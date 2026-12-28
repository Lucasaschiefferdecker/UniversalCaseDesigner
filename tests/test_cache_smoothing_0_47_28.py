"""0_47_28: gerar sem suavização e depois ligar tem de suavizar a MESMA malha, sem refazê-la."""
import numpy as np

from texture_engine import apply as ap
from texture_engine import case_direct as cd
from texture_engine import direct_engine, mesh_cache

OUTER = {"width": 30.0, "height": 40.0, "z_min": -4.0, "z_max": 4.0, "corner_r": 6.0, "edge_r": 2.0}
DEPTH = np.random.default_rng(1).random((64, 64)) * 0.4 - 0.2
REGIONS = [n for n in ap._NZ_RANGE if not n.startswith("inner")]


def _build(level):
    settings = {"tile_mm": 10.0, "smoothing": level, "regions": REGIONS}
    out = cd.build_textured_envelope(DEPTH, OUTER, settings, lip_thickness_mm=1.8)
    return out["verts"], out["tris"]


def test_turning_smoothing_on_reuses_the_unsmoothed_mesh(tmp_path, monkeypatch):
    monkeypatch.setenv("UCD_MESH_CACHE", "0")
    fresh = {level: _build(level) for level in ("low", "high")}
    monkeypatch.setenv("UCD_MESH_CACHE", str(tmp_path))
    off = _build("off")
    def forbidden(*args, **kwargs):
        raise AssertionError("a malha foi gerada de novo")
    monkeypatch.setattr(direct_engine, "_plan_face", forbidden)
    for level, (verts, tris) in fresh.items():
        cached = _build(level)
        assert np.array_equal(cached[1], tris) and np.array_equal(cached[0], verts)
    assert np.array_equal(_build("off")[1], off[1])


def test_default_relief_depth_is_020():
    from texture_engine.depth import sanitize_settings
    assert sanitize_settings({})["depth_mm"] == 0.20
