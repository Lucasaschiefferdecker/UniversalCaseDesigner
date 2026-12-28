"""Correções 0.26: edição em conjunto, cotas, espelhar imagem, formatos, margem de perfuração, rebaixo."""
import io
import math

import numpy as np
from PIL import Image

from engine.cutters import build_cutter_mesh
from geometry.cad_model import build_cad_model
from geometry.case_parameters import CaseParameters
from geometry.export_validation import apply_hole_error_margin
from geometry.group_edit import (
    common_value, diameter_from_radius, is_homogeneous, parse_number, radius_from_diameter,
)
from geometry.measurements import Box, compute_dimensions, resolve_edit
from project.image_formats import is_supported_filename, open_rgba
from project.image_ops import mirror_image_bytes
from tests.fakes import FakeCircle, FakeProject, FakeRect


def test_common_value_and_homogeneous():
    assert common_value([1.0, 1.0000001]) == 1.0
    assert common_value([1.0, 2.0]) is None
    assert common_value(["a", "a"]) == "a"
    circles = [FakeCircle(x=i * 10, radius=5.0).get_properties() for i in range(3)]
    assert is_homogeneous(circles)
    circles.append(FakeCircle(radius=6.0).get_properties())
    assert not is_homogeneous(circles)
    assert not is_homogeneous([FakeRect().get_properties(), FakeCircle().get_properties()])
    assert not is_homogeneous([FakeRect().get_properties()])


def test_diameter_and_parse():
    assert diameter_from_radius(3.0) == 6.0
    assert radius_from_diameter(7.0) == 3.5
    assert parse_number("1,5") == 1.5
    assert parse_number("") is None and parse_number("x") is None


def _dims():
    a = Box("a", 0, 0, 10, 10)
    b = Box("b", 20, 0, 30, 10)
    guide = Box(None, -5, -5, 60, 40)
    return {d.key: d for d in compute_dimensions([a, b], guide)}


def test_resolve_edit_default_and_selected():
    dim = _dims()[("x", "a", "b")]            # a -> b, vale 10, mover padrão = b (+1)
    movers, dx, dy = resolve_edit(dim, 15.0, [])
    assert movers == ["b"] and dx == 5.0 and dy == 0.0
    movers, dx, _ = resolve_edit(dim, 15.0, ["b"])
    assert movers == ["b"] and dx == 5.0
    movers, dx, _ = resolve_edit(dim, 15.0, ["a", "z"])   # a selecionado: sentido invertido, leva o grupo
    assert movers == ["a", "z"] and dx == -5.0
    movers, dx, _ = resolve_edit(dim, 15.0, ["a", "b"])   # as duas pontas: comportamento antigo
    assert movers == ["b"] and dx == 5.0


def test_mirror_and_formats():
    img = Image.new("RGB", (40, 20), (0, 0, 0))
    for x in range(10):
        for y in range(20):
            img.putpixel((x, y), (255, 0, 0))
    buf = io.BytesIO(); img.save(buf, "PNG")
    out, fmt = mirror_image_bytes(buf.getvalue(), "png", horizontal=True)
    m = open_rgba(out)
    assert fmt == "png" and m.getpixel((37, 5))[0] == 255 and m.getpixel((2, 5))[0] == 0
    out, _ = mirror_image_bytes(buf.getvalue(), "png", horizontal=False, vertical=True)
    assert open_rgba(out).getpixel((2, 5))[0] == 255      # vertical não troca esquerda/direita
    buf = io.BytesIO(); img.save(buf, "JPEG")
    assert mirror_image_bytes(buf.getvalue(), "jpeg")[1] == "jpg"
    assert is_supported_filename("a.AVIF") and is_supported_filename("b.heic")
    assert not is_supported_filename("c.txt")


