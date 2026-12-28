"""0_28_9: precisão da texturização (testes A-L da especificação). Sem Qt e sem manifold3d."""

import numpy as np
import pytest

from engine.mesh_utils import edge_report, signed_volume
from texture_engine import precision as prec
from texture_engine import quality as q
from texture_engine.apply import outer_sdf
from texture_engine.depth import sanitize_settings
from test_texture_phase5 import OUTER, shell

REGIONS = ["walls_outer", "lip_outer"]
N = 96
YY, XX = np.mgrid[0:N, 0:N]
AMP = 0.3


def sdf(p):
    return outer_sdf(p, **OUTER)


def heights(nv):
    """Deslocamento (mm) de cada vértice em relação ao envelope (só os que saíram da superfície)."""
    return sdf(nv)


def v_valley(steep=1.0):
    return AMP * (np.abs(XX - N / 2) / (N / 2) * 2.0 - 1.0).clip(-1, 1) * 0 - AMP * np.clip(1 - np.abs(XX - N / 2) / (6.0 / steep), 0, 1)


def test_legacy_ids_and_defaults_are_read_as_equivalents():
    assert q.sanitize_quality({"quality": "medium"})["quality"] == "limitado"
    assert q.sanitize_quality({"quality": "medium"})["detail_mm"] == 0.15
    assert q.sanitize_quality({"quality": "low"})["detail_mm"] == 0.30
    assert q.sanitize_quality({"quality": "ultra"})["detail_mm"] == 0.08
    assert q.sanitize_quality({"quality": "auto_quality"})["quality"] == "maximo"
    assert q.sanitize_quality({"quality": "dens_5"})["quality"] == "dens_5"
    assert q.sanitize_quality({"quality": "xx"})["quality"] == "limitado"
    assert sanitize_settings({"quality": "high"})["quality"] == "dens_3"          # 0_28_13: no projeto vira o nível Básico
    assert set(prec.MODES) == set(prec.LABELS)


def test_tolerance_policy_has_noise_and_quantization_floors():
    clean = AMP * np.sin(XX / 5.0)
    noisy = clean + np.random.default_rng(0).normal(0, 0.03, clean.shape)
    assert prec.tolerance_mm("maximo", noisy) > prec.tolerance_mm("maximo", clean) >= prec.ABS_MIN_TOL_MM
    assert prec.tolerance_mm("dens_1", clean) > prec.tolerance_mm("dens_5", clean)


def test_estimate_job_for_new_modes():
    o = dict(width=75, height=160, z_min=-3, z_max=5)
    a = q.estimate_job(o, 20.0, 256, {"quality": "dens_1"})
    b = q.estimate_job(o, 20.0, 256, {"quality": "dens_5"})
    assert a["triangles"] < b["triangles"] and a["mode"] == "dens_1"
    lim = q.estimate_job(o, 20.0, 1000, {"quality": "limitado", "detail_mm": 0.2})
    assert lim["image_reduced"] and lim["wanted_mm"] == pytest.approx(0.2)
