"""
Perfil de suavização das bordas em Z (ângulo + raio) do aparelho.

Matemática pura (sem Qt) usada em DOIS lugares, para que o
que o usuário VÊ na guia 2D seja exatamente o que o motor Python constrói:

    - ui/graphics_view_image.py: desenha a silhueta do aparelho nas
      faces Superior/Inferior/Esquerda/Direita (onde o eixo Z da
      espessura aparece como uma das duas dimensões da guia) e o
      contorno da face plana na Traseira;
    - o motor Python (engine/primitives.py: rounded_box e edge_arc_height),
      que aplica as mesmas regras na geometria 3D.

Convenção (a mesma do motor Python):

    ângulo  0 graus -> quina viva (sem suavização)
    ângulo 90 graus -> arredondamento tangente completo (quarto de
                       círculo)
    raio            -> tamanho do arco, em mm

O arco é varrido a partir da parede lateral: na base e no topo do
aparelho (as duas extremidades do eixo Z) o contorno recua
(`inset`) para dentro conforme sobe/desce o arco.
"""

import math


# ==========================================================
# Valores padrão
# ==========================================================

DEFAULT_EDGE_ANGLE_DEG = 90.0
DEFAULT_EDGE_RADIUS_MM = 0.4
# Padrão do "Raio borda Z" em PROJETO NOVO. DEFAULT_EDGE_RADIUS_MM continua
# valendo só como fallback ao abrir arquivos antigos que não trazem o campo.
NEW_PROJECT_EDGE_RADIUS_MM = 0.7

MIN_EDGE_ANGLE_DEG = 0.0
MAX_EDGE_ANGLE_DEG = 90.0

# Mesma folga usada pelo motor Python (engine/primitives.rounded_box) para o
# arco nunca encostar exatamente na metade da espessura.
_AXIAL_EPSILON_MM = 1e-4


# ==========================================================
# Limites
# ==========================================================

def clamp_edge_angle(angle_deg):
    """Limita o ângulo ao intervalo [0, 90] graus."""

    angle = float(angle_deg)

    if not math.isfinite(angle):
        raise ValueError("Ângulo da borda deve ser um número finito.")

    return max(MIN_EDGE_ANGLE_DEG, min(MAX_EDGE_ANGLE_DEG, angle))


def clamp_edge_radius(
    radius_mm,
    angle_deg,
    thickness_mm,
    width_mm=0.0,
    height_mm=0.0,
):
    """
    Raio (horizontal) efetivo do arco de borda, já limitado pelas mesmas
    regras do motor Python (engine/primitives.rounded_box):

        - o arco não pode passar de 1/4 do menor lado do contorno
          (largura/altura), quando esses valores são conhecidos.

    O raio também é limitado a (espessura / 2) / sen(ângulo): com 8 mm de
    espessura o campo \"Raio borda Z\" vai até ~4 mm (90 graus). Raios
    maiores faziam o arco virar elíptico e estragavam a capinha final, então
    o limite voltou. Espelho de edge_arc_height no motor Python.

    Retorna 0.0 se o ângulo for 0 (quina viva) ou o raio for 0.
    """

    radius = float(radius_mm)

    if not math.isfinite(radius):
        raise ValueError("Raio da borda deve ser um número finito.")

    radius = max(0.0, radius)

    angle = clamp_edge_angle(angle_deg)
    sin_t = math.sin(math.radians(angle))

    if radius <= 1e-9 or sin_t <= 1e-9:
        return 0.0

    limits = [radius]

    thickness = float(thickness_mm)

    if thickness > 0.0:
        limits.append(max(0.0, (thickness * 0.5 - _AXIAL_EPSILON_MM) / sin_t))

    sides = [float(v) for v in (width_mm, height_mm) if float(v) > 0.0]

    if sides:
        limits.append(min(sides) * 0.25)

    return max(0.0, min(limits))


def vertical_arc_radius(radius_mm, angle_deg, thickness_mm):
    """
    Raio VERTICAL (ao longo da espessura) do arco de borda: igual ao raio
    horizontal enquanto o arco da base + o do topo cabem na espessura
    (arco circular) e limitado a (espessura / 2) / sen(ângulo) quando o raio
    pedido é maior (arco elíptico). Espelho de rounded_box no motor Python
    (engine/primitives.py).
    """

    radius = max(0.0, float(radius_mm))
    sin_t = math.sin(math.radians(clamp_edge_angle(angle_deg)))

    if radius <= 1e-9 or sin_t <= 1e-9:
        return 0.0

    thickness = max(0.0, float(thickness_mm))
    limit_by_thickness = max(0.0, (thickness * 0.5 - _AXIAL_EPSILON_MM) / sin_t)

    return min(radius, limit_by_thickness)


