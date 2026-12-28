"""Motor direto do teste: geometria analítica, ladrilhos, RTIN e costura (T1, T2, T4, T5, T12, T14). Sem Qt."""

import numpy as np
import pytest

from engine.mesh_utils import edge_report, signed_volume
from texture_engine import box_param as bp
from texture_engine import direct_engine as de
from texture_engine import rtin

MINI = (36.0, 24.0, 5.0, 5.0, 1.0)
SLAB = (160.0, 75.0, 9.0, 10.0, 1.5)
SETTINGS = {"tile_mm": 20.0, "quality": "dens_1", "smoothing": "off"}


def _zero():
    return np.zeros((16, 16), dtype=np.float32)


def _noise(n=64, seed=1, amp=0.3):
    return ((np.random.default_rng(seed).random((n, n)) - 0.5) * 2 * amp).astype(np.float32)


@pytest.mark.parametrize("model", [MINI, SLAB])
def test_t1_geometry_with_zero_relief(model):
    dims = bp.make_dims(*model)
    out = de.render_box(dims, _zero(), SETTINGS, workers=1)
    v, t = out["verts"], out["tris"]
    # vértices na superfície S (distância ao núcleo = e)
    assert np.abs(bp.sdf_core(v, dims) - dims["e"]).max() <= 1e-6
    # pontos internos dos triângulos: dentro de tol_forma
    rng = np.random.default_rng(0)
    pick = rng.integers(0, len(t), 200_000)
    w = rng.random((len(pick), 3))
    w /= w.sum(axis=1, keepdims=True)
    pts = sum(w[:, k:k + 1] * v[t[pick, k]] for k in range(3))
    assert np.abs(bp.sdf_core(pts, dims) - dims["e"]).max() <= de.TOL_FORMA_MM
    lo, hi = v.min(axis=0), v.max(axis=0)
    np.testing.assert_allclose(hi - lo, [dims["L"], dims["W"], dims["T"]], atol=1e-6)
    # volume analítico (Steiner): C1 = C0 inchado de e (área A + P e + pi e^2) x altura h, mais as duas tampas
    e = dims["e"]
    area = 4 * (dims["a"] - e) * (dims["b"] - e) - (4 - np.pi) * dims["Rc"] ** 2
    perimeter = 4 * (dims["a"] - e) + 4 * (dims["b"] - e) - (8 - 2 * np.pi) * dims["Rc"]
    h = dims["T"] - 2 * e
    exact = (area + perimeter * e + np.pi * e * e) * h + 2 * area * e + perimeter * np.pi * e * e / 2.0 + 4.0 / 3.0 * np.pi * e ** 3
    assert signed_volume(v, t) == pytest.approx(exact, rel=1e-3)         # 0,1 %


@pytest.mark.parametrize("model", [MINI, SLAB])
def test_t2_closed_oriented_unique(model):
    dims = bp.make_dims(*model)
    out = de.render_box(dims, _noise(amp=0.05), SETTINGS, workers=1)      # relevo suave: nenhum triângulo fica de pé
    v, t = out["verts"], out["tris"]
    assert edge_report(t) == (0, 0)
    assert signed_volume(v, t) > 0
    assert not ((t[:, 0] == t[:, 1]) | (t[:, 1] == t[:, 2]) | (t[:, 0] == t[:, 2])).any()
    assert len(np.unique(np.round(v * 1e7).astype(np.int64), axis=0)) == len(v)       # sem vértices duplicados
    a, b, c = v[t[:, 0]], v[t[:, 1]], v[t[:, 2]]
    normal = np.cross(b - a, c - a)
    centroid = (a + b + c) / 3.0
    base_normal = centroid - bp.project_core(centroid, dims)           # normal da superfície base (para fora) no centróide
    assert (np.einsum("ij,ij->i", normal, base_normal) > 0).mean() >= 0.999
    assert out["note"] == ""


