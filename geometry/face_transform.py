"""
Camada de transformação 2D -> 3D: converte um ponto/tamanho 2D de
uma face (em pixels de tela, relativos à imagem de referência
daquela face) para uma posição/tamanho 3D em milímetros, no sistema
de coordenadas CAD único e compartilhado por todas as faces.

Esta é a peça que faltava entre o editor 2D e o motor 3D
(ver seções 8-10 do briefing de continuidade): sem ela,
`geometry/cad_export.py` (v1) só convertia px -> mm objeto a
objeto, sem nunca definir ONDE fica o (0, 0) de cada face nem como
uma face se relaciona com as outras — cada face era, na prática,
uma ilha de coordenadas independente. O v1 continua existindo e
funcionando (não foi alterado): ele serve para inspeção rápida do
projeto, não para reconstrução 3D.

------------------------------------------------------------------
SISTEMA DE COORDENADAS CAD (3D, em mm)
------------------------------------------------------------------

Origem: CENTRO GEOMÉTRICO do volume do aparelho.

    +X  ->  para a DIREITA do aparelho (largura)
    +Y  ->  para CIMA / em direção à borda "Superior" (altura)
    +Z  ->  para a FRENTE do aparelho / tela (espessura)

    Ou seja: a Traseira (parte de trás, onde ficam câmera e flash)
    é a superfície Z = -espessura/2, e a tela (frente) seria a
    superfície Z = +espessura/2 (não modelada: não é a capinha).

É a convenção INTERNA do modelo CAD deste programa; o motor Python
(engine/) usa o mapeamento direto, 1:1, deixando a orientação para
o usuário girar a view.

------------------------------------------------------------------
PLANO DE CADA FACE E ORIGEM 2D
------------------------------------------------------------------

Cada face tem uma foto de referência própria, com sua própria
escala (px -> mm) e sua própria posição/zoom daquela foto na tela
(Project.image_transforms). O ORIGEM 2D (u=0, v=0) de uma face é
sempre o CENTRO da guia/silhueta do aparelho desenhada sobre ela
(ver GraphicsView.update_device_guide, em
ui/graphics_view_image.py) — que fica FIXO em (0, 0) da cena,
independente da posição/escala da imagem de referência. Ver
`compute_face_origin_scene_px()` abaixo.

Dentro de cada face, os eixos locais (u, v) — u = horizontal da
tela, v = vertical da tela, já COM v invertido (tela cresce para
baixo; v cresce para cima, mesmo sentido de +Y do CAD) — mapeiam
para o espaço 3D assim:

    TRASEIRA   -> plano XY (z = -espessura/2)         u -> X   v -> Y
    SUPERIOR   -> plano XZ (y = +altura/2)             u -> X   v -> Z
    INFERIOR   -> plano XZ (y = -altura/2)             u -> X   v -> Z
    ESQUERDA   -> plano YZ (x = -largura/2)            u -> Z   v -> Y
    DIREITA    -> plano YZ (x = +largura/2)            u -> Z   v -> Y

Ou seja: o eixo Y (altura/"para cima") é sempre a vertical da foto
em TODAS as faces onde ele existe (Traseira, Esquerda, Direita), e
o eixo X (largura) é sempre a horizontal da foto onde ele existe
(Traseira, Superior, Inferior). Isso é uma CONVENÇÃO DE FOTOGRAFIA
que o usuário precisa seguir ao fotografar/enquadrar cada face:

    - Traseira: fotografada de frente para a parte de trás, com o
      topo do aparelho (Superior) para cima na foto.
    - Superior / Inferior: fotografadas de frente para aquela
      borda fina, com a Esquerda do aparelho para a esquerda na
      foto (mesmo sentido de X da Traseira).
    - Esquerda / Direita: fotografadas de frente para aquela
      borda fina, com o topo do aparelho (Superior) para cima na
      foto (mesmo sentido de Y da Traseira).

ORIENTAÇÃO DA TELA NAS FACES DE BORDA (convenção travada)
------------------------------------------------------------------

Em TODA face de borda o eixo Z (espessura) aparece no desenho, e o
sentido +Z é sempre o lado da TELA (frente do aparelho); -Z é sempre
o lado da TAMPA (Traseira):

    SUPERIOR / INFERIOR  -> a TELA fica PARA CIMA e a TAMPA PARA BAIXO
                            (v = +Z). Subir um objeto no CAD o aproxima
                            da tela no modelo 3D; descer o aproxima da
                            tampa.
    ESQUERDA / DIREITA   -> a TELA fica à DIREITA e a TAMPA à ESQUERDA
                            do desenho (u = +Z).

`screen_side(face)` devolve esse lado ("up", "down", "left", "right" ou
None na Traseira) DERIVANDO-O de FACE_DEFINITIONS, para que a interface
(linha grossa que destaca o lado da tela) nunca divirja do mapeamento
2D -> 3D realmente usado na exportação.

Não há (nesta versão) nenhuma forma de girar/espelhar uma foto
para compensar um enquadramento diferente: se o usuário fotografar
fora dessa convenção, os objetos daquela face ficam deslocados/
espelhados no modelo 3D. Ver limitações no README da exportação.

------------------------------------------------------------------
TAMANHOS (largura/altura/raio) E PROFUNDIDADE
------------------------------------------------------------------

O tamanho 2D de um objeto (largura/altura para retângulo, raio
para círculo) sempre vive no PLANO da face (mapeado pelos mesmos
u -> eixo / v -> eixo da tabela acima). A profundidade
(`depth_mm`, ou a espessura da parede para furos passantes) sempre
corre ao longo do eixo NORMAL da face (o terceiro eixo, o que não
aparece na tabela acima) — ver `FACE_DEFINITIONS[...]['normal_axis']`.
"""

