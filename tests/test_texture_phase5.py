"""Texturização, Etapa 5: relevo na geometria da capinha (sem Qt, sem manifold3d)."""

import numpy as np
import pytest
from PIL import Image

from engine.mesh_utils import clean_mesh, edge_report, signed_volume
from engine.primitives import rounded_box
from texture_engine.apply import box_uv, outer_sdf, plan_edge_length, sample_bilinear
from texture_engine.depth import depth_map

W, H, Z0, Z1, R, ER = 40.0, 30.0, -3.0, 4.0, 5.0, 1.0
OUTER = dict(width=W, height=H, z_min=Z0, z_max=Z1, corner_r=R, edge_r=ER)


def shell():
    """Casco fechado: caixa externa + cavidade interna (invertida), 3 mm de parede, sem Boolean."""
    ov, ot = rounded_box(W, H, Z1 - Z0, R, 6, center=(0, 0, (Z0 + Z1) / 2), profile="edge_rounded",
                         edge_radius=ER, edge_angle_deg=90)
    iv, it = rounded_box(W - 6, H - 6, Z1 - Z0 - 6, 2.0, 6, center=(0, 0, (Z0 + Z1) / 2))
    verts = np.concatenate([ov, iv])
    tris = np.concatenate([ot, it[:, ::-1] + len(ov)])
    verts, tris = clean_mesh(verts, tris, tol=1e-6)
    return verts, tris


def sdf(p):
    return outer_sdf(p, **{"width": W, "height": H, "z_min": Z0, "z_max": Z1, "corner_r": R, "edge_r": ER})


def test_base_shell_is_closed():
    v, t = shell()
    assert edge_report(t) == (0, 0)
    assert signed_volume(v, t) > 0


def test_plan_edge_length():
    assert plan_edge_length(100, 0.01, 1e9) == 0.08           # mínimo de detalhe
    assert plan_edge_length(100, 0.2, 1e9) == 0.2
    assert plan_edge_length(10000, 0.1, 10000) > 0.1          # estourou o orçamento


def test_uv_orientation_and_wrap():
    p = np.array([[0.0, 0.0, 10.0], [20.0, 0.0, 0.0], [0.0, 15.0, 0.0], [0.0, 0.0, -3.0]])
    n = np.array([[0, 0, 1.0], [1.0, 0, 0], [0, 1.0, 0], [0, 0, -1.0]])
    p[0, :2] = (2, 3); p[1, 1:] = (5, 7); p[2, [0, 2]] = (4, 6); p[3, :2] = (2, 3)
    u, v = box_uv(p, n)
    assert (u[0], v[0]) == (2, 3)          # topo: u=x, v=y
    assert (u[1], v[1]) == (5, 7)          # +X: u=y, v=z
    assert (u[2], v[2]) == (-4, 6)         # +Y: u=-x
    assert (u[3], v[3]) == (-2, 3)         # fundo: espelhado
    img = np.arange(6, dtype=float).reshape(2, 3)
    assert sample_bilinear(img, np.array([3.0]), np.array([2.0]))[0] == img[0, 0]
    assert sample_bilinear(img, np.array([0.5]), np.array([0.0]))[0] == pytest.approx(0.5)


def _state(value=255, enabled=True):
    from texture_engine.image_io import import_texture_bytes
    import io
    buf = io.BytesIO()
    Image.new("L", (8, 8), value).save(buf, "PNG")
    from texture_engine import TextureState
    state = TextureState.from_import(import_texture_bytes(buf.getvalue(), "t.png"), enabled=enabled)
    state.settings = dict(state.settings, tile_mm=8.0, depth_mm=0.3)
    return state


# ------------------------------------------------------------
# Etapa 6: qualidade, limites e estimativa
# ------------------------------------------------------------

def test_quality_presets_and_sanitize():
    # 0_28_9: ids antigos viram Limitado com o MESMO detalhe; o limite de triângulos vira só segurança
    from texture_engine.quality import resolve_quality, sanitize_quality
    assert resolve_quality({"quality": "low"})[0] == 0.30
    assert resolve_quality({"quality": "high"})[0] == 0.08
    from texture_engine.precision import UNLIMITED_TRIANGLES as U
    assert resolve_quality(None) == (0.15, U)
    assert resolve_quality({"quality": "custom", "detail_mm": 0.5, "max_triangles": 200_000}) == (0.5, U)   # sem limite
    bad = sanitize_quality({"quality": "x", "detail_mm": 0.001, "max_triangles": 5})
    assert bad == {"quality": "limitado", "detail_mm": 0.15, "max_triangles": U}


