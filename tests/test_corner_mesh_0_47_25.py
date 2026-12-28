"""0_47_25: a grade das quinas não pode esmagar células nem deixar triângulos quase sem área."""
import numpy as np

from texture_engine import box_param as bp
from texture_engine.corner_flip import flip_flat_triangles


def _corner_patch(edge):
    """Topo + 2 paredes de uma quina (grade de 0,1 mm), soldadas pelas chaves do motor; diagonais alternadas."""
    d = bp.make_dims(40.0, 60.0, 11.0, 10.0, edge)
    d["warp"] = True
    vectors, _ = bp.lattice_vectors(d, 0.1, 1)
    counts = [len(v) - 1 for v in vectors]
    keys, tris, points, offset = [], [], [], 0
    for name in ("top", "xpos", "ypos"):
        face = bp.FACES[name]
        u, v = face["u"], face["v"]
        iu = np.arange(counts[u] + 1)[vectors[u] >= (vectors[u][-1] - 11.0 if u < 2 else 0.0)]
        iv = np.arange(counts[v] + 1)[vectors[v] >= (vectors[v][-1] - 11.0 if v < 2 else 0.0)]
        gu, gv = np.meshgrid(iu, iv)
        q = np.zeros(gu.shape + (3,))
        q[..., u], q[..., v] = vectors[u][gu], vectors[v][gv]
        q[..., face["fixed"]] = bp.face_bound(d, name)
        points.append(bp.surface_point(q, d)[0].reshape(-1, 3))
        keys.append(bp.vertex_keys(name, gu, gv, counts).ravel())
        index = np.arange(gu.size).reshape(gu.shape) + offset
        a, b, c, e = index[:-1, :-1], index[:-1, 1:], index[1:, 1:], index[1:, :-1]
        odd = ((gu[:-1, :-1] + gv[:-1, :-1]) % 2 == 0)                  # na diagonal da quina: o corte ERRADO
        first = np.where(odd[..., None], np.stack([a, b, e], -1), np.stack([a, b, c], -1))
        second = np.where(odd[..., None], np.stack([b, c, e], -1), np.stack([a, c, e], -1))
        part = np.concatenate([first.reshape(-1, 3), second.reshape(-1, 3)])
        tris.append(part[:, [0, 2, 1]] if face["flip"] else part)
        offset += gu.size
    _, keep, inverse = np.unique(np.concatenate(keys), return_index=True, return_inverse=True)
    return np.concatenate(points)[keep], inverse[np.concatenate(tris)]


def _angles(p, t):
    out = []
    for k in range(3):
        u, v = p[t[:, (k + 1) % 3]] - p[t[:, k]], p[t[:, (k + 2) % 3]] - p[t[:, k]]
        cos = (u * v).sum(1) / np.linalg.norm(u, axis=1) / np.linalg.norm(v, axis=1)
        out.append(np.degrees(np.arccos(np.clip(cos, -1, 1))))
    return np.max(out, axis=0)


def test_corner_cells_are_not_crushed():
    for edge in (0.8, 1.5, 3.0):
        p, t = _corner_patch(edge)
        lengths = np.linalg.norm(p[t] - p[t[:, [1, 2, 0]]], axis=2)
        assert np.percentile(lengths, 0.5) > 0.06        # grade de 0,1 mm (antes: ~0,02 a 0,04)


def test_flip_removes_flat_triangles_and_keeps_mesh():
    p, t = _corner_patch(3.0)
    before = (_angles(p, t) > 160).sum()

    def open_edges(tris):
        e = np.sort(np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]]), axis=1)
        counts = np.unique(e, axis=0, return_counts=True)[1]
        return (counts == 1).sum(), (counts > 2).sum()

    reference = open_edges(t)
    assert flip_flat_triangles(p, t) > 0
    assert (_angles(p, t) > 160).sum() < max(1, before // 5)
    assert open_edges(t) == reference
