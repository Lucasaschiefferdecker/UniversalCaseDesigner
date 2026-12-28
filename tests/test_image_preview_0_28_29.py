"""0_28_29: a prévia da textura é a IMAGEM colada no modelo liso, posicionada pelo mesmo mapeamento do cálculo final."""
import numpy as np
from PIL import Image

from texture_engine import apply as ap
from texture_engine import image_preview as ip
from texture_engine.depth import sanitize_settings
from texture_engine.geodesic import region_pixels
from test_texture_phase5 import OUTER, shell

REGIONS = ["back_outer", "walls_outer", "lip_outer"]
Z0_IN, Z1_IN = -0.0, 60.0    # bolso de teste: fundo em z=0 (a cavidade do casco de teste), aberto para cima


def _soup():
    v, t = shell()
    return v[t].reshape(-1, 3)


def _settings(**kw):
    return sanitize_settings({"regions": REGIONS, "tile_mm": 20.0, **kw})


def test_uv_matches_final_mapping_and_flags_regions():
    corners = _soup()
    s = _settings()
    uv, info = ip.preview_uv(corners, OUTER, None, 0.8, s, (64, 64))
    assert uv.shape == (len(corners), 3)
    assert info["textured_triangles"] > 0
    assert info["regions"]["walls_outer"] > 0
    flagged = uv[:, 2] > 0.5
    # a malha da cavidade (interna) não é texturizada: só cantos do envelope externo recebem imagem
    assert flagged.any() and not flagged.all()
    assert np.abs(ap.outer_sdf(corners[flagged], **OUTER)).max() < 0.05
    # parede: (s, t) tem de ser exatamente a coluna/linha que o cálculo final amostra (mesmo mapeamento)
    specs = ap._region_specs(OUTER, None, {"walls_outer"}, 0.8)
    wall = specs[0]
    tri_wall = ap.classify_triangles(corners, np.arange(len(corners)).reshape(-1, 3), specs) == 1
    ids = np.nonzero(np.repeat(tri_wall, 3))[0]
    pts = corners[ids]
    nrm = wall["sign"] * ap.sdf_normals(pts, wall["sdf"])
    col, row, _ = region_pixels(pts, nrm, wall, (64, 64), 20.0, True, True, True)
    s_ref, t_ref = (col + 0.5) / 64, (row + 0.5) / 64
    ds = uv[ids, 0] - s_ref
    assert np.allclose(uv[ids, 1], t_ref, atol=1e-4)
    # s só difere por voltas inteiras da imagem (desembrulho da emenda) e, com ladrilho ajustado, o período é inteiro
    assert np.abs(ds - np.round(ds)).max() < 1e-3


def test_triangles_never_span_the_seam():
    corners = _soup()
    uv, _ = ip.preview_uv(corners, OUTER, None, 0.8, _settings(), (64, 64))
    tri = uv.reshape(-1, 3, 3)
    pts = corners.reshape(-1, 3, 3)
    edge = np.max([np.linalg.norm(pts[:, i] - pts[:, (i + 1) % 3], axis=1) for i in range(3)], axis=0)
    on = (tri[:, :, 2].min(axis=1) > 0.5) & (edge < 3.0)       # triângulos pequenos: a imagem não pode "dar a volta" neles
    assert on.any()
    span = tri[on][:, :, 0].max(axis=1) - tri[on][:, :, 0].min(axis=1)
    assert span.max() < 0.5 * 3.0 / 20.0 * 2 + 1e-3 + 0.5     # ~ aresta/ladrilho (folga p/ arredondamento), nunca voltas inteiras


def test_untextured_regions_stay_off():
    uv, info = ip.preview_uv(_soup(), OUTER, None, 0.8, _settings(regions=[]), (64, 64))
    assert info["textured_triangles"] == 0 and not uv.any()


def test_preview_image_is_power_of_two_and_inverts():
    img = Image.fromarray((np.arange(300 * 200) % 256).astype(np.uint8).reshape(200, 300), "L")
    a = ip.preview_image(img)
    assert a.dtype == np.uint8 and all(n & (n - 1) == 0 for n in a.shape)
    b = ip.preview_image(img, invert=True)
    assert np.array_equal(b, 255 - a)
    big = Image.new("L", (6000, 3000), 100)
    assert max(ip.preview_image(big).shape) <= ip.MAX_SIDE


def test_texture_geometry_without_builder():
    from engine.case_builder import texture_geometry
    cp = {"wall_thickness_mm": 1.5, "back_thickness_mm": 1.0, "clearance_mm": 0.2, "front_lip_height_mm": 1.0,
          "front_lip_thickness_mm": 0.8, "case_corner_radius_mm": None, "outer_bevel_mm": 0.5}
    dev = {"width_mm": 70.0, "height_mm": 150.0, "thickness_mm": 8.0, "corner_radius_mm": 8.0}
    outer, inner, lip = texture_geometry(cp, dev)
    assert outer["width"] == 70 + 0.4 + 3.0 and inner["width"] == 70.4 and lip == 0.8


# ---- 0_28_29: regiões separadas para os arredondamentos das bordas -------------------------------------------------

def test_edge_regions_are_separate_and_cover_the_rounding():
    from texture_engine.apply import REGION_ORDER, classify_triangles
    v, t = shell()
    specs = ap._region_specs(OUTER, None, set(REGION_ORDER), 0.8)
    label = classify_triangles(v, t, specs, ap.DEFAULT_TOL_MM)
    names = {s["name"]: k for k, s in enumerate(specs, start=1)}
    count = {n: int((label == k).sum()) for n, k in names.items()}
    assert count["edge_back_outer"] > 0 and count["edge_lip_outer"] > 0 and count["walls_outer"] > 0
    arc, top = ap.edge_arc_zone(v[t].mean(axis=1), OUTER)
    on_outer = label > 0
    # nenhum triângulo de região "plana/reta" está dentro do arredondamento, e todo triângulo dentro dele tem região própria
    for flat in ("back_outer", "walls_outer", "lip_outer"):
        assert not (arc & (label == names[flat])).any()
    outer_arc = arc & (np.abs(ap.outer_sdf(v[t].mean(axis=1), **OUTER)) < 0.2)
    assert (label[outer_arc] == names["edge_back_outer"]).sum() + (label[outer_arc] == names["edge_lip_outer"]).sum() \
        == int(outer_arc.sum())
    assert (on_outer & ~arc).any()
