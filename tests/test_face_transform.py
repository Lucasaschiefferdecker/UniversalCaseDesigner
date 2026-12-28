import math

from geometry.face_transform import (
    known_faces,
    compute_face_origin_scene_px,
    scene_px_to_face_local_mm,
    length_px_to_mm,
    face_point_to_3d,
    face_size_to_3d,
    face_normal,
)
from geometry.cad_model import DeviceModel
from tests.fakes import FakeProject


DEVICE = DeviceModel(width_mm=70.0, height_mm=150.0, thickness_mm=8.0, corner_radius_mm=6.0)


def test_known_faces_are_the_five_expected():
    assert set(known_faces()) == {"Traseira", "Superior", "Inferior", "Esquerda", "Direita"}


# ------------------------------------------------------------
# Origem 2D de cada face
# ------------------------------------------------------------

def test_origin_is_zero_without_image():
    project = FakeProject()
    for face in known_faces():
        assert compute_face_origin_scene_px(project, face) == (0.0, 0.0)


def test_origin_ignores_image_position_and_scale():
    """A base é fixa em (0, 0): mover/escalar a imagem NÃO desloca a origem."""
    project = FakeProject()
    project.set_fake_image("Traseira", width_px=400, height_px=800)
    project.set_image_transform("Traseira", {"x": 10.0, "y": 20.0, "scale": 0.5})

    assert compute_face_origin_scene_px(project, "Traseira") == (0.0, 0.0)

    project.set_image_transform("Traseira", {"x": -300.0, "y": 90.0, "scale": 2.0})

    assert compute_face_origin_scene_px(project, "Traseira") == (0.0, 0.0)


def test_scene_point_at_origin_is_zero_mm():
    project = FakeProject()
    project.set_fake_image("Traseira", width_px=200, height_px=400)
    project.set_image_transform("Traseira", {"x": 5.0, "y": 5.0, "scale": 1.0})

    origin_x, origin_y = compute_face_origin_scene_px(project, "Traseira")
    u_mm, v_mm = scene_px_to_face_local_mm(project, "Traseira", origin_x, origin_y)

    assert math.isclose(u_mm, 0.0, abs_tol=1e-9)
    assert math.isclose(v_mm, 0.0, abs_tol=1e-9)


def test_scene_point_below_origin_is_negative_v_because_screen_y_grows_down():
    project = FakeProject()

    # 10 px ABAIXO da origem na tela (y cresce pra baixo no Qt)
    u_mm, v_mm = scene_px_to_face_local_mm(project, "Traseira", 0.0, 10.0)

    assert math.isclose(u_mm, 0.0)
    assert v_mm == -10.0  # "pra baixo na tela" = v negativo = "pra baixo" no CAD


def test_length_px_to_mm_ignores_sign():
    """
    1 unidade de cena = 1 mm sempre (não há mais escala calibrável
    -- ver project/project.py); length_px_to_mm só precisa ignorar
    o sinal, não escalar o valor.
    """
    project = FakeProject()
    assert length_px_to_mm(project, "Traseira", 5.0) == 5.0
    assert length_px_to_mm(project, "Traseira", -5.0) == 5.0


# ------------------------------------------------------------
# Mapeamento de cada face para o plano 3D (seção 40 do briefing:
# teste de coordenadas obrigatório com pontos conhecidos)
# ------------------------------------------------------------

def test_traseira_center_is_back_surface_center():
    x, y, z = face_point_to_3d("Traseira", 0.0, 0.0, DEVICE)
    assert (x, y, z) == (0.0, 0.0, -DEVICE.thickness_mm / 2.0)


def test_superior_center_is_top_edge_center():
    x, y, z = face_point_to_3d("Superior", 0.0, 0.0, DEVICE)
    assert (x, y, z) == (0.0, DEVICE.height_mm / 2.0, 0.0)


def test_inferior_center_is_bottom_edge_center():
    x, y, z = face_point_to_3d("Inferior", 0.0, 0.0, DEVICE)
    assert (x, y, z) == (0.0, -DEVICE.height_mm / 2.0, 0.0)


def test_esquerda_center_is_left_edge_center():
    x, y, z = face_point_to_3d("Esquerda", 0.0, 0.0, DEVICE)
    assert (x, y, z) == (-DEVICE.width_mm / 2.0, 0.0, 0.0)


def test_direita_center_is_right_edge_center():
    x, y, z = face_point_to_3d("Direita", 0.0, 0.0, DEVICE)
    assert (x, y, z) == (DEVICE.width_mm / 2.0, 0.0, 0.0)