def test_hole_error_margin():
    assert apply_hole_error_margin(10, 4, 1.0, 0.2, "furo_passante") == (10.4, 4.4, 1.2)
    assert apply_hole_error_margin(10, 4, 0.0, 0.2, "furo_passante") == (10.4, 4.4, 0.0)
    assert apply_hole_error_margin(10, 4, 1.0, 0.2, "solido") == (10, 4, 1.0)
    assert CaseParameters().hole_error_margin_mm == 0.2
    assert CaseParameters.from_dict({}).hole_error_margin_mm == 0.2
    assert CaseParameters.from_dict(CaseParameters(hole_error_margin_mm=0.5).to_dict()).hole_error_margin_mm == 0.5


def test_margin_applied_before_connector_substitution():
    project = FakeProject()
    project.add_object(FakeCircle(radius=3.0, role="camera"), "Traseira")
    project.add_object(FakeCircle(radius=3.0, role="furo_microfone"), "Inferior")
    cp = CaseParameters(optimize_microphones=False)
    model = build_cad_model(project, cp)
    assert math.isclose(model.objects_by_face["Traseira"][0].radius_mm, 3.2)
    cp0 = CaseParameters(optimize_microphones=False, hole_error_margin_mm=0.0)
    assert math.isclose(build_cad_model(project, cp0).objects_by_face["Traseira"][0].radius_mm, 3.0)
    mic = build_cad_model(project, CaseParameters()).objects_by_face["Inferior"][0]
    assert math.isclose(mic.radius_mm, 0.75)       # medida do JSON, sem os 0,2 extras


def test_recess_margin_is_extra_ring_full_smoothing_at_surface():
    for sign in (1.0, -1.0):
        v, _ = build_cutter_mesh(
            shape="circle", size=3.0, axis="Z", normal_sign=sign, surface=0.0, wall_or_depth=1.0,
            chamfer=0.4, margin=1.0, corner_radius=0, segments=6, center_uv=(0, 0), through=False,
        )
        out = sign * v[:, 2]
        radius = np.hypot(v[:, 0], v[:, 1])
        assert math.isclose(radius[np.isclose(out, 0, atol=1e-6)].max(), 3.4, abs_tol=1e-6)  # suavização plena na superfície
        assert math.isclose(out.max(), 1.0, abs_tol=1e-6)      # margem para fora
        assert math.isclose(-out.min(), 1.0, abs_tol=1e-6)     # fundo exato, sem margem


def test_min_thickness_defaults_to_edge_radius_plus_5():
    from geometry.case_parameters import resolve_min_thickness_mm
    from geometry.thickness_check import min_thickness_from, thickness_config
    cp = CaseParameters()
    assert cp.min_thickness_mm is None
    assert cp.resolved_min_thickness_mm(0.9) == 5.9
    assert resolve_min_thickness_mm(None, None) == 0.8            # sem raio conhecido: padrão antigo
    assert min_thickness_from(cp.to_dict(), 0.0, 1.5) == 6.5
    assert min_thickness_from(cp.to_dict(), 2.0, 1.5) == 2.0      # Configurações Globais vale mais
    explicit = CaseParameters(min_thickness_mm=0.0)               # 0 = verificação desligada (definido)
    assert explicit.resolved_min_thickness_mm(0.9) == 0.0
    assert thickness_config(explicit.to_dict(), 0.0, True, 0.9) is None
    assert CaseParameters.from_dict(CaseParameters(min_thickness_mm=1.2).to_dict()).min_thickness_mm == 1.2
    assert CaseParameters.from_dict({}).min_thickness_mm is None


def test_camera_keeps_view_on_new_render():
    from geometry.preview_camera import OrbitCamera
    cam = OrbitCamera(50.0)
    cam.rotate(40, 10)
    cam.zoom(3)
    yaw, pitch, ratio = cam.yaw, cam.pitch, cam.distance / cam.radius
    cam.refit_keep_view(50.0)
    assert (cam.yaw, cam.pitch) == (yaw, pitch) and abs(cam.distance / cam.radius - ratio) < 1e-9
    cam.refit_keep_view(60.0)                                     # modelo cresceu: zoom proporcional
    assert (cam.yaw, cam.pitch) == (yaw, pitch) and abs(cam.distance / cam.radius - ratio) < 1e-9
