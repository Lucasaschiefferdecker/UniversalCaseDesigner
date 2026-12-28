import os
import zipfile

import pytest

from geometry import background_export as bgx
from geometry import cutter_export as cx
from geometry.cad_model import build_cad_export_v2
from tests.fakes import FakeProject, FakeCircle, FakeRect
from tests.test_background_export import fake_engine  # noqa: F401  (fixture)


def make_project():
    project = FakeProject()
    project.add_object(FakeCircle(x=5.0, y=-30.0, radius=4.0, role="camera"), "Traseira")
    project.add_object(FakeCircle(x=-5.0, y=-30.0, radius=4.0, role="camera"), "Traseira")
    project.add_object(FakeRect(x=0.0, y=0.0, width=8.0, height=15.0, role="botao_power"), "Direita")
    return project


def test_detect_groups_counts_by_role():
    data = build_cad_export_v2(make_project())
    groups = {g["role"]: g for g in cx.detect_cutter_groups(data)}
    assert groups["camera"]["count"] == 2
    assert groups["botao_power"]["count"] == 1
    assert groups["camera"]["label"]


def test_select_cutters_filters_roles_and_names_are_unique():
    data = build_cad_export_v2(make_project())
    sel = cx.select_cutters(data, ["camera"])
    assert len(sel) == 2
    assert len({s["filename"] for s in sel}) == 2
    assert all(s["filename"].endswith(".stl") and s["filename"].startswith("camera_") for s in sel)
    assert cx.select_cutters(data, []) == []
    assert cx.select_cutters(data, ["inexistente"]) == []


def test_build_package_zip_layout(tmp_path):
    main = tmp_path / "capa.stl"
    main.write_bytes(b"X")
    cdir = tmp_path / "cortes"
    cdir.mkdir()
    (cdir / "a.stl").write_bytes(b"1")
    (cdir / "b.stl").write_bytes(b"2")
    out = tmp_path / "p.zip"
    names = cx.build_package_zip(str(out), str(main), str(cdir))
    assert names == ["capa.stl", "cortes/a.stl", "cortes/b.stl"]
    assert sorted(zipfile.ZipFile(out).namelist()) == sorted(names)
    assert not (tmp_path / "p.zip.part").exists()


@pytest.mark.parametrize("fmt,main_name", [
    ("stl", "capa.stl"), ("json", "capa.json"),
])
def test_export_with_cutters_creates_zip(tmp_path, fake_engine, fmt, main_name):
    out = tmp_path / "out"
    res = bgx.export_3d(make_project(), fmt, str(out), base_name="capa",
                        cutter_roles=["camera", "botao_power"], model_stl=b"STL-DO-3D-VIEWER")
    assert res.path == str(out / "capa_pacote.zip")
    assert os.listdir(out) == ["capa_pacote.zip"]
    names = zipfile.ZipFile(res.path).namelist()
    assert main_name in names
    cuts = [n for n in names if n.startswith("cortes/")]
    assert len(cuts) == 3 and all(n.endswith(".stl") for n in cuts)


def test_export_with_only_one_role(tmp_path):
    # JSON + cortes não precisa do manifold3d: os STL dos cortes são só malhas.
    res = bgx.export_3d(make_project(), "json", str(tmp_path / "o"), base_name="capa",
                        cutter_roles=["botao_power"])
    names = zipfile.ZipFile(res.path).namelist()
    assert len([n for n in names if n.startswith("cortes/")]) == 1


def test_missing_cutter_stl_fails_and_leaves_no_zip(tmp_path, monkeypatch):
    import engine

    monkeypatch.setattr(engine, "generate_cutter_stls", lambda data, files, overrides=None: {})
    out = tmp_path / "o"
    with pytest.raises(bgx.ExportError):
        bgx.export_3d(make_project(), "json", str(out), base_name="capa", cutter_roles=["camera"])
    assert not any(out.iterdir())


def test_cutters_require_include_cutters_and_matching_roles(tmp_path):
    from geometry.case_parameters import CaseParameters

    with pytest.raises(bgx.ExportError):
        bgx.export_3d(make_project(), "stl", str(tmp_path / "a"),
                      case_parameters=CaseParameters(include_cutters=False),
                      cutter_roles=["camera"])
    with pytest.raises(bgx.ExportError):
        bgx.export_3d(make_project(), "stl", str(tmp_path / "b"), cutter_roles=["nada"])


def test_target_path():
    assert bgx.target_path("/x", "Minha Capa", "stl").endswith("Minha Capa.stl")
    assert bgx.target_path("/x", "Minha Capa", "stl", True).endswith("Minha Capa_pacote.zip")
