"""
Cutters (ferramentas de corte) em numpy: furo passante e rebaixo, perfil
retangular arredondado ou circular, com a boca afunilada por smoothstep.

Construído direto simétrico (primitivo -> espelho -> afunilamento em um só passo):
sem modifier, sem soldagem de costura.
"""

import math

import numpy as np

from engine.mesh_utils import AXIS_INDEX, loft_rings, local_to_world
from engine.primitives import circle_profile, rounded_profile

OP_FURO = "furo_passante"
OP_REBAIXO = "rebaixo"
OP_GRAVURA = "gravura"
OP_SOLIDO = "solido"
THROUGH_PATH_ROLES = ("camera", "flash")


def smoothstep(x):
    x = max(0.0, min(1.0, x))
    return 3.0 * x * x - 2.0 * x ** 3


def taper_layer_count(taper_len):
    return max(6, min(32, int(round(taper_len / 0.05)) + 1))


def half_d_values(boundary, taper_len, margin):
    """Posições axiais d >= 0 (a partir do plano de simetria) de uma METADE do cutter."""
    boundary = max(0.0, float(boundary))
    taper_len = max(0.0, min(float(taper_len), boundary))
    margin = max(0.0, float(margin))
    d_values = [0.0]
    flat_end = boundary - taper_len
    if flat_end > 1e-9:
        d_values.append(flat_end)
    if taper_len > 1e-9:
        layers = taper_layer_count(taper_len)
        for k in range(1, layers):
            d_values.append(flat_end + taper_len * k / float(layers - 1))
    if abs(d_values[-1] - boundary) > 1e-9:
        d_values.append(boundary)
    if margin > 1e-9:
        d_values.append(boundary + margin)
    return d_values


def _expansion(dist, flat_end, taper_len, chamfer):
    if chamfer <= 1e-9 or dist <= flat_end + 1e-9:
        return 0.0
    if taper_len <= 1e-9:
        return chamfer
    return chamfer * smoothstep((dist - flat_end) / taper_len)


PROFILE_CLASSIC = "classic"
PROFILE_STRAIGHT = "straight_flanks"
HOLE_PROFILES = (PROFILE_CLASSIC, PROFILE_STRAIGHT)


WAIST_ROUND_FRACTION = 0.4       # fração da meia-parede (a partir do centro) arredondada na cintura; o resto é reta seca


def _expansion_straight(dist, boundary, chamfer, round_frac=WAIST_ROUND_FRACTION):
    """
    0_28_33 (perfil "straight_flanks", só furo passante): como o perfil clássico (furo reto no centro, aberto até a boca nas
    duas faces), mas as LATERAIS da abertura são RETAS (secas, sem a curva em S) e só a cintura, no CENTRO da parede, é suave
    (parábola tangente às retas). dist = distância ao plano central. 0 no centro, `chamfer` na face (e além dela, na margem).
    """
    if chamfer <= 1e-9 or boundary <= 1e-9:
        return 0.0
    if dist >= boundary:
        return chamfer
    w = min(max(float(round_frac), 1e-6), 1.0)
    x = dist / boundary
    slope = chamfer / (1.0 - w / 2.0)                 # reta que sai da face (x = 1, chamfer) e é tangente à parábola em x = w
    if x >= w:
        return chamfer - slope * (1.0 - x)
    return slope / (2.0 * w) * x * x


def waist_d_values(boundary, margin, round_frac=WAIST_ROUND_FRACTION, round_layers=10):
    """Posições axiais d >= 0 de uma metade do cutter "straight_flanks": várias na cintura arredondada, uma na junção, uma na face."""
    boundary = max(0.0, float(boundary))
    w = min(max(float(round_frac), 1e-6), 1.0) * boundary
    d_values = [w * k / float(round_layers) for k in range(round_layers)]
    d_values.append(w)
    if boundary - w > 1e-9:
        d_values.append(boundary)
    if margin > 1e-9:
        d_values.append(boundary + margin)
    return d_values


