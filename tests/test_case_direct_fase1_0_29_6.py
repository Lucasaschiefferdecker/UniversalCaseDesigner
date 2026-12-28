"""
Fase 1 do motor direto da capinha (0_29_6): envelope externo, classificação por vértice, altura externa, composição por Boolean.
Sem Qt. Escritos na 0_29_6 e NÃO executados na sessão de desenvolvimento (a validação é feita na máquina do usuário).
"""

import numpy as np
import pytest

from engine.mesh_utils import edge_report, signed_volume
from texture_engine import apply as ap
from texture_engine import box_param as bp
from texture_engine import case_direct as cd
from texture_engine import direct_engine as de
from texture_engine import engine_options

# envelope no formato de engine.case_builder.texture_geometry (z não centrado em 0, como na capinha real)
OUTER = {"width": 76.0, "height": 160.0, "z_min": -5.6, "z_max": 5.4, "corner_r": 9.0, "edge_r": 1.2}
SETTINGS = {"tile_mm": 20.0, "quality": "dens_1", "smoothing": "off",
            "regions": ["edge_back_outer", "walls_outer", "corners_outer", "edge_lip_outer", "lip_outer"],
            "surface_mapping": True, "seamless_wrap": True, "geodesic_displacement": True}


def _noise(n=64, seed=1, amp=0.3):
    return ((np.random.default_rng(seed).random((n, n)) - 0.5) * 2 * amp).astype(np.float64)


def _small_outer():
    return {"width": 36.0, "height": 24.0, "z_min": -2.0, "z_max": 3.0, "corner_r": 5.0, "edge_r": 1.0}


# ---------------------------------------------------------------------------
# Ganchos do render_box (sem eles, nada muda)
# ---------------------------------------------------------------------------

def test_hooks_off_is_identical_to_before():
    dims = bp.make_dims(36.0, 24.0, 5.0, 5.0, 1.0)
    depth = _noise()
    a = de.render_box(dims, depth, SETTINGS, workers=1)
    b = de.render_box(dims, depth, SETTINGS, workers=1, height_factory=None, z_offset=0.0)
    np.testing.assert_array_equal(a["verts"], b["verts"])
    np.testing.assert_array_equal(a["tris"], b["tris"])


def test_z_offset_only_moves_z():
    dims = bp.make_dims(36.0, 24.0, 5.0, 5.0, 1.0)
    depth = _noise()
    a = de.render_box(dims, depth, SETTINGS, workers=1)
    b = de.render_box(dims, depth, SETTINGS, workers=1, z_offset=-2.0)
    np.testing.assert_allclose(b["verts"][:, :2], a["verts"][:, :2])
    np.testing.assert_allclose(b["verts"][:, 2], a["verts"][:, 2] - 2.0)
    np.testing.assert_array_equal(a["tris"], b["tris"])


def test_height_factory_replaces_height_and_disables_instancing():
    dims = bp.make_dims(36.0, 24.0, 5.0, 5.0, 1.0)
    seen = {}

    def factory(depth_map, tile_mm, step_mm):
        seen["shape"] = depth_map.shape
        return lambda p, n: np.full(len(p), 0.05)          # relevo constante: a caixa só "incha" 0,05 mm

    out = de.render_box(dims, _noise(), SETTINGS, workers=1, height_factory=factory)
    assert out["info"]["altura_externa"] is True
    assert out["info"]["ladrilhos"]["instanciados"] == 0
    assert seen["shape"][0] >= 8
    lo, hi = out["verts"].min(axis=0), out["verts"].max(axis=0)
    np.testing.assert_allclose(hi - lo, [dims["L"] + 0.1, dims["W"] + 0.1, dims["T"] + 0.1], atol=1e-6)


# ---------------------------------------------------------------------------
# Verificações do envelope (tudo que não bate com a fórmula cai no motor antigo)
# ---------------------------------------------------------------------------

def test_check_envelope_accepts_real_case_envelope():
    dims = cd.check_envelope(OUTER)
    assert dims["L"] == 76.0 and dims["W"] == 160.0
    assert dims["T"] == pytest.approx(11.0)
    assert dims["R"] == 9.0 and dims["e"] == 1.2


