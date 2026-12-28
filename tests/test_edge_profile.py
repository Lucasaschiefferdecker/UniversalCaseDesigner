"""
Testes da suavização de borda em Z (ângulo + raio) do aparelho:
matemática pura (geometry/edge_profile.py), parâmetros da capinha,
exportação CAD.
"""

import math

import pytest

from geometry.cad_model import build_cad_export_v2
from geometry.case_parameters import CaseParameters
from geometry.edge_profile import (
    clamp_edge_angle,
    clamp_edge_radius,
    vertical_arc_radius,
    edge_inset_mm,
    edge_profile_levels,
    limit_inner_radius_for_lip,
    silhouette_points,
)
from tests.fakes import FakeProject


# ------------------------------------------------------------
# Matemática pura
# ------------------------------------------------------------

def test_angle_is_clamped_to_0_90():
    assert clamp_edge_angle(-10) == 0.0
    assert clamp_edge_angle(45) == 45.0
    assert clamp_edge_angle(200) == 90.0


def test_angle_rejects_non_finite():
    with pytest.raises(ValueError):
        clamp_edge_angle(float("nan"))


def test_zero_angle_or_zero_radius_means_sharp_edge():
    assert clamp_edge_radius(2.0, 0.0, 8.0, 70.0, 150.0) == 0.0
    assert clamp_edge_radius(0.0, 90.0, 8.0, 70.0, 150.0) == 0.0


def test_radius_is_limited_to_half_thickness():
    # O raio voltou a ser limitado a (espessura / 2) / sen(ângulo): ~4 mm para
    # 8 mm de espessura. Acima disso o arco virava elíptico e estragava a capa.
    assert math.isclose(clamp_edge_radius(6.0, 90.0, 8.0, 0.0, 0.0), 4.0, abs_tol=1e-3)
    assert clamp_edge_radius(3.0, 90.0, 8.0, 0.0, 0.0) == 3.0

    assert vertical_arc_radius(3.0, 90.0, 8.0) == 3.0          # circular
    assert math.isclose(vertical_arc_radius(6.0, 90.0, 8.0), 4.0, abs_tol=1e-3)


def test_elliptical_levels_keep_full_horizontal_inset_and_fit_thickness():
    levels = edge_profile_levels(90.0, 6.0, 8.0, segments=10)  # função pura: aceita raio bruto
    zs = [z for z, _ in levels]
    insets = [i for _, i in levels]

    assert math.isclose(zs[0], -4.0, abs_tol=1e-9)
    assert math.isclose(zs[-1], 4.0, abs_tol=1e-9)
    assert math.isclose(max(insets), 6.0, rel_tol=1e-9)        # recuo horizontal = raio
    assert all(b >= a - 1e-12 for a, b in zip(zs, zs[1:]))     # nunca se sobrepõe


def test_radius_is_limited_by_quarter_of_smallest_side():
    assert clamp_edge_radius(50.0, 30.0, 400.0, 20.0, 150.0) == 5.0


def test_inset_matches_quarter_circle_at_90_and_zero_at_0():
    assert math.isclose(edge_inset_mm(90.0, 1.0), 1.0, rel_tol=1e-9)
    assert edge_inset_mm(0.0, 1.0) == 0.0
    assert math.isclose(edge_inset_mm(60.0, 2.0), 2.0 * (1 - 0.5), rel_tol=1e-9)


def test_levels_without_smoothing_are_just_the_two_faces():
    assert edge_profile_levels(0.0, 1.0, 8.0) == [(-4.0, 0.0), (4.0, 0.0)]
    assert edge_profile_levels(90.0, 0.0, 8.0) == [(-4.0, 0.0), (4.0, 0.0)]


def test_levels_are_symmetric_and_reach_max_inset_at_the_faces():
    levels = edge_profile_levels(90.0, 1.0, 8.0, segments=10)

    zs = [z for z, _ in levels]
    insets = [i for _, i in levels]

    assert math.isclose(zs[0], -4.0, abs_tol=1e-9)
    assert math.isclose(zs[-1], 4.0, abs_tol=1e-9)
    assert math.isclose(insets[0], 1.0, rel_tol=1e-9)
    assert math.isclose(insets[-1], 1.0, rel_tol=1e-9)
    assert min(insets) == 0.0

    half = len(levels) // 2
    base = levels[:half]
    top = list(reversed(levels[half:]))

    for (zb, ib), (zt, it) in zip(base, top):
        assert math.isclose(zb, -zt, abs_tol=1e-9)
        assert math.isclose(ib, it, abs_tol=1e-9)


def test_levels_z_is_monotonic_non_decreasing():
    levels = edge_profile_levels(70.0, 1.2, 8.0, segments=12)
    zs = [z for z, _ in levels]
    assert all(b >= a - 1e-12 for a, b in zip(zs, zs[1:]))


