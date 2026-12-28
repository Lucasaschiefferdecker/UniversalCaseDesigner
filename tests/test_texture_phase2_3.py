"""Texturização, Etapas 2 e 3: edições não destrutivas e profundidade (sem Qt)."""

import io

import numpy as np
import pytest
from PIL import Image

from project.validation import validate_project_data
from texture_engine import TextureState, import_texture_bytes
from texture_engine.depth import depth_map, depth_stats, sanitize_settings
from texture_engine.edits import (
    DEFAULT_EDITS, NEUTRAL, apply_edits, edited_size, is_default, render_preview, sanitize_edits,
)


def gradient(width=40, height=20):
    """Esquerda preta -> direita branca."""
    image = Image.new("L", (width, height))
    for x in range(width):
        value = int(round(255 * x / (width - 1)))
        for y in range(height):
            image.putpixel((x, y), value)
    return image


# ------------------------------------------------------------
# Edições
# ------------------------------------------------------------

def test_default_edits_do_nothing():
    image = gradient()
    result = apply_edits(image, None)
    assert list(result.getdata()) == list(image.getdata())
    assert result is not image
    assert is_default(DEFAULT_EDITS)


def test_invert_swaps_black_and_white():
    result = apply_edits(gradient(), {"invert": True})
    assert result.getpixel((0, 0)) == 255
    assert result.getpixel((39, 0)) == 0


def test_flip_horizontal_and_vertical():
    image = gradient()
    flipped = apply_edits(image, {"flip_h": True})
    assert flipped.getpixel((0, 0)) == 255 and flipped.getpixel((39, 0)) == 0
    image.putpixel((0, 0), 77)
    assert apply_edits(image, {"flip_v": True}).getpixel((0, 19)) == 77


def test_rotate_90_is_clockwise_and_swaps_size():
    image = Image.new("L", (40, 20), 0)
    image.putpixel((0, 0), 255)                         # canto superior esquerdo
    result = apply_edits(image, {"rotate": 90})
    assert result.size == (20, 40)
    assert result.getpixel((19, 0)) == 255              # vai para o canto superior direito
    assert apply_edits(image, {"rotate": -90}).getpixel((0, 39)) == 255


