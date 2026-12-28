"""0_29_26: suavização e conferência em vários núcleos; limite de RAM no motor direto."""
import numpy as np
import pytest

from engine import par_mesh
from engine.mesh_utils import edge_report
from texture_engine import box_param, direct_engine, mesh_melt, ram_guard


def _grid(n=900):
    x, y = np.meshgrid(np.arange(n) * 0.1, np.arange(n) * 0.1)
    base = np.stack([x.ravel(), y.ravel(), np.zeros(n * n)], axis=1)
    i = np.arange(n * n).reshape(n, n)
    a, b, c, d = i[:-1, :-1].ravel(), i[:-1, 1:].ravel(), i[1:, 1:].ravel(), i[1:, :-1].ravel()
    tris = np.concatenate([np.stack([a, b, c], 1), np.stack([a, c, d], 1)])
    h = np.random.default_rng(1).random(n * n) * 0.5
    return base, tris, h


def test_group_sum_equals_bincount():
    rng = np.random.default_rng(0)
    target, values = rng.integers(0, 90_000, 900_000), rng.random(900_000)
    got = par_mesh.GroupSum(target, 100_000, workers=4)(values)
    np.testing.assert_allclose(got, np.bincount(target, values, 100_000), rtol=1e-12)


def test_melt_identical_with_any_thread_count():
    base, tris, h = _grid()
    active = np.ones(len(h), dtype=bool)
    one = mesh_melt.melt_mesh(base, tris, h, active, "medium", 0.1, workers=1)[0]
    four = mesh_melt.melt_mesh(base, tris, h, active, "medium", 0.1, workers=4)[0]
    np.testing.assert_array_equal(one, four)


def test_edge_counts_match_edge_report():
    _base, tris, _h = _grid(500)
    broken = np.concatenate([tris[5:], tris[100:103]])
    expected = edge_report(broken)
    for workers in (1, 4):
        assert par_mesh.edge_counts(broken, directed=True, workers=workers) == expected


def _render(**kw):
    dims = box_param.make_dims(60.0, 40.0, 8.0, 6.0, 2.0)
    depth = np.random.default_rng(2).random((256, 256)) * 0.4
    settings = {"tile_mm": 20.0, "quality": "high", "smoothing": "medium"}
    return direct_engine.render_box(dims, depth, settings, workers=2, **kw)


def test_ram_limit_stops_with_memory_error(monkeypatch):
    monkeypatch.setenv("UCD_TEX_USE_DISK", "0")     # o limite rígido só vale com o disco desligado
    monkeypatch.setattr(ram_guard, "BYTES_PER_TRIANGLE", 10 ** 9)
    with pytest.raises(MemoryError, match="limite de RAM"):
        _render()


def test_ram_guard_stops_when_process_grows(monkeypatch):
    monkeypatch.setenv("UCD_TEX_USE_DISK", "0")     # o limite rígido só vale com o disco desligado
    readings = iter([0])
    monkeypatch.setattr(ram_guard, "process_rss_bytes", lambda: next(readings, 10 ** 13))
    with pytest.raises(MemoryError, match="passou do limite"):
        _render()
