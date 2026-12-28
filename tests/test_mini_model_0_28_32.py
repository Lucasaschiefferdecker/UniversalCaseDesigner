"""0_28_32: o modelo de teste padrão é um bloco pequeno (pouca área), e projetos antigos migram do 'slab' para ele."""
import numpy as np
from PIL import Image

from engine.mesh_utils import edge_report, signed_volume
from texture_engine import test_model as tm
from texture_engine.depth import sanitize_settings


def _area(v, t):
    return 0.5 * np.linalg.norm(np.cross(v[t[:, 1]] - v[t[:, 0]], v[t[:, 2]] - v[t[:, 0]]), axis=1).sum()


def test_mini_is_small_closed_and_default():
    assert tm.DEFAULT_MODEL == tm.MODEL_PLATE and next(iter(tm.MODEL_LABELS)) == tm.MODEL_PLATE   # 0_28_44
    v, t, _ = tm.build_mini()
    size = v.max(axis=0) - v.min(axis=0)
    assert np.allclose(size, [tm.MINI_LENGTH_MM, tm.MINI_WIDTH_MM, tm.MINI_THICKNESS_MM], atol=0.05)
    assert abs(v[:, 2].min()) < 1e-9 and signed_volume(v, t) > 0 and edge_report(t) == (0, 0)
    sv, st, _ = tm.build_slab()
    assert _area(v, t) * 8 < _area(sv, st)                      # bem menos área que a placa do tamanho da capinha


def test_mini_renders_and_stays_manifold():
    gray = Image.fromarray((np.indices((16, 16)).sum(axis=0) % 2 * 255).astype(np.uint8), "L")
    st = sanitize_settings({"quality": "low", "depth_mm": 0.3, "tile_mm": 30.0, "remesh_cache": False})
    r = tm.render_test_model("mini", gray, st)
    assert r["kind"] == "mini" and r["info"]["max_displacement_mm"] > 0.05 and not r["note"]


def test_old_projects_move_from_slab_to_mini():
    assert sanitize_settings({"test_model": "slab"})["test_model"] == "plate"
    assert sanitize_settings({"test_model": "boat"})["test_model"] == "plate"
    assert sanitize_settings({"test_model": "slab", "test_model_version": 2})["test_model"] == "slab"
    assert sanitize_settings({})["test_model"] == "plate"
    assert sanitize_settings({"test_model": "plate"})["test_model"] == "plate"
