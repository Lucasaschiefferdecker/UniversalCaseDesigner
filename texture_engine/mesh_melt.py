"""
Suavização por "derretimento" NA MALHA (sem Qt, numpy puro). Plano PLANO_SUAVIZACAO_NA_MALHA, Fase 1.

    melt_mesh(base, tris, h, active, level, pixel_mm, cancel_check=None, low_memory=True) -> (h_novo, info)

Só a ALTURA do relevo muda: quem chama monta o vértice como p + n * h, com p (superfície base) e n (normal) fixos. Por isso
nada aqui mexe em posições XYZ.

  base    (N, 3) posições SEM relevo            tris (M, 3)
  h       (N,)   altura em mm                   active (N,) bool: o vértice pode mudar
  level   "off" | "low" | "medium" | "high" (melt.LEVELS); pixel_mm = tamanho do pixel da textura

Vértice com active=False sai exatamente como entrou (condição de contorno).

Etapas, nesta ordem (vizinhança pela malha, sem laço Python por vértice):
  a) PICOS       vértice acima (ou abaixo) de TODOS os vizinhos é limitado a `teto` do maior (menor) vizinho;
  b) INCLINAÇÃO  aresta com |dh| > incl_max * comprimento na base tem o excesso dividido entre as pontas (ponta inativa não
                 anda, a ativa leva tudo). Cada vértice anda a MÉDIA das correções das arestas dele: a soma simples, em
                 atualização simultânea, passaria do ponto e oscilaria;
  c) DERRETER    difusão semi-implícita com pesos cotangentes da malha base e condutância de Tukey. A condutância é
                 calculada por TRIÂNGULO, com o gradiente de h: assim uma rampa tem a mesma condutância em todo lugar e
                 não entorta em malha irregular (por aresta, ela mudaria com a direção de cada aresta);
  d) ACABAMENTO  difusão curta sem Tukey.

Na difusão (c e d), vértices da borda ABERTA da malha ficam parados: ali o Laplaciano cotangente não reproduz uma rampa.
0_29_26: as contas usam vários núcleos (engine/par_mesh.py). O resultado não depende do número de threads.
"""

import math

import numpy as np

from engine import par_mesh
from texture_engine import melt
from texture_engine import memory as mem

# Raio máximo (em células da grade) do adensamento em volta do relevo. None = ceil(sigma / passo). Se a malha passar do
# dobro de triângulos da 0.29.18 com a mesma textura, o plano manda usar 1.
# 0_47_14: 2 células. Com o raio em mm, adensar o raio inteiro estouraria o teto de triângulos (e o teto apaga detalhe).
DENSITY_MAX_CELLS = 2

MIN_STEPS = 8                   # passos da difusão principal
MAX_STEPS = 200                 # 0_47_14: antes 16 (em malha fina o raio pedido não era alcançado)
MAX_POLISH_STEPS = 8
STEP_RATIO = 0.5                # alvo de tau * soma(w) por passo (acima disso o passo semi-implícito difunde menos)
DEGENERATE_EPS = 1e-10          # |e1 x e2| <= eps * (|e1|^2 + |e2|^2): triângulo sem área
SLOPE_EPS_MM = 1e-9
FLAT_EPS_MM = 1e-12

# Suavização em blocos (0_47_9): o pico de RAM das contas passa a depender do tamanho do bloco, não do modelo.
MELT_BYTES_PER_TRIANGLE = 360   # temporários das contas por triângulo do bloco (medido: ~360 a 375 B)
MIN_BLOCK_TRIANGLES = 300_000
MAX_BLOCK_TRIANGLES = 2_000_000
BLOCK_RAM_SHARE = 0.25          # fração do orçamento de RAM que um bloco pode usar
WHOLE_RAM_SHARE = 0.60          # a malha inteira só é usada se as contas couberem nesta fração (mais rápido)
BASE_RINGS = melt.SPIKE_PASSES + melt.SLOPE_PASSES + 2      # anéis de sobreposição, além das passadas de difusão