def test_check_envelope_edge_larger_than_corner_is_unavailable():
    with pytest.raises(cd.DirectUnavailable):
        cd.check_envelope(dict(OUTER, corner_r=1.0, edge_r=2.0))


def test_check_envelope_corner_clamped_is_unavailable():
    with pytest.raises(cd.DirectUnavailable):
        cd.check_envelope(dict(OUTER, corner_r=60.0))        # make_dims reduziria para 37,99999: o envelope real não bate


def test_check_envelope_angle_not_90_is_unavailable():
    with pytest.raises(cd.DirectUnavailable):
        cd.check_envelope(OUTER, edge_angle_deg=45.0)


def test_check_envelope_mesh_envelope_is_unavailable():
    class FakeMeshEnvelope:
        def region_specs(self, wanted):
            return []

    with pytest.raises(cd.DirectUnavailable):
        cd.check_envelope(FakeMeshEnvelope())


def test_split_regions_outer_inner_lip_and_empty():
    outer, inner = cd.split_regions({"regions": ["lip_outer", "walls_outer", "walls_inner", "floor_inner"]})
    assert outer == ["walls_outer", "lip_outer"] and inner == ["floor_inner", "walls_inner"]
    assert cd.wanted_outer_regions({"regions": ["lip_outer", "walls_outer"]}) == ["walls_outer", "lip_outer"]
    for name in cd.LIP_PROFILE_REGIONS:                        # perfil do lábio (Fase 3b): aceito, sai à parte
        assert cd.split_regions({"regions": ["walls_outer", name]}) == (["walls_outer"], [])
        assert cd.lip_regions({"regions": ["walls_outer", name]}) == [name]
        assert cd.split_regions({"regions": [name]}) == ([], [])
    with pytest.raises(cd.DirectUnavailable):
        cd.split_regions({"regions": []})
    with pytest.raises(cd.DirectUnavailable):
        cd.wanted_outer_regions({"regions": ["walls_inner"]})   # só bolso: nenhuma região EXTERNA


# ---------------------------------------------------------------------------
# Classificação por vértice == classificação por triângulo do motor antigo
# ---------------------------------------------------------------------------

def _envelope_points(outer, count=40_000, seed=3):
    """Pontos sobre a superfície do envelope (com normal analítica) no sistema da capinha."""
    dims = cd.check_envelope(outer)
    rng = np.random.default_rng(seed)
    q = np.empty((count, 3))
    q[:, 0] = rng.uniform(-dims["a"], dims["a"], count)
    q[:, 1] = rng.uniform(-dims["b"], dims["b"], count)
    q[:, 2] = rng.uniform(0.0, dims["T"], count)
    face = rng.integers(0, 3, count)                                  # projeta cada ponto numa das 3 faces da caixa
    side = rng.choice([-1.0, 1.0], count)
    q[face == 0, 0] = side[face == 0] * dims["a"]
    q[face == 1, 1] = side[face == 1] * dims["b"]
    q[face == 2, 2] = np.where(side[face == 2] > 0, dims["T"], 0.0)
    p, n = bp.surface_point(q, dims)
    p = p + np.array([0.0, 0.0, outer["z_min"]])
    return p, n


def test_classify_points_matches_old_rules():
    outer = _small_outer()
    p, n = _envelope_points(outer)
    wanted = set(cd.OUTER_REGIONS)
    specs = ap._region_specs(outer, None, wanted, 0.8)
    label = cd.classify_points(p, n, specs)
    assert (label > 0).mean() > 0.999                                 # todo ponto do envelope pertence a alguma região externa
    names = {specs[k - 1]["name"] for k in np.unique(label)}
    assert {"walls_outer", "corners_outer", "lip_outer", "back_outer"} <= names
    # tampa/lábio planos têm normal vertical; paredes retas, horizontal
    by_name = {s["name"]: k for k, s in enumerate(specs, start=1)}
    assert np.all(n[label == by_name["lip_outer"], 2] > 0.5)
    assert np.all(n[label == by_name["back_outer"], 2] < -0.5)
    assert np.all(np.abs(n[label == by_name["walls_outer"], 2]) <= 0.5)


