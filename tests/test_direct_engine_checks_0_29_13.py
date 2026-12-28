"""0_29_13: aviso antecipado de medidas não atendidas e emendas do relevo no motor direto."""

import numpy as np
import pytest

from engine.mesh_utils import edge_report, signed_volume
from texture_engine import box_param as bp
from texture_engine import case_direct as cd
from texture_engine.depth import sanitize_settings

OUTER = {"width": 74.0, "height": 150.0, "z_min": -5.0, "z_max": 5.0, "corner_r": 8.0, "edge_r": 1.5}
REGIONS = ['back_outer', 'edge_back_outer', 'walls_outer', 'corners_outer', 'edge_lip_outer', 'lip_outer']


def _settings():
    s = sanitize_settings({})
    s["regions"] = REGIONS
    return s


def test_supported_measures_have_no_warning():
    assert cd.unsupported_reason(OUTER, None, 90.0, 90.0, _settings()) == ""


@pytest.mark.parametrize("change, angle", [({"corner_r": 1.0}, 90.0), ({}, 60.0)])
def test_unsupported_measures_are_explained(change, angle):
    assert cd.unsupported_reason(dict(OUTER, **change), None, angle, 90.0, _settings())


@pytest.mark.parametrize("regions", [
    [r for r in REGIONS if "lip" not in r],
    pytest.param(REGIONS, marks=pytest.mark.xfail(strict=True, reason="salto em x = 0 na face do lábio (defeito conhecido)")),
])
def test_relief_has_no_jump_across_region_seams(regions):
    u = np.linspace(0.0, 2.0 * np.pi, 128, endpoint=False)
    depth = 0.3 * np.outer(np.sin(u), np.sin(u))
    out = cd.build_textured_envelope(depth, OUTER, dict(_settings(), regions=regions), edge_angle_deg=90.0, workers=1)
    verts, tris = out["verts"], out["tris"]
    assert edge_report(tris) == (0, 0) and signed_volume(verts, tris) > 0
    dims = cd.check_envelope(OUTER)
    local = verts - np.array([0.0, 0.0, OUTER["z_min"]])
    offset = bp.sdf_core(local, dims) - dims["e"]
    assert np.abs(offset).max() <= 0.3 + 0.02
    edges = np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])
    length = np.linalg.norm(verts[edges[:, 0]] - verts[edges[:, 1]], axis=1)
    jump = np.abs(offset[edges[:, 0]] - offset[edges[:, 1]])
    short = length < 0.5
    assert jump[short].max() < 0.15          # metade da profundidade: um degrau de emenda passaria disso
