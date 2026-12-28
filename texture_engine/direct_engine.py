"""
MOTOR DIRETO (malha paramétrica) dos modelos de teste "mini" e "slab" (sem Qt).

Em vez de remalhar e refinar por tentativa e erro, a malha final é CONSTRUÍDA direto: a superfície do modelo é analítica
(texture_engine/box_param.py), a textura é um mapa de altura conhecido (texture_engine/height_field.py) e a posição de cada
vértice é uma fórmula. Os triângulos a mais saem da decimação RTIN (texture_engine/rtin.py) em UMA passada, com erro máximo
garantido nos vértices de grade. Documento de projeto: ATUALIZACAO_TESTE_MOTOR_PARAMETRICO.txt.

    render_box(dims, depth, settings, progress=None, cancel_check=None, workers=None) -> {"verts", "tris", "info", "note"}

Fluxo (seção 9.1):
    1. mapa de altura (potência de 2, sem suavização), plano de precisão e passo g da grade;
    2. vetores 1D V_X, V_Y, V_Z (compartilhados entre as faces) e cobertura de cada face em ladrilhos quadrados de lado 2^k;
    3. por face e por lote de ladrilhos: altura, erro RTIN, extração. Ladrilhos PLANOS e regulares são INSTANCIADOS: a
       decimação é calculada UMA vez por "classe de fase" da textura (periódica) e copiada para todos os ladrilhos da classe;
    4. solda por CHAVE inteira (sem comparar floats), descarte de degenerados e concatenação;
    4b. suavização NA MALHA (mesh_melt), na placa de teste e na capinha: muda apenas a altura de cada vértice.
       Quando ligada, a etapa 3 força resolução cheia em volta do relevo, para haver vértices onde arredondar;
    5. checagens (aresta aberta, volume, caixa) e medida do erro de relevo;
    6. devolve (mesmos campos que a interface lê em texture_window._show_test_summary).

Constantes (seção 16): TILE_MAX, TOL_FORMA_MM, ENGINE_FLOOR_MM, LOTE_VERTICES, USE_INSTANCING.
O resultado NÃO depende do número de threads: os lotes são independentes e juntados na ordem fixa (face, ladrilho).
"""

import math
import time

import numpy as np

from engine import par_mesh
from texture_engine import mesh_cache
from texture_engine import memory as mem
from texture_engine import box_param as bp
from texture_engine.corner_flip import flip_flat_triangles
from texture_engine import height_field as hf
from texture_engine import melt
from texture_engine import mesh_melt as mm
from texture_engine import precision as prec
from texture_engine import ram_guard
from texture_engine import out_of_core
from texture_engine import rtin

TILE_MAX = bp.TILE_MAX                 # lado máximo do ladrilho RTIN, em células (potência de 2; 32 a 128 aceitáveis)
TOL_FORMA_MM = 0.02                    # fidelidade da superfície base (igual à "Forma" da malha adaptativa antiga)
ENGINE_FLOOR_MM = prec.ENGINE_FLOOR_MM  # piso do passo g da grade (0,02 mm)
LOTE_VERTICES = 250_000                # vértices por lote de ladrilhos (limita a RAM de pico). 0_46_13: antes 1 milhão - um modelo
                                       # pequeno virava 1 a 3 lotes e só 1 a 3 núcleos trabalhavam; o lote fixo mantém o resultado igual em qualquer nº de threads
USE_INSTANCING = True                  # False só para o teste T6 (instanciado == calculado direto)
VERIFY_SAMPLES_PER_BATCH = 200         # pontos sorteados por lote para medir o erro de relevo (seção 7.5)
VERIFY_SEED = 20261213
COMFORT_RAM_BYTES = 2 * 2 ** 30        # RAM livre a partir da qual todos os núcleos trabalham
RESERVE_RAM_BYTES = 512 * 2 ** 20      # nunca contar com isto
TASK_RAM_BYTES = 200 * 2 ** 20         # folga por lote em andamento
ARC_CELLS = 8.0                        # células por raio de borda: o passo g nunca passa de e / ARC_CELLS (fidelidade dos arcos)
ENGINE_NAME = "direto"


def _cancelled_exception():
    from texture_engine.test_model import Cancelled        # import tardio: test_model importa este módulo
    return Cancelled


class _Context:
    """Tudo que os lotes consultam (somente leitura depois de montado: seguro para threads)."""

    def __init__(self, dims, depth, tile_mm, tol_mm, step_px, pixel_mm, tile_max, instancing):
        self.dims = dims
        self.depth = depth
        self.tile_mm = float(tile_mm)
        self.tol_mm = float(tol_mm)
        self.tol_form = TOL_FORMA_MM
        self.step_px = float(step_px)
        self.pixel_mm = float(pixel_mm)
        self.g = self.step_px * self.pixel_mm
        self.tile_max = int(tile_max)
        self.instancing = bool(instancing)
        self.dense_cells = 0                     # > 0: suavização na malha, adensar este raio em volta do relevo
        self.vectors, self.starts = bp.lattice_vectors(dims, self.pixel_mm, self.step_px)
        self.counts = tuple(len(v) - 1 for v in self.vectors)            # células por eixo
        self.height = hf.HeightField(depth, self.tile_mm, self.g)
        h, w = depth.shape
        self.period_u = max(1, int(round(w / self.step_px)))              # período da textura, em passos do lattice
        self.period_v = max(1, int(round(h / self.step_px)))


# ---------------------------------------------------------------------------
# Um lote de ladrilhos do mesmo lado: altura + erro + extração
# ---------------------------------------------------------------------------

def _face_points(ctx, name, fi, fj):
    """Pontos da caixa proxy nos índices (fi, fj) dos vetores da face -> (q (..., 3))."""
    face = bp.FACES[name]
    q = np.empty(fi.shape + (3,), dtype=np.float64)
    q[..., face["u"]] = ctx.vectors[face["u"]][fi]
    q[..., face["v"]] = ctx.vectors[face["v"]][fj]
    q[..., face["fixed"]] = bp.face_bound(ctx.dims, name)
    return q