def block_triangles_for(count):
    """Triângulos por bloco conforme a RAM de agora; 0 = a malha inteira cabe de uma vez (sem o custo dos blocos)."""
    room = min(mem.available_ram_bytes(), mem.ram_budget_bytes())
    if count * MELT_BYTES_PER_TRIANGLE <= room * WHOLE_RAM_SHARE:
        return 0
    size = int(room * BLOCK_RAM_SHARE // MELT_BYTES_PER_TRIANGLE)
    size = max(MIN_BLOCK_TRIANGLES, min(MAX_BLOCK_TRIANGLES, size))
    return 0 if count <= size * 5 // 4 else size


def sigma_mm(level, pixel_mm):
    """Raio da difusão principal em mm para o nível (melt.LEVELS)."""
    values = melt.params(level)
    return max(melt.SIGMA_MIN_MM, values[5], values[0] * float(pixel_mm))


def dense_cells(level, pixel_mm, step_mm):
    """Quantas células em volta do relevo a malha precisa ter em resolução cheia para o derretimento poder arredondar."""
    cells = max(1, int(math.ceil(sigma_mm(level, pixel_mm) / float(step_mm) - 1e-9)))
    return cells if DENSITY_MAX_CELLS is None else min(cells, int(DENSITY_MAX_CELLS))


def melt_mesh(base, tris, h, active, level, pixel_mm, cancel_check=None, low_memory=True, progress=None,
              workers=None, block_triangles=None):
    """block_triangles: None = escolhe pela RAM; 0 = malha inteira; N = blocos de ~N triângulos (mesmo resultado, bit a bit).
    progress(fração 0..1, texto) opcional: só informa. Devolve (h_novo, info). Não altera os arrays de entrada. Ver o texto do módulo."""
    h_in = np.asarray(h)
    info = {"level": level, "spikes": 0, "slope_limited": 0, "diffuse_passes": 0, "polish_passes": 0, "sigma_mm": 0.0}
    if not melt.is_on(level):
        return h_in.copy(), info

    base = np.asarray(base, dtype=np.float64)
    tris = np.asarray(tris, dtype=np.int64)
    active = np.asarray(active, dtype=bool)
    count = len(h_in)
    if base.shape != (count, 3) or active.shape != (count,) or tris.ndim != 2 or tris.shape[1] != 3:
        raise ValueError("melt_mesh: formatos incompatíveis entre base, tris, h e active.")
    amplitude = float(np.abs(h_in).max()) if count else 0.0
    if amplitude <= FLAT_EPS_MM or not len(tris) or not active.any():
        return h_in.copy(), info

    info["sigma_mm"] = sigma_mm(level, pixel_mm)
    note = progress or (lambda _fraction, _text: None)
    size = block_triangles_for(len(tris)) if block_triangles is None else int(block_triangles)
    if size and len(tris) > size:
        return _melt_blocks(base, tris, h_in, active, amplitude, level, float(pixel_mm), cancel_check, low_memory,
                            note, workers, size, info)
    out = _melt_core(base, tris, h_in, active, amplitude, level, float(pixel_mm), cancel_check, low_memory, note,
                     workers, info)
    return out, info


def _melt_core(base, tris, h_in, active, amplitude, level, pixel_mm, cancel_check, low_memory, note, workers, info,
               median=None, owned=None):
    """
    As quatro etapas numa malha (ou num bloco). median: razão soma(w)/área da malha INTEIRA (define o nº de passos);
    owned (N,) bool: vértices que este bloco entrega (só eles entram nas contagens de `info`). Devolve h_novo.
    """
    count = len(h_in)
    dtype = np.float32 if low_memory else np.float64
    _radius, spike_fraction, max_slope, edge_slope, polish_px = melt.params(level)[:5]
    start = h_in.astype(dtype)
    cur = start.copy()

    _check(cancel_check)
    note(0.0, "mapeando as arestas")
    ei, ej, tri_edge = _edges(tris, count, workers)
    note(0.12, "removendo picos")
    info["spikes"] += _despike(cur, ei, ej, active, dtype(spike_fraction * amplitude), cancel_check, workers=workers,
                               owned=owned)
    note(0.20, "limitando inclinações")
    info["slope_limited"] += _limit_slope(cur, base, ei, ej, active, max_slope, cancel_check, workers=workers,
                                          owned=owned)

    _check(cancel_check)
    note(0.28, "preparando a difusão")
    geo = _Geometry(base, tris, ei, ej, tri_edge, count, dtype, workers)
    movable = active & (geo.area > 0) & ~geo.boundary
    if movable.any():
        done = _diffuse(cur, geo, movable, info["sigma_mm"], edge_slope, MIN_STEPS, MAX_STEPS, cancel_check,
                        lambda i, n: note(0.40 + 0.40 * i / n, "derretendo, passada %d de %d" % (i + 1, n)), median)
        info["diffuse_passes"] = max(info["diffuse_passes"], done)
        if polish_px > 0:
            done = _diffuse(cur, geo, movable, polish_px * pixel_mm, None, 1, MAX_POLISH_STEPS, cancel_check,
                            lambda i, n: note(0.80 + 0.20 * i / n, "acabamento, passada %d de %d" % (i + 1, n)), median)
            info["polish_passes"] = max(info["polish_passes"], done)

    # Soma só a VARIAÇÃO à entrada: o que não mudou fica bit a bit igual, mesmo com as contas em float32.
    out = h_in.copy()
    out[active] += (cur[active] - start[active]).astype(out.dtype)
    return out


def relax_3d(verts, tris, active, level, cancel_check=None):
    """
    0_47_14: alisamento de Taubin em 3D (encolhe e devolve) nos vértices `active`: diferente do derretimento da altura,
    move também para os lados, então desfaz degraus e facetas do desenho dos triângulos. Vértices inativos e de borda
    aberta não andam. Devolve o deslocamento (N, 3).
    """
    from scipy.sparse import coo_matrix
    count = len(verts)
    ei, ej, tri_edge = _edges(np.asarray(tris, dtype=np.int64), count)
    movable = np.array(active, dtype=bool)
    open_edges = np.bincount(tri_edge.ravel(), minlength=len(ei)) == 1
    movable[ei[open_edges]] = False
    movable[ej[open_edges]] = False
    del tri_edge, open_edges
    rows, cols = np.concatenate([ei, ej]), np.concatenate([ej, ei])
    adjacency = coo_matrix((np.ones(len(rows)), (rows, cols)), shape=(count, count)).tocsr()
    del rows, cols, ei, ej
    index = np.flatnonzero(movable)
    around = adjacency[index]
    degree = np.maximum(np.diff(around.indptr), 1)[:, None]
    out = np.array(verts, dtype=np.float64)
    for _ in range(melt.params(level)[6]):
        _check(cancel_check)
        for factor in (0.5, -0.53):
            out[index] += factor * (around @ out / degree - out[index])
    out -= verts
    return out


def _partition(base, tris, size):
    """Divide os triângulos em blocos compactos (corta ao meio no eixo mais comprido). Devolve (rótulo por triângulo, nº)."""
    centers = np.empty((len(tris), 3), dtype=np.float32)
    for lo in range(0, len(tris), 500_000):
        centers[lo:lo + 500_000] = base[tris[lo:lo + 500_000]].mean(axis=1)
    label = np.empty(len(tris), dtype=np.int32)
    stack, blocks = [np.arange(len(tris), dtype=np.int64)], 0
    while stack:
        index = stack.pop()
        if len(index) <= size:
            label[index] = blocks
            blocks += 1
            continue
        points = centers[index]
        axis = int(np.argmax(points.max(axis=0) - points.min(axis=0)))
        half = len(index) // 2
        order = np.argpartition(points[:, axis], half)
        stack += [index[order[:half]], index[order[half:]]]
    return label, blocks


class _Blocks:
    """Blocos com dono único por vértice e a sobreposição (anéis de vizinhos) que cada um precisa."""

    def __init__(self, base, tris, size):
        from scipy.sparse import coo_matrix
        self.tris = tris
        nv, nt = len(base), len(tris)
        label, self.count = _partition(base, tris, size)
        self.owner = np.full(nv, -1, dtype=np.int32)
        for k in range(3):
            self.owner[tris[:, k]] = label
        del label
        rows = np.empty(3 * nt, dtype=np.int32)
        for k in range(3):
            rows[k * nt:(k + 1) * nt] = tris[:, k]
        cols = np.tile(np.arange(nt, dtype=np.int32), 3)
        self.adjacent = coo_matrix((np.ones(3 * nt, dtype=np.int8), (rows, cols)), shape=(nv, nt)).tocsr()

    def take(self, block, rings):
        """(vértices globais, triângulos renumerados) do bloco com `rings` anéis em volta. Mantém a ordem original."""
        seen = self.owner == block
        frontier = np.flatnonzero(seen)
        used = np.zeros(len(self.tris), dtype=bool)
        for _ in range(rings):
            if not len(frontier):
                break
            near = self.adjacent[frontier].indices
            new = np.unique(near[~used[near]])
            used[new] = True
            corners = self.tris[new].ravel()
            frontier = np.unique(corners[~seen[corners]])
            seen[frontier] = True
        index = np.flatnonzero(seen)
        local = np.empty(len(seen), dtype=np.int64)
        local[index] = np.arange(len(index))
        return index, local[self.tris[np.flatnonzero(used)]]


def _melt_blocks(base, tris, h_in, active, amplitude, level, pixel_mm, cancel_check, low_memory, note, workers, size,
                 info):
    """
    Mesmas etapas, um bloco por vez. A sobreposição tem um anel por passada (cada passada só alcança o vizinho), então o
    resultado dos vértices do bloco é o mesmo da malha inteira. O nº de passos usa a mediana da malha inteira.
    """
    _check(cancel_check)
    note(0.0, "dividindo a malha em blocos")
    blocks = _Blocks(base, tris, size)
    dtype = np.float32 if low_memory else np.float64

    ratios = []
    for block in range(blocks.count):
        _check(cancel_check)
        note(0.1 * block / blocks.count, "medindo o bloco %d de %d" % (block + 1, blocks.count))
        index, local = blocks.take(block, 2)
        ei, ej, tri_edge = _edges(local, len(index), workers)
        geo = _Geometry(base[index], local, ei, ej, tri_edge, len(index), dtype, workers)
        pick = np.flatnonzero(active[index] & (geo.area > 0) & ~geo.boundary & (blocks.owner[index] == block))
        ratios.append(geo.vertex_sum(geo.weights(None, None))[pick] / geo.area[pick])
        del index, local, ei, ej, tri_edge, geo, pick
    ratios = np.concatenate(ratios)
    median = float(np.median(ratios)) if len(ratios) else 0.0
    del ratios

    polish_px = melt.params(level)[4]
    rings = BASE_RINGS + _step_count(info["sigma_mm"], median, MIN_STEPS, MAX_STEPS)
    if polish_px > 0:
        rings += _step_count(polish_px * pixel_mm, median, 1, MAX_POLISH_STEPS)

    out = mem.alloc(h_in.shape, h_in.dtype)                  # 0_47_11: no disco se não couber
    for lo in range(0, len(h_in), 1 << 20):
        out[lo:lo + (1 << 20)] = h_in[lo:lo + (1 << 20)]
    for block in range(blocks.count):
        _check(cancel_check)
        index, local = blocks.take(block, rings)
        owned = blocks.owner[index] == block
        part = _melt_core(base[index], local, h_in[index], active[index], amplitude, level, pixel_mm, cancel_check,
                          low_memory,
                          lambda f, text, b=block: note(0.1 + 0.9 * (b + f) / blocks.count,
                                                        "bloco %d de %d, %s" % (b + 1, blocks.count, text)),
                          workers, info, median=median, owned=owned)
        out[index[owned]] = part[owned]
        del index, local, owned, part
    info["blocks"] = blocks.count
    return out, info


def _step_count(sigma, median, min_steps, max_steps):
    ratio = 0.5 * float(sigma) ** 2 * median
    return int(min(max_steps, max(min_steps, math.ceil(ratio / STEP_RATIO))))


def _check(cancel_check):
    if cancel_check is not None and cancel_check():
        from texture_engine.test_model import Cancelled        # import tardio (test_model importa o motor)
        raise Cancelled()


def _blocks(func, size, workers):
    """func(lo, hi) sobre 0..size em blocos, em várias threads."""
    w = par_mesh._workers(workers, size)
    par_mesh._map(lambda r: func(*r), par_mesh.block_ranges(size, w), w)


def _edges(tris, count, workers=None):
    """Arestas únicas (ei < ej) e, por triângulo, o índice da aresta OPOSTA a cada canto (M, 3)."""
    pairs = np.stack([tris[:, [1, 2]], tris[:, [2, 0]], tris[:, [0, 1]]], axis=1)      # (M, 3, 2)
    lo = pairs.min(axis=2)
    hi = pairs.max(axis=2)
    keys = lo * np.int64(count) + hi
    del pairs, lo, hi
    uniq, inverse = par_mesh.par_unique(keys.ravel(), return_inverse=True, workers=workers)
    del keys
    return uniq // count, uniq % count, inverse.reshape(-1, 3)


def _despike(cur, ei, ej, active, cap, cancel_check, passes=melt.SPIKE_PASSES, workers=None, owned=None):
    """Picos e buracos isolados. Altera `cur` no lugar; devolve quantas alterações fez."""
    src = np.concatenate([ei, ej])
    dst = np.concatenate([ej, ei])
    order = par_mesh.argsort_stable(src, workers)
    src, dst = src[order], dst[order]
    verts, first = np.unique(src, return_index=True)          # CSR: vizinhos de verts[k] começam em first[k]
    del src, order
    use = active[verts]
    changed_total = 0
    for _ in range(passes):
        _check(cancel_check)
        top_all = np.empty(len(verts), dtype=cur.dtype)
        bottom_all = np.empty(len(verts), dtype=cur.dtype)

        def span(lo, hi):
            a = int(first[lo])
            b = int(first[hi]) if hi < len(verts) else len(dst)
            values = cur[dst[a:b]]
            top_all[lo:hi] = np.maximum.reduceat(values, first[lo:hi] - a)
            bottom_all[lo:hi] = np.minimum.reduceat(values, first[lo:hi] - a)

        _blocks(span, len(verts), workers)
        top, bottom = top_all[use], bottom_all[use]
        target = verts[use]
        old = cur[target]
        new = np.minimum(np.maximum(old, bottom - cap), top + cap)
        changed = int(np.count_nonzero(new != old))
        if not changed:
            break
        cur[target] = new
        changed_total += changed if owned is None else int(np.count_nonzero((new != old) & owned[target]))
    return changed_total


def _limit_slope(cur, base, ei, ej, active, max_slope, cancel_check, passes=melt.SLOPE_PASSES, workers=None,
                 owned=None):
    """Inclinação máxima por aresta, atualização simultânea. Altera `cur` no lugar; devolve o total de arestas limitadas."""
    diff = base[ej] - base[ei]
    limit = (max_slope * np.sqrt(np.einsum("ij,ij->i", diff, diff))).astype(cur.dtype)
    del diff
    move_i = active[ei]
    move_j = active[ej]
    usable = np.nonzero((move_i | move_j) & (limit > 0))[0]
    ei, ej, limit = ei[usable], ej[usable], limit[usable]
    move_i, move_j = move_i[usable], move_j[usable]
    count = len(cur)
    changed_total = 0
    for _ in range(passes):
        _check(cancel_check)
        d = np.empty(len(ei), dtype=cur.dtype)

        def difference(lo, hi):
            d[lo:hi] = cur[ej[lo:hi]] - cur[ei[lo:hi]]

        _blocks(difference, len(ei), workers)
        over = np.nonzero(np.abs(d) - limit > SLOPE_EPS_MM)[0]
        if not len(over):
            break
        changed_total += int(len(over) if owned is None else np.count_nonzero(owned[ei[over]]))
        step = np.sign(d[over]) * (np.abs(d[over]) - limit[over])
        both = move_i[over] & move_j[over]
        share = np.where(both, 0.5, 1.0)
        a, b = ei[over], ej[over]
        ma, mb = move_i[over], move_j[over]
        total = np.bincount(a[ma], (share * step)[ma], count) - np.bincount(b[mb], (share * step)[mb], count)
        hits = np.bincount(a[ma], minlength=count) + np.bincount(b[mb], minlength=count)
        moved = np.nonzero(hits)[0]
        cur[moved] += (total[moved] / hits[moved]).astype(cur.dtype)
    return changed_total


class _Geometry:
    """O que a difusão usa da malha BASE: cotangentes, métrica do gradiente por triângulo, área e borda por vértice."""

    def __init__(self, base, tris, ei, ej, tri_edge, count, dtype, workers=None):
        self.ei, self.ej, self.count = ei, ej, count
        self.workers = workers
        p0 = base[tris[:, 0]]
        e1 = base[tris[:, 1]] - p0
        e2 = base[tris[:, 2]] - p0
        del p0
        d11 = np.einsum("ij,ij->i", e1, e1)
        d22 = np.einsum("ij,ij->i", e2, e2)
        d12 = np.einsum("ij,ij->i", e1, e2)
        cross = np.cross(e1, e2)
        dbl = np.sqrt(np.einsum("ij,ij->i", cross, cross))      # 2 * área
        del e1, e2, cross
        good = dbl > DEGENERATE_EPS * (d11 + d22)
        self.tris = tris[good]
        self.tri_edge = tri_edge[good]
        d11, d12, d22, dbl = d11[good], d12[good], d22[good], dbl[good]

        # meia cotangente do ângulo de cada canto = peso da aresta oposta vindo deste triângulo
        half = 0.5 / dbl
        self.cot = np.stack([d12 * half, (d11 - d12) * half, (d22 - d12) * half], axis=1).astype(dtype)
        # |grad h|^2 = g11*a^2 + 2*g12*a*b + g22*b^2, com a = h1 - h0 e b = h2 - h0
        inv = 1.0 / (dbl * dbl)
        self.g11 = (d22 * inv).astype(dtype)
        self.g12 = (-d12 * inv).astype(dtype)
        self.g22 = (d11 * inv).astype(dtype)

        self.area = np.bincount(self.tris.ravel(), np.repeat(dbl / 6.0, 3), count)
        uses = np.bincount(self.tri_edge.ravel(), minlength=len(ei))
        open_edges = uses == 1
        self.boundary = np.zeros(count, dtype=bool)
        self.boundary[ei[open_edges]] = True
        self.boundary[ej[open_edges]] = True

        # somas por aresta e por vértice em vários núcleos (montadas uma vez, usadas em todas as passadas)
        self.sum_edges = par_mesh.GroupSum(self.tri_edge.ravel(), len(ei), workers)
        self.sum_i = par_mesh.GroupSum(ei, count, workers)
        self.sum_j = par_mesh.GroupSum(ej, count, workers)

    def weights(self, h, edge_slope):
        """Peso de cada aresta (>= 0). edge_slope None = sem condutância (acabamento)."""
        value = self.cot
        if edge_slope is not None:
            value = np.empty_like(self.cot)

            def span(lo, hi):
                t = self.tris[lo:hi]
                h0 = h[t[:, 0]]
                a = h[t[:, 1]] - h0
                b = h[t[:, 2]] - h0
                grad2 = self.g11[lo:hi] * a * a + 2 * self.g12[lo:hi] * a * b + self.g22[lo:hi] * b * b
                conduct = 1 - np.clip(grad2 / (edge_slope * edge_slope), 0, 1)
                conduct *= conduct                               # Tukey: (1 - (s/K)^2)^2
                value[lo:hi] = self.cot[lo:hi] * conduct[:, None]

            _blocks(span, len(self.tris), self.workers)
        total = self.sum_edges(value)
        return np.maximum(total, 0.0).astype(self.cot.dtype)

    def vertex_sum(self, w):
        return self.sum_i(w) + self.sum_j(w)


def _diffuse(cur, geo, movable, sigma_mm, edge_slope, min_steps, max_steps, cancel_check, on_step=None,
             median=None):
    """
    Calor até o tempo t = sigma^2 / 2 em passos semi-implícitos, escrito pela variação (um campo constante não muda nada):
        h_i += tau * soma(w * (h_j - h_i)) / (1 + tau * soma(w)),   tau = (t / n) / A_i
    Altera `cur` no lugar (só os vértices `movable`); devolve n.
    """
    _check(cancel_check)
    index = np.nonzero(movable)[0]
    time = 0.5 * float(sigma_mm) ** 2
    if not time > 0:
        return 0
    inv_area = 1.0 / geo.area[index]
    if median is None:
        median = float(np.median(geo.vertex_sum(geo.weights(cur, None))[index] * inv_area))
    steps = _step_count(sigma_mm, median, min_steps, max_steps)
    tau = (time / steps) * inv_area
    fixed = geo.weights(cur, None) if edge_slope is None else None       # sem proteção de borda os pesos não mudam
    for step in range(steps):
        _check(cancel_check)
        if on_step is not None:
            on_step(step, steps)
        w = fixed if fixed is not None else geo.weights(cur, edge_slope)
        flux = np.empty(len(w), dtype=w.dtype)

        def span(lo, hi):
            flux[lo:hi] = w[lo:hi] * (cur[geo.ej[lo:hi]] - cur[geo.ei[lo:hi]])

        _blocks(span, len(w), geo.workers)
        pull = geo.sum_i(flux) - geo.sum_j(flux)
        total = geo.vertex_sum(w)
        cur[index] += (tau * pull[index] / (1.0 + tau * total[index])).astype(cur.dtype)
    return steps
