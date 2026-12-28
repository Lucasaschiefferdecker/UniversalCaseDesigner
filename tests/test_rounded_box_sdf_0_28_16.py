"""0_28_16: RoundedBoxSDF (normais/curvatura analíticas) e reuso das tabelas do colapso."""
import numpy as np
from texture_engine.apply import RoundedBoxSDF


def _sdf():
    return RoundedBoxSDF(75.0, 160.0, 0.0, 8.0, 10.0, 2.0)


def _pts(n=4000, seed=3):
    r = np.random.default_rng(seed)
    p = np.column_stack([r.uniform(-37.5, 37.5, n), r.uniform(-80, 80, n), r.uniform(0, 8, n)])
    return p


def test_normals_unit_and_match_numeric():
    f = _sdf(); p = _pts()
    n = f.normals(p)
    assert np.allclose(np.linalg.norm(n, axis=1), 1.0, atol=1e-6)
    e = 1e-4; g = np.zeros_like(p)
    for k in range(3):
        d = np.zeros(3); d[k] = e
        g[:, k] = (f(p + d) - f(p - d)) / (2 * e)
    g /= np.maximum(np.linalg.norm(g, axis=1, keepdims=True), 1e-12)
    ok = (n * g).sum(axis=1) > 0.999
    assert ok.mean() > 0.97


def test_curvature_nonnegative_and_capped():
    f = _sdf(); c = f.curvature(_pts())
    assert np.all(c >= 0) and np.all(np.isfinite(c))
    flat = f.curvature(np.array([[0.0, 0.0, 0.0], [0.0, 0.0, 4.0]]))
    assert flat[0] < 1e-6