def test_classify_points_only_chosen_regions():
    outer = _small_outer()
    p, n = _envelope_points(outer)
    specs = ap._region_specs(outer, None, {"walls_outer"}, 0.8)
    label = cd.classify_points(p, n, specs)
    assert set(np.unique(label)) <= {0, 1}
    assert (label == 1).any() and (label == 0).any()


# ---------------------------------------------------------------------------
# Envelope texturizado completo
# ---------------------------------------------------------------------------

def test_textured_envelope_closed_volume_box_and_relief_only_in_chosen_regions():
    outer = _small_outer()
    depth = _noise(n=64, amp=0.3)
    settings = dict(SETTINGS, regions=["walls_outer", "corners_outer"])
    out = cd.build_textured_envelope(depth, outer, settings, max_inward_mm=10.0, lip_thickness_mm=0.8, workers=1)
    v, t = out["verts"], out["tris"]
    assert edge_report(t) == (0, 0)
    assert signed_volume(v, t) > 0
    dims = cd.check_envelope(outer)
    # topo e fundo (planos, regiões NÃO escolhidas) ficam lisos: z exato em z_min e z_max
    assert v[:, 2].min() == pytest.approx(outer["z_min"], abs=1e-9)
    assert v[:, 2].max() == pytest.approx(outer["z_max"], abs=1e-9)
    # as paredes têm relevo: x passa do envelope liso (a) e entra nele
    assert v[:, 0].max() > dims["a"] + 0.05 and v[:, 0].min() < -dims["a"] - 0.05
    assert np.abs(v[:, 0]).max() <= dims["a"] + 0.4                     # nunca muito além da amplitude (0,3) do relevo
    # pontos do topo plano (longe das bordas): sem deslocamento
    flat_top = (np.abs(v[:, 2] - outer["z_max"]) < 1e-9) & (np.abs(v[:, 0]) < dims["a"] - 6.0) & (np.abs(v[:, 1]) < dims["b"] - 6.0)
    assert flat_top.any()


def test_textured_envelope_depression_limit():
    outer = _small_outer()
    depth = -np.abs(_noise(n=64, amp=0.4)) - 0.2                        # só depressões (até -0,6 mm)
    settings = dict(SETTINGS, regions=["walls_outer"])
    out = cd.build_textured_envelope(depth, outer, settings, max_inward_mm=0.25, workers=1)
    dims = cd.check_envelope(outer)
    # nenhuma parede entra mais que 0,25 mm no envelope liso (vértices da PARTE RETA da parede: longe dos arredondamentos)
    v = out["verts"]
    z_mid = (outer["z_min"] + outer["z_max"]) / 2.0
    straight = ((np.abs(v[:, 1]) < dims["b"] - dims["R"] - 0.5) & (np.abs(v[:, 2] - z_mid) < dims["T"] / 2 - dims["e"] - 0.2)
                & (np.abs(v[:, 0]) > dims["a"] - 1.0))
    assert straight.any()
    depth_in = dims["a"] - np.abs(v[straight, 0])
    assert depth_in.min() >= -1e-6 and depth_in.max() <= 0.25 + 1e-6


def test_textured_envelope_neutral_image_is_unavailable():
    with pytest.raises(cd.DirectUnavailable):
        cd.build_textured_envelope(np.zeros((32, 32)), _small_outer(), SETTINGS, workers=1)


def test_textured_envelope_matches_old_height_function_in_walls():
    """A altura de uma parede reta é displacement_pixels do spec da região (a MESMA função do motor antigo)."""
    from texture_engine import antialias as aa
    from texture_engine.geodesic import displacement_pixels

    outer = _small_outer()
    specs = ap._region_specs(outer, None, {"walls_outer"}, 0.8)
    depth = _noise(n=64, amp=0.3)
    dims = cd.check_envelope(outer)
    factory = cd.make_height_factory(specs, outer["z_min"])
    height = factory(depth, 20.0, 0.05)
    # pontos da parede x = +a, longe das quinas e das bordas
    y = np.linspace(-3.0, 3.0, 50)
    z = np.linspace(dims["e"] + 0.3, dims["T"] - dims["e"] - 0.3, 50)       # só a parte reta (fora dos arredondamentos)
    p_local = np.stack([np.full(50, dims["a"]), y, z], axis=1)
    n = np.tile([1.0, 0.0, 0.0], (50, 1))
    got = height(p_local, n)
    world = p_local + np.array([0.0, 0.0, outer["z_min"]])
    want = displacement_pixels(world, n, specs[0], depth, 20.0, True, True, True, np.full(50, 0.05), aa.MipDepth(depth))
    np.testing.assert_allclose(got, want)


