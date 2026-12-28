"""Melhorias 0.25: medidas padrão, otimização de furos, automações e cotas (lógica sem Qt)."""
import json
import math
import os

import pytest

from geometry import cad_automation as auto
from geometry.cad_model import build_cad_export_v2, build_cad_model
from geometry.case_parameters import CaseParameters
from geometry.default_sizes import (
    DEFAULT_SIZES,
    ensure_default_sizes_file,
    load_default_sizes,
    sanitize_default_sizes,
)
from geometry.measurements import Box, compute_dimensions, displacement_for_edit
from objects.roles import ROLES, get_role_info
from settings_manager import AppSettings
from tests.fakes import FakeCircle, FakeProject, FakeRect


# ---------------------------------------------------------------- papéis
def test_roles_updated():
    assert "logo_gravura" not in ROLES
    assert "conector_v8" in ROLES
    assert get_role_info("camera")["operation"] == "furo_passante"
    assert get_role_info("flash")["operation"] == "furo_passante"


# ---------------------------------------------------------------- json
def test_default_sizes_file_is_recreated_and_sanitized(tmp_path):
    path = str(tmp_path / "medidas_padrao.json")
    assert not os.path.exists(path)
    ensure_default_sizes_file(path)
    assert json.load(open(path, encoding="utf-8"))["conectores"]["conector_usb_c"]["largura_mm"] == 12.8

    open(path, "w").write("{quebrado")
    assert load_default_sizes(path)["microfone"]["raio_mm"] == DEFAULT_SIZES["microfone"]["raio_mm"]
    assert json.load(open(path, encoding="utf-8"))["versao"] == 1   # recriado

    bad = sanitize_default_sizes({"microfone": {"raio_mm": -3}, "conectores": {"conector_v8": {"largura_mm": "x"}}})
    assert bad["microfone"]["raio_mm"] == 0.75
    assert bad["conectores"]["conector_v8"]["largura_mm"] == 11.0


# ---------------------------------------------------------------- otimização
SIZES = sanitize_default_sizes(None)


def _model(project, **params):
    return build_cad_model(project, CaseParameters(**params), SIZES)


def test_connector_is_optimized_keeping_orientation():
    project = FakeProject()
    project.add_object(FakeRect(x=0, y=0, width=9.0, height=3.0, role="conector_usb_c"), "Inferior")
    cad = _model(project).objects_by_face["Inferior"][0]
    # Inferior: X = u (lado maior do desenho continua na horizontal), Z = v
    assert math.isclose(cad.size_mm[0], 12.8) and math.isclose(cad.size_mm[2], 6.9)
    assert math.isclose(cad.corner_radius_mm, 3.0)

    off = _model(project, optimize_connectors=False).objects_by_face["Inferior"][0]
    assert off.corner_radius_mm != 3.0


def test_v8_uses_its_own_size():
    project = FakeProject()
    project.add_object(FakeRect(x=0, y=0, width=7.5, height=2.9, role="conector_v8"), "Inferior")
    cad = _model(project).objects_by_face["Inferior"][0]
    assert math.isclose(cad.corner_radius_mm, 1.5)


def test_microphone_is_standardized_and_egg_shaped_on_walls():
    project = FakeProject()
    project.add_object(FakeCircle(x=-20, y=0, radius=4.0, role="furo_microfone"), "Inferior")
    project.add_object(FakeCircle(x=0, y=10, radius=9.0, role="furo_microfone"), "Direita")
    project.add_object(FakeCircle(x=0, y=0, radius=9.0, role="furo_microfone"), "Traseira")
    model = _model(project, microphone_compression_pct=20.0)

    inf = model.objects_by_face["Inferior"][0]
    assert math.isclose(inf.radius_mm, 0.75)
    assert inf.cutter_scale == (0.8, 1.0, 1.0)          # estreita em X, Z inteiro

    right = model.objects_by_face["Direita"][0]
    assert math.isclose(right.radius_mm, 0.75)
    assert right.cutter_scale == (1.0, 0.8, 1.0)        # estreita em Y, Z inteiro

    back = model.objects_by_face["Traseira"][0]
    assert math.isclose(back.radius_mm, 0.75)
    assert back.cutter_scale == (1.0, 1.0, 1.0)         # tampa: círculo

    data = build_cad_export_v2(project, CaseParameters(), SIZES)
    assert math.isclose(data["objects"]["Inferior"][0]["cutter_scale"]["x"], 0.3)   # padrão 70 %
    assert "cutter_scale" not in data["objects"]["Traseira"][0]


