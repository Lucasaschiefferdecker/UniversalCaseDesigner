import json
import os

import pytest

from geometry import background_export as bgx
from tests.fakes import FakeProject, FakeCircle, FakeRect


def make_project():
    project = FakeProject()
    project.add_object(FakeCircle(x=5.0, y=-30.0, radius=4.0, role="camera"), "Traseira")
    project.add_object(FakeRect(x=0.0, y=0.0, width=8.0, height=15.0, role="botao_power"), "Direita")
    return project


class _FakeResult:
    report = ["linha de relatório"]

    def to_stl_bytes(self):
        return b"STL-DO-MOTOR-PYTHON"


@pytest.fixture
def fake_engine(monkeypatch):
    """Motor Python de mentira (o manifold3d real pode não estar instalado)."""
    import engine

    calls = []

    def fake_build_case(data, *a, **k):
        calls.append(data)
        return _FakeResult()

    monkeypatch.setattr(engine, "build_case", fake_build_case)
    return calls


def test_formats_are_only_stl_and_json():
    assert bgx.FORMATS == ("stl", "json")
    assert not hasattr(bgx, "find_blender")
    assert not hasattr(bgx, "needs_blender")


def test_stl_is_written_from_viewer_model_without_rebuilding(tmp_path, fake_engine):
    out = tmp_path / "out"
    res = bgx.export_3d(make_project(), "stl", str(out), base_name="capa", model_stl=b"STL-DO-3D-VIEWER")
    assert res.path == str(out / "capa.stl")
    assert open(res.path, "rb").read() == b"STL-DO-3D-VIEWER"
    assert os.listdir(out) == ["capa.stl"]          # sem .tmp nem temporários
    assert fake_engine == []                         # o motor NUNCA recria a capinha na exportação


def test_stl_without_viewer_model_fails_and_never_builds(tmp_path, fake_engine):
    out = tmp_path / "out"
    with pytest.raises(bgx.ExportError) as e:
        bgx.export_3d(make_project(), "stl", str(out))
    assert "3D Viewer" in str(e.value)
    assert not any(out.iterdir())
    assert fake_engine == []


def test_invalid_project_and_format(tmp_path):
    bad = FakeProject()
    bad.add_object(FakeCircle(x=0.0, y=0.0, radius=-1.0, role="camera"), "Traseira")
    with pytest.raises(ValueError):
        bgx.export_3d(bad, "json", str(tmp_path))
    for removed in ("obj", "blend", "py"):
        with pytest.raises(ValueError):
            bgx.export_3d(make_project(), removed, str(tmp_path))


def test_cancel(tmp_path, fake_engine):
    out = tmp_path / "o"
    with pytest.raises(bgx.ExportError):
        bgx.export_3d(make_project(), "stl", str(out), cancel_check=lambda: True, model_stl=b"X")
    assert not any(out.iterdir())


def test_json_writes_cad_data(tmp_path):
    res = bgx.export_3d(make_project(), bgx.FORMAT_JSON, str(tmp_path / "saida"), base_name="Minha Capa")
    assert res.format == bgx.FORMAT_JSON
    assert res.path.endswith("Minha Capa.json")
    assert os.listdir(tmp_path / "saida") == ["Minha Capa.json"]
    data = json.load(open(res.path, encoding="utf-8"))
    assert isinstance(data, dict) and data


def test_safe_base_name():
    assert bgx.safe_base_name("Minha/Capa:*?") == "MinhaCapa"
    assert bgx.safe_base_name("///") == "capinha"
