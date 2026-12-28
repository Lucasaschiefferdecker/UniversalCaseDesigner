"""0_46_7: remalhagem e correção de malha ISOLADAS na área texturizada (sem Qt, sem manifold3d)."""

import numpy as np
import pytest

from engine.case_builder import CaseBuilder
from engine.mesh_utils import edge_report, signed_volume
from engine.postprocess import postprocess_mesh
from texture_engine import isolate as iso
from texture_engine.apply import (_region_specs, classify_triangles, outer_sdf)
from texture_engine.depth import sanitize_settings
from test_texture_phase5 import OUTER, shell

REGIONS = ("walls_outer", "lip_outer")


def _depth():
    return np.random.default_rng(3).random((48, 48)) * 0.4


def _heavy_shell(passes=3):
    """Casco de teste subdividido uniformemente (1 triângulo vira 4, continua fechado)."""
    v, t = shell()
    for _ in range(passes):
        edges = np.sort(np.concatenate([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]]), axis=1)
        uniq, inv = np.unique(edges, axis=0, return_inverse=True)
        mid = inv.reshape(3, -1).T + len(v)
        v = np.concatenate([v, v[uniq].mean(axis=1)])
        a, b, c, ab, bc, ca = (*t.T, *mid.T)
        t = np.concatenate([np.stack(x, axis=1) for x in ((a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca))])
    return v, t


def _kw(**extra):
    kw = dict(tile_mm=20.0, max_inward_mm=1.0, regions=REGIONS, smoothing="low", rim_margin_mm=0.0, min_detail_mm=0.3,
              max_triangles=3_000_000, workers=1)
    kw.update(extra)
    return kw


def _work(v, t):
    specs = _region_specs(OUTER, None, set(REGIONS), 0.8)
    label = classify_triangles(v, t, specs, 0.08)
    return label > 0


# ---------------------------------------------------------------------------
# Sub-malha
# ---------------------------------------------------------------------------

def test_setting_default_and_sanitize():
    assert sanitize_settings({})["isolate_areas"] is True
    assert sanitize_settings({"isolate_areas": False})["isolate_areas"] is False


def test_dilation_grows_by_vertex_rings():
    v, t = shell()
    region = _work(v, t)
    one = iso.dilate_triangles(t, len(v), region, rings=1)
    two = iso.dilate_triangles(t, len(v), region, rings=2)
    assert region.sum() < one.sum() <= two.sum() < len(t)
    assert (one | ~region).all() and (two | ~one).all()                 # cada anel contém o anterior
    # todo vértice da região tem o anel completo na dilatação de 1 anel
    rv = np.zeros(len(v), dtype=bool)
    rv[t[region].ravel()] = True
    assert one[rv[t].any(axis=1)].all()


def test_split_and_merge_without_processing_is_identity():
    v, t = _heavy_shell(2)
    work = iso.dilate_triangles(t, len(v), _work(v, t), rings=1)
    sub = iso.split_submesh(v, t, work)
    label = np.zeros(len(sub.tris), dtype=np.int32)
    # contorno = triângulos do anel; marcamos tudo como "fora da região" (label 0) para a busca da costura
    nv, nt = iso.merge_submesh(v, t, sub, sub.verts, sub.tris, label)
    assert len(nt) == len(t) and edge_report(nt) == (0, 0)
    assert signed_volume(nv, nt) == pytest.approx(signed_volume(v, t), rel=1e-12)


def test_merge_detects_moved_seam_vertex():
    v, t = _heavy_shell(2)
    sub = iso.split_submesh(v, t, iso.dilate_triangles(t, len(v), _work(v, t), rings=1))
    moved = sub.verts.copy()
    moved[sub.seam_local[0]] += 0.01
    with pytest.raises(iso.SeamError):
        iso.merge_submesh(v, t, sub, moved, sub.tris, np.zeros(len(sub.tris), dtype=np.int32))


# ---------------------------------------------------------------------------
# Remalhagem isolada
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Correção de malha isolada
# ---------------------------------------------------------------------------

def _outside_triangle(v, t, work):
    return int(np.nonzero(~work)[0][0])


