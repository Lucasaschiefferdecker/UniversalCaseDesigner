"""0_47_2: emenda entre regiões com mapeamentos diferentes e borda suave junto de superfície sem textura.

Sem Qt e sem manifold3d. Mede, em pontos EXATOS do arco do fundo, o degrau do relevo na fronteira tampa/parede e, na malha
final, o relevo que sobra colado na borda de uma região vizinha lisa.
"""

import numpy as np
import pytest
from scipy.ndimage import gaussian_filter

from engine.mesh_utils import edge_report
from texture_engine import geodesic as geo
from texture_engine.apply import _region_specs, sdf_normals, seam_weights
from texture_engine.depth import DEFAULT_SETTINGS, sanitize_settings
from test_texture_phase5 import OUTER, W, Z0, ER, shell, sdf

TILE = 30.0


def _depth(seed=1, size=256, amp=0.4):
    rng = np.random.default_rng(seed)
    d = gaussian_filter(rng.standard_normal((size, size)), 4, mode="wrap")
    return (d / np.abs(d).max() * amp).astype(np.float64)


def _arc_points(step=0.01):
    """Pontos exatos do arco do fundo (lado +x, y = 1) e do começo da parede, ordenados por comprimento de arco."""
    s = np.arange(0.0, ER * np.pi / 2 + 1.5, step)
    th = np.minimum(s / ER, np.pi / 2)
    x = (W / 2 - ER) + ER * np.sin(th)
    z = Z0 + ER - ER * np.cos(th) + np.maximum(s - ER * np.pi / 2, 0)
    return s, np.stack([x, np.full_like(x, 1.0), z], axis=1)


def test_settings_defaults():
    assert DEFAULT_SETTINGS["seam_blend"] is True and DEFAULT_SETTINGS["edge_blend_mm"] == 1.0
    clean = sanitize_settings({})
    assert clean["seam_blend"] is True and clean["edge_blend_mm"] == 1.0
    assert sanitize_settings({"seam_blend": False, "edge_blend_mm": 0})["edge_blend_mm"] == 0.0
    assert sanitize_settings({"edge_blend_mm": 99})["edge_blend_mm"] == 10.0


def test_seam_weights_are_half_at_the_border_and_monotonic():
    assert seam_weights(-0.9, "back_outer") == pytest.approx(0.5)      # 0_28_29: a emenda fica onde o arredondamento começa
    assert seam_weights(0.9, "floor_inner") == pytest.approx(0.5)
    nz = np.linspace(-1.0, 0.0, 201)
    w = seam_weights(nz, "back_outer")
    assert w[0] == pytest.approx(0.0, abs=1e-12) and w[-1] == 1.0 and (np.diff(w) >= -1e-12).all()
    w2 = seam_weights(np.linspace(1.0, 0.0, 201), "floor_inner")
    assert w2[0] == pytest.approx(0.0, abs=1e-12) and w2[-1] == 1.0 and (np.diff(w2) >= -1e-12).all()


def _relief_at_border(nv, flat_edge=False):
    """Relevo máximo colado na fronteira: fim da parede reta/começo do arredondamento, ou (flat_edge) fim do fundo plano."""
    h = sdf(nv)
    if flat_edge:
        sel = (np.abs(h) < 0.5) & (np.abs(nv[:, 2] - Z0) < 0.05) & (np.abs(nv[:, 0] - (W / 2 - ER)) < 0.12) \
            & (np.abs(nv[:, 1]) < 9.0)
    else:
        sel = (np.abs(h) < 0.5) & (np.abs(nv[:, 2] - (Z0 + ER)) < 0.12) & (np.abs(nv[:, 1]) < 9.0) & (nv[:, 0] > 0)
    assert sel.sum() > 3
    return np.abs(h[sel]).max()