# ---------------------------------------------------------------------------
# Opção global (opt-in) e composição por Boolean
# ---------------------------------------------------------------------------

def test_direct_case_has_no_opt_in_option_and_errors_are_texture_engine_errors():
    """0_29_8: o motor direto é o único; não existe mais a opção global e todo motivo de recusa é um TextureEngineError."""
    assert not hasattr(engine_options, "direct_case_enabled")
    assert "direct_case_engine" not in engine_options.KEYS
    assert issubclass(cd.DirectUnavailable, cd.TextureEngineError)
    with pytest.raises(cd.TextureEngineError) as info:
        cd.check_envelope(dict(OUTER, corner_r=1.0, edge_r=2.0))
    assert "raio da borda" in str(info.value)


def test_boolean_composition_volume_and_closed_mesh():
    """casca texturizada = envelope_texturizado - (envelope_liso - casca), no manifold3d (pula se não instalado)."""
    pytest.importorskip("manifold3d")
    from engine.booleans import get_backend
    from engine.primitives import rounded_box

    be = get_backend()
    outer = _small_outer()
    z_mid = (outer["z_min"] + outer["z_max"]) / 2.0
    smooth = be.solid(*rounded_box(36.0, 24.0, 5.0, 5.0, 12, center=(0, 0, z_mid), profile="edge_rounded",
                                   edge_radius=1.0, edge_angle_deg=90.0), "envelope liso")
    z_bottom, z_top = outer["z_min"] + 1.5, outer["z_max"] + 1.0
    pocket = be.solid(*rounded_box(30.0, 18.0, z_top - z_bottom, 3.0, 12, center=(0, 0, (z_bottom + z_top) / 2.0)), "bolso")
    shell = be.difference(smooth, pocket)
    cavity = be.difference(smooth, shell)
    out = cd.build_textured_envelope(_noise(n=64, amp=0.2), outer, dict(SETTINGS, regions=["walls_outer", "corners_outer"]),
                                     max_inward_mm=10.0, workers=1)
    textured = be.solid(out["verts"], out["tris"], "envelope texturizado")
    new = be.difference(textured, cavity)
    assert not new.is_empty()
    verts, tris = be.export(new)
    assert edge_report(tris) == (0, 0)
    assert signed_volume(verts, tris) > 0
    # o relevo (amplitude 0,2 mm) só mexe nas paredes: o volume muda no máximo perímetro x altura x amplitude
    bound = 0.2 * 2.0 * (36.0 + 24.0) * 5.0
    assert abs(be.volume(new) - be.volume(shell)) <= bound
    assert be.volume(new) > 0.5 * be.volume(shell)


# ---------------------------------------------------------------------------
# Fase 2 (0_29_7): rampas de borda, emenda tampa x arredondamento e rim da abertura do lábio
# ---------------------------------------------------------------------------

def _frame():
    o = _small_outer()
    return {"width": o["width"], "height": o["height"], "z_min": o["z_min"], "z_max": o["z_max"],
            "corner_r": o["corner_r"], "edge_r": o["edge_r"]}


def _wall_points(zs, y=0.0):
    f = _frame()
    return np.array([[f["width"] / 2.0, y, z] for z in zs], dtype=np.float64)


def test_profile_bounds_values():
    f = _frame()
    bd = cd.profile_bounds(f)
    hz, e = 2.5, 1.0
    assert bd["B2"] == pytest.approx(-(hz - e)) and bd["B3"] == pytest.approx(hz - e)
    assert bd["B1"] == pytest.approx(bd["B2"] - e * np.pi / 2)
    assert bd["B4"] == pytest.approx(bd["B3"] + e * np.pi / 2)


