"""0_28_30: regiões do lábio (face de baixo, biséis, sulco, face reta) pelo perfil real e cantos verticais separados."""
import numpy as np
from PIL import Image

from engine.case_builder import texture_geometry
from engine.primitives import lip_ring
from texture_engine import apply as ap
from texture_engine.depth import depth_map, sanitize_settings
from texture_engine.lip_field import LipField
from test_texture_phase5 import OUTER, shell

CP = {"wall_thickness_mm": 1.5, "back_thickness_mm": 1.0, "clearance_mm": 0.2, "front_lip_height_mm": 1.6,
      "front_lip_thickness_mm": 0.9, "case_corner_radius_mm": None, "outer_bevel_mm": 0.5}
DEV = {"width_mm": 30.0, "height_mm": 50.0, "thickness_mm": 8.0, "corner_radius_mm": 6.0}
LIP_NAMES = ("lip_under", "lip_bevel", "lip_recess", "lip_inner")


def _lip_case():
    outer, inner, lip = texture_geometry(CP, DEV)
    info = inner["lip_profile"]
    v, t = lip_ring(*info["pocket"], [tuple(p) for p in info["points"]], 6)
    return outer, inner, lip, info, v, t


def test_profile_kinds_cover_underside_recess_bevel():
    _o, _i, _l, info, _v, _t = _lip_case()
    kinds = set(info["kinds"])
    assert {"under", "recess", "bevel", "top", "wall"} <= kinds


def test_corners_are_separate_from_straight_walls():
    v, t = shell()
    names = ("walls_outer", "corners_outer")
    specs = ap._region_specs(OUTER, None, set(names), 0.8)
    label = ap.classify_triangles(v, t, specs)
    k = {s["name"]: i for i, s in enumerate(specs, start=1)}
    cen = v[t].mean(axis=1)
    corner = ap.corner_zone(cen, OUTER)
    assert (label == k["corners_outer"]).sum() > 0 and (label == k["walls_outer"]).sum() > 0
    assert not (corner & (label == k["walls_outer"])).any()
    assert not (~corner & (label == k["corners_outer"])).any()


def test_old_saved_regions_keep_their_coverage():
    old = sanitize_settings({"regions": ["walls_outer", "lip_inner"]})
    assert {"corners_outer", "lip_bevel", "lip_recess"} <= set(old["regions"]) and "lip_under" not in old["regions"]
    new = sanitize_settings({"regions": ["walls_outer"], "regions_version": 3})
    assert new["regions"] == ["walls_outer"]