@pytest.mark.parametrize("tmax", [8, 16, 32, 64, 128])
def test_t4_cover_is_exact(tmax):
    rng = np.random.default_rng(tmax)
    for _ in range(40):
        cu, cv = (int(x) for x in rng.integers(1, 700, 2))
        tiles = bp.cover(cu, cv, tmax)
        assert int((tiles[:, 2] ** 2).sum()) == cu * cv
        assert tiles[:, 2].max() <= tmax and np.all((tiles[:, 2] & (tiles[:, 2] - 1)) == 0)
        mask = np.zeros((cv, cu), dtype=np.int8)
        for i0, j0, s in tiles:
            assert i0 + s <= cu and j0 + s <= cv
            mask[j0:j0 + s, i0:i0 + s] += 1
        assert mask.min() == 1 and mask.max() == 1                       # sem buraco e sem sobreposição


def test_t5_rtin_isolated_field():
    t = 64
    xs = np.arange(t + 1, dtype=float)
    x, y = np.meshgrid(xs, xs)
    height = 0.3 * np.sin(x / 5.0) * np.cos(y / 7.0) + (x > t / 2) * 0.2
    pos = np.stack([x, y, height], axis=-1).reshape(1, -1, 3)
    tol = 0.01
    err = rtin.compute_errors(t, pos, tol)
    tb, a, b, c = rtin.extract(t, err)
    tris = np.stack([a, b, c], axis=1)
    cross = (pos[0, tris[:, 1], 0] - pos[0, tris[:, 0], 0]) * (pos[0, tris[:, 2], 1] - pos[0, tris[:, 0], 1]) - \
            (pos[0, tris[:, 1], 1] - pos[0, tris[:, 0], 1]) * (pos[0, tris[:, 2], 0] - pos[0, tris[:, 0], 0])
    assert (cross > 0).all() and cross.sum() / 2 == pytest.approx(t * t)
    edges = np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])
    key = np.minimum(edges[:, 0], edges[:, 1]) * 10 ** 6 + np.maximum(edges[:, 0], edges[:, 1])
    _, counts = np.unique(key, return_counts=True)
    assert (counts == 1).sum() == 4 * t and (counts > 2).sum() == 0     # só a borda é aresta de 1 triângulo; borda em resolução cheia
    # erro nos vértices de grade: cada vértice fora da malha fica a <= tol de um triângulo que o cobre (vertical)
    used = np.unique(tris)
    assert len(used) < (t + 1) ** 2                                      # decimou
    on_border = {i for i in range((t + 1) ** 2) if i % (t + 1) in (0, t) or i // (t + 1) in (0, t)}
    assert on_border <= set(used.tolist())


@pytest.mark.parametrize("edge_equals_corner", [False, True])
def test_t12_limits_and_e_equals_R(edge_equals_corner):
    for length, width, thickness in ((40.0, 20.0, 3.0), (300.0, 200.0, 40.0), (40.0, 20.0, 40.0)):
        R = 5.0
        e = 5.0 if edge_equals_corner else 1.5
        dims = bp.make_dims(length, width, thickness, R, e)
        depth = _noise(32)
        out = de.render_box(dims, depth, {"tile_mm": 40.0, "quality": "dens_1", "smoothing": "off"}, workers=1)
        assert edge_report(out["tris"]) == (0, 0) and signed_volume(out["verts"], out["tris"]) > 0
        t = out["tris"]
        assert not ((t[:, 0] == t[:, 1]) | (t[:, 1] == t[:, 2]) | (t[:, 0] == t[:, 2])).any()


def test_dims_validation_clamps_and_logs():
    d = bp.make_dims(40.0, 20.0, 4.0, 30.0, 9.0)
    assert d["R"] <= 10.0 and d["e"] <= d["R"] and d["e"] <= 2.0 and d["log"]
    with pytest.raises(bp.BoxError):
        bp.make_dims(0.0, 20.0, 4.0, 5.0, 1.0)


@pytest.mark.parametrize("model", [MINI, SLAB])
def test_t14_uniform_relief_collapses(model):
    dims = bp.make_dims(*model)
    out = de.render_box(dims, np.zeros((64, 64), dtype=np.float32), SETTINGS, workers=1)
    assert len(out["tris"]) < 200_000
    assert edge_report(out["tris"]) == (0, 0)
    lo, hi = out["verts"].min(axis=0), out["verts"].max(axis=0)
    np.testing.assert_allclose(hi - lo, [dims["L"], dims["W"], dims["T"]], atol=1e-6)