import io

from PIL import Image


# ==========================================================
# Definição das 5 faces: para cada uma, qual eixo 3D corresponde
# a u (horizontal da foto), qual corresponde a v (vertical da foto,
# já com sentido para cima) e qual é o eixo NORMAL da face (o eixo
# ao longo do qual corre a profundidade/espessura da parede).
#
# `offset(device)` calcula a posição fixa (mm) do plano da face ao
# longo do seu próprio eixo normal, a partir das dimensões do
# aparelho (DeviceModel, ver geometry/cad_model.py).
#
# `normal_sign` é o sentido (+1/-1) do vetor normal que aponta para
# FORA do aparelho (usado pelo motor Python para saber para
# que lado um rebaixo deve escavar, e para orientar corretamente
# furos passantes/cutters).
# ==========================================================

FACE_DEFINITIONS = {

    "Traseira": {
        "u_axis": "x", "u_sign": 1,
        "v_axis": "y", "v_sign": 1,
        "normal_axis": "z", "normal_sign": -1,
        "offset_mm": lambda device: -device.thickness_mm / 2.0,
    },

    "Superior": {
        "u_axis": "x", "u_sign": 1,
        "v_axis": "z", "v_sign": 1,
        "normal_axis": "y", "normal_sign": 1,
        "offset_mm": lambda device: device.height_mm / 2.0,
    },

    "Inferior": {
        "u_axis": "x", "u_sign": 1,
        "v_axis": "z", "v_sign": 1,
        "normal_axis": "y", "normal_sign": -1,
        "offset_mm": lambda device: -device.height_mm / 2.0,
    },

    "Esquerda": {
        "u_axis": "z", "u_sign": 1,
        "v_axis": "y", "v_sign": 1,
        "normal_axis": "x", "normal_sign": -1,
        "offset_mm": lambda device: -device.width_mm / 2.0,
    },

    "Direita": {
        "u_axis": "z", "u_sign": 1,
        "v_axis": "y", "v_sign": 1,
        "normal_axis": "x", "normal_sign": 1,
        "offset_mm": lambda device: device.width_mm / 2.0,
    },

}