def _dense_marks(side, local, cells):
    """Marca (nb, nv) os vértices a até `cells` células de um ponto em que a altura não é linear (local > 1)."""
    from scipy import ndimage
    nb, n1 = len(local), side + 1
    mark = (local > 1.0).reshape(nb, n1, n1).view(np.uint8)
    size = (1, 2 * cells + 1, 2 * cells + 1)
    return ndimage.maximum_filter(mark, size=size, mode="constant").reshape(nb, n1 * n1).astype(bool)


def _tile_batch(ctx, name, side, i0, j0, keep_error=False):
    """Avalia e decima nb ladrilhos de lado `side`. Devolve dict com a malha local de cada ladrilho (keep_error: só o erro RTIN)."""
    nb = len(i0)
    n1 = side + 1
    nv = n1 * n1
    axis = np.arange(n1, dtype=np.int64)
    fi = (np.asarray(i0, dtype=np.int64)[:, None, None] + axis[None, None, :]) + np.zeros((1, n1, 1), dtype=np.int64)
    fj = (np.asarray(j0, dtype=np.int64)[:, None, None] + axis[None, :, None]) + np.zeros((1, 1, n1), dtype=np.int64)
    fi = fi.reshape(nb, nv)
    fj = fj.reshape(nb, nv)
    q = _face_points(ctx, name, fi, fj).reshape(-1, 3)
    p, n = bp.surface_point(q, ctx.dims)
    h = ctx.height(p, n)
    P = p + n * h[:, None]
    local = rtin.local_errors(side, h.reshape(nb, nv, 1), ctx.tol_mm) if ctx.dense_cells else None
    if keep_error:
        # relevo e forma SEPARADOS (erro total = max(relevo / m, forma) quando a tolerância do relevo sobe m vezes). Com o
        # adensamento, o relevo depende de m (as marcas mudam): quem chama recalcula a partir de P e local.
        relief = None if ctx.dense_cells else rtin.compute_errors(side, P.reshape(nb, nv, 3), ctx.tol_mm)
        return relief, rtin.compute_errors(side, p.reshape(nb, nv, 3), ctx.tol_form), local, P.reshape(nb, nv, 3)
    forced = _dense_marks(side, local, ctx.dense_cells) if ctx.dense_cells else None
    err = rtin.compute_errors(side, P.reshape(nb, nv, 3), ctx.tol_mm, p.reshape(nb, nv, 3), ctx.tol_form, forced)
    tb, a, b, c = rtin.extract(side, err)
    return {"name": name, "side": side, "nb": nb, "nv": nv, "fi": fi, "fj": fj, "p": p, "n": n, "h": h, "P": P,
            "tb": tb, "a": a, "b": b, "c": c}


def _used_vertices(batch):
    """(usado (nb*nv,) bool, novo_id (nb*nv,) int64) dos vértices realmente referenciados pelos triângulos."""
    nv, nb = batch["nv"], batch["nb"]
    gid = [batch["tb"] * nv + batch[k] for k in ("a", "b", "c")]
    used = np.zeros(nb * nv, dtype=bool)
    for g in gid:
        used[g] = True
    new_id = np.cumsum(used) - 1
    return used, new_id, gid


def _emit_generic(ctx, batch):
    """Vértices usados + chaves + triângulos (índices locais ao lote) de um lote avaliado direto."""
    used, new_id, gid = _used_vertices(batch)
    keys = bp.vertex_keys(batch["name"], batch["fi"].reshape(-1), batch["fj"].reshape(-1), ctx.counts)
    verts = batch["P"][used]
    tris = np.stack([new_id[gid[0]], new_id[gid[1]], new_id[gid[2]]], axis=1)
    if bp.FACES[batch["name"]]["flip"]:
        tris = tris[:, [0, 2, 1]]
    return verts, keys[used], tris


def _verify(ctx, batch, rng, count=VERIFY_SAMPLES_PER_BATCH):
    """
    Erro de relevo medido (seção 7.5): sorteia pontos DENTRO dos triângulos finais, compara a posição linear do triângulo com a
    posição "verdadeira" (superfície base + relevo avaliados nesse ponto da grade). Devolve array de distâncias em mm.
    """
    ntri = len(batch["tb"])
    if ntri == 0:
        return np.zeros(0)
    k = min(count, ntri)
    pick = rng.integers(0, ntri, size=k)
    bary = rng.random((k, 3))
    bary /= bary.sum(axis=1, keepdims=True)
    tb = batch["tb"][pick]
    corner = [tb * batch["nv"] + batch[key][pick] for key in ("a", "b", "c")]
    face = bp.FACES[batch["name"]]
    uv = []
    for axis_key in ("fi", "fj"):
        idx = batch[axis_key].reshape(-1)
        vec = ctx.vectors[face["u"] if axis_key == "fi" else face["v"]]
        uv.append(sum(bary[:, m] * vec[idx[corner[m]]] for m in range(3)))
    q = np.empty((k, 3), dtype=np.float64)
    q[:, face["u"]] = uv[0]
    q[:, face["v"]] = uv[1]
    q[:, face["fixed"]] = bp.face_bound(ctx.dims, batch["name"])
    p, n = bp.surface_point(q, ctx.dims)
    truth = p + n * ctx.height(p, n)[:, None]
    linear = sum(bary[:, m][:, None] * batch["P"][corner[m]] for m in range(3))
    return np.linalg.norm(truth - linear, axis=1)


def _generic_task(ctx, name, side, i0, j0, task_id):
    """Tarefa: ladrilhos avaliados direto. Devolve (verts, keys, tris, erros)."""
    batch = _tile_batch(ctx, name, side, i0, j0)
    verts, keys, tris = _emit_generic(ctx, batch)
    rng = np.random.default_rng([VERIFY_SEED, task_id])
    return verts, keys, tris, _verify(ctx, batch, rng)


# ---------------------------------------------------------------------------
# Instanciação de ladrilhos planos (seção 7.4)
# ---------------------------------------------------------------------------