def test_region_fade_walls_only_ramps_to_zero_at_arc_start_and_reaches_one():
    f = _frame()
    z_lo = f["z_min"] + f["edge_r"]                       # onde a parede reta encontra o arredondamento de baixo
    pts = _wall_points([z_lo, z_lo + 0.5, z_lo + 1.0], y=0.0)
    fade = cd.region_fade("walls_outer", pts, f, {"walls_outer"}, 1.0, True)
    assert fade[0] == pytest.approx(0.0, abs=1e-9)
    assert 0.0 < fade[1] < 1.0
    assert fade[1] < fade[2] or fade[2] == pytest.approx(1.0)


def test_region_fade_no_ramp_between_chosen_continuous_regions():
    f = _frame()
    chosen = {"edge_back_outer", "walls_outer", "corners_outer", "edge_lip_outer", "lip_outer"}
    pts = _wall_points([f["z_min"] + f["edge_r"], 0.5 * (f["z_min"] + f["z_max"]), f["z_max"] - f["edge_r"]])
    np.testing.assert_allclose(cd.region_fade("walls_outer", pts, f, chosen, 1.0, True), 1.0)


def test_region_fade_seam_pair_depends_on_seam_blend():
    f = _frame()
    # ponto do arredondamento de baixo logo acima da fronteira com a tampa plana (v perto de B1)
    e = f["edge_r"]
    x = f["width"] / 2.0 - e - 3.0
    p = np.array([[x, 0.0, f["z_min"]]])                  # tampa plana, longe do arredondamento
    chosen = {"back_outer", "edge_back_outer", "walls_outer", "corners_outer"}
    on = cd.region_fade("back_outer", p, f, chosen, 1.0, True)
    off = cd.region_fade("back_outer", p, f, chosen, 1.0, False)
    assert on[0] == pytest.approx(1.0) and off[0] == pytest.approx(1.0)      # longe (3 mm) da fronteira: 1 nos dois casos
    near = np.array([[f["width"] / 2.0 - e - 0.1, 0.0, f["z_min"]]])
    assert cd.region_fade("back_outer", near, f, chosen, 1.0, True)[0] == pytest.approx(1.0)      # emenda: sem rampa
    assert cd.region_fade("back_outer", near, f, chosen, 1.0, False)[0] < 1.0                      # sem emenda: rampa


def test_region_fade_wall_next_to_unchosen_corner():
    f = _frame()
    start = f["height"] / 2.0 - f["corner_r"]             # o canto começa em y = b - R na parede x = +a
    pts = np.array([[f["width"] / 2.0, start, 0.5], [f["width"] / 2.0, start - 0.5, 0.5], [f["width"] / 2.0, 0.0, 0.5]])
    fade = cd.region_fade("walls_outer", pts, f, {"walls_outer", "edge_back_outer", "edge_lip_outer"}, 1.0, True)
    assert fade[0] == pytest.approx(0.0, abs=1e-9)
    assert 0.0 < fade[1] < 1.0
    assert fade[2] == pytest.approx(1.0)


def test_region_fade_rim_opening():
    f = _frame()
    inner = {"width": 30.0, "height": 18.0, "corner_r": 3.0}
    op = cd.opening_outline(inner, 1.0)                    # abertura: 28 x 16, canto 2
    assert op["a"] == pytest.approx(14.0) and op["b"] == pytest.approx(8.0) and op["r"] == pytest.approx(2.0)
    chosen = {"lip_outer"}
    z = f["z_max"]
    pts = np.array([[0.0, 0.0, z],                          # sobre a abertura: será cortado, relevo 0
                    [14.0, 0.0, z],                         # exatamente no contorno da abertura
                    [14.3, 0.0, z],                         # 0,3 mm para fora, dentro da margem de 0,6
                    [16.5, 0.0, z]])                        # 2,5 mm para fora
    fade = cd.region_fade("lip_outer", pts, f, chosen, 0.0, True, rim_mm=0.6, opening=op)
    assert fade[0] == pytest.approx(0.0) and fade[1] == pytest.approx(0.0, abs=1e-9)
    assert 0.0 < fade[2] < 1.0
    assert fade[3] == pytest.approx(1.0)
    assert cd.opening_outline(inner, 20.0) is None         # lábio maior que o bolso: sem abertura


