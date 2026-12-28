"""
Utilitários de malha em numpy puro (sem Qt).

Uma malha é sempre um par (verts, tris):
    verts : (N, 3) float64
    tris  : (M, 3) int64, orientação anti-horária vista de FORA (normais para fora)
"""

import numpy as np

AXIS_INDEX = {"X": 0, "Y": 1, "Z": 2}


def quads_to_tris(quads):
    q = np.asarray(quads, dtype=np.int64).reshape(-1, 4)
    return np.concatenate([q[:, [0, 1, 2]], q[:, [0, 2, 3]]], axis=0)


def fan(indices):
    idx = list(indices)
    return np.array([[idx[0], idx[i], idx[i + 1]] for i in range(1, len(idx) - 1)], dtype=np.int64)


def loft_rings(rings, cap_first=True, cap_last=True, closed=False):
    """
    Une anéis (cada um (n, 3), todos com o mesmo n) em um sólido.

    closed=False: tubo com tampas opcionais nas pontas (contornos convexos).
    closed=True : o último anel volta ao primeiro (toro, ex.: lábio).
    """
    rings = [np.asarray(r, dtype=np.float64) for r in rings]
    n = len(rings[0])
    if any(len(r) != n for r in rings):
        raise ValueError("anéis com números de pontos diferentes")
    verts = np.vstack(rings)
    m = len(rings)
    quads = []
    count = m if closed else m - 1
    ks = np.arange(n)
    ls = (ks + 1) % n
    for i in range(count):
        j = (i + 1) % m
        quads.append(np.stack([i * n + ks, i * n + ls, j * n + ls, j * n + ks], axis=1))
    tris = [quads_to_tris(np.vstack(quads))]
    if not closed:
        if cap_first:
            tris.append(fan(reversed(range(n))))
        if cap_last:
            last = (m - 1) * n
            tris.append(fan(range(last, last + n)))
    tris = np.vstack(tris)
    return orient_outward(verts, tris)


def sorted_unique(a):
    """
    0_28_17: igual a np.unique(a) (valores distintos em ordem crescente, array achatado), mas por ORDENAÇÃO.
    No numpy 2.3+ o np.unique sem argumentos usa uma tabela de hash que, em milhões de inteiros distintos (chaves de
    arestas, índices de vértices), leva ~50x mais tempo que a ordenação (medido: 5,5 s contra 0,1 s em 6 M chaves).
    """
    a = np.asarray(a).reshape(-1)
    if len(a) < 2:
        return a.copy()
    s = np.sort(a)
    keep = np.empty(len(s), dtype=bool)
    keep[0] = True
    np.not_equal(s[1:], s[:-1], out=keep[1:])
    return s[keep]


def has_duplicates(a):
    """0_28_17: True se algum valor aparece mais de uma vez (ordena e compara vizinhos; sem np.unique)."""
    a = np.asarray(a).reshape(-1)
    if len(a) < 2:
        return False
    s = np.sort(a)
    return bool((s[1:] == s[:-1]).any())


def signed_volume(verts, tris):
    t = np.asarray(tris, dtype=np.int64)
    if len(t) >= 400_000:                       # 0_28_14: malha grande = soma em blocos, em várias threads
        from engine import par_mesh
        return par_mesh.signed_volume(verts, t)
    v = np.asarray(verts, dtype=np.float64)
    a, b, c = v[t[:, 0]], v[t[:, 1]], v[t[:, 2]]
    return float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6.0)


def orient_outward(verts, tris):
    """Inverte a orientação se o volume com sinal for negativo."""
    if signed_volume(verts, tris) < 0:
        tris = tris[:, ::-1].copy()
    return verts, tris


def unique_rows(a):
    """
    Equivalente a np.unique(a, axis=0, return_index=True, return_inverse=True) para linhas de inteiros (N, k), devolvendo
    (indice_da_primeira_ocorrencia, inverso) na MESMA ordem (lexicografica). 0_28_10: o np.unique(axis=0) copia a matriz
    para uma visao estruturada e ordena em Python-C lento (e com muita RAM); aqui as linhas viram UMA chave int64 (base mista)
    quando cabe, e so cai no lexsort quando nao cabe.
    """
    a = np.asarray(a)
    if a.ndim != 2 or len(a) == 0:
        _, first, inverse = np.unique(a, axis=0, return_index=True, return_inverse=True)
        return first, np.asarray(inverse).reshape(-1)
    lo = a.min(axis=0).astype(np.int64)
    span = [int(x) + 1 for x in (a.max(axis=0).astype(np.int64) - lo)]
    total = 1
    for s_ in span:
        total *= s_
    if total < (1 << 62):
        key = np.zeros(len(a), dtype=np.int64)
        for col in range(a.shape[1]):
            key *= span[col]
            key += a[:, col].astype(np.int64) - lo[col]
        if len(key) >= 400_000:                 # 0_28_14: ordenação em várias threads (mesma saída do np.unique)
            from engine import par_mesh
            _, first, inverse = par_mesh.par_unique(key, return_index=True, return_inverse=True)
        else:
            _, first, inverse = np.unique(key, return_index=True, return_inverse=True)
        return first, np.asarray(inverse).reshape(-1)
    order = np.lexsort(a.T[::-1])
    srt = a[order]
    new = np.ones(len(a), dtype=bool)
    new[1:] = (srt[1:] != srt[:-1]).any(axis=1)
    group = np.cumsum(new) - 1
    inverse = np.empty(len(a), dtype=np.int64)
    inverse[order] = group
    first = order[new]                       # lexsort e estavel: a primeira linha de cada grupo e a ocorrencia mais antiga
    return first, inverse


