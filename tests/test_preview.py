"""Pré-visualização 3D: malha em memória, câmera orbital e agendador de 5 s."""

import struct

import numpy as np
import pytest

from geometry.preview_camera import OrbitCamera
from geometry.preview_mesh import MeshError, build_preview_mesh, mesh_from_stl_bytes, parse_stl
from geometry.preview_scheduler import PreviewScheduler


def _binary_stl(tris):
    out = bytearray(b"\0" * 80) + struct.pack("<I", len(tris))
    for t in tris:
        out += struct.pack("<3f", 0, 0, 0)
        for v in t:
            out += struct.pack("<3f", *v)
        out += b"\0\0"
    return bytes(out)


def _cube_tris(s=1.0):
    p = [(x, y, z) for x in (0, s) for y in (0, s) for z in (0, s)]
    idx = [(0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5), (0, 4, 5), (0, 5, 1),
           (2, 3, 7), (2, 7, 6), (0, 2, 6), (0, 6, 4), (1, 5, 7), (1, 7, 3)]
    return [[p[i] for i in tri] for tri in idx]


def test_parse_binary_and_ascii_agree():
    tris = _cube_tris(2.0)
    a = parse_stl(_binary_stl(tris))
    ascii_text = "solid x\n" + "".join(
        "facet normal 0 0 0\nouter loop\n" + "".join("vertex %f %f %f\n" % v for v in t)
        + "endloop\nendfacet\n" for t in tris) + "endsolid x\n"
    b = parse_stl(ascii_text.encode())
    assert a.shape == (12, 3, 3) and np.allclose(a, b)


def test_parse_rejects_garbage():
    with pytest.raises(MeshError):
        parse_stl(b"nao e um stl de verdade, bytes aleatorios...")
    with pytest.raises(MeshError):
        parse_stl(b"")


def test_mesh_is_centered_and_sized_and_normals_unit():
    mesh = mesh_from_stl_bytes(_binary_stl(_cube_tris(4.0)))
    assert mesh.triangle_count == 12
    assert np.allclose(mesh.positions.min(axis=0), -2.0) and np.allclose(mesh.positions.max(axis=0), 2.0)
    assert mesh.size == (4.0, 4.0, 4.0)
    assert np.allclose(np.linalg.norm(mesh.normals, axis=1), 1.0, atol=1e-5)
    assert mesh.interleaved().shape == (36, 6)
    # cubo: quinas de 90° ficam com normal plana (acima do ângulo de vinco)
    face_normal = np.cross(mesh.positions[1] - mesh.positions[0], mesh.positions[2] - mesh.positions[0])
    face_normal /= np.linalg.norm(face_normal)
    assert np.allclose(mesh.normals[0], face_normal, atol=1e-5)


def test_degenerate_and_nan_triangles_are_dropped():
    tris = _cube_tris() + [[(0, 0, 0)] * 3, [(float("nan"), 0, 0), (1, 0, 0), (0, 1, 0)]]
    assert build_preview_mesh(np.array(tris, dtype=np.float32)).triangle_count == 12
    with pytest.raises(MeshError):
        build_preview_mesh(np.zeros((0, 3, 3)))


def test_camera_orbit_zoom_and_matrices():
    cam = OrbitCamera(radius=50.0)
    d0 = cam.distance
    cam.zoom(3)
    assert cam.distance < d0
    cam.zoom(-100)
    assert cam.distance <= cam.max_distance + 1e-9
    cam.zoom(1000)
    assert cam.distance >= cam.min_distance - 1e-9
    cam.rotate(0, 10000)
    assert cam.pitch == cam.MAX_PITCH
    cam.rotate(0, -10000)
    assert cam.pitch == cam.MIN_PITCH

    cam = OrbitCamera(radius=10.0)
    clip = cam.mvp(1.5) @ np.array([0, 0, 0, 1.0])
    ndc = clip[:3] / clip[3]
    assert abs(ndc[0]) < 1e-9 and abs(ndc[1]) < 1e-9 and -1 < ndc[2] < 1
    # a esfera inteira cabe no quadro
    for p in ([10, 0, 0], [-10, 0, 0], [0, 10, 0], [0, 0, 10], [0, 0, -10]):
        c = cam.mvp(1.0) @ np.array([*p, 1.0])
        assert abs(c[0] / c[3]) <= 1.0 and abs(c[1] / c[3]) <= 1.0
    assert abs(np.linalg.norm(cam.light_direction()) - 1.0) < 1e-9


class Clock:
    t = 0.0
    def __call__(self):
        return self.t