def test_height_factory_applies_fades_and_seam():
    outer = _small_outer()
    depth = _noise(n=64, amp=0.3)
    specs = ap._region_specs(outer, None, {"walls_outer"}, 0.8)
    plain = cd.make_height_factory(specs, outer["z_min"])(depth, 20.0, 0.05)
    ramp = cd.make_height_factory(specs, outer["z_min"], blend_mm=1.0, seam_blend=True)(depth, 20.0, 0.05)
    dims = cd.check_envelope(outer)
    z = np.array([dims["e"] + 1e-6, dims["e"] + 0.5, dims["e"] + 1.5])      # local: arredondamento de baixo em z = e
    p = np.stack([np.full(3, dims["a"]), np.zeros(3), z], axis=1)
    n = np.tile([1.0, 0.0, 0.0], (3, 1))
    h_plain, h_ramp = plain(p, n), ramp(p, n)
    assert abs(h_ramp[0]) < 1e-3 * max(1.0, abs(h_plain[0]))                # colado na fronteira: ~0
    assert abs(h_ramp[2]) == pytest.approx(abs(h_plain[2]))                 # a 1,5 mm: relevo inteiro


def test_height_factory_seam_matches_plane_on_flat_back_and_ribbon_on_wall_side():
    outer = _small_outer()
    depth = _noise(n=64, amp=0.3)
    specs = ap._region_specs(outer, None, {"back_outer", "edge_back_outer"}, 0.8)
    dims = cd.check_envelope(outer)
    seam_on = cd.make_height_factory(specs, outer["z_min"], seam_blend=True)(depth, 20.0, 0.05)
    seam_off = cd.make_height_factory(specs, outer["z_min"], seam_blend=False)(depth, 20.0, 0.05)
    flat = np.array([[3.0, 2.0, 0.0]])
    down = np.array([[0.0, 0.0, -1.0]])
    assert seam_on(flat, down)[0] == pytest.approx(seam_off(flat, down)[0])  # tampa plana: peso 0, só o plano
    # no arredondamento, perto da fronteira com a tampa, a emenda mistura (difere de usar só a fita)
    e = dims["e"]
    th = np.radians(12.0)                                                    # normal a 12 graus da vertical: faixa da emenda
    a_edge = dims["a"] - e
    p = np.array([[a_edge + e * np.sin(th), 0.0, e - e * np.cos(th)]])
    n = np.array([[np.sin(th), 0.0, -np.cos(th)]])
    assert seam_on(p, n)[0] == pytest.approx(seam_off(p, n)[0], abs=1e-9)    # plano e fita são contínuos aqui: a mistura não altera


def test_textured_envelope_phase2_runs_with_ramps_and_rim():
    outer = _small_outer()
    settings = dict(SETTINGS, regions=["edge_back_outer", "walls_outer", "corners_outer", "edge_lip_outer", "lip_outer"],
                    edge_blend_mm=1.0, holes_margin_mm=0.6, seam_blend=True)
    inner = {"width": 30.0, "height": 18.0, "corner_r": 3.0}
    out = cd.build_textured_envelope(_noise(n=64, amp=0.3), outer, settings, max_inward_mm=10.0, lip_thickness_mm=1.0, inner=inner,
                                     workers=1)
    assert edge_report(out["tris"]) == (0, 0)
    assert signed_volume(out["verts"], out["tris"]) > 0
    v = out["verts"]
    # sobre a abertura do lábio (|x| < 14, |y| < 8 no topo) o relevo é 0: o topo fica exatamente em z_max
    on_opening = (np.abs(v[:, 0]) < 13.0) & (np.abs(v[:, 1]) < 7.0) & (v[:, 2] > outer["z_max"] - 0.5)
    assert on_opening.any()
    np.testing.assert_allclose(v[on_opening, 2], outer["z_max"], atol=1e-9)
    assert out["regions"].get("rampa", 0) > 0


# ---------------------------------------------------------------------------
# Fase 3a (0_29_9): regiões internas do bolso (fundo, arredondamento do fundo, paredes), só afundam
# ---------------------------------------------------------------------------

