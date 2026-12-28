"""Fase 3b (0_29_11): relevo no perfil do lábio pelo motor direto; relevo interno aplicado depois dos furos; espessura mínima."""

import copy
import json
import os

import numpy as np
import pytest

from engine import case_builder as cb
from engine.mesh_utils import edge_report, signed_volume
from texture_engine import case_lip
from texture_engine import case_direct as cd

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "sample_cad.json")
ALL_LIP = ["lip_inner", "lip_under", "lip_bevel", "lip_recess"]
SETTINGS = {"tile_mm": 20.0, "quality": "basic", "smoothing": "low", "edge_blend_mm": 0.3}


def _noise(n=64, seed=1):
    rng = np.random.default_rng(seed)
    return -0.3 * rng.random((n, n))


def _geometry(**cp):
    data = json.load(open(FIXTURE, encoding="utf-8"))
    params = dict(data["case_parameters"], **dict({"front_lip_thickness_mm": 1.8, "front_lip_height_mm": 2.0}, **cp))
    return params, cb.texture_geometry(params, data["device"])


def test_exposed_chain_skips_wall_and_top_and_starts_inside_pocket():
    _params, (_outer, inner, _lip) = _geometry()
    chain, kinds = case_lip.exposed_chain(inner["lip_profile"], 0.4)
    assert chain[0, 0] == pytest.approx(0.4) and set(kinds) <= {"under", "face", "recess", "bevel"}
    assert {"under", "face", "bevel"} <= set(kinds)


@pytest.mark.parametrize("bevel", [0.3, 0.0])
def test_lip_layer_is_closed_and_respects_depth(bevel):
    params, (_outer, inner, lip) = _geometry(lip_bevel_mm=bevel)
    out = case_lip.build_lip_layer(_noise(), inner, SETTINGS, ALL_LIP, lip_thickness_mm=lip, max_inward_mm=0.2,
                                   segments=params["edge_segments"])
    assert edge_report(out["tris"]) == (0, 0)
    assert signed_volume(out["verts"], out["tris"]) > 0
    assert 0.0 < out["info"]["max_depth_mm"] <= 0.2 + 1e-9


def test_lip_layer_neutral_image_is_none():
    _params, (_outer, inner, lip) = _geometry()
    assert case_lip.build_lip_layer(np.zeros((32, 32)) + 0.0, inner, SETTINGS, ALL_LIP, lip_thickness_mm=lip) is None


def test_contour_matches_real_lip_polygon():
    from engine.primitives import rounded_profile

    centers, directions = case_lip.contour(78.0, 162.0, 9.5, 0.2, 8)
    for d in (0.0, 1.0):
        ring = rounded_profile(78.0 - 2 * d, 162.0 - 2 * d, 9.5 - d, 8)
        points = centers + (9.5 - d) * directions
        for vertex in ring:
            assert np.min(np.linalg.norm(points - vertex, axis=1)) < 0.11 + 1e-9


def _build(regions, **cp):
    pytest.importorskip("manifold3d")
    data = json.load(open(FIXTURE, encoding="utf-8"))
    data["case_parameters"].update(dict({"min_thickness_mm": 0.6, "include_reference_device": False,
                                         "front_lip_thickness_mm": 1.8}, **cp))
    builder = cb.CaseBuilder(copy.deepcopy(data), None, None, 2, None)
    return data, builder


def test_relief_budget_splits_when_both_wall_sides_sink():
    _data, builder = _build([])
    depth = _noise() * 3.0                                   # até 0,9 mm
    wall = float(builder.cp["wall_thickness_mm"]) - 0.6
    alone, _lip = builder._relief_budget(depth, {"walls_outer"}, 0.6)
    both, _lip = builder._relief_budget(depth, {"walls_outer", "walls_inner"}, 0.6)
    assert alone == pytest.approx(wall) and both == pytest.approx(wall / 2)


def test_inner_layers_are_subtracted_after_restores():
    _data, builder = _build([])
    be = builder.be
    shell = be.solid(*cd.box_mesh(0, 10, 0, 10, 0, 2))
    builder._inner_layers = [("bolso", be.solid(*cd.box_mesh(2, 4, 2, 4, 1.5, 3)))]
    new = builder._apply_inner_layers(shell)
    assert be.volume(new) == pytest.approx(200.0 - 2.0, rel=1e-5) and builder._inner_layers == []


def test_top_relief_ends_where_the_flat_top_ends():
    _params, (_outer, inner, lip) = _geometry(lip_bevel_mm=0.3, front_lip_height_mm=0.8)
    assert cd.top_flat_end(inner, lip) == pytest.approx(lip - 0.3, abs=1e-6)
    assert cd.top_flat_end({}, lip) == lip
