import math

from geometry.cad_model import build_cad_model, build_cad_export_v2, DeviceModel
from geometry.case_parameters import CaseParameters
from tests.fakes import FakeProject, FakeRect, FakeCircle


def make_project(**kwargs):
    return FakeProject(**kwargs)


def test_empty_project_produces_valid_device_and_no_objects():
    project = make_project()
    model = build_cad_model(project)

    assert model.device.is_valid()
    assert model.device.width_mm == 70.0
    assert model.device.height_mm == 150.0

    for face, objects in model.objects_by_face.items():
        assert objects == []


def test_camera_role_becomes_furo_passante_through_the_whole_back():
    project = make_project()
    camera = FakeCircle(x=10.0, y=0.0, radius=5.0, role="camera")
    project.add_object(camera, "Traseira")

    model = build_cad_model(project)
    cad_obj = model.objects_by_face["Traseira"][0]

    assert cad_obj.role == "camera"
    # Câmera e flash deixaram de ser "rebaixo": são furos passantes e
    # atravessam o fundo inteiro (profundidade = fundo + folga).
    assert cad_obj.operation == "furo_passante"
    assert cad_obj.depth_mm == model.case_parameters.back_thickness_mm
    # Círculo na Traseira: posição em X = u_mm (10 px * 1.0 escala)
    assert math.isclose(cad_obj.position_mm[0], 10.0)
    assert math.isclose(cad_obj.position_mm[2], -project.device_thickness_mm / 2.0)


def test_botao_power_becomes_furo_passante_through_side_wall():
    project = make_project()
    button = FakeRect(x=0.0, y=0.0, width=6.0, height=10.0, role="botao_power")
    project.add_object(button, "Direita")

    case_params = CaseParameters(wall_thickness_mm=1.7, clearance_mm=0.2)
    model = build_cad_model(project, case_params)
    cad_obj = model.objects_by_face["Direita"][0]

    assert cad_obj.operation == "furo_passante"
    # profundidade não veio do objeto (None) -> precisa atravessar a
    # FOLGA (clearance, entre a borda do aparelho e a parede real)
    # + a espessura da parede lateral -- não só a parede sozinha
    # (bug encontrado numa revisão: sem a folga, o furo não
    # alcançava a superfície externa real da capinha).
    assert cad_obj.depth_mm == 1.7 + 0.2
    # Direita: eixo normal é X, então size_x_mm deve ser a profundidade.
    assert cad_obj.size_mm[0] == 1.7 + 0.2


def test_traseira_furo_has_no_clearance_gap():
    """
    Na Traseira o aparelho encosta direto no fundo da capinha (sem
    folga na espessura, ver engine/case_builder.py) -- só nas 4 faces de borda a folga (clearance)
    existe entre a borda do aparelho e a parede real.
    """
    project = make_project()
    mic = FakeCircle(x=0.0, y=0.0, radius=1.0, role="furo_microfone")
    project.add_object(mic, "Traseira")

    case_params = CaseParameters(back_thickness_mm=1.1, clearance_mm=0.3)
    model = build_cad_model(project, case_params)
    cad_obj = model.objects_by_face["Traseira"][0]

    assert cad_obj.depth_mm == 1.1  # sem somar clearance_mm


def test_traseira_furo_uses_back_thickness_not_wall_thickness():
    project = make_project()
    mic = FakeCircle(x=0.0, y=0.0, radius=1.0, role="furo_microfone")
    project.add_object(mic, "Traseira")

    case_params = CaseParameters(wall_thickness_mm=1.7, back_thickness_mm=1.1)
    model = build_cad_model(project, case_params)
    cad_obj = model.objects_by_face["Traseira"][0]

    assert cad_obj.depth_mm == 1.1


def test_tolerance_grows_furo_passante_diameter_but_not_solido():
    project = make_project()
    hole = FakeCircle(x=0.0, y=0.0, radius=5.0, role="botao_generico")
    hole.tolerance_mm = 0.2
    project.add_object(hole, "Esquerda")

    # sem a margem de erro de perfuração, para isolar a tolerância
    model = build_cad_model(project, CaseParameters(hole_error_margin_mm=0.0))
    cad_obj = model.objects_by_face["Esquerda"][0]

    # diâmetro nominal 10mm + tolerância 0.2mm = 10.2mm -> raio 5.1mm
    assert math.isclose(cad_obj.radius_mm, 5.1)

    # com a margem padrão (0,2 mm por lado) o raio cresce mais 0,2
    model = build_cad_model(project)
    assert math.isclose(model.objects_by_face["Esquerda"][0].radius_mm, 5.3)


def test_personalizado_role_without_operation_is_not_cut():
    project = make_project()
    reference_point = FakeRect(x=0.0, y=0.0, width=2.0, height=2.0, role="personalizado")
    project.add_object(reference_point, "Traseira")

    model = build_cad_model(project)
    cad_obj = model.objects_by_face["Traseira"][0]

    assert cad_obj.operation == "nenhuma"


def test_build_cad_export_v2_has_expected_format_and_is_json_serializable():
    import json

    project = make_project()
    project.add_object(FakeCircle(role="flash"), "Traseira")

    data = build_cad_export_v2(project)

    assert data["format"] == "ucd_cad_export_v2"
    assert "device" in data
    assert "case_parameters" in data
    assert "objects" in data

    # Não deve levantar exceção: só tipos JSON puros (dict/list/str/
    # número/bool/None), nada de objetos Qt ou instâncias Python.
    json.dumps(data)


def test_export_v2_includes_resolved_case_corner_radius():
    """
    Evita a duplicação encontrada numa revisão: o raio de canto da
    capinha (quando não informado explicitamente) precisa vir
    RESOLVIDO no JSON, para o motor 3D nunca ter que
    reimplementar a regra "None = aparelho + parede".
    """
    project = make_project()
    case_params = CaseParameters(wall_thickness_mm=1.5, case_corner_radius_mm=None)

    data = build_cad_export_v2(project, case_params)

    assert data["case_parameters"]["case_corner_radius_mm"] is None
    assert data["case_parameters"]["resolved_case_corner_radius_mm"] == (
        project.device_corner_radius_mm + 1.5
    )


def test_backward_compatible_project_without_case_parameters_field():
    """Projeto antigo (sem o campo case_parameters no dict salvo)."""
    project = make_project()
    del project.case_parameters  # simula ausência total do atributo

    model = build_cad_model(project, case_parameters=CaseParameters.from_dict({}))
    assert model.case_parameters.wall_thickness_mm == CaseParameters().wall_thickness_mm
