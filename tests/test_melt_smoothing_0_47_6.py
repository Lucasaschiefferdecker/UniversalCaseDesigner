"""0_47_6: suavização por derretimento (picos + inclinação + difusão que preserva bordas, pesos cotangentes). Sem Qt."""

import numpy as np
import pytest
from scipy.spatial import Delaunay

import texture_engine.apply as ap
import texture_engine.melt as melt


def _plane(nx=60, spacing=0.1, seed=0, irregular=False):
    rng = np.random.default_rng(seed)
    X, Y = np.meshgrid(np.arange(nx) * spacing, np.arange(nx) * spacing)
    pts = np.c_[X.ravel(), Y.ravel()]
    if irregular:
        pts = pts + rng.normal(0, spacing * 0.22, pts.shape)
    tris = Delaunay(pts).simplices
    return np.c_[pts, np.zeros(len(pts))], tris, pts


def _inside(pts, margin):
    hi = pts.max(axis=0) - margin
    return (pts[:, 0] > margin) & (pts[:, 1] > margin) & (pts[:, 0] < hi[0]) & (pts[:, 1] < hi[1])


def test_levels_are_ordered_from_gentle_to_strong():
    low, medium, high = (melt.LEVELS[k] for k in ("low", "medium", "high"))
    assert low[0] < medium[0] < high[0]                       # raio
    assert low[1] > medium[1] > high[1]                       # teto do pico (menor = raspa mais)
    assert low[2] > medium[2] > high[2]                       # inclinação máxima (menor = mais plano)
