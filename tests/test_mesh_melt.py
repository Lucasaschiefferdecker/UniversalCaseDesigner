"""Fase 1 da suavização na malha: texture_engine/mesh_melt.py. Sem Qt."""

import numpy as np
import pytest
from scipy.spatial import Delaunay

from texture_engine import mesh_melt as mm
from texture_engine import melt
from texture_engine.test_model import Cancelled

LEVELS = ("low", "medium", "high")
SPACING = 0.1
SIDE = 21                       # vértices por lado (malha de 2 x 2 mm)


def _mesh(jitter=0.0):
    """(base (N, 3) no plano z = 0, tris). Com jitter, os vértices do miolo saem da grade (triângulos irregulares)."""
    axis = np.arange(SIDE) * SPACING
    x, y = np.meshgrid(axis, axis)
    pts = np.stack([x.ravel(), y.ravel()], axis=1)
    if jitter:
        rng = np.random.default_rng(1)
        inner = ((x > 0) & (x < axis[-1]) & (y > 0) & (y < axis[-1])).ravel()
        pts[inner] += rng.uniform(-jitter, jitter, (int(inner.sum()), 2))
        tris = Delaunay(pts).simplices.astype(np.int64)
    else:
        ids = np.arange(SIDE * SIDE).reshape(SIDE, SIDE)
        a, b = ids[:-1, :-1].ravel(), ids[:-1, 1:].ravel()
        c, d = ids[1:, 1:].ravel(), ids[1:, :-1].ravel()
        tris = np.concatenate([np.stack([a, b, c], axis=1), np.stack([a, c, d], axis=1)])
    base = np.column_stack([pts, np.zeros(len(pts))])
    return base, tris


def _run(base, tris, h, level, active=None, **kw):
    if active is None:
        active = np.ones(len(h), dtype=bool)
    return mm.melt_mesh(base, tris, h, active, level, SPACING, **kw)


def _max_slope(base, tris, h):
    slopes = []
    for i, j in ((0, 1), (1, 2), (2, 0)):
        a, b = tris[:, i], tris[:, j]
        slopes.append(np.abs(h[a] - h[b]) / np.linalg.norm(base[a] - base[b], axis=1))
    return float(np.max(slopes))


@pytest.mark.parametrize("level", LEVELS)
def test_flat_plane_does_not_change(level):
    base, tris = _mesh(jitter=0.03)
    h = np.full(len(base), 0.3)
    out, _ = _run(base, tris, h, level)
    assert np.array_equal(out, h)


@pytest.mark.parametrize("level", LEVELS)
def test_slope_on_irregular_mesh_does_not_bend(level):
    base, tris = _mesh(jitter=0.03)
    for gradient in (0.2, 0.8):                        # rampa suave e rampa forte, abaixo da inclinação de borda
        h = gradient * base[:, 0]
        out, info = _run(base, tris, h, level)
        assert info["slope_limited"] == 0
        assert np.abs(out - h).max() < 1e-4


@pytest.mark.parametrize("level", LEVELS)
def test_isolated_spike_is_shaved(level):
    base, tris = _mesh()
    centre = (SIDE // 2) * SIDE + SIDE // 2
    for sign in (1.0, -1.0):                           # pico e buraco
        h = np.zeros(len(base))
        h[centre] = 0.3 * sign
        out, info = _run(base, tris, h, level)
        assert info["spikes"] >= 1
        assert abs(out[centre]) <= melt.LEVELS[level][1] * 0.3 + 1e-6


@pytest.mark.parametrize("level", LEVELS)
def test_step_becomes_ramp(level):
    base, tris = _mesh()
    h = np.where(base[:, 0] > 1.0, 1.0, 0.0)
    out, info = _run(base, tris, h, level)
    assert info["slope_limited"] > 0
    assert _max_slope(base, tris, out) < 0.7 * _max_slope(base, tris, h)
    assert out.min() >= -0.05 and out.max() <= 1.05


@pytest.mark.parametrize("level", LEVELS)
def test_inactive_vertices_do_not_move(level):
    base, tris = _mesh(jitter=0.03)
    rng = np.random.default_rng(5)
    h = rng.uniform(-0.3, 0.3, len(base))
    active = rng.random(len(base)) < 0.5
    before = h.copy()
    out, _ = _run(base, tris, h, level, active=active)
    assert np.array_equal(h, before)                   # a entrada não é alterada
    assert np.array_equal(out[~active], h[~active])
    assert np.any(out[active] != h[active])


def test_off_returns_identical_input():
    base, tris = _mesh(jitter=0.03)
    for dtype in (np.float32, np.float64):
        h = np.random.default_rng(2).uniform(-0.3, 0.3, len(base)).astype(dtype)
        out, info = _run(base, tris, h, "off")
        assert out.dtype == h.dtype and np.array_equal(out, h)
        assert info["diffuse_passes"] == 0


def test_noise_is_reduced_and_float64_agrees():
    base, tris = _mesh(jitter=0.02)
    h = np.random.default_rng(7).uniform(-0.02, 0.02, len(base))
    out32, info = _run(base, tris, h, "high")
    out64, _ = _run(base, tris, h, "high", low_memory=False)
    assert mm.MIN_STEPS <= info["diffuse_passes"] <= mm.MAX_STEPS
    assert np.std(out32) < 0.6 * np.std(h)
    assert np.abs(out32 - out64).max() < 1e-5


def test_cancel():
    base, tris = _mesh()
    h = np.random.default_rng(1).uniform(-0.3, 0.3, len(base))
    with pytest.raises(Cancelled):
        _run(base, tris, h, "medium", cancel_check=lambda: True)