INNER = {"width": 30.0, "height": 18.0, "z_min": -1.5, "z_max": 53.0, "corner_r": 3.0, "edge_r": 0.8, "lip_z_start": 2.0}
POCKET_SETTINGS = dict(SETTINGS, regions=["floor_inner", "edge_floor_inner", "walls_inner"], edge_blend_mm=0.5, seam_blend=True)


def test_box_mesh_is_closed_with_positive_volume():
    v, t = cd.box_mesh(-1.0, 2.0, -3.0, 4.0, 0.0, 5.0)
    assert edge_report(t) == (0, 0)
    assert signed_volume(v, t) == pytest.approx(3.0 * 7.0 * 5.0)


def test_check_pocket_accepts_and_refuses():
    dims = cd.check_pocket(INNER)
    assert dims["L"] == 30.0 and dims["W"] == 18.0 and dims["T"] == pytest.approx(3.5)
    assert dims["z_top_relief"] == pytest.approx(2.0 - 0.8 - cd.POCKET_TOP_MARGIN_MM)
    for bad in (dict(INNER, corner_r=0.0), dict(INNER, edge_r=4.0), dict(INNER, lip_z_start=-1.0)):
        with pytest.raises(cd.TextureEngineError):
            cd.check_pocket(bad)
    with pytest.raises(cd.TextureEngineError):
        cd.check_pocket(INNER, edge_angle_deg=45.0)
    with pytest.raises(cd.TextureEngineError):
        cd.check_pocket(None)


def _pocket_specs():
    specs = ap._region_specs(_small_outer(), INNER, {"floor_inner", "edge_floor_inner", "walls_inner"}, 0.8)
    dims = cd.check_pocket(INNER)
    for spec in specs:
        spec["z_top"] = dims["z_top_relief"]
    return specs, dims


def test_classify_pocket_points_by_region_and_z_limit():
    specs, dims = _pocket_specs()
    names = {s["name"]: k for k, s in enumerate(specs, start=1)}
    # pontos da caixa do bolso (sistema local; z de 0 a T) -> mundo: soma z_min do bolso
    floor = np.array([[2.0, 1.0, 0.0]])
    wall = np.array([[dims["a"], 0.0, 1.5]])               # parede x = +a, dentro da parte reta
    wall_high = np.array([[dims["a"], 0.0, dims["T"] - 0.1]])   # perto do arredondamento do topo da caixa: acima de z_top
    n_floor, n_wall = np.array([[0.0, 0.0, -1.0]]), np.array([[1.0, 0.0, 0.0]])   # normais da CAIXA (para fora dela)
    off = np.array([0.0, 0.0, INNER["z_min"]])
    assert cd.classify_points(floor + off, n_floor, specs)[0] == names["floor_inner"]
    assert cd.classify_points(wall + off, n_wall, specs)[0] == names["walls_inner"]
    assert cd.classify_points(wall_high + off, n_wall, specs)[0] == 0


def test_pocket_height_only_depresses_and_bias_shrinks_where_flat():
    specs, dims = _pocket_specs()
    depth = _noise(n=64, amp=0.3)
    factory = cd.make_height_factory(specs, INNER["z_min"], max_inward_mm=10.0, pocket_bias_mm=cd.POCKET_BIAS_MM,
                                     z_end=dims["z_top_relief"])
    height = factory(depth, 20.0, 0.05)
    rng = np.random.default_rng(5)
    n = 400
    p = np.stack([rng.uniform(-10, 10, n), rng.uniform(-5, 5, n), np.zeros(n)], axis=1)      # fundo plano do bolso
    h = height(p, np.tile([0.0, 0.0, -1.0], (n, 1)))
    assert h.min() >= -cd.POCKET_BIAS_MM - 1e-12             # nunca cresce para dentro do material mais que a folga (encolhe)
    assert h.max() <= 0.3 + 0.1                              # profundidade <= amplitude (com folga do bicúbico)
    assert (h > 0.1).any() and (h < 0.0).any()               # há depressões fundas e áreas sem relevo (encolhidas)
    top = np.array([[dims["a"], 0.0, dims["T"] - 0.05]])     # acima do fim do relevo: só a folga
    assert height(top, np.array([[1.0, 0.0, 0.0]]))[0] == pytest.approx(-cd.POCKET_BIAS_MM)