def test_microphone_untouched_when_option_off():
    project = FakeProject()
    project.add_object(FakeCircle(x=0, y=0, radius=4.0, role="furo_microfone"), "Inferior")
    cad = _model(project, optimize_microphones=False).objects_by_face["Inferior"][0]
    # sem otimização o microfone é só o furo desenhado + a margem de erro de perfuração (0,2)
    assert math.isclose(cad.radius_mm, 4.0 + CaseParameters().hole_error_margin_mm)
    assert cad.cutter_scale == (1.0, 1.0, 1.0)


def test_defaults_are_all_on_and_old_projects_inherit_them():
    cp = CaseParameters.from_dict({})
    assert cp.optimize_connectors and cp.optimize_microphones
    assert cp.microphone_compression_pct == 70.0
    # projeto antigo (sem marcador de versão) NÃO reaproveita o valor da semântica antiga
    legacy = CaseParameters.from_dict({"microphone_compression_pct": 90.0})
    assert legacy.microphone_compression_pct == 70.0
    new = CaseParameters.from_dict(CaseParameters(microphone_compression_pct=40.0).to_dict())
    assert new.microphone_compression_pct == 40.0
    assert cp.clearance_mm == 0.0


# ---------------------------------------------------------------- automações
def test_new_project_objects_follow_settings():
    s = AppSettings()
    specs = auto.new_project_specs(77.0, 162.0, 8.0, s)
    assert [o["role"] for o in specs["Traseira"]] == ["camera"]
    roles = [o["role"] for o in specs["Direita"]]
    assert roles == ["botao_power", "botao_volume", "botao_volume"]
    p, v1, v2 = specs["Direita"]
    assert p["v_mm"] > v1["v_mm"] > v2["v_mm"]            # volumes ABAIXO do power
    assert v1["v_mm"] + 5 < p["v_mm"] - 4.5               # sem sobrepor

    s.cad_start_power_button = False
    s.cad_start_with_camera = False
    specs = auto.new_project_specs(77.0, 162.0, 8.0, s)
    assert specs["Traseira"] == []
    assert [o["role"] for o in specs["Direita"]] == ["botao_volume", "botao_volume"]


def test_connector_centering_rules():
    s = AppSettings()
    assert auto.should_center_connector("Inferior", "conector_usb_c", s, [])
    assert not auto.should_center_connector("Inferior", "conector_usb_c", s, ["conector_v8"])
    assert not auto.should_center_connector("Superior", "conector_usb_c", s, [])
    spec = auto.connector_spec("conector_v8", s)
    assert (spec["width_mm"], spec["height_mm"]) == (7.5, 2.9)       # tamanho REAL, não o do json
    s.cad_auto_center_connector = False
    assert not auto.should_center_connector("Inferior", "conector_usb_c", s, [])


def test_companions_side_by_side_and_not_duplicated():
    s = AppSettings()
    specs = auto.companion_specs(0.0, 8.94, 77.0, s, SIZES, [])
    by_role = {x["role"]: x for x in specs}
    assert by_role["furo_alto_falante"]["u_mm"] > 0 > by_role["furo_microfone"]["u_mm"]
    assert by_role["furo_microfone"]["radius_mm"] == 0.75           # tamanho do json
    assert auto.companion_specs(0.0, 8.94, 77.0, s, SIZES, ["furo_alto_falante", "furo_microfone"]) == []
    s.cad_auto_speaker = False
    assert [x["role"] for x in auto.companion_specs(0.0, 8.94, 77.0, s, SIZES, [])] == ["furo_microfone"]


# ---------------------------------------------------------------- cotas
def test_dimensions_and_edit():
    guide = Box(None, 0, 0, 100, 50)
    a, b = Box("a", 10, 20, 20, 30), Box("b", 40, 22, 50, 28)
    dims = {d.key: d for d in compute_dimensions([a, b], guide)}
    ab = dims[("x", "a", "b")]
    assert math.isclose(ab.value_mm, 20.0) and ab.mover == "b"
    assert displacement_for_edit(ab, 25.0) == (5.0, 0.0)
    assert math.isclose(dims[("x", "L", "a")].value_mm, 10.0)
    right = dims[("x", "b", "R")]
    assert displacement_for_edit(right, 45.0) == (5.0, 0.0)          # folga à direita menor => b vai p/ direita
    assert displacement_for_edit(ab, -4.0)[0] == -20.0               # nunca abaixo de 0 mm
