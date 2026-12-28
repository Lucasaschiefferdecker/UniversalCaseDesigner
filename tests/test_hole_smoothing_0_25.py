"""
Suavização POR FURO (campo "suavizacao_furo_mm" do objeto).

Cada furo/rebaixo segue por padrão o valor global ("Suavização dos furos",
case_parameters["cutout_bevel_mm"]); um valor próprio no objeto (0 = boca
reta) substitui o global só naquele furo. Roda sem PySide6/bpy (tests/fakes.py).
"""

import pytest

from engine.cutters import cutter_from_object
from geometry.cad_model import build_cad_export_v2
from tests.fakes import FakeCircle, FakeProject, FakeRect


def _project(**objs):
    project = FakeProject()
    project.add_object(objs["a"], "Traseira")
    return project


def _export_objects(project):
    data = build_cad_export_v2(project)
    return data, [o for face in data["objects"].values() for o in face]


def _mouth_extent(data, obj):
    """Maior largura (eixo X) do cutter: a boca afunilada é a parte mais larga."""
    verts, _ = cutter_from_object(obj, data["case_parameters"], data["device"])
    return float(verts[:, 0].max() - verts[:, 0].min())


def test_default_follows_global_and_export_has_no_override_key():
    camera = FakeCircle(x=0.0, y=-30.0, radius=6.0, role="camera")
    assert camera.suavizacao_furo_mm is None
    assert camera.get_properties()["suavizacao_furo_mm"] is None

    data, objs = _export_objects(_project(a=camera))
    assert "cutout_bevel_mm" not in objs[0]


def test_override_is_exported_and_zero_is_kept():
    camera = FakeCircle(x=0.0, y=-30.0, radius=6.0, role="camera")
    camera.suavizacao_furo_mm = 0.0
    _, objs = _export_objects(_project(a=camera))
    assert objs[0]["cutout_bevel_mm"] == 0.0

    camera.suavizacao_furo_mm = 0.9
    _, objs = _export_objects(_project(a=camera))
    assert objs[0]["cutout_bevel_mm"] == 0.9


def test_engine_uses_per_hole_value_over_global():
    camera = FakeCircle(x=0.0, y=-30.0, radius=6.0, role="camera")
    data, objs = _export_objects(_project(a=camera))
    data["case_parameters"]["cutout_bevel_mm"] = 0.8

    follows_global = _mouth_extent(data, objs[0])

    disabled = dict(objs[0], cutout_bevel_mm=0.0)
    bigger = dict(objs[0], cutout_bevel_mm=1.6)

    straight = _mouth_extent(data, disabled)
    wide = _mouth_extent(data, bigger)

    # 0 = boca reta: só o diâmetro nominal; global 0,8 alarga a boca; 1,6 alarga mais.
    assert abs(straight - 12.4) < 1e-6   # 12,0 desenhado + 2 x 0,2 de margem de erro de perfuração
    assert follows_global > straight + 1.0
    assert wide > follows_global + 1.0


def test_engine_per_hole_value_only_affects_that_hole():
    a = FakeCircle(x=0.0, y=-30.0, radius=6.0, role="camera")
    b = FakeCircle(x=20.0, y=-30.0, radius=6.0, role="camera")
    a.suavizacao_furo_mm = 0.0
    project = FakeProject()
    project.add_object(a, "Traseira")
    project.add_object(b, "Traseira")
    data, objs = _export_objects(project)
    data["case_parameters"]["cutout_bevel_mm"] = 0.8

    by_uuid = {o["uuid"]: o for o in objs}
    straight = _mouth_extent(data, by_uuid[a.object_id])
    follows = _mouth_extent(data, by_uuid[b.object_id])
    assert straight < follows - 1.0


def test_rect_hole_override_flows_to_export():
    rect = FakeRect(x=0.0, y=0.0, width=20.0, height=8.0, role="botao_power")
    rect.suavizacao_furo_mm = 0.3
    project = FakeProject()
    project.add_object(rect, "Direita")
    data = build_cad_export_v2(project)
    obj = data["objects"]["Direita"][0]
    assert obj["cutout_bevel_mm"] == 0.3


def test_capture_and_apply_state_roundtrip_for_undo():
    pytest.importorskip("PySide6")    # commands/undo_commands.py usa QUndoCommand

    from commands.undo_commands import apply_object_state, capture_state

    camera = FakeCircle(x=1.0, y=2.0, radius=5.0, role="camera")
    old = capture_state(camera)
    assert old["suavizacao_furo_mm"] is None

    new = dict(old, suavizacao_furo_mm=0.0)
    apply_object_state(camera, new)
    assert camera.suavizacao_furo_mm == 0.0

    apply_object_state(camera, old)
    assert camera.suavizacao_furo_mm is None