def clean_mesh(verts, tris, tol=1e-6):
    """Solda vértices a menos de `tol` e remove triângulos degenerados."""
    v = np.asarray(verts, dtype=np.float64)
    t = np.asarray(tris, dtype=np.int64)
    from engine import par_mesh                 # 0_47_13: chaves e áreas em vários núcleos
    key = par_mesh.quantize(v, tol)
    first, inverse = unique_rows(key)
    new_v = v[first]
    new_t = inverse[t]
    ok = (new_t[:, 0] != new_t[:, 1]) & (new_t[:, 1] != new_t[:, 2]) & (new_t[:, 0] != new_t[:, 2])
    new_t = new_t[ok]
    # descarta triângulos de área ~0
    new_t = new_t[par_mesh.triangle_area2(new_v, new_t) > 1e-14]
    # remove vértices órfãos
    used = sorted_unique(new_t)
    remap = -np.ones(len(new_v), dtype=np.int64)
    remap[used] = np.arange(len(used))
    return new_v[used], remap[new_t]


def edge_report(tris):
    """(arestas_abertas, arestas_não_manifold): 0 e 0 = malha fechada e manifold."""
    t = np.asarray(tris, dtype=np.int64)
    from engine import par_mesh
    if len(t) >= par_mesh.PAR_MIN_ELEMENTS:        # 0_47_13: mesma contagem, toda em vários núcleos
        count = par_mesh.edge_counts_blocks if len(t) > 1_000_000 else par_mesh.edge_counts
        return count(t, directed=True)
    e = np.concatenate([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]], axis=0)
    from engine.par_mesh import par_unique         # 0_28_14: as duas ordenações usam vários núcleos
    base = e.max() + 1
    directed = e[:, 0] * base + e[:, 1]
    _, counts = par_unique(np.minimum(e[:, 0], e[:, 1]) * base + np.maximum(e[:, 0], e[:, 1]), return_counts=True)
    dset, dcounts = par_unique(directed, return_counts=True)
    open_edges = int((counts == 1).sum())
    bad = int((counts > 2).sum() + (dcounts > 1).sum())
    return open_edges, bad


SLIVER_MAX_CANDIDATES = 200_000     # candidatos conferidos com a distancia exata; acima disso a contagem e estimada