# Rotação (graus) que alinharia um objeto "canônico" desenhado no
# plano XY (como se fosse a Traseira) ao plano real desta face.
# Puramente informativa neste momento (o motor Python atual
# constrói cada cutter já com as dimensões nos eixos corretos, sem
# precisar rotacionar uma primitiva) — reservada para um futuro
# exportador (STEP/OBJ) que prefira aplicar rotação genérica a uma
# primitiva padrão em vez de calcular eixo a eixo.
FACE_ROTATION_DEG = {
    "Traseira": (0.0, 0.0, 0.0),
    "Superior": (-90.0, 0.0, 0.0),
    "Inferior": (90.0, 0.0, 0.0),
    "Esquerda": (0.0, -90.0, 0.0),
    "Direita": (0.0, 90.0, 0.0),
}


def known_faces():
    return list(FACE_DEFINITIONS.keys())


def screen_side(face):
    """
    Lado do DESENHO 2D da face onde fica a TELA do aparelho (+Z):
    "up", "down", "left" ou "right". None na Traseira, onde Z é a
    profundidade (a tela fica atrás da imagem, não em um dos lados).

    Derivado de FACE_DEFINITIONS (fonte única da verdade): se o eixo
    vertical (v) da face é Z, a tela fica em cima quando v_sign > 0;
    se o eixo horizontal (u) é Z, fica à direita quando u_sign > 0.
    """

    definition = FACE_DEFINITIONS[face]

    if definition["v_axis"] == "z":
        return "up" if definition["v_sign"] > 0 else "down"

    if definition["u_axis"] == "z":
        return "right" if definition["u_sign"] > 0 else "left"

    return None


def side_face_drawing_offset(face, u_mm, z_mm):
    """
    Deslocamento (dx_mm, dy_mm) a partir do CENTRO da guia, no desenho 2D
    de uma face de borda, de um ponto da silhueta lateral do aparelho dado
    por (u_mm, z_mm): u = coordenada perpendicular a Z (largura em
    Superior/Inferior, altura em Esquerda/Direita) e z = posição ao longo
    da espessura (+Z = tela).

    dx cresce para a DIREITA e dy cresce para CIMA (convenção CAD; quem
    desenha em cena Qt, que cresce para baixo, inverte o sinal de dy).
    Usa FACE_DEFINITIONS, então segue exatamente o mapeamento 2D -> 3D:

        Superior/Inferior: (dx, dy) = (u,  z)  -> tela (+Z) para CIMA
        Esquerda/Direita:  (dx, dy) = (z,  u)  -> tela (+Z) à DIREITA
    """

    definition = FACE_DEFINITIONS[face]

    if definition["v_axis"] == "z":
        return u_mm * definition["u_sign"], z_mm * definition["v_sign"]

    if definition["u_axis"] == "z":
        return z_mm * definition["u_sign"], u_mm * definition["v_sign"]

    raise ValueError("A face %r não mostra o eixo Z (espessura)" % face)


# ==========================================================
# Origem 2D de cada face (centro da guia do aparelho na cena)
# ==========================================================

def _pixel_size_from_image(image):
    """
    Retorna (largura_px, altura_px) da imagem bruta de uma face
    (Project.get_face_image(face), dict com "data"/"format"), lida
    com Pillow — sem depender de QPixmap/QApplication, para que a
    exportação funcione mesmo fora de uma sessão gráfica.

    Retorna None se a imagem não existir ou não puder ser lida.
    """

    if not image or not image.get("data"):
        return None

    try:
        with Image.open(io.BytesIO(image["data"])) as pil_image:
            return float(pil_image.width), float(pil_image.height)
    except Exception:
        return None


