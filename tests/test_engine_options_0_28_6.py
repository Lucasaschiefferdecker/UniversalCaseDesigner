"""0_28_6: opções técnicas da malha da texturização viraram globais (texture_engine/engine_options.py)."""

import os

import pytest

from settings_manager import AppSettings
from texture_engine import engine_options as eo
from texture_engine.depth import sanitize_settings


@pytest.fixture(autouse=True)
def _clean():
    eo.configure()
    yield
    eo.configure()


def test_without_configure_project_values_rule():
    assert eo.current() == {}
    project = sanitize_settings({"surface_mapping": False, "isolate_areas": False})
    merged = eo.overlay(project)
    assert merged["surface_mapping"] is False and merged["isolate_areas"] is False
    assert eo.option("surface_mapping", project) is False and eo.option("seam_blend") is True


def test_configure_overrides_project_and_defaults_are_all_on():
    app = AppSettings()
    for field in eo.FIELD_TO_KEY:
        assert getattr(app, field) is True
    app.texture_seam_blend = False
    app.texture_geodesic = False
    eo.configure(app)
    project = sanitize_settings({"seam_blend": True, "geodesic_displacement": True, "surface_mapping": False})
    merged = eo.overlay(project)
    assert merged["seam_blend"] is False and merged["geodesic_displacement"] is False
    assert merged["surface_mapping"] is True                # o global (ligado) vence o valor antigo do projeto
    assert eo.option("geodesic_displacement", project) is False
    assert set(eo.current()) == set(eo.KEYS)


def test_reaches_subprocess_through_environment():
    eo.configure(seam_blend=False)
    assert "UCD_TEX_OPTS" in os.environ
    assert eo.current() == {"seam_blend": False}
    eo.configure()
    assert "UCD_TEX_OPTS" not in os.environ and eo.current() == {}


def test_broken_environment_is_ignored():
    os.environ["UCD_TEX_OPTS"] = "{nao json"
    assert eo.current() == {}
    os.environ["UCD_TEX_OPTS"] = "[1,2]"
    assert eo.current() == {}


def test_app_settings_roundtrip(tmp_path):
    from settings_manager import load_app_settings
    app = AppSettings()
    app.texture_geodesic = False
    path = str(tmp_path / "app_settings.json")
    app.save(path)
    again = load_app_settings(path)
    assert again.texture_geodesic is False and again.texture_seam_blend is True


def test_old_settings_file_without_new_fields_loads_with_defaults(tmp_path):
    from settings_manager import load_app_settings
    path = tmp_path / "app_settings.json"
    path.write_text('{"language": "pt-BR", "texture_use_disk": true}', encoding="utf-8")
    app = load_app_settings(str(path))
    assert all(getattr(app, f) is True for f in eo.FIELD_TO_KEY)
