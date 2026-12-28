"""0_28_42: "Prévia textura" na janela Texturizar (imagem colada no modelo de teste liso) e RAM padrão 80%."""
import numpy as np
from PIL import Image

import settings_manager as sm
from texture_engine import test_model as tm


def _gray(w=64, h=32):
    arr = (np.add.outer(np.arange(h), np.arange(w)) * 3 % 256).astype(np.uint8)
    return Image.fromarray(arr, "L")


def _settings(**extra):
    base = {"depth_mm": 0.3, "invert_relief": False, "tile_mm": 20.0, "test_width_mm": 40.0, "test_base_mm": 2.0,
            "regions": ["surface"], "surface_mapping": True, "seamless_wrap": True, "geodesic_displacement": True}
    base.update(extra)
    return base


def test_default_texture_ram_share_is_80_percent():
    assert sm.DEFAULT_TEXTURE_RAM_PERCENT == 80
    assert sm.AppSettings().texture_ram_percent == 80


def test_plate_preview_is_flat_with_image_on_top_only():
    result = tm.preview_test_model(tm.MODEL_PLATE, _gray(), _settings())
    verts, tris, uv = result["verts"], result["tris"], result["uv"]
    assert uv.shape == (len(tris) * 3, 3) and result["image"].ndim == 2
    assert np.allclose(verts[:, 2].max(), 0.0)                       # sem relevo: o topo é plano (z = 0)
    marked = uv[:, 2].reshape(-1, 3).all(axis=1)
    assert marked.any() and not marked.all()                         # só o topo recebe a imagem (laterais/base não)
    top = uv[np.repeat(marked, 3)]
    assert top[:, 0].min() >= 0.0 and top[:, 0].max() <= 1.0 and top[:, 1].max() <= 1.0
    assert result["info"]["textured_triangles"] == int(marked.sum())


def test_mini_block_preview_maps_every_corner_in_mesh_order():
    result = tm.preview_test_model(tm.MODEL_MINI, _gray(), _settings())
    assert result["uv"].shape[0] == len(result["tris"]) * 3
    assert result["info"]["textured_triangles"] > 0
    assert np.isfinite(result["uv"]).all()


def test_preview_can_be_cancelled():
    import pytest
    with pytest.raises(tm.Cancelled):
        tm.preview_test_model(tm.MODEL_MINI, _gray(), _settings(), cancel_check=lambda: True)


# ---------------------------------------------------------------------------
# 0_28_43: texturas realistas do sistema funcionam no 3D (relevo imprimível, sem emenda)
# ---------------------------------------------------------------------------
import pytest
from texture_engine import system_textures as systex

REALISTIC = systex.system_keys()[10:]


def test_catalog_has_the_new_textures_after_the_original_10():
    keys = systex.system_keys()
    assert len(keys) == 40 and len(REALISTIC) == 30 and len(set(keys)) == 40      # 10 + 14 (0_28_43) + 16 (0_28_44)
    assert keys[:10] == ["couro", "fibra_carbono", "colmeia", "estrias", "pontos", "grade", "ondas", "madeira",
                         "granulado", "losangos"]                                  # ids/ordem antigos intactos


@pytest.mark.parametrize("key", REALISTIC)
def test_realistic_texture_is_printable_tileable_and_uses_the_range(key):
    a = np.asarray(systex.render_image(key), dtype=np.int32)
    assert a.shape == (1024, 1024) and abs(a.mean() - 128.0) <= 1.5                 # 1024 px, neutro 128
    assert a.std() >= 25 and a.max() - a.min() >= 140                               # usa a faixa (relevo de verdade)
    dx, dy = np.abs(np.diff(a, axis=1)), np.abs(np.diff(a, axis=0))
    steps = np.concatenate([dx.ravel(), dy.ravel()])
    assert np.percentile(steps, 99.5) <= 45 and steps.max() <= 70, "degraus/penhascos: a malha não segue"
    # emenda: a diferença entre a última e a primeira coluna/linha não pode passar da de uma fronteira comum
    # (percentil 90 das fronteiras, para não punir texturas de topo plano onde a média é minúscula)
    seam_x = np.abs(a[:, 0] - a[:, -1]).mean() / max(1e-9, np.percentile(dx.mean(axis=0), 90))
    seam_y = np.abs(a[0, :] - a[-1, :]).mean() / max(1e-9, np.percentile(dy.mean(axis=1), 90))
    assert seam_x <= 2.5 and seam_y <= 2.5, "a emenda aparece quando a textura repete"


@pytest.mark.parametrize("key", REALISTIC)
def test_realistic_texture_asset_png_matches_the_code(key):
    from PIL import Image
    import io
    with Image.open(io.BytesIO(systex.system_gray_png(key))) as asset:
        assert asset.mode == "L" and asset.size == (1024, 1024)
        assert np.array_equal(np.asarray(asset), np.asarray(systex.render_image(key)))


def test_flat_plate_is_the_default_and_first_test_model():
    assert tm.DEFAULT_MODEL == tm.MODEL_PLATE and next(iter(tm.MODEL_LABELS)) == tm.MODEL_PLATE
    from texture_engine.depth import sanitize_settings
    assert sanitize_settings({})["test_model"] == "plate"
