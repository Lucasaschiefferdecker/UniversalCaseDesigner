"""Item 1 do documento: redução de escala dinâmica dos suportes exportados (% da margem de corte)."""

import numpy as np
import pytest

import engine
from engine import cutters as ct
from engine.stl_io import to_stl_bytes  # noqa: F401  (garante o módulo)
from geometry.case_parameters import CaseParameters
from geometry.cad_model import build_cad_export_v2
from geometry import cutter_export as cx
from tests.test_cutter_export import make_project


def box(w, h, length, axis="Z"):
    xs = np.array([-w / 2, w / 2])
    ys = np.array([-h / 2, h / 2])
    zs = np.array([-length / 2, length / 2])
    pts = np.array([[x, y, z] for x in xs for y in ys for z in zs])
    return pts


def extent(v, k):
    return float(v[:, k].max() - v[:, k].min())


def test_defaults_and_persistence():
    p = CaseParameters()
    assert p.support_shrink_percent == 80.0
    assert CaseParameters.from_dict(CaseParameters(support_shrink_percent=35).to_dict()).support_shrink_percent == 35
    assert CaseParameters(support_shrink_percent=500).support_shrink_percent == 100.0
    assert CaseParameters(support_shrink_percent=-3).support_shrink_percent == 0.0
    assert CaseParameters.from_dict({}).support_shrink_percent == 80.0          # projetos antigos


def test_zero_percent_disables():
    v = box(10, 10, 4)
    assert np.array_equal(ct.shrink_support_mesh(v, "Z", 1.0, 0.0), v)
    assert np.array_equal(ct.shrink_support_mesh(v, "Z", 0.0, 80.0), v)


def test_inset_is_percent_of_margin_per_side_and_axis_is_kept():
    v = box(10, 6, 4)
    out = ct.shrink_support_mesh(v, "Z", 1.0, 80.0)
    assert extent(out, 0) == pytest.approx(10 - 2 * 0.8)
    assert extent(out, 1) == pytest.approx(6 - 2 * 0.8)
    assert extent(out, 2) == pytest.approx(4)                        # comprimento do eixo não muda
    assert out[:, :2].mean(axis=0) == pytest.approx(v[:, :2].mean(axis=0))   # continua centrado


def test_dynamic_scale_depends_on_size_and_never_collapses():
    big = ct.shrink_support_mesh(box(20, 20, 4), "Z", 1.0, 80.0)
    small = ct.shrink_support_mesh(box(2.0, 2.0, 4), "Z", 1.0, 80.0)   # recuo de 1,6 mm tiraria 80% do tamanho
    assert extent(big, 0) == pytest.approx(20 - 1.6)
    assert extent(small, 0) == pytest.approx(1.0)                      # piso de 50%: a peça não some
    for axis, k in (("X", 0), ("Y", 1)):
        out = ct.shrink_support_mesh(box(10, 10, 10), axis, 1.0, 100.0)
        assert extent(out, k) == pytest.approx(10)                     # o eixo do furo nunca é reduzido


def test_exported_supports_are_smaller_than_case_cutters():
    data = build_cad_export_v2(make_project(), CaseParameters(support_shrink_percent=80.0))
    sel = cx.select_cutters(data, ["camera"])
    files = {s["uuid"]: s["filename"] for s in sel}
    from engine.case_builder import build_cutter_meshes
    raw = build_cutter_meshes(data, files.keys())
    shrunk = build_cutter_meshes(data, files.keys(), for_support=True)
    assert raw.keys() == shrunk.keys() and raw
    for uid in raw:
        rv, rt = raw[uid]
        sv, st = shrunk[uid]
        assert np.array_equal(rt, st)                                  # mesma malha (só muda a escala)
        assert extent(sv, 0) == pytest.approx(extent(rv, 0) - 2 * 0.8, abs=1e-6)
        assert extent(sv, 1) == pytest.approx(extent(rv, 1) - 2 * 0.8, abs=1e-6)
        assert extent(sv, 2) == pytest.approx(extent(rv, 2), abs=1e-6)  # câmera na traseira: eixo Z


def test_percent_zero_exports_exact_cutter():
    from engine.case_builder import build_cutter_meshes
    project = make_project()
    data = build_cad_export_v2(project, CaseParameters(support_shrink_percent=0.0, support_print_orient=False))
    files = {s["uuid"]: s["filename"] for s in cx.select_cutters(data, ["camera"])}
    raw = build_cutter_meshes(data, files.keys())
    same = build_cutter_meshes(data, files.keys(), for_support=True)
    assert raw and all(np.array_equal(raw[u][0], same[u][0]) for u in raw)


def test_case_cutters_ignore_the_support_setting():
    """Sem for_support (o que a capinha usa) o valor configurado nunca interfere na geometria."""
    from engine.case_builder import build_cutter_meshes
    project = make_project()
    d80 = build_cad_export_v2(project, CaseParameters(support_shrink_percent=80.0))
    d0 = build_cad_export_v2(project, CaseParameters(support_shrink_percent=0.0))
    files = {s["uuid"]: s["filename"] for s in cx.select_cutters(d80, ["camera"])}
    a, b = build_cutter_meshes(d80, files.keys()), build_cutter_meshes(d0, files.keys())
    assert a and all(np.array_equal(a[u][0], b[u][0]) for u in a)


def test_generate_cutter_stls_uses_support_scale():
    project = make_project()
    d80 = build_cad_export_v2(project, CaseParameters(support_shrink_percent=80.0))
    d0 = build_cad_export_v2(project, CaseParameters(support_shrink_percent=0.0))
    files = {s["uuid"]: s["filename"] for s in cx.select_cutters(d80, ["camera"])}
    shrunk, exact = engine.generate_cutter_stls(d80, files), engine.generate_cutter_stls(d0, files)
    assert shrunk.keys() == exact.keys() and shrunk
    assert all(shrunk[k] != exact[k] for k in shrunk)