def test_scheduler_waits_5s_without_changes_and_only_when_visible():
    clk = Clock()
    s = PreviewScheduler(clock=clk)
    s.touch()
    assert not s.should_check()          # oculto: nunca calcula
    s.set_visible(True)
    clk.t = 4.9
    assert not s.should_check()
    clk.t = 5.0
    assert s.should_check() and s.decide("A") and s.busy
    assert not s.should_check()          # nunca dois ao mesmo tempo
    s.finished("A", True)

    # sem mudança real (mesma assinatura) -> não reconstrói
    s.touch()
    clk.t = 25.0
    assert s.should_check() and not s.decide("A")
    assert not s.should_check()


def test_scheduler_change_resets_the_wait_and_rebuilds():
    clk = Clock()
    s = PreviewScheduler(clock=clk)
    s.set_visible(True)
    clk.t = 25.0
    assert s.should_check() and s.decide("A")
    clk.t = 26.0
    s.touch()                            # mudou durante o build
    s.finished("A", True)
    clk.t = 30.0
    assert not s.should_check()          # só 4 s sem mudar
    clk.t = 31.0
    assert s.should_check() and s.decide("B")


def test_scheduler_manual_refresh_and_unready_project_and_failure():
    clk = Clock()
    s = PreviewScheduler(clock=clk)
    s.set_visible(True)
    s.request_now()
    assert s.should_check()
    assert not s.decide(None)            # projeto incompleto
    assert not s.should_check()
    s.touch(); clk.t = 100
    assert s.should_check() and s.decide("X")
    s.finished("X", False)               # falhou: não fica em loop
    assert not s.should_check() and s.built_signature is None


def test_hiding_stops_work_and_showing_rechecks():
    clk = Clock()
    s = PreviewScheduler(clock=clk)
    s.set_visible(True); clk.t = 30
    assert s.decide("A"); s.finished("A", True)
    s.set_visible(False)
    clk.t = 500
    assert not s.should_check()
    s.set_visible(True)
    assert s.should_check() and not s.decide("A")   # nada mudou: não reconstrói


# ------------------------------------------------------------
# Job de preview (motor Python)
# ------------------------------------------------------------

def _project():
    from tests.fakes import FakeProject, FakeCircle
    p = FakeProject()
    p.add_object(FakeCircle(x=5.0, y=-30.0, radius=4.0, role="flash"), "Traseira")
    return p


def test_preview_job_carries_signature_and_cad_data():
    from geometry import preview_export as pe

    job = pe.prepare_preview_job(_project())
    assert len(job.signature) == 40
    assert job.data["format"] == "ucd_cad_export_v2"
    assert not hasattr(job, "script_text")


def test_preview_job_returns_stl_bytes_from_python_engine(monkeypatch):
    from geometry import preview_export as pe

    stl = _binary_stl(_cube_tris())
    seen = []

    def fake_python_job(job, cancel_check=None, progress=None):
        seen.append(job)
        return stl

    monkeypatch.setattr(pe, "run_python_job", fake_python_job)
    job = pe.prepare_preview_job(_project())
    data = pe.run_preview_job(job)
    assert data == stl and seen == [job]
    assert mesh_from_stl_bytes(data).triangle_count == 12


def test_preview_job_without_data_raises():
    from geometry import background_export as bgx, preview_export as pe

    with pytest.raises(bgx.ExportError):
        pe.run_preview_job(pe.PreviewJob("sig"))


def test_preview_signature_changes_only_with_the_model():
    from geometry import preview_export as pe

    p = _project()
    a = pe.model_signature(p)
    assert a and a == pe.model_signature(p) == pe.prepare_preview_job(p).signature
    p.set_case_parameters({"wall_thickness_mm": 2.4})
    assert pe.model_signature(p) != a


def test_preview_excludes_debug_and_reference():
    from geometry import preview_export as pe

    params = pe.preview_parameters(_project(), {"include_reference_device": True})
    assert params.include_reference_device is False


def test_scheduler_idle_is_configurable_and_applies_to_a_wait_in_progress():
    clk = Clock()
    s = PreviewScheduler(idle_s=10.0, clock=clk)
    s.touch()
    s.set_visible(True)
    clk.t = 5.0
    assert not s.should_check()          # com 10 s ainda faltam 5 s
    s.set_idle(3.0)                      # encurtou: vale na hora, sem reiniciar a contagem
    assert s.idle_s == 3.0
    assert s.should_check()
    s.set_idle(30.0)                     # alongou: volta a esperar
    assert not s.should_check()
    assert abs(s.seconds_left() - 25.0) < 1e-9


def test_scheduler_set_idle_ignores_invalid_values():
    s = PreviewScheduler(idle_s=5.0, clock=Clock())
    for bad in (None, "abc", float("nan"), -1.0, float("inf")):
        s.set_idle(bad)
        assert s.idle_s == 5.0
    s.set_idle("2.5")
    assert s.idle_s == 2.5