def horizontal_slivers(verts, tris, max_gap=0.05, xy_radius=0.6, flat_cos=0.999, max_candidates=SLIVER_MAX_CANDIDATES,
                       cancel_check=None):
    """
    Conta triângulos horizontais voltados para +Z que têm, logo acima (0 <= dz < max_gap) e perto no plano XY, um
    triângulo horizontal voltado para -Z: é a lâmina/fresta que sobra quando dois planos de corte quase coincidem
    (espessura que nenhuma impressora faz). Aproximação barata por centróides; devolve (quantidade, [(x, y, z)...]
    dos primeiros).

    0_28_10: a versão anterior fazia, para CADA face +Z, um query_ball_point de 0,6 mm no plano XY (milhares de vizinhas
    numa malha densa e plana) e testava as vizinhas uma a uma em Python: custo ~ N^2 (1,3 milhão de triângulos = 141 s;
    uma capinha inteira = dezenas de minutos a horas em UM núcleo, com a barra de progresso parada em "Conferindo
    defeitos na malha"). Agora a altura entra na própria busca: o eixo Z é esticado para que a janela
    0 <= dz <= max_gap vire uma caixa de lado `xy_radius` (norma do máximo) e SÓ as faces que têm uma vizinha dentro da
    janela chegam à conferência exata do raio. Em malha normal quase nenhuma chega: segundos, em todos os núcleos.
    Acima de `max_candidates` candidatas (fresta em toda parte) a contagem é estimada pela amostra.
    """
    v = np.asarray(verts, dtype=np.float64)
    t = np.asarray(tris, dtype=np.int64)
    if len(t) == 0:
        return 0, []
    # 0_47_12: normais e centróides em blocos, um por núcleo (antes: a malha inteira de uma vez, num núcleo só)
    from engine.parallel import parallel_blocks
    nz = np.zeros(len(t))
    cen = np.empty((len(t), 3))

    def measure(span):
        lo, hi = span
        tt = t[lo:hi]
        a, b, c = v[tt[:, 0]], v[tt[:, 1]], v[tt[:, 2]]
        n = np.cross(b - a, c - a)
        length = np.linalg.norm(n, axis=1)
        ok = length > 1e-12
        nz[lo:hi][ok] = n[ok, 2] / length[ok]
        cen[lo:hi] = (a + b + c) / 3.0

    parallel_blocks(measure, [(lo, min(len(t), lo + 250_000)) for lo in range(0, len(t), 250_000)])
    up, down = np.flatnonzero(nz > flat_cos), np.flatnonzero(nz < -flat_cos)
    if not len(up) or not len(down):
        return 0, []
    from scipy.spatial import cKDTree   # SciPy é obrigatório (requirements.txt); import local: este módulo é leve
    half = float(max_gap) / 2.0
    stretch = float(xy_radius) / half
    # árvore sem balanceamento: monta bem mais rápido (essa montagem é de um núcleo só) e acha as mesmas vizinhas
    tree = cKDTree(np.column_stack([cen[down, 0], cen[down, 1], cen[down, 2] * stretch]), balanced_tree=False,
                   compact_nodes=False)
    query = np.column_stack([cen[up, 0], cen[up, 1], (cen[up, 2] + half) * stretch])
    counts = np.zeros(len(up), dtype=np.int64)
    step = 250_000
    for lo in range(0, len(up), step):
        if cancel_check is not None and cancel_check():
            return 0, []
        counts[lo:lo + step] = tree.query_ball_point(query[lo:lo + step], r=float(xy_radius), p=np.inf, workers=-1,
                                                     return_length=True)
    cand = np.flatnonzero(counts > 0)
    if not len(cand):
        return 0, []
    checked = cand if len(cand) <= max_candidates else cand[np.linspace(0, len(cand) - 1, max_candidates).astype(np.int64)]
    down_xy, down_z = cen[down, :2], cen[down, 2]
    hits = []
    r2 = float(xy_radius) ** 2
    for k in range(0, len(checked), 20_000):
        if cancel_check is not None and cancel_check():
            break
        block = checked[k:k + 20_000]
        lists = tree.query_ball_point(query[block], r=float(xy_radius), p=np.inf, workers=-1)
        for i, near in zip(block, lists):
            if not near:
                continue
            near = np.asarray(near, dtype=np.int64)
            dz = down_z[near] - cen[up[i], 2]
            dxy = down_xy[near] - cen[up[i], :2]
            good = (dz >= 0.0) & (dz < max_gap) & ((dxy * dxy).sum(axis=1) <= r2)
            if good.any():
                hits.append(i)
    count = len(hits)
    if len(checked) < len(cand) and len(checked):
        count = int(round(count * len(cand) / len(checked)))
    return count, [tuple(cen[up[i]]) for i in hits[:5]]


def horizontal_slivers_reference(verts, tris, max_gap=0.05, xy_radius=0.6, flat_cos=0.999):
    """
    (0_28_10: versao ANTIGA, so para os testes comparar; quadratica, nunca use em malha densa.)
    Conta triângulos horizontais voltados para +Z que têm, logo acima (0 <= dz < max_gap) e perto no plano XY, um
    triângulo horizontal voltado para -Z: é a lâmina/fresta que sobra quando dois planos de corte quase coincidem
    (espessura que nenhuma impressora faz). Aproximação barata por centróides; devolve (quantidade, [(x, y, z)...]
    dos primeiros).
    """
    v = np.asarray(verts, dtype=np.float64)
    t = np.asarray(tris, dtype=np.int64)
    if len(t) == 0:
        return 0, []
    a, b, c = v[t[:, 0]], v[t[:, 1]], v[t[:, 2]]
    n = np.cross(b - a, c - a)
    length = np.linalg.norm(n, axis=1)
    ok = length > 1e-12
    nz = np.zeros(len(t))
    nz[ok] = n[ok, 2] / length[ok]
    cen = (a + b + c) / 3.0
    up, down = np.flatnonzero(nz > flat_cos), np.flatnonzero(nz < -flat_cos)
    if not len(up) or not len(down):
        return 0, []
    from scipy.spatial import cKDTree   # SciPy é obrigatório (requirements.txt); import local: este módulo é leve
    tree = cKDTree(cen[down][:, :2])
    hits = []
    for i in up:
        for j in tree.query_ball_point(cen[i, :2], xy_radius):
            dz = cen[down[j], 2] - cen[i, 2]
            if 0.0 <= dz < max_gap:
                hits.append(tuple(cen[i]))
                break
    return len(hits), hits[:5]


def transform(verts, offset=(0, 0, 0)):
    return np.asarray(verts, dtype=np.float64) + np.asarray(offset, dtype=np.float64)


def local_to_world(u, v, d, axis):
    """(u, v, d) locais -> (x, y, z)."""
    if axis == "X":
        return np.stack([d, u, v], axis=-1)
    if axis == "Y":
        return np.stack([u, d, v], axis=-1)
    return np.stack([u, v, d], axis=-1)


def to_triangle_soup(verts, tris):
    return np.asarray(verts, dtype=np.float32)[np.asarray(tris, dtype=np.int64)]