def test_y_axis_is_consistent_between_traseira_esquerda_and_direita():
    """
    Um ponto "pra cima" (v positivo) deve mover +Y do mesmo jeito
    na Traseira, na Esquerda e na Direita -- essas três faces
    compartilham o eixo Y (altura). É exatamente a convergência de
    referência física exigida na seção 40 do briefing.
    """

    _, y_back, _ = face_point_to_3d("Traseira", 0.0, 12.3, DEVICE)
    _, y_left, _ = face_point_to_3d("Esquerda", 0.0, 12.3, DEVICE)
    _, y_right, _ = face_point_to_3d("Direita", 0.0, 12.3, DEVICE)

    assert y_back == y_left == y_right == 12.3


def test_x_axis_is_consistent_between_traseira_superior_and_inferior():
    x_back, _, _ = face_point_to_3d("Traseira", 7.7, 0.0, DEVICE)
    x_top, _, _ = face_point_to_3d("Superior", 7.7, 0.0, DEVICE)
    x_bottom, _, _ = face_point_to_3d("Inferior", 7.7, 0.0, DEVICE)

    assert x_back == x_top == x_bottom == 7.7


def test_face_size_maps_depth_to_normal_axis():
    # Botão na Direita: du (largura na foto) -> Z, dv (altura) -> Y,
    # profundidade -> X (eixo normal da Direita).
    size = face_size_to_3d("Direita", du_mm=3.0, dv_mm=6.0, depth_mm=1.5)
    assert size == (1.5, 6.0, 3.0)


def test_face_normal_points_outward():
    assert face_normal("Traseira") == (0.0, 0.0, -1.0)
    assert face_normal("Superior") == (0.0, 1.0, 0.0)
    assert face_normal("Inferior") == (0.0, -1.0, 0.0)
    assert face_normal("Esquerda") == (-1.0, 0.0, 0.0)
    assert face_normal("Direita") == (1.0, 0.0, 0.0)


# ------------------------------------------------------------
# Orientação da TELA nas faces de borda (tela = +Z)
# ------------------------------------------------------------

from geometry.face_transform import screen_side, side_face_drawing_offset  # noqa: E402
from geometry.cad_model import build_cad_model  # noqa: E402
from tests.fakes import FakeRect  # noqa: E402


def test_screen_is_up_on_top_and_bottom_faces():
    assert screen_side("Superior") == "up"
    assert screen_side("Inferior") == "up"


def test_screen_is_right_on_left_and_right_faces():
    assert screen_side("Esquerda") == "right"
    assert screen_side("Direita") == "right"


def test_back_face_has_no_screen_side():
    assert screen_side("Traseira") is None


def test_lower_object_on_top_and_bottom_faces_gets_closer_to_the_cover():
    """
    Mais PARA BAIXO no CAD (Superior/Inferior) = mais perto da TAMPA (Z menor);
    mais para cima = mais perto da TELA (Z maior). Nunca o contrário.
    """
    project = FakeProject()
    for face in ("Superior", "Inferior"):
        project.add_object(FakeRect(x=0.0, y=-20.0, width=10, height=3), face)  # acima
        project.add_object(FakeRect(x=0.0, y=0.0, width=10, height=3), face)    # centro
        project.add_object(FakeRect(x=0.0, y=20.0, width=10, height=3), face)   # abaixo

    model = build_cad_model(project)

    for face in ("Superior", "Inferior"):
        z_up, z_mid, z_down = [o.position_mm[2] for o in model.objects_by_face[face]]
        assert z_up > z_mid > z_down
        assert z_up == 20.0 and z_down == -20.0


def test_right_object_on_left_and_right_faces_gets_closer_to_the_screen():
    project = FakeProject()
    for face in ("Esquerda", "Direita"):
        project.add_object(FakeRect(x=-20.0, y=0.0, width=3, height=10), face)
        project.add_object(FakeRect(x=20.0, y=0.0, width=3, height=10), face)

    model = build_cad_model(project)

    for face in ("Esquerda", "Direita"):
        z_left, z_right = [o.position_mm[2] for o in model.objects_by_face[face]]
        assert z_right > z_left


def test_silhouette_drawing_puts_screen_edge_on_the_screen_side():
    # Topo da silhueta (z = +espessura/2) aparece ACIMA do centro
    # (dy > 0) em Superior/Inferior e à DIREITA (dx > 0) em Esquerda/Direita.
    for face in ("Superior", "Inferior"):
        dx, dy = side_face_drawing_offset(face, 5.0, 4.0)
        assert (dx, dy) == (5.0, 4.0)

    for face in ("Esquerda", "Direita"):
        dx, dy = side_face_drawing_offset(face, 5.0, 4.0)
        assert (dx, dy) == (4.0, 5.0)


def test_silhouette_drawing_rejects_back_face():
    import pytest
    with pytest.raises(ValueError):
        side_face_drawing_offset("Traseira", 1.0, 1.0)
