"""0_47_29: a suavização tem de valer nos três modelos de teste; o bloco precisa gravar e reaproveitar a cache."""
import numpy as np
import pytest
from PIL import Image

from texture_engine import mesh_cache
from texture_engine import test_model as tm
from texture_engine.depth import sanitize_settings


def _gray():
    return Image.fromarray((np.random.default_rng(3).random((96, 96)) * 255).astype(np.uint8), "L")


@pytest.mark.parametrize("kind", [tm.MODEL_PLATE, tm.MODEL_MINI])
def test_smoothing_changes_test_model(kind, monkeypatch):
    monkeypatch.setenv("UCD_MESH_CACHE", "0")
    out = {}
    for level in ("off", "high"):
        settings = sanitize_settings({"smoothing": level, "tile_mm": 10.0, "test_width_mm": 10.0})
        out[level] = tm.render_test_model(kind, _gray(), settings)
    a, b = out["off"]["verts"], out["high"]["verts"]
    assert a.shape != b.shape or not np.allclose(a, b)
    edges = np.sort(np.concatenate([out["high"]["tris"][:, c] for c in ([0, 1], [1, 2], [2, 0])]), axis=1)
    assert set(np.unique(edges, axis=0, return_counts=True)[1]) == {2}


def test_mini_block_cache_is_written_without_errors(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("UCD_MESH_CACHE", str(tmp_path))
    for level in ("off", "low"):
        tm.render_test_model(tm.MODEL_MINI, _gray(), sanitize_settings({"smoothing": level, "tile_mm": 10.0}))
    assert "não gravada" not in caplog.text
    assert len(list(tmp_path.glob("*.npz"))) == 2