def test_build_textured_pocket_meshes_and_extents():
    outer = _small_outer()
    out = cd.build_textured_pocket(_noise(n=64, amp=0.3), outer, INNER, POCKET_SETTINGS, max_inward_mm=10.0, workers=1)
    for key in ("tex", "base"):
        v, t = out[key]["verts"], out[key]["tris"]
        assert edge_report(t) == (0, 0)
        assert signed_volume(v, t) > 0
    base = out["base"]["verts"]
    assert base[:, 2].min() == pytest.approx(INNER["z_min"] + cd.POCKET_BIAS_MM, abs=1e-9)       # base: bolso encolhido
    assert base[:, 0].max() == pytest.approx(INNER["width"] / 2.0 - cd.POCKET_BIAS_MM, abs=1e-9)
    tex = out["tex"]["verts"]
    assert tex[:, 2].min() < INNER["z_min"] - 0.05                                               # depressões no fundo
    assert tex[:, 2].min() >= INNER["z_min"] - 0.4
    assert out["z_crop"] == pytest.approx(cd.check_pocket(INNER)["z_top_relief"])
    assert out["regions"].get("floor_inner", 0) > 0 and out["regions"].get("walls_inner", 0) > 0


def test_build_textured_pocket_errors_are_clear():
    outer = _small_outer()
    with pytest.raises(cd.DirectUnavailable):
        cd.build_textured_pocket(np.zeros((32, 32)), outer, INNER, POCKET_SETTINGS, workers=1)            # imagem neutra
    with pytest.raises(cd.DirectUnavailable):
        cd.build_textured_pocket(_noise(), outer, INNER, dict(POCKET_SETTINGS, regions=["walls_outer"]), workers=1)


def test_pocket_layer_boolean_removes_only_depressions():
    """casca - ((bolso texturizado - bolso base) recortado abaixo do lábio): fecha, perde volume e só até o limite do relevo."""
    pytest.importorskip("manifold3d")
    from engine.booleans import get_backend
    from engine.primitives import rounded_box

    be = get_backend()
    outer = _small_outer()
    z_mid = (outer["z_min"] + outer["z_max"]) / 2.0
    box = be.solid(*rounded_box(36.0, 24.0, 5.0, 5.0, 12, center=(0, 0, z_mid), profile="edge_rounded",
                                edge_radius=1.0, edge_angle_deg=90.0), "caixa externa")
    z_bottom, z_top = INNER["z_min"], outer["z_max"] + 2.0
    pocket = be.solid(*rounded_box(INNER["width"], INNER["height"], z_top - z_bottom, INNER["corner_r"], 12,
                                   center=(0, 0, (z_bottom + z_top) / 2.0), profile="edge_rounded",
                                   edge_radius=INNER["edge_r"], edge_angle_deg=90.0), "cavidade")
    shell = be.difference(box, pocket)
    out = cd.build_textured_pocket(_noise(n=64, amp=0.3), outer, INNER, POCKET_SETTINGS, max_inward_mm=1.0, workers=1)
    tex = be.solid(out["tex"]["verts"], out["tex"]["tris"], "bolso texturizado")
    base = be.solid(out["base"]["verts"], out["base"]["tris"], "bolso base")
    layer = be.difference(tex, base)
    assert not layer.is_empty()
    slab = be.solid(*cd.box_mesh(-20.0, 20.0, -14.0, 14.0, z_bottom - 3.0, out["z_crop"]), "faixa")
    layer = be.intersect(layer, slab)
    new = be.difference(shell, layer)
    verts, tris = be.export(new)
    assert edge_report(tris) == (0, 0)
    assert signed_volume(verts, tris) > 0
    lost = be.volume(shell) - be.volume(new)
    area = INNER["width"] * INNER["height"] + 2.0 * (INNER["width"] + INNER["height"]) * 3.5
    assert 0.0 < lost <= area * 0.3                           # só depressões: no máximo a área do bolso x a amplitude do relevo