def test_ultra_preset_is_above_high():
    from texture_engine.quality import LABELS, sanitize_quality
    from texture_engine.precision import FACES_PER_PIXEL
    assert LABELS["dens_5"].startswith("Ultra") and FACES_PER_PIXEL["dens_5"] > FACES_PER_PIXEL["dens_4"]
    assert sanitize_quality({"quality": "dens_5"})["quality"] == "dens_5"      # não cai no padrão


def test_estimate_job_flags():
    from texture_engine.quality import estimate_job
    o = dict(width=75, height=160, z_min=-3, z_max=5)
    e = estimate_job(o, 20.0, 256, {"quality": "limitado", "detail_mm": 0.02, "max_triangles": 200_000})
    assert not e["limited"] and e["edge_mm"] == e["wanted_mm"]                  # 0_28_9: sem teto de triângulos
    easy = estimate_job(o, 20.0, 10, {"quality": "limitado", "detail_mm": 0.3})           # pixel 2 mm > detalhe 0,3
    assert not easy["limited"] and easy["wanted_mm"] == pytest.approx(2.0)
    assert estimate_job(o, 20.0, 1000, {"quality": "limitado", "detail_mm": 0.3})["image_reduced"]


# ------------------------------------------------------------
# Etapa 7: regiões
# ------------------------------------------------------------

INNER = dict(width=W - 6, height=H - 6, z_min=Z0 + 3, z_max=Z1 - 3, corner_r=2.0, edge_r=0.0)


def _white(depth=0.3, size=8):
    return depth_map(Image.new("L", (size, size), 255), depth)


def _black(depth=0.3, size=8):
    return depth_map(Image.new("L", (size, size), 0), depth)


def test_classification_covers_each_outer_region():
    from texture_engine.apply import _region_specs, classify_triangles
    v, t = shell()
    specs = _region_specs(OUTER, INNER, {"back_outer", "walls_outer", "lip_outer", "floor_inner", "walls_inner"}, 0.8)
    label = classify_triangles(v, t, specs)
    names = [s["name"] for s in specs]
    for k, name in enumerate(names, start=1):
        assert (label == k).any(), name
    cent = v[t].mean(axis=1)
    assert (cent[label == names.index("back_outer") + 1][:, 2] < Z0 + 1).all()
    assert (cent[label == names.index("lip_outer") + 1][:, 2] > Z1 - 1).all()
    assert (label == names.index("floor_inner") + 1).sum() > 0


def test_regions_sanitize():
    from texture_engine.depth import sanitize_settings
    assert sanitize_settings(None)["regions"] == ["edge_back_outer", "walls_outer", "corners_outer", "edge_lip_outer", "lip_outer"]
    assert sanitize_settings({"regions": []})["regions"] == []
    assert sanitize_settings({"regions": ["walls_inner", "x", "walls_inner", 3, "back_outer"]})["regions"] == [
        "back_outer", "walls_inner"]
    assert sanitize_settings({"regions": "tudo"})["regions"] == ["edge_back_outer", "walls_outer", "corners_outer", "edge_lip_outer", "lip_outer"]


# ------------------------------------------------------------
# Etapa 8: suavização
# ------------------------------------------------------------

def _checker(depth=0.3, size=16):
    img = np.full((size, size), 0, np.uint8)
    img[::2, ::2] = 255
    img[1::2, 1::2] = 255
    return depth_map(Image.fromarray(img, "L"), depth)


def test_smoothing_setting_sanitize():
    from texture_engine.depth import sanitize_settings
    assert sanitize_settings(None)["smoothing"] == "low"
    assert sanitize_settings({"smoothing": "high"})["smoothing"] == "high"
    assert sanitize_settings({"smoothing": "xx"})["smoothing"] == "low"


# ------------------------------------------------------------
# Etapa 10/11: persistência completa e borda dos recortes
# ------------------------------------------------------------