def test_silhouette_is_closed_and_symmetric_left_right():
    pts = silhouette_points(35.0, 90.0, 1.0, 8.0, segments=8)

    assert len(pts) % 2 == 0

    xs = [u for u, _ in pts]
    assert math.isclose(max(xs), 35.0, rel_tol=1e-9)
    assert math.isclose(min(xs), -35.0, rel_tol=1e-9)

    # Nos extremos de Z a silhueta é mais estreita (recuo = raio).
    top_z = max(z for _, z in pts)
    at_top = [abs(u) for u, z in pts if math.isclose(z, top_z, abs_tol=1e-9)]
    assert math.isclose(max(at_top), 34.0, rel_tol=1e-9)


def test_inner_radius_is_limited_by_lip_thickness_like_python_engine():
    # Lábio de 0.5 mm: recuo máximo 0.4 mm -> raio máximo 0.4 a 90 graus.
    assert math.isclose(limit_inner_radius_for_lip(90.0, 1.0, 0.5), 0.4, rel_tol=1e-9)
    # Sem estourar o lábio, o raio fica como está.
    assert limit_inner_radius_for_lip(90.0, 0.3, 0.5) == 0.3
    # Quina viva nunca limita.
    assert limit_inner_radius_for_lip(0.0, 5.0, 0.5) == 5.0


# ------------------------------------------------------------
# Parâmetros da capinha (lado de fora)
# ------------------------------------------------------------

def test_outer_smoothing_defaults_and_round_trip():
    params = CaseParameters()
    assert params.outer_smoothing_angle_deg == 90.0
    assert params.outer_smoothing_radius_mm == 0.4

    custom = CaseParameters(outer_smoothing_angle_deg=45.0, outer_smoothing_radius_mm=1.5)
    again = CaseParameters.from_dict(custom.to_dict())

    # O ângulo não é mais configurável: valores antigos voltam ao padrão (90°).
    assert again.outer_smoothing_angle_deg == 90.0
    assert again.outer_smoothing_radius_mm == 1.5


def test_outer_smoothing_is_clamped_and_old_projects_use_defaults():
    assert CaseParameters(outer_smoothing_angle_deg=500).outer_smoothing_angle_deg == 90.0
    assert CaseParameters(outer_smoothing_radius_mm=-3).outer_smoothing_radius_mm == 0.0

    legacy = CaseParameters.from_dict({"wall_thickness_mm": 2.0})
    assert legacy.outer_smoothing_angle_deg == 90.0


# ------------------------------------------------------------
# Exportação CAD: o aparelho (base) é a fonte da suavização interna
# ------------------------------------------------------------

def test_cad_export_takes_inner_smoothing_from_device_base():
    project = FakeProject(device_edge_angle_deg=35.0, device_edge_radius_mm=1.1)
    data = build_cad_export_v2(project)

    assert data["device"]["edge_angle_deg"] == 35.0
    assert data["device"]["edge_radius_mm"] == 1.1
    assert data["case_parameters"]["inner_smoothing_angle_deg"] == 35.0
    assert data["case_parameters"]["inner_smoothing_radius_mm"] == 1.1


def test_cad_export_inner_smoothing_comes_from_device_not_case_parameters():
    project = FakeProject(device_edge_angle_deg=20.0, device_edge_radius_mm=0.9)
    params = CaseParameters(outer_smoothing_angle_deg=60.0, outer_smoothing_radius_mm=2.0, outer_bevel_mm=1.7)
    data = build_cad_export_v2(project, params)

    assert data["case_parameters"]["outer_smoothing_angle_deg"] == 60.0
    # "Bevel interno" não é mais opção da exportação: segue o "Raio borda Z" da interface (aparelho).
    # O raio da borda EXTERNA em Z tem parâmetro próprio: o "Bevel externo" (outer_bevel_mm; ver geometry/cad_model.py).
    assert data["case_parameters"]["outer_smoothing_radius_mm"] == 1.7
    assert data["case_parameters"]["inner_bevel_mm"] == 0.9
    assert data["case_parameters"]["inner_smoothing_angle_deg"] == 20.0
    assert data["case_parameters"]["inner_smoothing_radius_mm"] == 0.9


def test_cad_export_works_with_projects_that_predate_edge_fields():
    class OldProject(FakeProject):
        def get_device_dimensions(self):
            dims = super().get_device_dimensions()
            dims.pop("angulo_borda_z_deg")
            dims.pop("raio_borda_z_mm")
            return dims

    data = build_cad_export_v2(OldProject())
    assert data["device"]["edge_angle_deg"] == 90.0
    assert data["device"]["edge_radius_mm"] == 0.4