def _class_data(ctx, name, rep_i0, rep_j0):
    """
    Decimação de cada ladrilho representante (um por classe): devolve lista de (vértices locais usados, triângulos
    compactos, alturas dos vértices usados) e as medidas de erro dos representantes.
    """
    side = ctx.tile_max
    batch = _tile_batch(ctx, name, side, rep_i0, rep_j0)
    used, new_id, gid = _used_vertices(batch)
    nv, nb = batch["nv"], batch["nb"]
    per_tile = used.reshape(nb, nv).sum(axis=1)
    offset = np.cumsum(per_tile) - per_tile
    order = np.argsort(batch["tb"], kind="stable")
    tb = batch["tb"][order]
    tri_compact = np.stack([new_id[gid[m]][order] - offset[tb] for m in range(3)], axis=1)
    cut = np.searchsorted(tb, np.arange(nb + 1))
    out = []
    used2d = used.reshape(nb, nv)
    h2d = batch["h"].reshape(nb, nv)
    for r in range(nb):
        local = np.nonzero(used2d[r])[0]
        out.append((local, tri_compact[cut[r]:cut[r + 1]], h2d[r, local]))
    rng = np.random.default_rng([VERIFY_SEED, 7_000_001, nb])
    return out, _verify(ctx, batch, rng, count=max(VERIFY_SAMPLES_PER_BATCH, 4 * nb))


