"""Item 2 (0_43_0): correção por esferas UV achatadas + união (sem manifold3d: backend falso)."""

import numpy as np

from engine.mesh_utils import signed_volume
from geometry import thickness_fix as tf


def test_flat_sphere_is_closed_outward_and_has_requested_extent():
    center, normal = np.array([5.0, 2.0, 1.0]), np.array([0.0, 0.0, 1.0])
    v, t = tf.build_flat_sphere(center, normal, radius=1.5, height_up=0.4, depth_down=0.1)
    assert signed_volume(v, t) > 0
    assert abs(v[:, 2].max() - (1.0 + 0.4)) < 1e-9
    assert abs(v[:, 2].min() - (1.0 - 0.1)) < 1e-9
    assert abs(np.ptp(v[:, 0]) / 2 - 1.5) < 0.05
    edges = {}
    for tri in t:                                   # fechada: cada aresta aparece 2 vezes
        for a, b in ((0, 1), (1, 2), (2, 0)):
            e = tuple(sorted((int(tri[a]), int(tri[b]))))
            edges[e] = edges.get(e, 0) + 1
    assert set(edges.values()) == {2}


def test_flat_sphere_follows_any_normal():
    n = np.array([1.0, 1.0, 0.0]) / np.sqrt(2)
    v, t = tf.build_flat_sphere(np.zeros(3), n, 1.0, 0.5, 0.1)
    assert signed_volume(v, t) > 0
    assert abs((v @ n).max() - 0.5) < 1e-9


def test_cluster_keeps_largest_push_per_cell():
    pts = np.array([[0.0, 0, 0], [0.1, 0, 0], [5.0, 0, 0]])
    idx = tf.cluster_sources(pts, np.tile([0, 0, 1.0], (3, 1)), np.array([0.1, 0.3, 0.2]), 1.0)
    assert list(idx) == [1, 2]


def test_spheres_for_sources_respects_limit_and_skips_zero_push():
    pts = np.array([[i * 5.0, 0, 0] for i in range(6)])
    nor = np.tile([0, 0, 1.0], (6, 1))
    push = np.array([0.3, 0.0, 0.2, 0.4, 0.1, 0.5])
    mesh = tf.spheres_for_sources(pts, nor, push, np.full(6, 0.4), 1.0, max_spheres=3)
    per = (tf.SPHERE_LAT - 1) * tf.SPHERE_LON + 2
    assert len(mesh[0]) == 3 * per
    assert tf.spheres_for_sources(pts, nor, np.zeros(6), np.full(6, 0.4), 1.0, 10) is None


class FakeBackend:
    """Une por simples concatenação (só para testar a fiação)."""

    def solid(self, verts, tris, label=""):
        return (np.asarray(verts, float), np.asarray(tris, np.int64))

    def union(self, handles):
        verts, tris, off = [], [], 0
        for v, t in handles:
            verts.append(v)
            tris.append(t + off)
            off += len(v)
        return np.vstack(verts), np.vstack(tris)

    def export(self, handle):
        return handle


def _cube(size=10.0):
    h = size / 2
    v = np.array([[x, y, z] for x in (-h, h) for y in (-h, h) for z in (-h, h)], float)
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    t = []
    for a, b, c, d in quads:
        t += [(a, b, c), (a, c, d)]
    t = np.array(t)
    return v[t]


def test_union_with_spheres_adds_triangles_with_fake_backend():
    tris = _cube()
    sm = tf.spheres_for_sources(np.array([[0.0, 0, 5.0]]), np.array([[0, 0, 1.0]]), np.array([0.3]),
                                np.array([0.5]), 1.0, 10)
    out = tf._union_with_spheres(tris, sm, FakeBackend())
    assert out.shape[1:] == (3, 3) and len(out) == len(tris) + len(sm[1])


def test_fix_falls_back_when_backend_missing(monkeypatch):
    called = {}

    def boom(*a, **k):
        raise RuntimeError("sem manifold3d")

    monkeypatch.setattr(tf, "_union_with_spheres", boom)
    notes = []
    red = tf._empty_map(1.0)
    red = tf.dataclasses.replace(red, points=np.array([[0.0, 0, 5]]), normals=np.array([[0, 0, 1.0]]),
                                 thickness=np.array([0.5]), source="mesh")
    monkeypatch.setattr(tf, "refine_map", lambda r, *a, **k: r)
    monkeypatch.setattr(tf, "_sources", lambda r, *a, **k: (r.points, r.normals, np.array([0.3]), 0))
    try:
        out = tf._fix_with_spheres(_cube(), red, type("C", (), {"tolerance_mm": 0.02})(), tf.FixConfig(), None,
                                   None, None, notes, 0.0, None)
    except RuntimeError as exc:
        called["error"] = str(exc)
    assert called["error"] == "sem manifold3d"       # a exceção sobe; fix_mesh é quem a captura e cai no método antigo