def compute_face_origin_scene_px(project, face):
    """
    Ponto (x, y), em pixels de cena, que corresponde ao centro da
    guia do aparelho (u=0, v=0) na face informada.

    É SEMPRE (0, 0) da cena, igual ao ponto onde
    `GraphicsView.update_device_guide()` desenha a base. A origem não
    depende mais da imagem de referência: mover, escalar ou trocar a
    imagem de fundo não desloca a base nem altera as medidas em mm
    dos objetos (que ficam em coordenadas de cena fixas).

    (Antes a origem era o centro da imagem, o que fazia a base
    "seguir" a imagem enquanto os objetos ficavam parados. Projetos
    antigos são convertidos ao carregar — ver
    project.migrations.migrate_base_origin_to_scene_zero.)
    """

    return 0.0, 0.0


def scene_px_to_face_local_mm(project, face, x_scene, y_scene):
    """
    Converte um ponto (x_scene, y_scene), em pixels de cena, para
    coordenadas LOCAIS da face (u_mm, v_mm) em milímetros, relativas
    ao centro do aparelho naquela face (ver
    `compute_face_origin_scene_px`), com v já invertido para que
    "para cima na foto" = "v positivo" (a cena do Qt cresce para
    baixo; o CAD cresce para cima).
    """

    origin_x, origin_y = compute_face_origin_scene_px(project, face)

    dx_px = float(x_scene) - origin_x
    dy_px = float(y_scene) - origin_y

    u_mm = project.pixel_to_mm(dx_px, face)
    v_mm = -project.pixel_to_mm(dy_px, face)

    return u_mm, v_mm


def length_px_to_mm(project, face, length_px):
    """
    Converte um COMPRIMENTO (largura, altura, raio — não uma
    posição) de pixels para mm usando a escala da face. Diferente
    de uma posição, um comprimento não tem origem a subtrair.
    """

    return abs(project.pixel_to_mm(float(length_px), face))


def face_point_to_3d(face, u_mm, v_mm, device):
    """
    Mapeia um ponto local (u_mm, v_mm) da face para uma posição 3D
    completa (x_mm, y_mm, z_mm) no sistema de coordenadas CAD
    (ver docstring do módulo).

    `device` é um geometry.cad_model.DeviceModel (ou qualquer
    objeto com os atributos width_mm/height_mm/thickness_mm).
    """

    definition = FACE_DEFINITIONS[face]

    point = {"x": 0.0, "y": 0.0, "z": 0.0}

    point[definition["u_axis"]] = u_mm * definition["u_sign"]
    point[definition["v_axis"]] = v_mm * definition["v_sign"]

    normal_axis = definition["normal_axis"]
    point[normal_axis] = definition["offset_mm"](device)

    return point["x"], point["y"], point["z"]


def face_size_to_3d(face, du_mm, dv_mm, depth_mm):
    """
    Mapeia um TAMANHO local da face (du_mm ao longo de u, dv_mm ao
    longo de v, depth_mm ao longo do eixo normal) para um tamanho
    3D completo (size_x_mm, size_y_mm, size_z_mm).

    Tamanhos são sempre não-negativos (não têm sinal/sentido).
    """

    definition = FACE_DEFINITIONS[face]

    size = {"x": 0.0, "y": 0.0, "z": 0.0}

    size[definition["u_axis"]] = abs(du_mm)
    size[definition["v_axis"]] = abs(dv_mm)
    size[definition["normal_axis"]] = abs(depth_mm)

    return size["x"], size["y"], size["z"]


def face_normal(face):
    """
    Vetor normal (unitário, apontando para FORA do aparelho) da
    face informada, como tupla (nx, ny, nz).
    """

    definition = FACE_DEFINITIONS[face]

    normal = {"x": 0.0, "y": 0.0, "z": 0.0}
    normal[definition["normal_axis"]] = float(definition["normal_sign"])

    return normal["x"], normal["y"], normal["z"]


def face_rotation_deg(face):
    return FACE_ROTATION_DEG[face]