def _plate_with_cut_wall():
    """Grade 10x10 no fundo externo (z = Z0) + triângulos de uma parede de corte descendo da borda x = -5."""
    xs = np.linspace(-5, 5, 11)
    verts = [(x, y, Z0) for y in xs for x in xs]
    idx = lambda i, j: j * 11 + i
    tris = []
    for j in range(10):
        for i in range(10):
            a, b, c, d = idx(i, j), idx(i + 1, j), idx(i, j + 1), idx(i + 1, j + 1)
            tris += [(a, b, d), (a, d, c)]
    base = len(verts)
    verts.append((-5.0, -5.0, Z0 + 2.0))
    verts.append((-5.0, 5.0, Z0 + 2.0))
    for j in range(10):                      # parede vertical na borda x = -5 (fora de qualquer superfície)
        tris.append((idx(0, j), idx(0, j + 1), base + (0 if j < 5 else 1)))
    return np.array(verts, float), np.array(tris)


def test_holes_margin_setting_sanitize():
    from texture_engine.depth import sanitize_settings
    assert sanitize_settings(None)["holes_margin_mm"] == 0.6
    assert sanitize_settings({"holes_margin_mm": 0})["holes_margin_mm"] == 0.0
    assert sanitize_settings({"holes_margin_mm": 99})["holes_margin_mm"] == 10.0
    assert sanitize_settings({"holes_margin_mm": "x"})["holes_margin_mm"] == 0.6


def _roundtrip(state):
    """Salva/valida/carrega como o projeto faz (JSON), sem precisar de Qt."""
    import json
    from project.validation import validate_texture_block
    from texture_engine import TextureState
    block = json.loads(json.dumps(state.to_dict()))
    validate_texture_block(block)
    return TextureState.from_dict(block)


def test_every_texture_setting_survives_save_and_load():
    state = _state()
    state.settings = dict(
        state.settings, quality="maximo", detail_mm=0.4, regions=["back_outer", "walls_inner"],
        smoothing="medium", holes_margin_mm=1.5, tile_mm=12.0, test_width_mm=40.0, test_base_mm=2.0)
    got = _roundtrip(state)
    assert got.settings == state.settings
    assert got.gray_bytes == state.gray_bytes and got.enabled


def test_old_texture_block_gets_defaults_and_garbage_is_sanitized():
    import json
    from texture_engine import TextureState
    block = json.loads(json.dumps(_state().to_dict()))
    block["settings"] = {"depth_mm": 0.5, "invert_relief": True}                 # arquivo de antes das etapas 4-11
    s = TextureState.from_dict(block).settings
    assert s["depth_mm"] == 0.5 and s["invert_relief"] is True
    assert s["quality"] == "dens_1" and s["regions"] == ["edge_back_outer", "walls_outer", "corners_outer", "edge_lip_outer", "lip_outer"]            # 0_28_13: padrão = Essencial
    assert s["smoothing"] == "low" and s["holes_margin_mm"] == 0.6 and s["tile_mm"] == 20.0
    block["settings"] = {"quality": [1], "regions": 5, "smoothing": {}, "holes_margin_mm": None,
                         "tile_mm": -3, "max_triangles": "muitos"}
    s = TextureState.from_dict(block).settings
    assert s["quality"] == "dens_1" and s["tile_mm"] == 1.0 and s["max_triangles"] == 10 ** 12   # -3 vira o mínimo


def test_project_object_round_trip_when_qt_is_available(tmp_path):
    pytest.importorskip("PySide6")
    from project.project import Project
    state = _state()
    state.settings = dict(state.settings, smoothing="high", holes_margin_mm=2.0, regions=["lip_outer"])
    project = Project()
    project.set_texture(state)
    path = str(tmp_path / "p.ucdproj")
    project.save_to_file(path)
    loaded = Project.load_from_file(path)
    assert loaded.texture.settings == state.settings
    project.is_dirty = False
    current = dict(project.texture.settings)
    assert not project.update_texture_params(settings=current) and not project.is_dirty
    assert project.update_texture_params(settings=dict(current, smoothing="low")) and project.is_dirty


def test_default_regions_are_the_lateral_plus_smooth_preset_0_28_39():
    from texture_engine.apply import DEFAULT_REGIONS
    from texture_engine.depth import DEFAULT_SETTINGS, sanitize_settings
    expected = ["edge_back_outer", "walls_outer", "corners_outer", "edge_lip_outer", "lip_outer"]
    assert list(DEFAULT_REGIONS) == expected
    assert DEFAULT_SETTINGS["regions"] == expected
    assert sanitize_settings(None)["regions"] == expected
    assert sanitize_settings(None)["melt_low_memory"] is True       # float32 por padrão
    assert sanitize_settings({"melt_low_memory": False})["melt_low_memory"] is False
