"""Fase 4 da suavização na malha: lábio. Sem Qt."""

import json
import os

import numpy as np
import pytest

from engine import case_builder as cb
from engine.mesh_utils import edge_report, signed_volume
from texture_engine import case_lip

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "sample_cad.json")
ALL_LIP = ["lip_inner", "lip_under", "lip_bevel", "lip_recess"]


def _build(smoothing, max_inward=0.2):
    data = json.load(open(FIXTURE, encoding="utf-8"))
    params = dict(data["case_parameters"], front_lip_thickness_mm=1.8, front_lip_height_mm=2.0)
    _outer, inner, lip = cb.texture_geometry(params, data["device"])
    depth = -0.3 * np.random.default_rng(1).random((64, 64))
    settings = {"tile_mm": 20.0, "quality": "basic", "smoothing": smoothing, "edge_blend_mm": 0.3}
    return case_lip.build_lip_layer(depth, inner, settings, ALL_LIP, lip_thickness_mm=lip, max_inward_mm=max_inward,
                                    segments=params["edge_segments"])


def test_grid_triangles_close_in_u():
    tris = case_lip.grid_triangles(5, 3)
    assert len(tris) == 5 * 2 * 2 and tris.max() == 14 and len(np.unique(tris)) == 15


@pytest.mark.parametrize("level", ["low", "medium", "high"])
def test_lip_is_closed_melted_and_respects_depth(level):
    out = _build(level)
    assert edge_report(out["tris"]) == (0, 0)
    assert signed_volume(out["verts"], out["tris"]) > 0
    assert out["info"]["suavizacao_malha"]["diffuse_passes"] > 0
    assert 0.0 < out["info"]["max_depth_mm"] <= 0.2 + 1e-9
