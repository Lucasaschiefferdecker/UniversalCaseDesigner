"""0_46_8: mapeamento da textura que acompanha a superfície (fita contínua; sem Qt, sem manifold3d)."""

import numpy as np
import pytest

from engine.mesh_utils import edge_report, signed_volume
from texture_engine.apply import _region_specs, box_uv, classify_triangles, sdf_normals
from texture_engine.depth import sanitize_settings
from texture_engine.mapping import outline_length, outline_param, profile_param, ribbon_uv, stretch_stats
from test_texture_phase5 import OUTER, shell

A, B, R = OUTER["width"] / 2, OUTER["height"] / 2, OUTER["corner_r"]


def _outline_points():
    def line(p0, p1, n=2000):
        return np.linspace(p0, p1, n)

    def arc(c, a0, n=2000):
        ang = np.linspace(a0, a0 + np.pi / 2, n)
        return np.stack([c[0] + R * np.cos(ang), c[1] + R * np.sin(ang)], 1)

    return np.concatenate([
        line((0, -B), (A - R, -B)), arc((A - R, -(B - R)), -np.pi / 2), line((A, -(B - R)), (A, B - R)),
        arc((A - R, B - R), 0), line((A - R, B), (-(A - R), B)), arc((-(A - R), B - R), np.pi / 2),
        line((-A, B - R), (-A, -(B - R))), arc((-(A - R), -(B - R)), np.pi), line((-(A - R), -B), (0, -B))])


def test_outline_param_is_arc_length_and_continuous():
    pts = _outline_points()
    s, dist, length = outline_param(pts[:, 0], pts[:, 1], A, B, R)
    assert length == pytest.approx(outline_length(A, B, R))
    assert np.abs(dist).max() < 1e-9
    step = np.diff(s)
    real = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    wrap = step < -length / 2                      # a única volta de emenda (início/fim do contorno)
    assert wrap.sum() == 1
    ok = ~wrap & (real > 0)
    assert np.abs(step[ok] - real[ok]).max() < 1e-6


def test_profile_param_is_continuous_across_wall_fillet_and_top():
    z0, z1, e = OUTER["z_min"], OUTER["z_max"], OUTER["edge_r"]
    wall = np.stack([np.zeros(50), np.linspace(0, z1 - e, 50)], 1)                 # (dist, z)
    ang = np.linspace(0, np.pi / 2, 50)
    fillet = np.stack([-e + e * np.cos(ang), (z1 - e) + e * np.sin(ang)], 1)
    top = np.stack([np.linspace(-e, -4, 50), np.full(50, z1)], 1)
    path = np.concatenate([wall, fillet, top])
    v = profile_param(path[:, 0], path[:, 1], z0, z1, e)
    real = np.linalg.norm(np.diff(path, axis=0), axis=1)
    assert np.abs(np.diff(v) - real).max() < 5e-2                                  # comprimento de arco (corda x arco)
    assert (np.diff(v) >= -1e-12).all()


def _distortion(v, t, label, specs, name, mode, band=None):
    k = [s["name"] for s in specs].index(name) + 1
    spec = specs[k - 1]
    tt = t[label == k]
    ids = np.unique(tt)
    loc = np.full(len(v), -1)
    loc[ids] = np.arange(len(ids))
    lt, pv = loc[tt], v[ids]
    if mode == "box":
        u, w = box_uv(pv, spec["sign"] * sdf_normals(pv, spec["sdf"]))
    else:
        u, w, _ = ribbon_uv(pv, spec, 20.0, True)
    uv = np.stack([u, w], 1)
    d = stretch_stats(pv, lt, uv)
    du = np.abs(uv[lt][:, :, 0] - uv[lt][:, [1, 2, 0], 0]).max(axis=1)
    d[du > 20.0] = np.nan                                                          # triângulos sobre a emenda do contorno
    P = pv[lt]
    area = np.linalg.norm(np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]), axis=1) / 2
    quality = 4 * np.sqrt(3) * area / sum(((P[:, i] - P[:, (i + 1) % 3]) ** 2).sum(1) for i in range(3))
    d[quality < 0.4] = np.nan                                                      # lascas do refino não medem o mapa
    if band is not None:
        c = P.mean(axis=1)
        d[outline_param(c[:, 0], c[:, 1], A, B, R)[1] < -band] = np.nan            # faixa do lábio de verdade (borda + ~1 mm)
    return d[np.isfinite(d)]


def test_seamless_closes_the_wrap_with_a_whole_number_of_tiles():
    spec = {"name": "walls_outer", "frame": dict(OUTER)}
    pts = np.array([[A, 0.0, 0.0]])
    for tile in (7.0, 20.0, 33.3, 90.0):
        _u, _v, scale = ribbon_uv(pts, spec, tile, True)
        repeats = outline_length(A, B, R) / (tile * scale)
        assert repeats == pytest.approx(round(repeats), abs=1e-9) and round(repeats) >= 1
        assert 0.6 < scale < 1.5
    assert ribbon_uv(pts, spec, 20.0, False)[2] == 1.0


def test_inner_ribbon_is_mirrored_relative_to_outer():
    out = {"name": "walls_outer", "frame": dict(OUTER)}
    inn = {"name": "walls_inner", "frame": dict(OUTER)}
    p = np.array([[A, 3.0, 0.0], [A, 6.0, 0.0]])
    uo = ribbon_uv(p, out, 20.0, False)[0]
    ui = ribbon_uv(p, inn, 20.0, False)[0]
    assert (uo[1] - uo[0]) == pytest.approx(3.0) and (ui[1] - ui[0]) == pytest.approx(-3.0)


def test_settings_defaults():
    s = sanitize_settings({})
    assert s["surface_mapping"] is True and s["seamless_wrap"] is True
    assert sanitize_settings({"surface_mapping": False})["surface_mapping"] is False
    assert sanitize_settings({"seamless_wrap": 0})["seamless_wrap"] is False
