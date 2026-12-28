from geometry.case_parameters import CaseParameters


def test_defaults_are_sane():
    params = CaseParameters()
    assert params.wall_thickness_mm > 0
    assert params.back_thickness_mm > 0
    assert params.clearance_mm >= 0
    assert params.case_corner_radius_mm is None
    assert params.cutter_margin_mm > 0


def test_from_dict_empty_uses_defaults():
    params = CaseParameters.from_dict({})
    defaults = CaseParameters()
    assert params.to_dict() == defaults.to_dict()


def test_from_dict_none_uses_defaults():
    params = CaseParameters.from_dict(None)
    defaults = CaseParameters()
    assert params.to_dict() == defaults.to_dict()


def test_from_dict_partial_keeps_unspecified_defaults():
    params = CaseParameters.from_dict({"wall_thickness_mm": 2.0})
    assert params.wall_thickness_mm == 2.0
    assert params.back_thickness_mm == CaseParameters().back_thickness_mm


def test_from_dict_ignores_unknown_future_fields():
    # Simula um .ucdproj salvo por uma versão FUTURA com um campo
    # que esta versão ainda não conhece: não deve quebrar.
    params = CaseParameters.from_dict({
        "wall_thickness_mm": 1.8,
        "campo_que_ainda_nao_existe": 999,
    })
    assert params.wall_thickness_mm == 1.8


def test_round_trip_to_dict_from_dict():
    original = CaseParameters(wall_thickness_mm=2.2, clearance_mm=0.3, case_corner_radius_mm=5.0)
    restored = CaseParameters.from_dict(original.to_dict())
    assert restored.to_dict() == original.to_dict()


def test_resolved_case_corner_radius_defaults_to_device_plus_wall():
    params = CaseParameters(wall_thickness_mm=1.5, case_corner_radius_mm=None)
    assert params.resolved_case_corner_radius_mm(6.0) == 7.5


def test_resolved_case_corner_radius_respects_explicit_value():
    params = CaseParameters(wall_thickness_mm=1.5, case_corner_radius_mm=3.0)
    assert params.resolved_case_corner_radius_mm(6.0) == 3.0


def test_negative_clearance_is_clamped_to_zero():
    params = CaseParameters(clearance_mm=-1.0)
    assert params.clearance_mm == 0.0


def test_cutter_margin_is_configurable_and_persists():
    params = CaseParameters(cutter_margin_mm=2.5)
    restored = CaseParameters.from_dict(params.to_dict())
    assert restored.cutter_margin_mm == 2.5


def test_negative_cutter_margin_is_clamped_to_zero():
    params = CaseParameters(cutter_margin_mm=-3.0)
    assert params.cutter_margin_mm == 0.0


def test_post_processing_defaults_round_trip_and_legacy():
    from geometry.case_parameters import CaseParameters

    p = CaseParameters()
    assert p.post_repair_mesh and p.post_remove_bad_vertices and p.post_recalc_normals
    # Bevel de acabamento e Suavizar foram removidos da exportação.
    assert not hasattr(p, "post_smooth") and not hasattr(p, "post_finish_bevel")
    data = p.to_dict()
    assert "post_smooth" not in data and "post_finish_bevel" not in data and "post_bevel_mm" not in data

    custom = CaseParameters(post_repair_mesh=False)
    assert CaseParameters.from_dict(custom.to_dict()).post_repair_mesh is False

    # projeto antigo (com campos removidos ou sem campos) continua carregando
    legacy = CaseParameters.from_dict({"wall_thickness_mm": 2.0, "post_smooth": False,
                                       "post_finish_bevel": True, "post_bevel_mm": 0.5})
    assert legacy.post_repair_mesh and legacy.wall_thickness_mm == 2.0


# ------------------------------------------------------------
# Preferências de exportação guardadas no projeto
# ------------------------------------------------------------

def test_sanitize_export_settings():
    from geometry.export_settings import sanitize_export_settings

    d = sanitize_export_settings(None)
    assert d["format"] == "stl" and d["folder"] == "" and d["export_cutters"] is False
    assert d["cutter_roles_unchecked"] == []

    good = sanitize_export_settings({
        "format": "json", "folder": "C:/x", "export_cutters": 1,
        "cutter_roles_unchecked": ["camera", "camera", 3, ""], "open_blender": True,
    })
    # "open_blender" (de projetos antigos) é simplesmente ignorado
    assert good == {
        "format": "json", "folder": "C:/x", "export_cutters": True,
        "cutter_roles_unchecked": ["camera"],
    }
    # formatos que deixaram de existir (.blend e .py) voltam ao padrão (STL)
    for removed in ("blend", "py"):
        assert sanitize_export_settings({"format": removed})["format"] == "stl"

    bad = sanitize_export_settings({"format": "exe", "folder": 5, "cutter_roles_unchecked": "x"})
    assert bad == sanitize_export_settings(None)


def test_project_round_trips_export_settings_and_case_parameters(tmp_path):
    try:
        from project.project import Project
    except ImportError:      # sem PySide6 neste ambiente
        return

    p = Project()
    p.mark_clean()
    p.set_export_settings(p.get_export_settings())        # nada mudou
    assert not p.is_dirty

    p.set_export_settings({"format": "json", "folder": "/tmp/saida",
                           "export_cutters": True, "cutter_roles_unchecked": ["flash"]})
    assert p.is_dirty
    p.set_case_parameters({"wall_thickness_mm": 2.2, "post_repair_mesh": False})

    path = str(tmp_path / "t.ucdproj")
    p.save_to_file(path)
    assert not p.is_dirty

    q = Project.load_from_file(path)
    assert q.get_export_settings()["format"] == "json"
    assert q.get_export_settings()["folder"] == "/tmp/saida"
    assert q.get_export_settings()["cutter_roles_unchecked"] == ["flash"]
    assert q.get_case_parameters()["wall_thickness_mm"] == 2.2
    assert q.get_case_parameters()["post_repair_mesh"] is False


def test_batch_cutters_is_on_by_default():
    assert CaseParameters().batch_cutters is True
    # Projeto antigo, salvo sem o campo, também nasce ligado.
    assert CaseParameters.from_dict({"wall_thickness_mm": 1.8}).batch_cutters is True
    assert CaseParameters.from_dict(None).batch_cutters is True


def test_batch_cutters_roundtrip_and_old_mode_choice():
    params = CaseParameters(batch_cutters=False)
    data = params.to_dict()
    assert data["batch_cutters"] is False
    assert CaseParameters.from_dict(data).batch_cutters is False
    assert CaseParameters.from_dict({"batch_cutters": True}).batch_cutters is True


def test_restore_floor_is_on_by_default_and_roundtrips():
    assert CaseParameters().restore_floor_after_side_cutters is True
    assert CaseParameters.from_dict({"wall_thickness_mm": 1.8}).restore_floor_after_side_cutters is True
    off = CaseParameters(restore_floor_after_side_cutters=False).to_dict()
    assert off["restore_floor_after_side_cutters"] is False
    assert CaseParameters.from_dict(off).restore_floor_after_side_cutters is False


def test_restore_lip_is_on_by_default_and_roundtrips():
    assert CaseParameters().restore_lip_after_side_cutters is True
    assert CaseParameters.from_dict({"wall_thickness_mm": 1.8}).restore_lip_after_side_cutters is True
    off = CaseParameters(restore_lip_after_side_cutters=False).to_dict()
    assert off["restore_lip_after_side_cutters"] is False
    assert CaseParameters.from_dict(off).restore_lip_after_side_cutters is False
