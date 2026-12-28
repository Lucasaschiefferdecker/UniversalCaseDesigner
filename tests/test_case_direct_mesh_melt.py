"""Fase 3 da suavização na malha: envelope externo e bolso da capinha. Sem Qt."""

import numpy as np
import pytest

from engine.mesh_utils import edge_report, signed_volume
from texture_engine import apply as ap
from texture_engine import box_param as bp
from texture_engine import case_direct as cd

OUTER = {"width": 36.0, "height": 24.0, "z_min": -2.0, "z_max": 3.0, "corner_r": 5.0, "edge_r": 1.0}
INNER = {"width": 30.0, "height": 18.0, "z_min": -1.5, "z_max": 53.0, "corner_r": 3.0, "edge_r": 0.8, "lip_z_start": 2.0}
SETTINGS = {"tile_mm": 20.0, "quality": "dens_1", "smoothing": "medium", "surface_mapping": True, "seamless_wrap": True,
            "geodesic_displacement": True, "edge_blend_mm": 0.5, "seam_blend": True,
            "regions": ["walls_outer", "corners_outer"]}
POCKET_SETTINGS = dict(SETTINGS, regions=["floor_inner", "edge_floor_inner", "walls_inner"])


def _checker(n=64, cell=8, amp=0.3):
    y, x = np.mgrid[0:n, 0:n]
    return np.where((x // cell + y // cell) % 2 == 0, -amp, amp).astype(np.float64)


def _core_distance(verts, frame, height):
    """Distância ao núcleo da caixa: vale edge_r na superfície lisa, mais (fora) ou menos (dentro) a altura."""
    dims = bp.make_dims(frame["width"], frame["height"], height, frame["corner_r"], frame["edge_r"])
    return bp.sdf_core(verts - np.array([0.0, 0.0, frame["z_min"]]), dims), dims["e"]


@pytest.fixture(scope="module")
def outer_mesh():
    return cd.build_textured_envelope(_checker(), OUTER, SETTINGS, max_inward_mm=0.1, workers=1)


def test_outer_is_closed_and_melted(outer_mesh):
    assert edge_report(outer_mesh["tris"]) == (0, 0)
    assert signed_volume(outer_mesh["verts"], outer_mesh["tris"]) > 0 and outer_mesh["note"] == ""
    assert outer_mesh["info"]["suavizacao_malha"]["diffuse_passes"] > 0
    assert any("na malha" in entry for entry in outer_mesh["info"]["log"])
    assert not any("na imagem" in entry for entry in outer_mesh["info"]["log"])


def test_outer_respects_min_thickness(outer_mesh):
    dist, edge = _core_distance(outer_mesh["verts"], OUTER, 5.0)
    assert dist.min() >= edge - 0.1 - 1e-9


def test_unchosen_back_stays_flat(outer_mesh):
    v = outer_mesh["verts"]
    back = (np.abs(v[:, 0]) < 12.0) & (np.abs(v[:, 1]) < 6.0) & (v[:, 2] < 0.0)
    assert back.any()
    np.testing.assert_allclose(v[back, 2], OUTER["z_min"], atol=1e-9)


def test_active_only_in_chosen_regions():
    specs = ap._region_specs(OUTER, None, {"walls_outer"}, 0.8)
    factory = cd.make_height_factory(specs, OUTER["z_min"], blend_mm=0.5)
    height = factory(_checker(), 20.0, 0.1)
    points = np.array([[18.0, 0.0, 2.5], [0.0, 0.0, 0.0]])          # meio da parede; meio da tampa (não escolhida)
    normals = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, -1.0]])
    assert list(height.active(points, normals)) == [True, False]


def test_pocket_depth_conversion_is_inverse():
    factory = cd.make_height_factory([], INNER["z_min"], max_inward_mm=1.0, pocket_bias_mm=cd.POCKET_BIAS_MM)
    height = factory(_checker(), 20.0, 0.1)
    depth = np.concatenate([np.linspace(0.0, 0.2, 500), [0.5, 1.0]])
    np.testing.assert_allclose(height.to_relief(height.from_relief(depth)), depth, atol=1e-7)
    np.testing.assert_array_equal(height.clamp(np.array([-0.1, 0.5, 3.0])), [0.0, 0.5, 1.0])


def test_pocket_only_depresses_and_base_is_not_smoothed():
    out = cd.build_textured_pocket(_checker(), OUTER, INNER, POCKET_SETTINGS, max_inward_mm=0.2, workers=1)
    assert out["base"]["info"]["suavizacao_malha"] is None
    assert out["tex"]["info"]["suavizacao_malha"]["diffuse_passes"] > 0
    for key in ("tex", "base"):
        assert edge_report(out[key]["tris"]) == (0, 0)
        assert signed_volume(out[key]["verts"], out[key]["tris"]) > 0
    height = INNER["lip_z_start"] - INNER["z_min"]
    dist, edge = _core_distance(out["tex"]["verts"], INNER, height)
    assert dist.min() >= edge - cd.POCKET_BIAS_MM - 1e-9           # nunca encolhe além da folga (relevo nunca positivo)
    assert dist.max() <= edge + 0.2 + 1e-9                          # nunca passa do limite de profundidade
    base_dist, _ = _core_distance(out["base"]["verts"], INNER, height)
    np.testing.assert_allclose(base_dist, edge - cd.POCKET_BIAS_MM, atol=1e-9)