def limit_inner_radius_for_lip(angle_deg, radius_mm, lip_thickness_mm):
    """
    Espelho do cálculo interno do motor Python
    (engine/primitives.py): o recuo do bolso na face do topo
    (raio * (1 - cos(ângulo))) nunca pode ultrapassar a espessura do
    lábio frontal menos 0.1 mm -- senão a abertura do lábio ficaria
    mais larga que o bolso e o lábio sumiria.
    """

    angle = clamp_edge_angle(angle_deg)
    radius = max(0.0, float(radius_mm))

    flat = 1.0 - math.cos(math.radians(angle))
    max_inset = max(0.0, float(lip_thickness_mm) - 0.1)

    if flat > 1e-9 and radius * flat > max_inset:
        return max_inset / flat

    return radius


# ==========================================================
# Perfil
# ==========================================================

def edge_inset_mm(angle_deg, radius_mm):
    """
    Recuo máximo do contorno na face (base/topo): quanto a face
    plana fica menor que a parede lateral, de cada lado.
    """

    angle = clamp_edge_angle(angle_deg)

    return max(0.0, float(radius_mm)) * (1.0 - math.cos(math.radians(angle)))


def edge_profile_levels(angle_deg, radius_mm, depth_mm, segments=10):
    """
    Lista de (z, inset) de baixo para cima, com z medido a partir do
    CENTRO da espessura (de -depth/2 a +depth/2) e `inset` o quanto
    o contorno recua para dentro naquela altura.

    É a mesma construção de rounded_box
    no motor Python: um arco na base (da face até
    a parede) e outro no topo (da parede até a face). O `radius_mm`
    recebido deve JÁ estar limitado (clamp_edge_radius).

    Sem suavização (raio 0 ou ângulo 0) devolve só os dois níveis
    extremos, sem recuo.
    """

    depth = max(float(depth_mm), 1e-6)
    radius = max(0.0, float(radius_mm))
    theta = math.radians(clamp_edge_angle(angle_deg))
    sin_t = math.sin(theta)

    if radius <= 1e-9 or sin_t <= 1e-9:
        return [(-depth * 0.5, 0.0), (depth * 0.5, 0.0)]

    seg = max(1, int(segments))
    n_arc = max(3, int(math.ceil(seg * theta / (math.pi * 0.5))))

    # Raio vertical (== `radius` enquanto o arco cabe na espessura; menor,
    # elíptico, quando o raio pedido é maior que metade da espessura).
    radius_v = vertical_arc_radius(radius, angle_deg, depth)

    levels = []

    # Arco da base: da face (phi = theta) até a parede (phi = 0).
    for k in range(n_arc + 1):
        phi = theta * (1.0 - k / n_arc)
        levels.append((
            -depth * 0.5 + radius_v * (sin_t - math.sin(phi)),
            radius * (1.0 - math.cos(phi)),
        ))

    # Arco do topo: da parede (phi = 0) até a face (phi = theta).
    for k in range(n_arc + 1):
        phi = theta * k / n_arc
        levels.append((
            depth * 0.5 - radius_v * (sin_t - math.sin(phi)),
            radius * (1.0 - math.cos(phi)),
        ))

    return levels


def silhouette_points(half_extent_mm, angle_deg, radius_mm, depth_mm, segments=10):
    """
    Pontos (u, z) do contorno fechado da silhueta lateral do
    aparelho, no sentido horário, em mm:

        u -> distância horizontal ao centro da silhueta (a dimensão
             que NÃO é o eixo Z: largura nas faces Superior/Inferior,
             altura nas faces Esquerda/Direita);
        z -> posição ao longo da espessura, a partir do centro.

    `half_extent_mm` é metade da dimensão perpendicular a Z.
    """

    levels = edge_profile_levels(angle_deg, radius_mm, depth_mm, segments)

    right = [(half_extent_mm - inset, z) for z, inset in levels]
    left = [(-(half_extent_mm - inset), z) for z, inset in reversed(levels)]

    return right + left
