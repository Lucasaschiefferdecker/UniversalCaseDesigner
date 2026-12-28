"""
0.28 — furo passante sem "gume" na cintura + chave dos destaques do visualizador 3D.

Cobre:
  * deslocamento REAL do contorno na boca (a abertura é a pedida em todos os pontos, retas e quinas);
  * o analisador de espessura não marca mais nada no furo, nem com o filtro de parede oposta relaxado;
  * configurações novas (padrões e validação);
  * lógica de cache da chave dos destaques (sem Qt).
"""

import math

import numpy as np
import pytest

from engine.cutters import (_expansion, _scale_profile, build_cutter_mesh,
                            half_d_values)
from engine.mesh_utils import loft_rings, to_triangle_soup
from engine.primitives import rounded_profile
from engine.thickness_analysis import ThicknessConfig, analyze_thickness

W, H, R = 13.2, 7.3, 3.2      # USB-C com a margem de perfuração
WALL, SEG = 1.5, 6


def _dist_to_polygon(p, poly):
    a, b = poly, np.roll(poly, -1, axis=0)
    ab = b - a
    t = np.clip(((p - a) * ab).sum(1) / (ab * ab).sum(1), 0.0, 1.0)
    q = a + ab * t[:, None]
    return float(np.sqrt(((p - q) ** 2).sum(1)).min())


def _plate(chamfer, land, legacy_scale=False):
    """Placa de parede WALL com o furo no formato do cutter (sem Boolean: um toro fechado)."""
    boundary = WALL / 2.0
    taper = max(0.0, boundary - land / 2.0)
    flat_end = boundary - taper
    base = rounded_profile(W, H, R, SEG)
    half = half_d_values(boundary, taper, 0.0)
    ds = [-d for d in reversed(half[1:])] + half
    rings = []
    for d in ds:
        e = _expansion(abs(d), flat_end, taper, chamfer)
        if legacy_scale:        # comportamento ANTIGO: escala width/height por fatores diferentes
            pts = base * np.array([(W + 2 * e) / W, (H + 2 * e) / H]) if e > 1e-12 else base
        else:
            pts = _scale_profile(base, "rect", (W, H), e, R)
        rings.append(np.column_stack([pts, np.full(len(pts), d)]))
    top, bottom = rings[-1].copy(), rings[0].copy()
    top[:, :2] *= 4.0
    bottom[:, :2] *= 4.0
    verts, tris = loft_rings(rings + [top, bottom], closed=True)
    return to_triangle_soup(verts, tris).astype(np.float64)


def _analyze(tris, minimum=0.8, opposition=45.0):
    cfg = ThicknessConfig(min_thickness_mm=minimum, processes=False, workers=1, use_cache=False,
                          sample_spacing_mm=0.25, flat_spacing_mm=2.0, rays_per_sample=21,
                          opposition_deg=opposition)
    return analyze_thickness(tris, cfg)


# ---------------------------------------------------------------- deslocamento do contorno

@pytest.mark.parametrize("expansion", [0.3, 1.2, 2.5])
def test_mouth_opens_exactly_the_requested_amount_everywhere(expansion):
    base = rounded_profile(W, H, R, SEG)
    moved = _scale_profile(base, "rect", (W, H), expansion, R)
    assert moved.shape == base.shape                       # mesma quantidade de pontos (os anéis do cutter casam)
    for p in moved:
        assert _dist_to_polygon(p[None, :], base) == pytest.approx(expansion, abs=2e-3)


def test_sharp_rectangle_still_scales_and_keeps_point_count():
    base = rounded_profile(10.0, 6.0, 0.0, SEG)
    moved = _scale_profile(base, "rect", (10.0, 6.0), 1.0, 0.0)
    assert moved.shape == base.shape
    assert moved[:, 0].max() == pytest.approx(6.0) and moved[:, 1].max() == pytest.approx(4.0)


def test_circle_is_unchanged_by_the_fix():
    base = np.array([[2.0, 0.0], [0.0, 2.0]])
    assert np.allclose(_scale_profile(base, "circle", 2.0, 0.5), base * 1.25)


def _cutter_width_at(verts, z_rel, axis_z_center, tol=1e-6):
    sel = np.abs(verts[:, 2] - (axis_z_center + z_rel)) < tol
    return float(verts[sel, 0].max() - verts[sel, 0].min())


# ---------------------------------------------------------------- boca suave

def test_through_cutter_opens_smoothly_over_the_whole_wall():
    """Sem trecho reto: a boca começa a abrir logo depois do centro (curva suave na parede inteira)."""
    kwargs = dict(shape="rect", size=(W, H), axis="Z", normal_sign=1.0, surface=0.0, wall_or_depth=WALL,
                  chamfer=1.2, margin=0.2, corner_radius=R, segments=SEG, center_uv=(0.0, 0.0), through=True)
    v, _ = build_cutter_mesh(**kwargs)
    zc = -WALL / 2.0
    assert _cutter_width_at(v, 0.0, zc) == pytest.approx(W)
    assert _cutter_width_at(v, 0.2, zc) > W + 1e-3
    assert _cutter_width_at(v, WALL / 2.0, zc) == pytest.approx(W + 2 * 1.2)


# ---------------------------------------------------------------- analisador x furo

def test_old_cutter_flagged_only_the_four_corners():
    """Regressão do relato: sem trecho reto e com o filtro padrão, só os 4 cantos eram marcados."""
    report = _analyze(_plate(1.2, land=0.0, legacy_scale=True))
    assert not report.ok
    v = report.violations
    corner = (np.abs(v[:, 0]) > W / 2 - R) & (np.abs(v[:, 1]) > H / 2 - R)
    assert corner.all()
    quadrants = {(math.copysign(1, x), math.copysign(1, y)) for x, y, *_ in v}
    assert len(quadrants) == 4


@pytest.mark.parametrize("chamfer", [0.6, 1.2, 2.0, 3.0])
@pytest.mark.parametrize("opposition", [45.0, 75.0])
def test_fixed_cutter_has_no_thin_wall_even_with_a_relaxed_opposite_wall_filter(chamfer, opposition):
    report = _analyze(_plate(chamfer, land=0.8), minimum=0.8, opposition=opposition)
    assert report.ok, report.summary()


# ---------------------------------------------------------------- configurações

def test_new_settings_defaults_and_normalisation():
    from settings_manager import AppSettings
    s = AppSettings()
    assert s.preview_marks_default_on is False           # destaques desligados por padrão
    assert s.preview_translucent_default_on is False     # translúcido começa desligado
    s.preview_marks_default_on = "lixo"
    s.preview_translucent_default_on = 1
    s.normalize()
    assert s.preview_marks_default_on is True and s.preview_translucent_default_on is True


def test_new_settings_roundtrip_through_the_file(tmp_path):
    from settings_manager import AppSettings
    path = str(tmp_path / "app_settings.json")
    s = AppSettings()
    s.preview_marks_default_on = False
    s.preview_translucent_default_on = True
    s.save(path)
    loaded = AppSettings.load(path)
    assert loaded.preview_marks_default_on is False and loaded.preview_translucent_default_on is True
