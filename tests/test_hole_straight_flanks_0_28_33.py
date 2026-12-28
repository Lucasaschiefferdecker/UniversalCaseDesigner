"""0.28.33: furo passante como o clássico, mas com as laterais RETAS e a cintura suave só no centro ("straight_flanks")."""
import numpy as np

from engine.cutters import PROFILE_CLASSIC, PROFILE_STRAIGHT, _expansion_straight, build_cutter_mesh
from geometry.case_parameters import CaseParameters

KW = dict(shape="circle", size=4.0, axis="Z", normal_sign=1.0, surface=0.75, wall_or_depth=1.5, chamfer=1.2, margin=0.5,
          corner_radius=0.0, segments=6, center_uv=(0.0, 0.0), through=True)
H, C, W = 0.75, 1.2, 0.4


def _radius_by_z(v):
    r = np.hypot(v[:, 0], v[:, 1])
    return {float(z): float(r[np.abs(v[:, 2] - z) < 1e-6].max()) for z in np.unique(np.round(v[:, 2], 6))}


def test_expansion_round_waist_straight_flanks_full_opening_at_faces():
    assert _expansion_straight(0.0, H, C) == 0.0                            # centro: raio do furo
    assert abs(_expansion_straight(H, H, C) - C) < 1e-12 and _expansion_straight(1.2, H, C) == C
    slope = C / (1 - W / 2)
    for x in (0.5, 0.7, 0.9):                                               # laterais RETAS
        assert abs(_expansion_straight(x * H, H, C) - (C - slope * (1 - x))) < 1e-12
    eps = 1e-5
    assert abs((_expansion_straight(eps, H, C) - _expansion_straight(0.0, H, C)) / eps) < 1e-3      # cintura suave
    left = (_expansion_straight(W * H, H, C) - _expansion_straight(W * H - eps, H, C)) / eps
    right = (_expansion_straight(W * H + eps, H, C) - _expansion_straight(W * H, H, C)) / eps
    assert abs(left - right) < 1e-3                                         # sem quina entre a curva e a reta
    assert _expansion_straight(0.3, H, 0.0) == 0.0


def test_mesh_matches_the_profile_and_has_straight_flanks():
    v, _t = build_cutter_mesh(profile=PROFILE_STRAIGHT, **KW)
    r = _radius_by_z(v)
    assert abs(r[min(r, key=abs)] - 4.0) < 1e-6                             # cintura no raio do furo
    assert abs(r[max(r, key=abs)] - 5.2) < 1e-6                             # margem fora da face: aberto
    pts = sorted({round(abs(z), 6): rad for z, rad in r.items() if abs(z) <= H + 1e-9}.items())
    assert abs(pts[-1][1] - 5.2) < 1e-6                                     # na face: raio + suavização
    flank = [(a, b) for a, b in pts if a >= W * H - 1e-9]
    slopes = [(flank[i + 1][1] - flank[i][1]) / (flank[i + 1][0] - flank[i][0]) for i in range(len(flank) - 1)]
    assert np.allclose(slopes, C / (1 - W / 2) / H, atol=1e-6)              # inclinação constante
    near = [b for a, b in pts if a < W * H]
    assert len(near) >= 8 and max(near) - min(near) > 0.05                  # cintura amostrada em vários anéis


def test_classic_profile_unchanged_and_rebaixo_not_affected():
    a, _ = build_cutter_mesh(profile=PROFILE_CLASSIC, **KW)
    b, _ = build_cutter_mesh(**KW)
    assert np.array_equal(a, b)                                             # padrão do motor continua o clássico
    pocket = dict(KW, through=False, wall_or_depth=2.0)
    c, _ = build_cutter_mesh(profile=PROFILE_STRAIGHT, **pocket)
    d, _ = build_cutter_mesh(profile=PROFILE_CLASSIC, **pocket)
    assert np.array_equal(c, d)


def test_case_parameters_carry_the_profile():
    assert CaseParameters().to_dict()["cutout_profile"] == "straight_flanks"
    assert CaseParameters.from_dict({"cutout_profile": "classic"}).to_dict()["cutout_profile"] == "classic"
    assert CaseParameters.from_dict({"cutout_profile": "xyz"}).to_dict()["cutout_profile"] == "straight_flanks"
    assert CaseParameters.from_dict({}).to_dict()["cutout_profile"] == "straight_flanks"
