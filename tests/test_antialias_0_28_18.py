"""0_28_18: anti-aliasing da textura 3D (vértice lê o mapa filtrado na escala da malha). Sem Qt e sem manifold3d."""

import numpy as np
import pytest

from texture_engine import antialias as aa
from texture_engine.apply import outer_sdf, sample_bicubic
from test_texture_phase5 import OUTER, shell


def _spiky(nv, nt, h):
    e = np.concatenate([nt[:, [0, 1]], nt[:, [1, 2]], nt[:, [2, 0]]])
    e = np.concatenate([e, e[:, ::-1]])
    cnt = np.bincount(e[:, 0], minlength=len(nv))
    s = np.bincount(e[:, 0], weights=h[e[:, 1]], minlength=len(nv))
    dev = np.where(cnt > 0, np.abs(h - s / np.maximum(cnt, 1)), 0.0)
    return dev[np.abs(h) > 1e-9]


def _noise(n, seed=3):
    return np.random.default_rng(seed).uniform(-0.3, 0.3, (n, n))


def test_fine_mesh_reads_the_original_map_unchanged():
    d = _noise(64)
    mip = aa.MipDepth(d)
    rng = np.random.default_rng(0)
    col, row = rng.uniform(0, 64, 500), rng.uniform(0, 64, 500)
    for footprint in (0.0, 0.5, 1.0):                           # aresta <= 1 pixel: nenhum filtro
        assert np.array_equal(mip.sample(col, row, footprint), sample_bicubic(d, col, row))


def test_coarse_mesh_reads_the_local_average_not_a_single_pixel():
    n = 64
    d = np.zeros((n, n))
    d[5::8, 5::8] = 0.3                                          # pontos de 1 pixel, 1 em cada 64
    mip = aa.MipDepth(d)
    spot = mip.sample(np.array([5.0]), np.array([5.0]), 8.0)[0]   # vértice em cima do ponto, aresta de 8 pixels
    assert spot < 0.3 * 0.2                                       # sem pico de altura cheia: vira a média da área
    flat = mip.sample(np.array([1.0]), np.array([1.0]), 8.0)[0]
    assert abs(spot - flat) < 0.02                                # em cima do ponto e fora dele dão quase o mesmo valor


def test_average_is_preserved_and_constant_map_stays_constant():
    d = _noise(48)
    mip = aa.MipDepth(d)
    assert mip.levels[1].mean() == pytest.approx(d.mean(), abs=1e-12) or mip.levels[1].shape != (24, 24)
    const = np.full((37, 53), 0.17)                              # lados ímpares: a repetição não pode criar degrau
    out = aa.MipDepth(const).sample(np.random.default_rng(1).uniform(0, 53, 200), np.random.default_rng(2).uniform(0, 37, 200), 20.0)
    assert np.allclose(out, 0.17)


def test_vertex_footprint_is_the_mean_incident_edge():
    verts = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]], dtype=float)
    tris = np.array([[0, 1, 2], [1, 3, 2]])
    fp = aa.vertex_footprint_mm(verts, tris)
    assert (fp > 0.9).all() and (fp < 1.5).all()
    assert (aa.vertex_footprint_mm(verts, tris, label=np.zeros(2)) == 0).all()      # fora da região = sem filtro
