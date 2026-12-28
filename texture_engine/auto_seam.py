"""
0_29_17: emendas automáticas da prévia da textura, para QUALQUER malha (sem lista de regiões).

Emenda = aresta em que os dois triângulos pedem pontos diferentes da imagem. Numa faixa de `width_mm` de cada lado,
cada canto ganha uma 2ª coordenada (a do lado de lá, "desdobrada" pela aresta) e k = 1 - distância/faixa. O peso, calculado
por pixel, é 0,5 * limitar(k, 0, 1): 0,5 na emenda e 0 no fim da faixa. O visualizador mistura as duas amostras, então os dois lados chegam à aresta com a mesma cor.
"""

import heapq

import numpy as np

WIDTH_MM = 1.2
TOL_UV = 0.01


def compute(corners, uv, tile_mm, width_mm=WIDTH_MM):
    """corners (T*3, 3) mm; uv (T*3, 3) = (s, t, marca). Devolve (seam (T*3, 3) float32 = (s2, t2, k), nº de arestas)."""
    pts = np.asarray(corners, dtype=np.float64)
    uvs = np.asarray(uv, dtype=np.float64)
    out = np.zeros((len(pts), 3), dtype=np.float32)
    count = len(pts) // 3
    if not count:
        return out, 0
    _u, vid = np.unique(np.round(pts * 1e4).astype(np.int64), axis=0, return_inverse=True)
    vid = vid.reshape(-1, 3)
    marked = uvs[:, 2].reshape(-1, 3).min(axis=1) > 0.5

    # arestas soldadas compartilhadas por exatamente dois triângulos
    first = np.arange(count * 3).reshape(-1, 3)
    ends = np.stack([first, np.roll(first, -1, axis=1)], axis=2).reshape(-1, 2)
    flat = vid.reshape(-1)
    swap = flat[ends[:, 0]] > flat[ends[:, 1]]
    ends[swap] = ends[swap][:, ::-1]
    key = flat[ends[:, 0]] * (flat.max() + 1) + flat[ends[:, 1]]
    order = np.argsort(key, kind="stable")
    same = key[order][1:] == key[order][:-1]
    pair = same.copy()
    pair[1:] &= ~same[:-1]
    pair[:-1] &= ~same[1:]
    at = np.nonzero(pair)[0]
    a, b = order[at], order[at + 1]
    ta, tb = a // 3, b // 3

    diff = uvs[ends[a], :2] - uvs[ends[b], :2]
    diff -= np.round(diff)                              # a imagem se repete: salto inteiro não é emenda
    seam = marked[ta] & marked[tb] & (np.abs(diff).max(axis=(1, 2)) > TOL_UV)

    neighbours = [[] for _ in range(count)]
    for x, y in zip(ta[~seam].tolist(), tb[~seam].tolist()):
        neighbours[x].append(y)
        neighbours[y].append(x)

    limit = 3.0 / max(float(tile_mm), 1e-6)             # maior variação de uv por mm aceita (triângulos finos)
    records, heap = [], []
    centre = pts.reshape(-1, 3, 3).mean(axis=1)

    def distance(points, rec):
        start, axis, length = rec[0], rec[1], rec[2]
        t = np.clip((points - start) @ axis, 0.0, length)
        return np.linalg.norm(points - start - np.multiply.outer(t, axis), axis=-1)

    for i in np.nonzero(seam)[0]:
        i0, i1 = ends[a[i]]
        start, stop = pts[i0], pts[i1]
        length = float(np.linalg.norm(stop - start))
        if length < 1e-9:
            continue
        axis = (stop - start) / length
        for own, other, other_ends in ((ta[i], tb[i], ends[b[i]]), (tb[i], ta[i], ends[a[i]])):
            j0, j1 = other_ends
            third = 3 * other + 3 - (j0 - 3 * other) - (j1 - 3 * other)
            rel = pts[third] - start
            tc = float(rel @ axis)
            height = float(np.linalg.norm(rel - tc * axis))
            u0, du = uvs[j0, :2], (uvs[j1, :2] - uvs[j0, :2])
            dh = np.zeros(2)
            if height > 1e-3:
                d = uvs[third, :2] - u0 - du * tc / length
                d -= np.round(d)
                dh = d / height
                norm = float(np.linalg.norm(dh))
                if norm > limit:
                    dh *= limit / norm
            records.append((start, axis, length, u0, du, dh))
            heapq.heappush(heap, (float(distance(centre[own], records[-1])), int(own), len(records) - 1))

    done = np.zeros(count, dtype=bool)
    while heap:
        _dist, tri, rid = heapq.heappop(heap)
        if done[tri]:
            continue
        done[tri] = True
        start, axis, length, u0, du, dh = records[rid]
        points = pts[3 * tri:3 * tri + 3]
        if distance(points, records[rid]).min() >= width_mm and distance(centre[tri], records[rid]) >= width_mm:
            continue
        t = (points - start) @ axis
        inward = np.linalg.norm(points - start - np.multiply.outer(t, axis), axis=1)
        if marked[tri]:
            out[3 * tri:3 * tri + 3, :2] = u0 + np.multiply.outer(t / length, du) - np.multiply.outer(inward, dh)
            out[3 * tri:3 * tri + 3, 2] = 1.0 - inward / width_mm     # linear no triângulo: o peso sai por PIXEL
        for other in neighbours[tri]:
            if not done[other]:
                near = float(distance(centre[other], records[rid]))
                heapq.heappush(heap, (near, other, rid))
    return out, int(seam.sum())
