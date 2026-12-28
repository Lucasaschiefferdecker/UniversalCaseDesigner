"""0_29_4 - velocidade do motor direto: pixel fino não é ampliado, teto de triângulos. Sem Qt."""

import numpy as np

from texture_engine import box_param as bp
from texture_engine import direct_engine as de
from texture_engine import height_field as hf

SLAB = bp.make_dims(160.0, 75.0, 9.0, 10.0, 1.5)


def _noise(shape, seed=5):
    from scipy import ndimage
    rng = np.random.default_rng(seed)
    h = ndimage.gaussian_filter(rng.random(shape), 1.5, mode="wrap")
    h = (h - h.min()) / (h.max() - h.min()) * 0.6 - 0.3
    h[:, shape[1] // 2:] += 0.25                         # degrau nítido (aciona a proteção de borda)
    return h


def test_fine_source_is_not_upsampled():
    # foto 3000 x 2000 em 30 mm: pixel 0,01 mm = metade do piso da grade (0,02 mm). Antes subia para 4096, agora vai para 2048.
    assert hf.nearest_pow2(3000) == 4096 and hf.nearest_pow2(3000, fine_source=True) == 2048
    img = np.random.default_rng(1).random((200, 400)).astype(np.float64)           # largura 400: a regra antiga sobe para 512
    out, changed = hf.resample_to_pow2(img, tile_mm=4.0)                           # pixel 0,01 mm: fino, desce para 256
    assert changed and out.shape == (128, 256)
    out2, _ = hf.resample_to_pow2(img, tile_mm=40.0)                               # pixel 0,1 mm: grosso, sobe como antes
    assert out2.shape == (256, 512)
    out3, _ = hf.resample_to_pow2(img)                                             # sem tile_mm: regra antiga
    assert out3.shape == out2.shape


def test_triangle_cap_reduces_mesh_and_is_deterministic():
    depth = _noise((128, 128)).astype(np.float32)
    st = {"tile_mm": 20.0, "quality": "dens_1", "smoothing": "off"}
    free = de.render_box(SLAB, depth, st, workers=1)
    cap = int(len(free["tris"]) * 0.6)
    capped = de.render_box(SLAB, depth, st, workers=1, max_triangles=cap)
    other = de.render_box(SLAB, depth, st, workers=3, max_triangles=cap)
    info = capped["info"]["teto"]
    assert info["multiplicador_tolerancia"] > 1.0
    assert len(capped["tris"]) < len(free["tris"])
    assert len(capped["tris"]) <= cap * 1.15                                       # a estimativa é por amostra
    assert np.array_equal(capped["verts"], other["verts"]) and np.array_equal(capped["tris"], other["tris"])
    assert capped["note"] == ""                                                    # continua fechada e com volume positivo
    assert any("teto" in line for line in capped["info"]["log"])


def test_triangle_cap_is_noop_when_it_already_fits():
    depth = _noise((128, 128)).astype(np.float32)
    st = {"tile_mm": 20.0, "quality": "dens_1", "smoothing": "off"}
    free = de.render_box(SLAB, depth, st, workers=1)
    capped = de.render_box(SLAB, depth, st, workers=1, max_triangles=10 * len(free["tris"]))
    assert capped["info"]["teto"]["multiplicador_tolerancia"] == 1.0
    assert np.array_equal(free["verts"], capped["verts"]) and np.array_equal(free["tris"], capped["tris"])
