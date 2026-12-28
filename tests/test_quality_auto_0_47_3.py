"""0_47_3 -> 0_28_9: análise de detalhe da imagem e ligação exportação/modelo de teste com os NOVOS modos de qualidade
(os testes de plan_auto e dos modos automáticos antigos foram substituídos por tests/test_texture_precision_0_28_9.py). Sem Qt."""

import io

import numpy as np
import pytest
from PIL import Image, ImageFilter

from engine.mesh_utils import clean_mesh, edge_report
from engine.primitives import rounded_box
from texture_engine import quality as q
from texture_engine.depth import sanitize_settings

RNG = np.random.default_rng(7)
OUTER = dict(width=150.0, height=75.0, z_min=0.0, z_max=10.0, corner_r=8.0, edge_r=2.0)


def _sharp(size=256, block=8):
    cells = (RNG.random((size // block, size // block)) > 0.5).astype(float)
    return np.kron(cells, np.ones((block, block))) * 200 + 28


def _blurred(size=256, radius=3):
    base = Image.fromarray((RNG.random((size, size)) * 255).astype(np.uint8))
    return np.asarray(base.filter(ImageFilter.GaussianBlur(radius)), dtype=float)


def _upscaled(factor=4, size=64):
    base = Image.fromarray((RNG.random((size, size)) * 255).astype(np.uint8))
    return np.asarray(base.resize((size * factor, size * factor), Image.BICUBIC), dtype=float)


# ---------------------------------------------------------------------------
# Configuração
# ---------------------------------------------------------------------------

def test_cutoff_tells_sharp_from_upscaled_and_blurred():
    sharp = q.detail_cutoff(_sharp(), 0.99)
    up = q.detail_cutoff(_upscaled(), 0.99)
    blur = q.detail_cutoff(_blurred(), 0.99)
    assert sharp > 0.4                 # ~1 pixel de detalhe
    assert up < 0.25 and blur < 0.2    # a imagem ampliada/borrada tem detalhe de vários pixels
    assert up < sharp and blur < sharp
    assert q.detail_cutoff(np.full((64, 64), 128.0), 0.99) == 0.0       # imagem lisa


def test_cutoff_big_image_uses_windows_only():
    big = np.zeros((3000, 3000))
    big[:] = _sharp(3000, 6)
    assert len(q._windows(big)) == 5
    assert all(w.shape[0] <= q.SPECTRUM_WINDOW and w.shape[1] <= q.SPECTRUM_WINDOW for w in q._windows(big))
    assert q.detail_cutoff(big, 0.99) > 0.4
    assert len(q._windows(np.zeros((300, 200)))) == 1


def _state(quality, size=64):
    from texture_engine import TextureState
    from texture_engine.image_io import import_texture_bytes
    buf = io.BytesIO()
    Image.fromarray(_sharp(size, 4).astype(np.uint8), "L").save(buf, "PNG")
    state = TextureState.from_import(import_texture_bytes(buf.getvalue(), "t.png"), enabled=True)
    state.settings = dict(state.settings, tile_mm=16.0, depth_mm=0.3, quality=quality, regions=["back_outer"])
    return state


def test_test_model_accepts_new_and_legacy_modes():
    from texture_engine.test_model import render_test_model
    gray = Image.fromarray(_sharp(64, 4).astype(np.uint8), "L")
    for quality in ("maximo", "dens_1", "limitado", "auto_quality", "auto_needed"):
        settings = sanitize_settings({"quality": quality, "tile_mm": 20.0, "depth_mm": 0.3, "test_width_mm": 20.0})
        result = render_test_model("plate", gray, settings)
        assert len(result["tris"]) > 0