def _instance_task(ctx, name, data, i0, j0):
    """Tarefa: copia a decimação de uma classe para os ladrilhos (i0, j0) dela. Devolve (verts, keys, tris)."""
    local, tri, h = data
    side = ctx.tile_max
    n1 = side + 1
    face = bp.FACES[name]
    nm, nu = len(i0), len(local)
    ii = np.asarray(i0, dtype=np.int64)[:, None] + (local % n1)[None, :]
    jj = np.asarray(j0, dtype=np.int64)[:, None] + (local // n1)[None, :]
    verts = np.empty((nm, nu, 3), dtype=np.float64)
    verts[..., face["u"]] = ctx.vectors[face["u"]][ii]
    verts[..., face["v"]] = ctx.vectors[face["v"]][jj]
    verts[..., face["fixed"]] = bp.face_bound(ctx.dims, name) + face["side"] * h[None, :]
    keys = bp.vertex_keys(name, ii.reshape(-1), jj.reshape(-1), ctx.counts)
    tris = tri[None, :, :] + (np.arange(nm, dtype=np.int64) * nu)[:, None, None]
    tris = tris.reshape(-1, 3)
    if face["flip"]:
        tris = tris[:, [0, 2, 1]]
    return verts.reshape(-1, 3), keys, tris


# ---------------------------------------------------------------------------
# Execução das tarefas (ordem fixa; threads opcionais)
# ---------------------------------------------------------------------------

def _in_flight(workers):
    """Quantos lotes podem estar em andamento agora: folga = 2 por núcleo; RAM apertada = menos (mínimo 1)."""
    free = mem.available_ram_bytes()
    if free >= COMFORT_RAM_BYTES:
        return 2 * workers
    return max(1, min(workers, int((free - RESERVE_RAM_BYTES) // TASK_RAM_BYTES)))


def _run_tasks(tasks, workers, check, tick, sink=None):
    """Roda as tarefas (funções sem argumento) e devolve os resultados NA ORDEM. `check()` levanta Cancelled."""
    results = [None] * len(tasks)
    if workers <= 1 or len(tasks) <= 1:
        for index, task in enumerate(tasks):
            check()
            results[index] = task()
            if sink is not None:
                sink(results[index])
                results[index] = None
            tick(index + 1, len(tasks))
        return results
    from concurrent.futures import ThreadPoolExecutor
    from concurrent.futures import TimeoutError as FutureTimeout
    import threading
    stop = threading.Event()

    def guarded(task):
        if stop.is_set():
            return None
        return task()

    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ucd-par")
    futures = [None] * len(tasks)
    submitted = 0
    try:
        for index in range(len(tasks)):
            # 0_47_9: só mantém em andamento o que a RAM livre de agora comporta (volta a subir quando sobra)
            while submitted < len(tasks) and (submitted <= index or submitted - index < _in_flight(workers)):
                futures[submitted] = pool.submit(guarded, tasks[submitted])
                submitted += 1
            while True:
                try:
                    results[index] = futures[index].result(timeout=0.2)
                    break
                except FutureTimeout:
                    check()
            futures[index] = None
            if sink is not None:                       # entrega na ordem e solta o bloco da RAM
                sink(results[index])
                results[index] = None
            tick(index + 1, len(tasks))
        return results
    except BaseException:
        stop.set()
        for future in futures:
            if future is not None:
                future.cancel()
        raise
    finally:
        pool.shutdown(wait=True)


# ---------------------------------------------------------------------------
# Montagem das tarefas de uma face
# ---------------------------------------------------------------------------

def _plan_face(ctx, name):
    """Divide a face em ladrilhos. Devolve (tiles_genericos [(lado, i0, j0)], instanciaveis (i0, j0 arrays) ou None)."""
    face = bp.FACES[name]
    vu, vv = ctx.vectors[face["u"]], ctx.vectors[face["v"]]
    cu, cv = len(vu) - 1, len(vv) - 1
    tiles = bp.cover(cu, cv, ctx.tile_max)
    i0, j0, side = tiles[:, 0], tiles[:, 1], tiles[:, 2]
    inst = np.zeros(len(tiles), dtype=bool)
    if ctx.instancing:
        cand = (side == ctx.tile_max) & (i0 >= 1) & (i0 + side <= cu - 1) & (j0 >= 1) & (j0 + side <= cv - 1)
        if cand.any():
            ci = np.nonzero(cand)[0]
            flat = bp.flat_rect_ok(ctx.dims, name, vu[i0[ci]], vu[i0[ci] + side[ci]], vv[j0[ci]], vv[j0[ci] + side[ci]])
            inst[ci[flat]] = True
    return tiles, inst



# ---------------------------------------------------------------------------
# Teto de triângulos do teste (0_29_4)
# ---------------------------------------------------------------------------
# O teste antigo respeitava VIEW_MAX_TRIANGLES (3 M: o visualizador e o STL de teste não precisam de mais). O motor direto
# perdeu esse teto: a placa do tamanho da capinha passou a gerar 12 a 24 milhões de triângulos (RAM de 2 a 3,4 GB, normais,
# upload para a GPU e STL gigantes). Agora a tolerância de relevo sobe só o bastante para caber no teto. O erro RTIN já é
# guardado normalizado (erro / tolerância), então "tolerância x m" é só dividir o erro por m: uma amostra de ladrilhos de cada
# face e de cada tamanho dá a contagem para vários m sem calcular a malha inteira.

TOLERANCE_STEP = 1.25                  # passo geométrico dos multiplicadores testados
TOLERANCE_MAX_MULT = 6.0               # teto do multiplicador: acima disso o relevo começa a sumir, então o teto de triângulos NÃO é cumprido e o aviso diz isso
SAMPLE_TILES_PER_GROUP = 6             # ladrilhos medidos por (face, lado)
TRIANGLE_MARGIN = 0.92                 # a estimativa é por amostra: mira um pouco abaixo do teto


def _estimate_counts(ctx, plans, mults, step=None):
    """Triângulos estimados (float) para cada multiplicador de tolerância em `mults`, por amostra de ladrilhos."""
    totals = np.zeros(len(mults), dtype=np.float64)
    groups = [(name, side) for name in bp.FACE_ORDER for side in sorted(set(int(v) for v in plans[name][0][:, 2]))]
    for done, (name, side) in enumerate(groups):
        if step is not None:
            step(done, len(groups))                      # 0_29_30: avanço visível, cancelável e com limite de RAM
        tiles = plans[name][0]
        sel = np.nonzero(tiles[:, 2] == side)[0]
        take = min(len(sel), SAMPLE_TILES_PER_GROUP)
        pick = sel[np.unique(np.linspace(0, len(sel) - 1, take).astype(np.int64))]
        err_relief, err_form, local, P = _tile_batch(ctx, name, side, tiles[pick, 0], tiles[pick, 1], keep_error=True)
        for k, mult in enumerate(mults):
            if local is None:
                scaled = err_relief / mult
            else:
                forced = _dense_marks(side, local / mult, ctx.dense_cells)
                scaled = rtin.compute_errors(side, P, ctx.tol_mm * mult, forced=forced)
            count = len(rtin.extract(side, np.maximum(scaled, err_form))[0])
            totals[k] += count * (len(sel) / float(len(pick)))
    return totals


def _fit_tolerance(ctx, plans, max_triangles, step=None):
    """
    Menor multiplicador m >= 1 da tolerância para o qual a malha estimada cabe em `max_triangles`. Devolve (m, estimativa em m = 1,
    estimativa final). m = 1 quando já cabe.
    """
    mults = [1.0]
    while mults[-1] < TOLERANCE_MAX_MULT:
        mults.append(min(TOLERANCE_MAX_MULT, mults[-1] * TOLERANCE_STEP))
    est = _estimate_counts(ctx, plans, mults, step)
    goal = float(max_triangles) * TRIANGLE_MARGIN
    for k, mult in enumerate(mults):
        if est[k] <= goal:
            return mult, float(est[0]), float(est[k])
    return mults[-1], float(est[0]), float(est[-1])


LEAN_EDGE_CHECK_TRIANGLES = 3_000_000   # acima disso a checagem de arestas usa a versão enxuta (RAM)
BLOCK_CHECK_TRIANGLES = 1_000_000       # acima disso a checagem é feita em blocos


def _edge_report_lean(tris):
    """
    (abertas, não-manifold) como engine.mesh_utils.edge_report, mas com ~1/6 da RAM: só as chaves das arestas sem direção,
    ordenadas no próprio lugar. (A consistência de orientação fica com o volume com sinal.)
    """
    t = np.asarray(tris)
    base = np.int64(int(t.max()) + 1)
    keys = np.empty(3 * len(t), dtype=np.int64)
    n = len(t)
    for col, (i, j) in enumerate(((0, 1), (1, 2), (2, 0))):
        lo = np.minimum(t[:, i], t[:, j]).astype(np.int64)
        hi = np.maximum(t[:, i], t[:, j]).astype(np.int64)
        keys[col * n:(col + 1) * n] = lo * base + hi
    keys.sort()
    same = keys[1:] == keys[:-1]                    # só booleanos: 1 byte por aresta
    del keys
    left = np.concatenate([[False], same])           # igual ao vizinho da esquerda
    right = np.concatenate([same, [False]])          # igual ao vizinho da direita
    open_edges = int(np.count_nonzero(~left & ~right))
    triple = int(np.count_nonzero(same[1:] & same[:-1]))   # 3 iguais seguidos = aresta em 3+ faces
    return open_edges, triple


def _batch_size(side):
    return max(1, LOTE_VERTICES // ((side + 1) * (side + 1)))


def render_box(*args, **kwargs):
    """Ver _render_box; o monitor de RAM fica ligado durante toda a geração."""
    with ram_guard.RamGuard() as guard:
        settings = args[2] if len(args) > 2 else kwargs.get("settings", {})
        guard.set_profile(melt.is_on(melt.level_of(settings)))
        out = _render_box(guard, *args, **kwargs)
        melt_info = out["info"].get("suavizacao_malha")
        # suavização com a malha inteira não representa o mínimo necessário (os blocos gastam menos): não serve de medida
        if not out["info"]["cache_malha"] and (not melt_info or "blocks" in melt_info):
            guard.learn(len(out["tris"]))
        return out


def _render_box(guard, dims, depth, settings, progress=None, cancel_check=None, workers=None, tile_max=None, instancing=None,
               max_triangles=None, height_factory=None, z_offset=0.0):
    """
    Malha texturizada do modelo analítico `dims` (box_param.make_dims) com o mapa de altura `depth` (H, W) em mm.
    Devolve {"verts" (N, 3) float64, "tris" (M, 3) int64, "info", "note"}. `settings`: tile_mm, quality, smoothing (como o resto
    do projeto). Levanta test_model.Cancelled se `cancel_check()` ficar verdadeiro.
    `max_triangles` (0_29_4): teto aproximado de triângulos; acima dele a tolerância de relevo sobe o necessário (info["teto"]).

    0_29_6 (Fase 1 da migração do motor da capinha) - dois GANCHOS, ambos opcionais (sem eles o resultado é idêntico ao de antes):
      height_factory(mapa, tile_mm, passo_mm) -> altura(p, n): troca a função de altura. Recebe o mapa JÁ preparado (potência
        de 2, sem suavização) e devolve um chamável que, para pontos p (N, 3) da superfície no sistema LOCAL da caixa
        (z de 0 a T) e suas normais n (N, 3), devolve a altura em mm (N,). É por aqui que a capinha injeta a classificação de
        região por vértice, o mapeamento em fita e o limite de depressão. Com ele a INSTANCIAÇÃO de ladrilhos fica desligada
        (a altura deixa de ser periódica) e o mapa todo zero NÃO vira "caixa lisa" (a função decide).
      z_offset: soma ao z de todos os vértices da malha final (a caixa local vai de 0 a T; o envelope da capinha vai de
        z_min a z_max). Aplicado DEPOIS das checagens, que continuam no sistema local.
    """
    t_start = time.perf_counter()
    stage = {}
    cancelled = _cancelled_exception()
    tile_max = int(tile_max or TILE_MAX)
    instancing = USE_INSTANCING if instancing is None else bool(instancing)
    if height_factory is not None:
        instancing = False

    def check():
        if cancel_check is not None and cancel_check():
            raise cancelled()

    def report(percent, text):
        check()
        if progress is not None:
            progress(int(percent), str(text))

    if workers is None:
        from engine.parallel import in_worker, resolve_workers
        workers = 1 if in_worker() else resolve_workers(None)
    workers = max(1, int(workers))

    user_cancel = cancel_check

    def cancel_check():                                      # consultado dentro dos laços (lotes e suavização)
        guard.check()
        return bool(user_cancel is not None and user_cancel())

    # -- etapa 1: mapa, plano e passo da grade ------------------------------------------------------------------------
    report(5, "Preparando o mapa de relevo")
    t0 = time.perf_counter()
    tile_mm = float(settings["tile_mm"])
    if not tile_mm > 0:
        raise bp.BoxError("A largura da textura deve ser maior que zero.")
    depth = np.asarray(depth)
    if depth.ndim != 2 or min(depth.shape) < 1:
        raise bp.BoxError("Mapa de profundidade inválido.")
    log = list(dims.get("log", []))
    flat_relief = (not np.any(depth)) and height_factory is None
    level = melt.level_of(settings)
    mesh_level = level if (not flat_relief and melt.is_on(level)) else None
    if flat_relief:
        a = np.zeros((hf.MIN_SIDE_PX, hf.MIN_SIDE_PX), dtype=np.float64)
        mode, _legacy = prec.normalize_mode(hf.sanitize_quality(settings)["quality"])
        plan = prec.make_plan(mode, a, tile_mm)
        pixel = tile_mm / a.shape[1]
        want = max(dims["e"] / ARC_CELLS, ENGINE_FLOOR_MM)       # sem relevo basta amostrar bem os arcos da borda
        step_px = 2.0 ** math.ceil(math.log2(want / pixel))
        prep = {"resampled": False, "shape": a.shape, "pixel_mm": pixel, "mode": mode, "log": []}
    else:
        a, plan, prep = hf.prepare_map(depth, tile_mm, settings)
        pixel = prep["pixel_mm"]
        step_px = 2.0 ** hf.step_exponent(plan["mode"], pixel)
        # Pixel grande (textura de baixa resolução): o passo da tabela não amostra bem os arcos da borda (a decimação só tira
        # vértices, não cria). Afina o passo (potências de 2, alinhado ao pixel) até ter ARC_CELLS células por raio de borda.
        finer = 0
        while step_px * pixel > dims["e"] / ARC_CELLS and step_px * pixel / 2.0 >= ENGINE_FLOOR_MM:
            step_px /= 2.0
            finer += 1
        if finer:
            log.append("passo da grade afinado %dx para amostrar bem as bordas arredondadas (pixel grande)" % (2 ** finer))
    log.extend(prep["log"])
    ctx = _Context(dims, a, tile_mm, plan["tol_mm"], step_px, pixel, tile_max, instancing)
    if height_factory is not None:
        ctx.height = height_factory(a, tile_mm, ctx.g)          # 0_29_6: altura externa (capinha); lida em _tile_batch e _verify
    # Altura externa sem active() (bolso base): nada a suavizar nem a adensar.
    can_melt = not flat_relief and (height_factory is None or hasattr(ctx.height, "active"))
    melts = bool(mesh_level) and can_melt
    if can_melt:
        # 0_47_28: o MESMO adensamento com a suavização desligada ou em qualquer nível: a malha base é uma só, e ligar ou
        # trocar a suavização só suaviza a malha já pronta (ponto de retorno)
        ctx.dense_cells = max(mm.dense_cells(name, pixel, ctx.g) for name in melt.LEVELS)
    stage["mapa"] = time.perf_counter() - t0

    # -- ponto de retorno (0_47_15): malha soldada, antes da suavização ------------------------------------------------
    key = None
    factory_data = None if height_factory is None else getattr(height_factory, "cache_data", None)
    flat_base = factory_data is not None and "bolso_liso" in factory_data
    if flat_base:
        # 0_47_18: o bolso liso não tem textura; com tolerância fixa (a de forma) ele só depende das medidas e da grade
        ctx.tol_mm = ctx.tol_form
        key = mesh_cache.make_key(flat=factory_data, dims=dims, tile_mm=tile_mm, pixel=pixel, step=step_px,
                                  tile_max=tile_max, max_triangles=max_triangles)
    elif not flat_relief and (height_factory is None or factory_data is not None):
        key = mesh_cache.make_key(
            depth=depth, dims=dims, tile_mm=tile_mm, quality=hf.sanitize_quality(settings), tile_max=tile_max,
            instancing=instancing, max_triangles=max_triangles, dense_cells=ctx.dense_cells, factory=factory_data)
    region_stats = getattr(height_factory, "stats", None)
    # segundo ponto de retorno: já suavizada (mudar furos ou outra parte da capinha não repete a suavização)
    smooth_key = None
    if key is not None and melts:
        smooth_key = mesh_cache.make_key(mesh=key, level=mesh_level, low_memory=bool(settings.get("melt_low_memory", True)))
    limit = getattr(height_factory, "limit", None)

    def usable(entry):
        """Com outro limite de espessura, a malha só serve se nenhum dos dois limites cortaria o relevo dela."""
        if entry is None or limit is None:
            return entry
        old = entry[1]["limit"]
        inf = float("inf")
        then, now = (inf if v is None else v for v in (old["floor"], limit["floor"]))
        if then == now or old["reach"] <= min(then, now):
            limit["reach"] = max(limit["reach"], old["reach"])
            return entry
        return None

    smoothed = usable(mesh_cache.load(smooth_key))
    saved = smoothed if smoothed is not None else usable(mesh_cache.load(key))
    if saved is None:
        # -- etapa 2: ladrilhos ------------------------------------------------------------------------------------------
        report(15, "Cobrindo as faces com ladrilhos")
        t0 = time.perf_counter()
        plans = {name: _plan_face(ctx, name) for name in bp.FACE_ORDER}
        stage["ladrilhos"] = time.perf_counter() - t0

        # -- etapa 2b: teto de triângulos (sobe a tolerância só o necessário) -----------------------------------------------
        cap_info = None
        ram_note = None
        if height_factory is not None:
            # 0_47_10: relevo da capinha ainda passa pelo Boolean (manifold3d), que fica na RAM e não trabalha em blocos
            guard.per_triangle = max(guard.per_triangle, mem.BYTES_PER_TRIANGLE)
        ram_cap = guard.max_triangles()
        asked_cap = max_triangles
        max_triangles = min(int(max_triangles), ram_cap) if max_triangles else ram_cap
        if not flat_relief:
            report(18, "Estimando o tamanho da malha")
            t0 = time.perf_counter()
            def estimate_step(done, total):
                check()
                report(18, "Estimando o tamanho da malha (%d/%d)" % (done + 1, total))

            mult, est_full, est_final = _fit_tolerance(ctx, plans, max_triangles, estimate_step)
            if mult > 1.0:
                ctx.tol_mm = ctx.tol_mm * mult
                log.append("teto de %s triângulos: tolerância de relevo x%.2f (de %.4f para %.4f mm); sem o teto seriam ~%s triângulos" % (
                    format(int(max_triangles), ",").replace(",", "."), mult, ctx.tol_mm / mult, ctx.tol_mm,
                    format(int(round(est_full, -3)), ",").replace(",", ".")))
            if est_final > float(max_triangles):
                log.append("o teto de %s triângulos não coube sem apagar o relevo: ficou ~%s (tolerância x%.2f)" % (
                    format(int(max_triangles), ",").replace(",", "."), format(int(round(est_final, -3)), ",").replace(",", "."), mult))
            cap_info = {"max_triangulos": int(max_triangles), "multiplicador_tolerancia": float(mult),
                        "estimado_sem_teto": int(est_full), "estimado_final": int(est_final)}
            stage["teto"] = time.perf_counter() - t0
            limited_by_ram = not asked_cap or ram_cap < int(asked_cap)
            if limited_by_ram and est_final > float(ram_cap):
                raise MemoryError("Este modelo não cabe no limite de RAM nem no disco livre (~%d triângulos possíveis e ~%d necessários, "
                                  "orçamento de RAM %d MB). Libere espaço no disco, feche outros programas, ligue o uso do "
                                  "disco ou use uma qualidade menor." % (ram_cap, est_final, guard.budget // ram_guard.MB))
            if limited_by_ram and mult > 1.0:
                ram_note = "o limite de RAM (%d MB) reduziu o detalhe do relevo (tolerância x%.2f)" % (
                    guard.budget // ram_guard.MB, mult)

        # -- aviso antes do trabalho pesado: quanto vai custar --------------------------------------------------------------
        resources = guard.forecast(cap_info["estimado_final"] if cap_info else 0)
        if resources["texto"]:
            log.append(resources["texto"])
            report(19, resources["texto"])

        # -- etapa 3: classes de fase (representantes) e tarefas ------------------------------------------------------------
        report(20, "Calculando os ladrilhos planos (classes de fase)")
        t0 = time.perf_counter()
        errors = []
        tasks, task_meta = [], []
        classes_total = 0
        inst_total = 0
        tiles_total = 0
        for fidx, name in enumerate(bp.FACE_ORDER):
            tiles, inst = plans[name]
            tiles_total += len(tiles)
            face = bp.FACES[name]
            if inst.any():
                ii = np.nonzero(inst)[0]
                i0, j0 = tiles[ii, 0], tiles[ii, 1]
                ju = ctx.starts[face["u"]] + i0 - 1                   # índice j do lattice no canto do ladrilho
                jv = ctx.starts[face["v"]] + j0 - 1
                class_key = (ju % ctx.period_u) * ctx.period_v + (jv % ctx.period_v)    # 0_47_29: "key" é a chave da cache
                uniq, first, inverse = np.unique(class_key, return_index=True, return_inverse=True)
                classes_total += len(uniq)
                inst_total += len(ii)
                reps, rep_err = _class_data(ctx, name, i0[first], j0[first])
                errors.append(rep_err)
                order = np.argsort(inverse, kind="stable")           # membros agrupados por classe, ordem estável
                bounds = np.searchsorted(inverse[order], np.arange(len(uniq) + 1))
                for cls in range(len(uniq)):
                    members = order[bounds[cls]:bounds[cls + 1]]
                    nu = max(1, len(reps[cls][0]))
                    step = max(1, LOTE_VERTICES // nu)
                    for lo in range(0, len(members), step):
                        part = members[lo:lo + step]
                        tasks.append(lambda d=reps[cls], n=name, x=i0[part], y=j0[part]: (_instance_task(ctx, n, d, x, y) + (None,)))
                        task_meta.append(("inst", name))
            gen = np.nonzero(~inst)[0]
            if len(gen):
                sides = tiles[gen, 2]
                for side in sorted(set(int(s) for s in sides), reverse=True):
                    sel = gen[sides == side]
                    step = _batch_size(side)
                    for lo in range(0, len(sel), step):
                        part = sel[lo:lo + step]
                        tid = len(tasks)
                        tasks.append(lambda n=name, s=side, x=tiles[part, 0], y=tiles[part, 1], t=tid: _generic_task(ctx, n, s, x, y, t))
                        task_meta.append(("gen", name))
        stage["classes"] = time.perf_counter() - t0

        t0 = time.perf_counter()

        slow = " - usando o disco, vai demorar mais" if resources["disco"] else ""

        def tick(done, total):
            report(25 + 60.0 * done / max(1, total), "Gerando a malha (%d/%d lotes)%s" % (done, total, slow))

        store = ram_guard.BlockStore(3, on_disk=resources["disco"])      # 0_47_9: disco só quando a RAM não basta
        offset = 0

        def sink(res):
            nonlocal offset
            if len(res) > 3 and res[3] is not None:
                errors.append(res[3])
            block = (res[0], res[1], res[2] + offset)
            offset += len(res[0])
            store.add(block)

        _run_tasks(tasks, workers, check, tick, sink)
        stage["lotes"] = time.perf_counter() - t0

        # -- etapa 4: solda por chave ---------------------------------------------------------------------------------------
        report(86, "Soldando as faces")
        t0 = time.perf_counter()
        all_verts, all_keys, all_tris = store.arrays()
        vert_keys, verts, tris, dropped = out_of_core.weld(all_verts, all_keys, all_tris)     # 0_47_11: uma faixa por vez
        del all_verts, all_keys, all_tris
        if dropped:
            log.append("%d triângulo(s) degenerado(s) descartado(s) na solda" % dropped)
        if dims.get("warp"):                             # 0_47_25: diagonais erradas nas quinas (ver corner_flip)
            check()
            base = mem.alloc((len(vert_keys), 3), np.float64)
            for lo, hi in mem.block_ranges(len(vert_keys)):
                index = bp.decode_keys(vert_keys[lo:hi], ctx.counts)
                base[lo:hi] = bp.surface_point(np.stack([ctx.vectors[a][index[a]] for a in range(3)], axis=1), dims)[0]
            (icx, icy), corner = dims["ic"], mem.alloc(len(vert_keys), bool)
            for lo, hi in mem.block_ranges(len(vert_keys)):
                corner[lo:hi] = (np.abs(base[lo:hi, 0]) > icx) & (np.abs(base[lo:hi, 1]) > icy)
            near = np.concatenate([lo + np.flatnonzero(corner[tris[lo:hi]].any(axis=1))
                                   for lo, hi in mem.block_ranges(len(tris))])
            part = np.array(tris[near])                  # só as quinas: o resto não tem o problema
            flip_flat_triangles(base, part)
            tris[near] = part
            del base, corner, near, part
        stage["solda"] = time.perf_counter() - t0
        if key is not None and ram_note is not None:
            mesh_cache.logger.warning("malha não guardada na cache: %s", ram_note)
        if key is not None and ram_note is None:         # malha reduzida por falta de RAM não vale para depois
            err_saved = np.concatenate(errors) if errors else np.zeros(0)
            mesh_cache.save(key, {"vert_keys": vert_keys, "verts": verts, "tris": tris, "errors": err_saved}, {
                "tol_mm": float(ctx.tol_mm), "cap_info": cap_info, "log": log, "tiles_total": int(tiles_total),
                "inst_total": int(inst_total), "classes_total": int(classes_total),
                "region_stats": dict(region_stats or {}), "limit": limit})
    else:
        report(85 if smoothed is None else 91, "Reaproveitando a malha %s (cache)" % (
            "sem suavização" if smoothed is None else "já suavizada"))
        arrays, meta = saved
        vert_keys, verts, tris = arrays["vert_keys"], arrays["verts"], arrays["tris"]
        errors = [arrays["errors"]]
        ctx.tol_mm, cap_info, log = meta["tol_mm"], meta["cap_info"], list(meta["log"])
        tiles_total, inst_total, classes_total = meta["tiles_total"], meta["inst_total"], meta["classes_total"]
        if region_stats is not None:
            region_stats.update(meta["region_stats"])
        ram_note = None
        resources = guard.forecast(len(tris))
        slow = " - usando o disco, vai demorar mais" if resources["disco"] else ""

    # -- etapa 4b: suavização na malha (a malha já é única, então atravessa as emendas entre faces) --------------------
    melt_info = None if smoothed is None else smoothed[1]["melt_info"]
    if melts and smoothed is None:
        report(88, "Suavizando a malha")
        t0 = time.perf_counter()
        p = mem.alloc((len(vert_keys), 3), np.float64)
        n = mem.alloc((len(vert_keys), 3), np.float64)
        for lo, hi in mem.block_ranges(len(vert_keys)):      # 0_47_9: em blocos (sem temporários do tamanho da malha)
            index = bp.decode_keys(vert_keys[lo:hi], ctx.counts)
            q = np.stack([ctx.vectors[axis][index[axis]] for axis in range(3)], axis=1)
            p[lo:hi], n[lo:hi] = bp.surface_point(q, dims)
        external = height_factory is not None
        count = len(vert_keys)
        h = mem.alloc(count, np.float64)                     # 0_47_11: alturas e marcas também vão para o disco se preciso
        active = mem.alloc(count, bool)
        relief = mem.alloc(count, np.float64) if external else h
        for lo, hi in mem.block_ranges(count):
            h[lo:hi] = np.einsum("ij,ij->i", verts[lo:hi] - p[lo:hi], n[lo:hi])
            active[lo:hi] = ctx.height.active(p[lo:hi], n[lo:hi]) if external else True
            if external:
                relief[lo:hi] = ctx.height.to_relief(h[lo:hi])
        def melt_step(fraction, text):                          # 0_29_25: a suavização (lenta) relata por dentro (88 a 92)
            if progress is not None:
                progress(88.0 + 4.0 * fraction, "Suavizando a malha: " + text + slow)

        new_relief, melt_info = mm.melt_mesh(p, tris, relief, active, mesh_level, pixel, cancel_check=cancel_check,
                                             low_memory=bool(settings.get("melt_low_memory", True)), progress=melt_step,
                                             workers=workers)
        for lo, hi in mem.block_ranges(count):
            new_h = new_relief[lo:hi]
            if external:
                changed = new_h != relief[lo:hi]             # converte só o que mudou: o resto fica bit a bit igual
                converted = np.array(h[lo:hi])
                converted[changed] = ctx.height.from_relief(ctx.height.clamp(new_h[changed]))
                new_h = converted
            verts[lo:hi] += n[lo:hi] * (new_h - h[lo:hi])[:, None]       # só a variação
        report(91, "Suavizando a malha: alisando em 3D" + slow)
        shift = mm.relax_3d(verts, tris, active, mesh_level, cancel_check=cancel_check)
        verts += shift
        if external:                                         # os limites da peça (bolso, piso) continuam valendo
            for lo, hi in mem.block_ranges(count):
                now = np.einsum("ij,ij->i", verts[lo:hi] - p[lo:hi], n[lo:hi])
                # andar de lado numa borda arredondada afasta da superfície até |lado|² / 2R: o limite considera isso
                along = np.einsum("ij,ij->i", shift[lo:hi], n[lo:hi])
                side = np.maximum(np.einsum("ij,ij->i", shift[lo:hi], shift[lo:hi]) - along * along, 0.0)
                fix = np.zeros(hi - lo)
                for value in (now, now + side / (2.0 * max(float(dims["e"]), 0.1))):
                    bounded = ctx.height.from_relief(ctx.height.clamp(ctx.height.to_relief(value)))     # 0_47_25: não usar
                    fix = np.where(np.abs(bounded - value) > np.abs(fix) + 1e-9, bounded - value, fix)  # o nome "limit"
                fix[~np.asarray(active[lo:hi])] = 0.0
                verts[lo:hi] += n[lo:hi] * fix[:, None]
        del p, n, h, new_h, relief, new_relief, active, shift
        log.append("suavização %s na malha: %d picos, %d inclinações, %d passadas de difusão (adensamento de %d célula(s))" % (
            mesh_level, melt_info["spikes"], melt_info["slope_limited"], melt_info["diffuse_passes"], ctx.dense_cells))
        stage["suavizacao"] = time.perf_counter() - t0
        if smooth_key is not None and ram_note is None:
            mesh_cache.save(smooth_key, {"vert_keys": np.zeros(0, dtype=np.int64), "verts": verts, "tris": tris,
                                         "errors": np.concatenate(errors) if errors else np.zeros(0)}, {
                "tol_mm": float(ctx.tol_mm), "cap_info": cap_info, "log": log, "tiles_total": int(tiles_total),
                "inst_total": int(inst_total), "classes_total": int(classes_total),
                "region_stats": dict(region_stats or {}), "melt_info": melt_info, "limit": limit})
    del vert_keys

    # -- etapa 5: checagens ------------------------------------------------------------------------------------------------
    report(92, "Conferindo a malha")
    t0 = time.perf_counter()
    from engine.mesh_utils import edge_report
    problems = []
    check()
    if len(tris) > BLOCK_CHECK_TRIANGLES:                  # 0_47_9: conferência em blocos (pico de RAM fixo)
        open_edges, bad_edges = par_mesh.edge_counts_blocks(tris, directed=len(tris) <= LEAN_EDGE_CHECK_TRIANGLES,
                                                            workers=workers)
    elif len(tris) >= par_mesh.PAR_MIN_ELEMENTS:             # 0_29_26: conferência em vários núcleos
        open_edges, bad_edges = par_mesh.edge_counts(tris, directed=len(tris) <= LEAN_EDGE_CHECK_TRIANGLES,
                                                     workers=workers)
    elif len(tris) > LEAN_EDGE_CHECK_TRIANGLES:
        open_edges, bad_edges = _edge_report_lean(tris)
    else:
        open_edges, bad_edges = edge_report(tris)
    check()
    if open_edges or bad_edges:
        problems.append("malha final com %d aresta(s) aberta(s) e %d não-manifold" % (open_edges, bad_edges))
    if par_mesh.signed_volume(verts, tris, workers=workers) <= 0.0:
        problems.append("o modelo parece aberto ou invertido (o relevo pode sair para dentro)")
    if flat_relief:
        lo, hi = verts.min(axis=0), verts.max(axis=0)
        expected = np.array([dims["L"], dims["W"], dims["T"]])
        if float(np.abs((hi - lo) - expected).max()) > 1e-6:
            problems.append("a caixa do modelo difere do esperado")
    err_all = np.concatenate(errors) if errors else np.zeros(0)
    relief_error = {"p95": float(np.percentile(err_all, 95)) if len(err_all) else 0.0,
                    "max": float(err_all.max()) if len(err_all) else 0.0, "amostras": int(len(err_all))}
    if relief_error["p95"] > ctx.tol_mm * 1.0001 or relief_error["max"] > 2.0 * ctx.tol_mm * 1.0001:
        log.append("erro de relevo medido acima do esperado (p95 %.4f mm, máx %.4f mm, tolerância %.4f mm)" % (
            relief_error["p95"], relief_error["max"], ctx.tol_mm))
    stage["checagens"] = time.perf_counter() - t0
    if z_offset:
        verts[:, 2] += float(z_offset)                      # 0_29_6: de volta ao sistema do envelope da capinha
    stage["total"] = time.perf_counter() - t_start
    report(100, "Relevo aplicado")

    amplitude = float(np.abs(a).max()) if a.size else 0.0
    info = {
        "triangles_before": 0, "triangles_after": int(len(tris)), "refined": True, "truncated": False,
        "resampled_depth": bool(prep["resampled"]), "edge_mm": float(ctx.g), "max_displacement_mm": amplitude,
        "engine": ENGINE_NAME, "log": log, "mesh_notes": [],
        "tempo_s": stage, "tolerancia_mm": float(ctx.tol_mm), "teto": cap_info, "tolerancia_forma_mm": float(TOL_FORMA_MM),
        "erro_relevo_mm": relief_error, "ladrilhos": {"total": int(tiles_total), "instanciados": int(inst_total),
                                                       "classes": int(classes_total)},
        "grade_vertices": int(len(verts)), "workers": int(workers), "pixel_mm": float(pixel), "z_offset_mm": float(z_offset),
        "altura_externa": height_factory is not None,
        "mapa_px": (int(a.shape[1]), int(a.shape[0])),
        "suavizacao_malha": melt_info, "cache_malha": saved is not None,
    }
    if ram_note:
        log.append(ram_note)
        problems.append(ram_note)
    return {"verts": verts, "tris": tris, "info": info, "note": "; ".join(problems)}
