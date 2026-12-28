from geometry.export_validation import validate_export_readiness, calculate_effective_geometry
from geometry.case_parameters import CaseParameters
from tests.fakes import FakeProject, FakeRect, FakeCircle


# ------------------------------------------------------------
# calculate_effective_geometry
# ------------------------------------------------------------

def test_tolerance_grows_furo_passante():
    assert calculate_effective_geometry(10.0, 0.2, "furo_passante") == 10.2


def test_tolerance_grows_rebaixo():
    assert calculate_effective_geometry(10.0, 0.2, "rebaixo") == 10.2


def test_tolerance_ignored_for_solido():
    assert calculate_effective_geometry(10.0, 0.2, "solido") == 10.0


def test_tolerance_ignored_for_gravura():
    assert calculate_effective_geometry(10.0, 0.2, "gravura") == 10.0


def test_zero_tolerance_is_noop():
    assert calculate_effective_geometry(10.0, 0.0, "furo_passante") == 10.0


# ------------------------------------------------------------
# validate_export_readiness
# ------------------------------------------------------------

def test_valid_empty_device_has_no_errors():
    project = FakeProject()
    assert validate_export_readiness(project) == []


def test_zero_device_dimensions_is_rejected():
    project = FakeProject(device_width_mm=0.0)
    errors = validate_export_readiness(project)
    assert any("dimensões" in msg.lower() for msg in errors)


def test_impossible_corner_radius_is_rejected():
    project = FakeProject(device_width_mm=10.0, device_height_mm=100.0, device_corner_radius_mm=8.0)
    errors = validate_export_readiness(project)
    assert any("raio de canto" in msg.lower() for msg in errors)


def test_impossible_case_corner_radius_is_rejected():
    """
    Mesmo com o raio do APARELHO válido, um raio de canto da
    CAPINHA explicitamente grande demais (maior que a metade do
    lado externo já somando parede+folga) também precisa ser
    rejeitado -- não só o raio do aparelho.
    """

    project = FakeProject(
        device_width_mm=10.0, device_height_mm=100.0, device_corner_radius_mm=1.0
    )
    case_params = CaseParameters(
        wall_thickness_mm=0.5, clearance_mm=0.1, case_corner_radius_mm=20.0
    )
    errors = validate_export_readiness(project, case_params)
    assert any("raio de canto da capinha" in msg.lower() for msg in errors)


def test_depth_greater_than_device_thickness_is_rejected():
    project = FakeProject(device_thickness_mm=8.0)
    obj = FakeCircle(role="camera")
    obj.depth_mm = 20.0
    project.add_object(obj, "Traseira")
    errors = validate_export_readiness(project)
    assert any("Profundidade" in msg for msg in errors)


def test_negative_tolerance_is_rejected():
    project = FakeProject()
    obj = FakeCircle(role="camera")
    obj.tolerance_mm = -0.1
    project.add_object(obj, "Traseira")
    errors = validate_export_readiness(project)
    assert any("Tolerância negativa" in msg for msg in errors)


def test_degenerate_rectangle_is_rejected():
    project = FakeProject()
    obj = FakeRect(width=0.0, height=10.0)
    project.add_object(obj, "Traseira")
    errors = validate_export_readiness(project)
    assert any("Dimensão degenerada" in msg for msg in errors)


def test_degenerate_circle_is_rejected():
    project = FakeProject()
    obj = FakeCircle(radius=0.0)
    project.add_object(obj, "Traseira")
    errors = validate_export_readiness(project)
    assert any("Raio degenerado" in msg for msg in errors)


def test_unknown_role_is_rejected():
    project = FakeProject()
    obj = FakeCircle()
    obj.object_role = "papel_que_nao_existe"
    project.add_object(obj, "Traseira")
    errors = validate_export_readiness(project)
    assert any("Papel funcional desconhecido" in msg for msg in errors)