def _offset_rounded_rect(pts, width, height, corner_radius, expansion):
    """
    Desloca `expansion` mm, NA NORMAL, o contorno de um retângulo de cantos arredondados (pts = o próprio contorno).
    O contorno é o conjunto de pontos a distância `r` do retângulo interno; deslocar é afastar cada ponto desse
    retângulo ao longo da direção que o liga a ele (r -> r + expansion). Reta fica reta, arco mantém o centro e
    ganha raio r + expansion. Escalar largura e altura por fatores diferentes (como antes) abria mais nos cantos.
    """
    radius = min(max(float(corner_radius), 0.0), max(0.0, min(width, height) * 0.5 - 1e-5))
    if radius <= 1e-8:                         # canto vivo: só a escala reproduz o canto vivo (mesma quantidade de pontos)
        return pts * np.array([(width + 2 * expansion) / width, (height + 2 * expansion) / height])
    inner = np.array([width * 0.5 - radius, height * 0.5 - radius])
    nearest = np.clip(pts, -inner, inner)
    direction = pts - nearest
    length = np.linalg.norm(direction, axis=1, keepdims=True)
    length = np.where(length < 1e-12, 1.0, length)
    return nearest + direction * ((length + expansion) / length)


def _scale_profile(pts, shape, size, expansion, corner_radius=0.0):
    if expansion <= 1e-12:
        return pts
    if shape == "circle":
        radius = size
        return pts * ((radius + expansion) / radius)
    width, height = size
    return _offset_rounded_rect(pts, width, height, corner_radius, expansion)


def build_cutter_mesh(*, shape, size, axis, normal_sign, surface, wall_or_depth,
                      chamfer, margin, corner_radius, segments, center_uv,
                      through, position_axis=None, profile=PROFILE_CLASSIC):
    """
    Constrói um cutter em coordenadas de MUNDO.

    shape      : 'circle' (size = raio) ou 'rect' (size = (largura_u, altura_v))
    through    : True = passante (espessura da parede), False = rebaixo (profundidade)
    profile    : "classic" (boca aberta em S nas duas faces) ou "straight_flanks" (passante: igual ao clássico, mas com as
                 laterais retas; só a cintura, no centro, é suave)
    surface    : posição da superfície externa real ao longo de `axis`
    wall_or_depth : espessura da parede (passante) ou profundidade (rebaixo)
    center_uv  : (u, v) do centro do furo nos dois outros eixos
    """
    chamfer = max(0.0, float(chamfer))
    margin = max(0.0, float(margin))
    seg = max(1, int(segments))
    length = max(float(wall_or_depth), 1e-6)

    boundary = length / 2.0
    if through:
        taper_len = boundary          # a curva suave ocupa a parede inteira, de dentro para fora
    else:
        taper_len = min(chamfer, length * 0.45)
    flat_end = boundary - taper_len

    if shape == "circle":
        radius = max(float(size), 1e-6)
        base = circle_profile(radius, max(32, 4 * seg))
        scale_size = radius
    else:
        width, height = max(float(size[0]), 1e-6), max(float(size[1]), 1e-6)
        base = rounded_profile(width, height, max(0.0, float(corner_radius)), seg)
        scale_size = (width, height)

    if through:
        # Passante: margem nas DUAS bocas (simétrico).
        if through and profile == PROFILE_STRAIGHT:
            d_full_half = waist_d_values(boundary, margin)
        else:
            d_full_half = half_d_values(boundary, taper_len, margin)
        d_full = [-d for d in reversed(d_full_half[1:])] + d_full_half
    else:
        # Rebaixo: a margem existe só no lado de FORA. Ela é um anel EXTRA depois do anel pleno
        # da superfície (a região suave termina inteira na superfície e a margem segue dali),
        # em vez de empurrar esse anel para fora e esticar/"retrair" a região suave.
        inner_half = half_d_values(boundary, taper_len, 0.0)
        outer_half = half_d_values(boundary, taper_len, margin)
        if normal_sign > 0:
            positive, negative = outer_half, inner_half
        else:
            positive, negative = inner_half, outer_half
        d_full = [-d for d in reversed(negative[1:])] + positive

    rings = []
    straight = through and profile == PROFILE_STRAIGHT
    for d in d_full:
        e = _expansion_straight(abs(d), boundary, chamfer) if straight else _expansion(abs(d), flat_end, taper_len, chamfer)
        pts = _scale_profile(base, shape, scale_size, e, corner_radius)
        rings.append(local_to_world(pts[:, 0], pts[:, 1], np.full(len(pts), d), axis))

    verts, tris = loft_rings(rings)

    inward = -normal_sign
    offset = np.zeros(3)
    offset[AXIS_INDEX[axis]] = surface + inward * boundary
    others = [i for i in range(3) if i != AXIS_INDEX[axis]]
    offset[others[0]] = center_uv[0]
    offset[others[1]] = center_uv[1]
    return verts + offset, tris


