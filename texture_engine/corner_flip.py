"""
0_47_25: vira a diagonal dos triângulos quase sem área que sobram nas quinas (numpy puro, sem Qt).

A grade da quina (box_param.warp_proxy) transforma "quadrados" de células em arcos. Nas células em cima da diagonal de
45 graus, se o corte for no sentido errado, um triângulo fica com os três pontos quase em linha (serrilhado na textura).
Os vértices NÃO mudam: só a aresta dividida pelos dois triângulos é trocada pela outra diagonal.
"""

import numpy as np

FLAT_ANGLE_DEG = 150.0
CHUNK = 500_000


def _max_cos(p, tris):
    """Cosseno do MAIOR ângulo de cada triângulo (o menor cosseno) e o canto onde ele está."""
    a, b, c = p[tris[:, 0]], p[tris[:, 1]], p[tris[:, 2]]
    cos = np.empty((len(tris), 3))
    for k, (o, u, v) in enumerate(((a, b, c), (b, c, a), (c, a, b))):
        x, y = u - o, v - o
        norm = np.sqrt((x * x).sum(axis=1) * (y * y).sum(axis=1))
        cos[:, k] = (x * y).sum(axis=1) / np.maximum(norm, 1e-300)
    corner = cos.argmin(axis=1)
    return cos[np.arange(len(tris)), corner], corner


def _edge_keys(tris, count):
    """Chaves (M, 3) das arestas (k, k+1) de cada triângulo."""
    u, v = tris, tris[:, [1, 2, 0]]
    return np.minimum(u, v) * np.int64(count) + np.maximum(u, v)


def flip_flat_triangles(base, tris):
    """
    base (N, 3): posições SEM relevo. tris (M, 3): alterado no lugar. Devolve quantos pares foram virados.
    Só vira quando o pior ângulo do par melhora e a aresta nova ainda não existe (a malha continua fechada).
    """
    count = len(base)
    limit = np.cos(np.radians(FLAT_ANGLE_DEG))
    bad, apex = [], []
    for lo in range(0, len(tris), CHUNK):
        cos, corner = _max_cos(base, np.asarray(tris[lo:lo + CHUNK]))
        hit = np.flatnonzero(cos < limit)
        bad.append(hit + lo)
        apex.append(corner[hit])
    bad = np.concatenate(bad) if bad else np.zeros(0, dtype=np.int64)
    if not len(bad):
        return 0
    apex = np.concatenate(apex)
    t = np.array(tris[bad])
    row = np.arange(len(bad))
    c, a, b = t[row, apex], t[row, (apex + 1) % 3], t[row, (apex + 2) % 3]     # ab = aresta oposta ao ângulo aberto
    shared = np.minimum(a, b) * np.int64(count) + np.maximum(a, b)

    wanted = np.unique(shared)
    owners = {}
    for lo in range(0, len(tris), CHUNK):
        keys = _edge_keys(np.asarray(tris[lo:lo + CHUNK]), count)
        for i, k in zip(*np.nonzero(np.isin(keys, wanted))):
            owners.setdefault(int(keys[i, k]), []).append((lo + int(i), int(k)))

    plans = []
    for j in range(len(bad)):
        others = [(i, k) for i, k in owners.get(int(shared[j]), ()) if i != bad[j]]
        if len(others) != 1:
            continue
        i, k = others[0]
        d = int(tris[i][(k + 2) % 3])
        if d != c[j]:
            plans.append((int(bad[j]), i, int(a[j]), int(b[j]), int(c[j]), d))
    if not plans:
        return 0
    pl = np.array(plans, dtype=np.int64)
    first, second, a, b, c, d = pl.T
    new1 = np.stack([c, a, d], axis=1)
    new2 = np.stack([d, b, c], axis=1)
    old_worst = np.minimum(_max_cos(base, np.asarray(tris[first]))[0], _max_cos(base, np.asarray(tris[second]))[0])
    new_worst = np.minimum(_max_cos(base, new1)[0], _max_cos(base, new2)[0])
    fresh = np.minimum(c, d) * np.int64(count) + np.maximum(c, d)
    wanted = np.unique(fresh)
    existing = set()
    for lo in range(0, len(tris), CHUNK):
        keys = _edge_keys(np.asarray(tris[lo:lo + CHUNK]), count)
        existing.update(keys[np.isin(keys, wanted)].tolist())

    used, done = set(), 0
    for j in np.argsort(old_worst):                    # os piores primeiro
        i1, i2, key = int(first[j]), int(second[j]), int(fresh[j])
        if new_worst[j] <= old_worst[j] + 1e-6 or i1 in used or i2 in used or key in existing:
            continue
        tris[i1], tris[i2] = new1[j], new2[j]
        used.update((i1, i2))
        existing.add(key)
        done += 1
    return done