def _region_triangle(work):
    return int(np.nonzero(work)[0][len(np.nonzero(work)[0]) // 2])


def test_correction_fixes_defects_inside_and_ignores_outside():
    v, t = _heavy_shell(2)
    work = iso.dilate_triangles(t, len(v), _work(v, t), rings=2)
    inside, outside = _region_triangle(work), _outside_triangle(v, t, work)
    far = np.nonzero(~iso.dilate_triangles(t, len(v), work, rings=1))[0][5]
    # defeitos: triângulo repetido dentro da área, triângulo repetido FORA, normal invertida dentro e fora
    t2 = np.vstack([t, t[inside], t[far]])
    t2[outside] = t2[outside][::-1]
    work2 = np.concatenate([work, [True, False]])
    nv, nt, log = postprocess_mesh(v, t2, work_mask=work2)
    # dentro: o repetido sumiu; fora: o repetido continua
    assert len(nt) == len(t2) - 1
    assert any("repetida" in line for line in log)
    assert np.array_equal(nt[-1], t[far])                              # o repetido de fora não foi tocado
    # fora: a normal invertida fica como estava (a correção não toca fora da área)
    assert np.array_equal(nt[outside], t2[outside])


def test_correction_fixes_flipped_normal_inside_the_area():
    v, t = _heavy_shell(2)
    work = iso.dilate_triangles(t, len(v), _work(v, t), rings=2)
    t2 = t.copy()
    inside = _region_triangle(work)
    t2[inside] = t2[inside][::-1]
    assert edge_report(t2)[1] > 0
    nv, nt, log = postprocess_mesh(v, t2, work_mask=work)
    assert edge_report(nt) == (0, 0)
    assert any("invertida" in line for line in log)
    assert signed_volume(nv, nt) == pytest.approx(signed_volume(v, t), rel=1e-12)


def test_correction_welds_close_vertices_inside_the_area():
    v, t = _heavy_shell(2)
    work = iso.dilate_triangles(t, len(v), _work(v, t), rings=2)
    # duplica um vértice da região, deslocado 0,004 mm, e passa metade das faces dele para a cópia (costura aberta)
    region = np.nonzero(_work(v, t))[0]
    vid = int(t[region[len(region) // 2]][0])
    users = np.nonzero((t == vid).any(axis=1))[0]
    v2 = np.vstack([v, v[vid] + np.array([0.004, 0.0, 0.0])])
    t2 = t.copy()
    for f in users[: len(users) // 2]:
        t2[f][t2[f] == vid] = len(v)
    assert edge_report(t2)[0] > 0
    nv, nt, log = postprocess_mesh(v2, t2, work_mask=work, weld_close=True, weld_tol=0.03)
    assert edge_report(nt) == (0, 0)
    assert len(nv) == len(v)


def test_correction_leaves_a_clean_mesh_equivalent():
    v, t = _heavy_shell(2)
    work = iso.dilate_triangles(t, len(v), _work(v, t), rings=2)
    nv, nt, log = postprocess_mesh(v, t, work_mask=work, weld_close=True, weld_tol=0.03)
    assert len(nt) == len(t) and len(nv) == len(v)
    assert edge_report(nt) == (0, 0)
    assert signed_volume(nv, nt) == pytest.approx(signed_volume(v, t), rel=1e-12)


def test_correction_does_not_close_the_artificial_border():
    """Os laços de contorno da área (que existem só porque a área é uma parte da malha) nunca viram 'buracos'."""
    v, t = _heavy_shell(2)
    work = iso.dilate_triangles(t, len(v), _work(v, t), rings=2)
    nv, nt, _ = postprocess_mesh(v, t, work_mask=work)
    assert len(nt) == len(t)


# ---------------------------------------------------------------------------
# Ligação com o CaseBuilder
# ---------------------------------------------------------------------------

def _builder(isolate=True):
    b = object.__new__(CaseBuilder)
    b.data = {"texture": {"enabled": True, "settings": {"isolate_areas": isolate, "regions": list(REGIONS)}}}
    b.cp = {"post_repair_mesh": True, "post_remove_bad_vertices": True, "post_recalc_normals": True,
            "post_weld_close_vertices": True, "post_weld_tolerance_mm": 0.03}
    b.report = []
    b.progress = None
    b.log = b.report.append
    b._texture_geometry = lambda: (dict(OUTER), None, 0.8)
    return b


def test_builder_uses_work_mask_only_when_enabled():
    v, t = _heavy_shell(2)
    on = _builder(True)._texture_work_mask(v, t)
    assert on is not None and 0 < on.sum() < len(t)
    assert _builder(False)._texture_work_mask(v, t) is None


def test_builder_correction_reports_isolated_scope():
    v, t = _heavy_shell(2)
    b = _builder(True)
    nv, nt = b._correct_mesh_for_texture(v, t)
    assert any("só nas áreas texturizadas" in line for line in b.report)
    assert len(nt) == len(t)
    b2 = _builder(False)
    b2._correct_mesh_for_texture(v, t)
    assert not any("só nas áreas texturizadas" in line for line in b2.report)