def apply_world_scale(verts, center, scale):
    """Escala não uniforme (microfone ovalado) em torno de `center`, nos eixos do mundo."""
    s = np.array([max(float(v), 1e-4) for v in scale])
    if np.allclose(s, 1.0, atol=1e-9):
        return verts
    c = np.asarray(center, dtype=np.float64)
    return c + (verts - c) * s


def axis_from_normal(normal):
    ax, ay, az = abs(normal["x"]), abs(normal["y"]), abs(normal["z"])
    if ax >= ay and ax >= az:
        return "X"
    if ay >= az:
        return "Y"
    return "Z"


def cutter_from_object(obj, case_params, device):
    """Equivalente de build_cutter_for_object do gerador. Devolve (verts, tris)."""
    shape = obj.get("shape")
    normal = obj["normal"]
    axis = axis_from_normal(normal)
    pos = (obj["position_x_mm"], obj["position_y_mm"], obj["position_z_mm"])
    size = (obj["size_x_mm"], obj["size_y_mm"], obj["size_z_mm"])
    normal_sign = 1.0 if normal[axis.lower()] >= 0 else -1.0
    op = obj.get("role_operation")

    wall = float(case_params["wall_thickness_mm"])
    back = float(case_params["back_thickness_mm"])
    clearance = float(case_params["clearance_mm"])
    margin = max(0.05, float(case_params.get("cutter_margin_mm", 1.0)))
    chamfer = max(0.0, float(case_params.get("cutout_bevel_mm", case_params.get("outer_bevel_mm", 0.4))))
    # Suavização própria deste furo (0 = boca reta); ausente = valor global.
    if obj.get("cutout_bevel_mm") is not None:
        chamfer = max(0.0, float(obj["cutout_bevel_mm"]))
    segments = max(1, int(case_params.get("edge_segments", 6)))
    profile = case_params.get("cutout_profile", PROFILE_STRAIGHT)
    profile = profile if profile in HOLE_PROFILES else PROFILE_STRAIGHT

    outer_w = device["width_mm"] + 2 * clearance + 2 * wall
    outer_h = device["height_mm"] + 2 * clearance + 2 * wall
    z_min = -device["thickness_mm"] / 2.0 - back
    z_max = device["thickness_mm"] / 2.0 + clearance + float(case_params["front_lip_height_mm"])

    if axis == "X":
        surface, wall_t = normal_sign * outer_w * 0.5, wall
        pu, pv, center_uv = size[1], size[2], (pos[1], pos[2])
    elif axis == "Y":
        surface, wall_t = normal_sign * outer_h * 0.5, wall
        pu, pv, center_uv = size[0], size[2], (pos[0], pos[2])
    else:
        surface = z_max if normal_sign > 0 else z_min
        wall_t = wall if normal_sign > 0 else back
        pu, pv, center_uv = size[0], size[1], (pos[0], pos[1])

    radius_req = obj.get("corner_radius_mm")
    radius_req = 0.0 if radius_req is None or radius_req < 0 else float(radius_req)
    through = op == OP_FURO or obj.get("role") in THROUGH_PATH_ROLES

    if through:
        length = wall_t
    else:
        length = max(float(obj.get("depth_mm") or size[AXIS_INDEX[axis]]), 0.01)

    if shape == "circle":
        shp, shp_size = "circle", max(float(obj.get("radius_mm") or 0.0), 1e-6)
    else:
        shp, shp_size = "rect", (pu, pv)

    verts, tris = build_cutter_mesh(
        shape=shp, size=shp_size, axis=axis, normal_sign=normal_sign, surface=surface,
        wall_or_depth=length, chamfer=chamfer, margin=margin, corner_radius=radius_req,
        segments=segments, center_uv=center_uv, through=through, profile=profile,
    )

    scale = obj.get("cutter_scale")
    if scale:
        verts = apply_world_scale(verts, pos, (scale.get("x", 1.0), scale.get("y", 1.0), scale.get("z", 1.0)))
    return verts, tris


