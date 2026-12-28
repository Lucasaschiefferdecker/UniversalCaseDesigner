"""0_47_5: reconstrução bicúbica (limitada) da imagem ao entalhar. Sem Qt."""

import numpy as np
import pytest

import texture_engine.apply as ap

RNG = np.random.default_rng(3)


def test_bicubic_passes_through_pixels_and_keeps_constants():
    img = RNG.random((12, 9))
    rows, cols = np.mgrid[0:12, 0:9]
    got = ap.sample_bicubic(img, cols.ravel().astype(float), rows.ravel().astype(float))
    assert got == pytest.approx(img.ravel(), abs=1e-12)
    flat = np.full((8, 8), 0.37)
    assert ap.sample_bicubic(flat, RNG.random(50) * 8, RNG.random(50) * 8) == pytest.approx(0.37)


def test_bicubic_never_overshoots_a_sharp_edge():
    img = np.zeros((16, 16))
    img[:, 8:] = 1.0
    cols = np.linspace(5.0, 11.0, 200)
    got = ap.sample_bicubic(img, cols, np.full_like(cols, 6.0))
    assert got.min() >= -1e-12 and got.max() <= 1.0 + 1e-12
    assert np.all(np.diff(got) >= -1e-9)                      # sobe sem ondas


def test_bicubic_wraps_like_bilinear_and_is_smoother_on_a_diagonal_edge():
    img = RNG.random((8, 8))
    wrapped = ap.sample_bicubic(img, np.array([-0.25, 7.75]), np.array([3.4, 3.4]))
    assert wrapped[0] == pytest.approx(wrapped[1], abs=1e-12)                      # a imagem repete (tile)
    assert ap.sample_bicubic(img, np.array([2.3]), np.array([-1.6])) == pytest.approx(
        ap.sample_bicubic(img, np.array([2.3]), np.array([6.4])), abs=1e-12)
    # escadinha de baixa resolução (borda diagonal): a bicúbica tem menos "quinas" que a bilinear (2ª diferença menor)
    yy, xx = np.mgrid[0:24, 0:24]
    stairs = (xx + yy > 23).astype(float)
    t = np.linspace(4.0, 18.0, 400)
    cols, rows = t, 23.0 - t + 0.3
    bil = ap.sample_bilinear(stairs, cols, rows)
    bic = ap.sample_bicubic(stairs, cols, rows)
    assert np.abs(np.diff(bic, 2)).max() <= np.abs(np.diff(bil, 2)).max() + 1e-12


def test_sample_depth_switch_and_displacement_use_it(monkeypatch):
    img = RNG.random((10, 10))
    col, row = RNG.random(30) * 10, RNG.random(30) * 10
    assert ap.DEPTH_SAMPLING == "bicubic"
    assert ap.sample_depth(img, col, row) == pytest.approx(ap.sample_bicubic(img, col, row))
    monkeypatch.setattr(ap, "DEPTH_SAMPLING", "bilinear")
    assert ap.sample_depth(img, col, row) == pytest.approx(ap.sample_bilinear(img, col, row))