def test_free_rotation_fills_corners_with_neutral():
    result = apply_edits(Image.new("L", (40, 40), 255), {"rotate": 45})
    assert result.getpixel((0, 0)) == NEUTRAL
    assert result.getpixel((result.width // 2, result.height // 2)) == 255


def test_crop_removes_percentages():
    result = apply_edits(gradient(100, 50), {"crop": [10, 20, 30, 0]})
    assert result.size == (60, 40)


def test_crop_never_empties_the_image():
    clean = sanitize_edits({"crop": [90, 90, 90, 90]})
    assert clean["crop"][0] + clean["crop"][2] <= 95.0
    assert apply_edits(gradient(), {"crop": [90, 90, 90, 90]}).width >= 1


def test_brightness_and_contrast():
    mid = Image.new("L", (4, 4), NEUTRAL)
    assert apply_edits(mid, {"contrast": 80}).getpixel((0, 0)) == NEUTRAL          # neutro continua neutro
    assert apply_edits(mid, {"brightness": 50}).getpixel((0, 0)) > NEUTRAL
    assert apply_edits(mid, {"brightness": -50}).getpixel((0, 0)) < NEUTRAL
    dark = Image.new("L", (2, 2), 100)
    assert apply_edits(dark, {"contrast": 50}).getpixel((0, 0)) < 100              # contraste afasta do neutro
    assert apply_edits(dark, {"contrast": -50}).getpixel((0, 0)) > 100


def test_resize_and_tile():
    assert apply_edits(gradient(40, 20), {"resize_pct": 50}).size == (20, 10)
    tiled = apply_edits(gradient(40, 20), {"tile_x": 3, "tile_y": 2})
    assert tiled.size == (120, 40)
    assert tiled.getpixel((0, 0)) == tiled.getpixel((40, 20))


def test_edited_size_matches_real_result():
    for edits in (
        {}, {"rotate": 90}, {"rotate": -90}, {"rotate": 180}, {"crop": [10, 5, 20, 7]},
        {"resize_pct": 150, "tile_x": 2}, {"rotate": 30, "tile_y": 3}, {"rotate": 77.5},
    ):
        real = apply_edits(gradient(64, 48), edits).size
        guess = edited_size(edits, 64, 48)
        assert abs(real[0] - guess[0]) <= 1 and abs(real[1] - guess[1]) <= 1, (edits, real, guess)


def test_sanitize_clamps_and_repairs():
    clean = sanitize_edits({"brightness": 999, "contrast": "x", "tile_x": 0, "resize_pct": 1,
                            "zoom": 100, "rotate": 270, "crop": "ruim"})
    assert clean["brightness"] == 100 and clean["contrast"] == 0
    assert clean["tile_x"] == 1 and clean["resize_pct"] == 5
    assert clean["zoom"] == 8.0 and clean["rotate"] == -90.0
    assert clean["crop"] == [0.0, 0.0, 0.0, 0.0]
    assert sanitize_edits(None) == sanitize_edits({})


def test_render_preview_is_small_but_has_same_shape():
    big = Image.new("L", (4000, 2000), 90)
    preview = render_preview(big, {"tile_x": 4}, max_side=800)
    assert max(preview.size) <= 800
    assert abs(preview.width / preview.height - 8.0) < 0.2         # 4 repetições de 2:1 = 8:1


def test_input_image_is_not_modified():
    image = gradient()
    before = list(image.getdata())
    apply_edits(image, {"invert": True, "flip_h": True, "brightness": 30})
    assert list(image.getdata()) == before


# ------------------------------------------------------------
# Profundidade
# ------------------------------------------------------------

def test_depth_map_is_symmetric_with_exact_neutral():
    image = Image.new("L", (3, 1))
    image.putpixel((0, 0), 0)
    image.putpixel((1, 0), NEUTRAL)
    image.putpixel((2, 0), 255)
    values = depth_map(image, 0.30)[0]
    assert values[0] == pytest.approx(-0.30)
    assert values[1] == 0.0
    assert values[2] == pytest.approx(0.30)


def test_depth_map_is_linear_on_each_side():
    image = Image.new("L", (2, 1))
    image.putpixel((0, 0), 64)       # metade do caminho preto -> neutro
    image.putpixel((1, 0), 192)      # ~ metade do caminho neutro -> branco
    values = depth_map(image, 0.4)[0]
    assert values[0] == pytest.approx(-0.2)
    assert values[1] == pytest.approx(0.4 * (192 - 128) / 127.0)


def test_invert_relief_flips_sign():
    image = gradient()
    assert np.allclose(depth_map(image, 0.3, True), -depth_map(image, 0.3, False))


def test_depth_stats_counts():
    image = Image.new("L", (4, 1))
    for x, value in enumerate((0, 128, 128, 255)):
        image.putpixel((x, 0), value)
    stats = depth_stats(image, 0.3)
    assert stats["pixels"] == 4
    assert stats["relief"] == 0.25 and stats["depression"] == 0.25 and stats["neutral"] == 0.5
    assert stats["min_mm"] == pytest.approx(-0.3) and stats["max_mm"] == pytest.approx(0.3)
    flipped = depth_stats(image, 0.3, True)
    assert flipped["min_mm"] == pytest.approx(-0.3)


def test_settings_defaults_and_limits():
    assert sanitize_settings(None) == {
        "depth_mm": 0.20, "invert_relief": False, "inner_relief": False, "melt_low_memory": True, "test_width_mm": 30.0, "test_base_mm": 1.5, "tile_mm": 20.0,
        "quality": "dens_1", "detail_mm": 0.15, "max_triangles": 10 ** 12,
        "regions": ["edge_back_outer", "walls_outer", "corners_outer", "edge_lip_outer", "lip_outer"], "regions_version": 3, "smoothing": "low", "holes_margin_mm": 0.6, "before_cuts": False, "regularize": True, "quad_mesh": True, "adaptive_mesh": True, "geodesic_displacement": True, "seam_blend": True, "edge_blend_mm": 1.0, "isolate_areas": True, "remesh_cache": True, "surface_mapping": True, "seamless_wrap": True,
        "test_model": "plate", "test_model_version": 2, "test_model_path": "", "auto_seam": True, "smoothing_mm": 0.1,
    }
    assert sanitize_settings({"depth_mm": 50})["depth_mm"] == 2.0
    assert sanitize_settings({"depth_mm": -1})["depth_mm"] == 0.01
    assert sanitize_settings({"depth_mm": "x"})["depth_mm"] == 0.20


# ------------------------------------------------------------
# Estado / projeto
# ------------------------------------------------------------

def make_state():
    buffer = io.BytesIO()
    gradient(48, 24).save(buffer, "PNG")
    return TextureState.from_import(import_texture_bytes(buffer.getvalue(), "grad.png"))


def test_state_keeps_edits_and_settings_in_round_trip():
    state = make_state()
    state.edits = sanitize_edits({"invert": True, "rotate": 90, "tile_x": 2, "zoom": 2.0})
    state.settings = sanitize_settings({"depth_mm": 0.5, "invert_relief": True})
    again = TextureState.from_dict(state.to_dict())
    assert again.edits == state.edits and again.settings == state.settings
    assert again.same_as(state)
    assert again.final_image().size == (24 * 2, 48)
    assert again.final_image().getpixel((0, 0)) == state.final_image().getpixel((0, 0))


def test_old_files_without_edits_open_with_defaults():
    data = make_state().to_dict()
    data.pop("edits")
    data.pop("settings")
    state = TextureState.from_dict(data)
    assert state.edits == sanitize_edits(None)
    assert state.settings == sanitize_settings(None)


def test_garbage_edits_do_not_break_loading():
    data = make_state().to_dict()
    data["edits"] = {"rotate": "x", "crop": [1, 2], "brightness": None}
    data["settings"] = "ruim"
    state = TextureState.from_dict(data)
    assert state.edits == sanitize_edits(None) and state.settings == sanitize_settings(None)


def test_final_image_cache_follows_edits():
    state = make_state()
    first = state.final_image().getpixel((0, 0))
    state.edits = sanitize_edits({"invert": True})
    assert state.final_image().getpixel((0, 0)) == 255 - first


def test_validation_rejects_non_dict_edits():
    from project.migrations import CURRENT_FORMAT_VERSION
    base = {
        "format_version": CURRENT_FORMAT_VERSION, "name": "P",
        "device": {"altura_mm": 150, "largura_mm": 70, "espessura_mm": 8, "raio_canto_mm": 10},
        "faces": {"Traseira": [], "Inferior": [], "Superior": [], "Esquerda": [], "Direita": []},
        "images": {}, "image_transforms": {},
    }
    block = make_state().to_dict()
    validate_project_data(dict(base, texture=block))
    block["edits"] = [1, 2]
    with pytest.raises(ValueError):
        validate_project_data(dict(base, texture=block))


def test_project_update_params():
    pytest.importorskip("PySide6")
    from project.project import Project

    project = Project()
    assert project.update_texture_params({"invert": True}) is False        # sem textura
    project.set_texture(make_state())
    project.is_dirty = False
    assert project.update_texture_params({"invert": True}, {"depth_mm": 0.4}) is True
    assert project.is_dirty and project.texture.edits["invert"] and project.texture.settings["depth_mm"] == 0.4
    project.is_dirty = False
    assert project.update_texture_params({"invert": True}, {"depth_mm": 0.4}) is False
    assert not project.is_dirty
