"""Texturização, Etapa 4: relevo numa superfície de teste (sem Qt)."""

import numpy as np
import pytest
from PIL import Image

from engine.stl_io import to_stl_bytes
from texture_engine.depth import sanitize_settings
from texture_engine.relief import (
    ReliefError, build_test_surface, estimate, fit_size, is_closed_manifold, mesh_volume, triangle_count,
)


def flat(value, w=6, h=4):
    return Image.new("L", (w, h), value)


def test_neutral_image_gives_flat_closed_plate():
    r = build_test_surface(flat(128), 0.3, width_mm=10, base_mm=2)
    assert is_closed_manifold(r["tris"])
    assert len(r["tris"]) == triangle_count(6, 4)
    assert r["relief_min_mm"] == 0 and r["relief_max_mm"] == 0
    assert (r["verts"][:6 * 4, 2] == 0).all()
    w, h, t = r["size_mm"]
    assert w == pytest.approx(10) and h == pytest.approx(10 * 3 / 5) and t == pytest.approx(2)
    assert mesh_volume(r["verts"], r["tris"]) == pytest.approx(w * h * 2, rel=1e-5)


def test_white_and_black_move_surface_symmetrically():
    up = build_test_surface(flat(255), 0.4, 10, 1.0)
    down = build_test_surface(flat(0), 0.4, 10, 1.0)
    assert up["verts"][0, 2] == pytest.approx(0.4)
    assert down["verts"][0, 2] == pytest.approx(-0.4)
    assert mesh_volume(up["verts"], up["tris"]) > mesh_volume(down["verts"], down["tris"]) > 0
    assert is_closed_manifold(up["tris"]) and is_closed_manifold(down["tris"])


def test_invert_relief_swaps():
    r = build_test_surface(flat(255), 0.4, 10, 1.0, invert_relief=True)
    assert r["verts"][0, 2] == pytest.approx(-0.4)


def test_image_orientation_top_row_is_high_y():
    img = flat(128, 5, 5)
    img.putpixel((0, 0), 255)           # canto superior esquerdo
    r = build_test_surface(img, 0.3, 8, 1.0)
    v = r["verts"][:25]
    peak = v[np.argmax(v[:, 2])]
    assert peak[0] == pytest.approx(0) and peak[1] == pytest.approx(8)


def test_random_texture_is_closed_and_normals_outward():
    rng = np.random.default_rng(1)
    img = Image.fromarray(rng.integers(0, 256, (30, 40), dtype=np.uint8), "L")
    r = build_test_surface(img, 0.5, 20, 1.5)
    assert is_closed_manifold(r["tris"])
    assert mesh_volume(r["verts"], r["tris"]) > 0
    assert r["tris"].max() < len(r["verts"])


def test_resamples_when_over_triangle_limit():
    nx, ny, f = fit_size(1000, 1000, 100_000)
    assert triangle_count(nx, ny) <= 100_000 and f < 1
    r = build_test_surface(flat(200, 1000, 1000), 0.3, 20, 1.0, max_triangles=100_000)
    assert r["resampled"] and len(r["tris"]) <= 100_000
    assert is_closed_manifold(r["tris"])
    assert not build_test_surface(flat(200), 0.3)["resampled"]


def test_estimate_matches_real_mesh():
    r = build_test_surface(flat(90, 7, 5), 0.3)
    e = estimate(7, 5)
    assert e["triangles"] == len(r["tris"]) and e["vertices"] == len(r["verts"])


def test_invalid_parameters():
    with pytest.raises(ReliefError):
        build_test_surface(flat(128), 0.3, width_mm=0)
    with pytest.raises(ReliefError):
        build_test_surface(flat(128), 0.3, base_mm="x")
    with pytest.raises(ReliefError):
        build_test_surface(Image.new("L", (1, 5)), 0.3)


def test_stl_roundtrip_size():
    r = build_test_surface(flat(128), 0.3)
    data = to_stl_bytes(r["verts"], r["tris"])
    assert len(data) == 84 + 50 * len(r["tris"])


def test_settings_defaults_and_clamp():
    s = sanitize_settings(None)
    assert s["test_width_mm"] == 30.0 and s["test_base_mm"] == 1.5
    s = sanitize_settings({"test_width_mm": 9999, "test_base_mm": "abc"})
    assert s["test_width_mm"] == 300.0 and s["test_base_mm"] == 1.5