def shrink_support_mesh(verts, axis, margin_mm, percent, min_scale=0.5):
    """
    Suporte exportado (cortes/*.stl) que ENCAIXA no furo: o cutter sai com a margem de segurança
    (`cutter_margin_mm`) e a boca chanfrada, então é maior que o furo. Aqui o corte é reduzido, em torno do
    eixo do furo, para ficar `percent`% da margem MENOR que o furo de cada lado (padrão 80%; 0 desliga).

    Escala DINÂMICA: o recuo por lado é fixo em mm (percent% x margem), então a escala de cada eixo depende do
    tamanho real do corte (largura medida na própria malha, incluindo a boca): s = 1 - 2*recuo/largura. Cortes
    pequenos não somem: s nunca fica abaixo de `min_scale`. O comprimento ao longo do eixo não muda.
    """

    verts = np.asarray(verts, dtype=np.float64)
    percent = max(0.0, min(100.0, float(percent)))
    inset = percent / 100.0 * max(0.0, float(margin_mm))
    if inset <= 1e-9 or not len(verts):
        return verts
    out = verts.copy()
    for k in range(3):
        if k == AXIS_INDEX[axis]:
            continue
        low, high = float(verts[:, k].min()), float(verts[:, k].max())
        width = high - low
        if width <= 1e-9:
            continue
        scale = max(float(min_scale), 1.0 - 2.0 * inset / width)
        mid = 0.5 * (low + high)
        out[:, k] = mid + (verts[:, k] - mid) * scale
    return out


def orient_for_print(verts, axis, normal_sign):
    """
    Posição de impressão do suporte (item 7): gira o suporte para que a direção "para fora da capinha" do furo
    (`axis` + `normal_sign`) aponte para +Z. A extremidade plana (lado de dentro) fica na mesa e a boca chanfrada
    fica para cima, o que dispensa suporte de impressão. Depois, centraliza em X/Y no zero e põe a base em Z = 0.

    Só rotações próprias (sem espelhar): o sentido das faces é preservado.
    """

    v = np.asarray(verts, dtype=np.float64)
    if not len(v):
        return v
    k = AXIS_INDEX[axis]
    sign = 1.0 if normal_sign >= 0 else -1.0
    out = np.empty_like(v)
    if k == 2:
        if sign > 0:                      # já aponta para cima
            out[:] = v
        else:                             # 180 graus em torno de X: (x, y, z) -> (x, -y, -z)
            out[:, 0], out[:, 1], out[:, 2] = v[:, 0], -v[:, 1], -v[:, 2]
    elif k == 0:                          # +X -> +Z: 90 graus em torno de Y: (x, y, z) -> (-z, y, x)
        if sign > 0:
            out[:, 0], out[:, 1], out[:, 2] = -v[:, 2], v[:, 1], v[:, 0]
        else:                             # -X -> +Z: (x, y, z) -> (z, y, -x)
            out[:, 0], out[:, 1], out[:, 2] = v[:, 2], v[:, 1], -v[:, 0]
    else:                                 # +Y -> +Z: 90 graus em torno de X: (x, y, z) -> (x, -z, y)
        if sign > 0:
            out[:, 0], out[:, 1], out[:, 2] = v[:, 0], -v[:, 2], v[:, 1]
        else:                             # -Y -> +Z: (x, y, z) -> (x, z, -y)
            out[:, 0], out[:, 1], out[:, 2] = v[:, 0], v[:, 2], -v[:, 1]
    for i in range(2):
        out[:, i] -= 0.5 * (out[:, i].min() + out[:, i].max())
    out[:, 2] -= out[:, 2].min()
    return out
