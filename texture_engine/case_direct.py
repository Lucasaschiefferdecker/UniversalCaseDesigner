"""
MOTOR DIRETO DA CAPINHA - Fase 1 (envelope externo; sem Qt).

Gera o relevo da capinha DIRETO sobre o envelope externo (caixa de cantos e bordas arredondados), com a malha por fórmula do
motor direto (texture_engine/direct_engine.py: ladrilhos RTIN, sem remalhagem e sem refino por tentativa e erro), em vez do
motor antigo (texture_engine/apply.py e os módulos de remalhagem). Quem COMPÕE o resultado com a casca é o
engine/case_builder.py, por Boolean:

    casca texturizada = envelope_texturizado - (envelope_liso - casca)

O que este módulo entrega (ver docs/historico/fases/FASE_1_MOTOR_DIRETO_CAPINHA.txt):

  1. check_envelope(outer)            -> medidas do modelo analítico, ou DirectUnavailable com o MOTIVO (volta ao motor antigo)
  2. wanted_outer_regions(settings)   -> regiões externas pedidas; DirectUnavailable se houver região INTERNA (Fase 3)
  3. classify_points(p, n, specs)     -> região de cada VÉRTICE (mesma regra de apply.classify_triangles, mas por ponto)
  4. make_height_factory(...)         -> a função de altura injetada no render_box: a MESMA displacement_pixels de hoje
                                         (mapeamento em fita nas paredes, geodésica no fundo, antialias), só nas regiões
                                         escolhidas, com o limite de depressão (espessura mínima) já aplicado na altura
  5. build_textured_envelope(...)     -> malha do envelope texturizado no sistema do envelope da capinha (z_min a z_max)

FASE 2 (0_29_7) - as três rampas do motor antigo, agora FÓRMULAS sobre as coordenadas desenroladas (sem grafo, sem malha):
  - edge_blend: o relevo desce suave (smoothstep) até 0 na fronteira com uma região vizinha NÃO escolhida. A distância é o
    comprimento de arco no PERFIL (a coordenada v da fita, mapping.profile_param) e, entre parede e canto, o arco no CONTORNO;
  - seam_blend: tampa plana x arredondamento (back_outer x edge_back_outer) misturam os dois mapeamentos pelo peso de
    apply.seam_weights (a mesma conta de apply.blend_seams, com a normal analítica);
  - rim: o relevo some perto da abertura do lábio (a borda do recorte que existe ANTES dos furos), a holes_margin_mm do contorno
    da abertura (bolso encolhido pela espessura do lábio; distância em planta, aproximação do arco real).
SUAVIZAÇÃO NA MALHA (Fase 3 do plano PLANO_SUAVIZACAO_NA_MALHA): o envelope externo e o bolso são suavizados depois da solda,
dentro do render_box (mesh_melt), e o mapa entra cru. A altura injetada leva os ganchos que o render_box usa para isso:
active(p, n) (quem pode mudar), to_relief / from_relief (no bolso, altura da caixa <-> profundidade) e clamp (limites).
O lábio (case_lip) usa o mesmo mesh_melt na própria grade.
"""

import threading

import numpy as np

from texture_engine import box_param as bp

# regiões do envelope externo (nomes de texture_engine.apply.REGION_ORDER) que o motor direto sabe gerar na Fase 1
OUTER_REGIONS = ("back_outer", "edge_back_outer", "walls_outer", "corners_outer", "edge_lip_outer", "lip_outer")
EDGE_ANGLE_MIN_DEG = 89.9            # o motor direto só conhece a borda em QUARTO DE CÍRCULO (ângulo de suavização = 90 graus)
SHAPE_TOL_MM = 1e-6                  # o envelope do projeto precisa bater com a fórmula nesta tolerância (raios e medidas)
UNLIMITED_TRIANGLES = 10 ** 9        # acima disto o teto de triângulos é tratado como "sem teto"
INNER_BOX_REGIONS = ("floor_inner", "edge_floor_inner", "walls_inner")           # Fase 3a: o bolso (caixa arredondada)
LIP_PROFILE_REGIONS = ("lip_inner", "lip_under", "lip_bevel", "lip_recess")      # Fase 3b: perfil do lábio (texture_engine/case_lip.py)
POCKET_BIAS_MM = 0.05                # encolhe o bolso onde não há relevo: fica DENTRO do vazio real (sem lâminas na casca)
MIN_RIM_MM = 0.05                    # mesmo com margem zero o relevo some antes do fim do topo plano
POCKET_TOP_MARGIN_MM = 0.05          # o relevo das paredes internas termina esta folga + o raio do topo abaixo do lábio


class TextureEngineError(Exception):
    """
    Erro da texturização da capinha (0_29_8: o motor direto é o ÚNICO; não há volta ao motor antigo). A mensagem, em português, é
    a que o usuário lê: o que falhou e, quando existe, o que mudar no projeto. A exportação PARA com ela (nada sai liso em silêncio).
    """


class DirectUnavailable(TextureEngineError):
    """O motor direto não atende este caso (o envelope não bate com a fórmula, região ainda não suportada...). A mensagem é o MOTIVO."""


# ---------------------------------------------------------------------------
# Verificações (tudo que faria o motor direto gerar um envelope DIFERENTE do real cai no motor antigo)
# ---------------------------------------------------------------------------

def check_envelope(outer, edge_angle_deg=90.0):
    """
    Medidas validadas do modelo analítico (box_param.make_dims) para o envelope `outer` (dict de texture_geometry: width, height,
    z_min, z_max, corner_r, edge_r). Levanta DirectUnavailable quando a fórmula não descreve esse envelope EXATAMENTE:
    ângulo de suavização diferente de 90 graus, raio da borda maior que o do canto (a fórmula exige borda <= canto), ou
    qualquer medida que o make_dims precisaria corrigir.
    """
    if hasattr(outer, "region_specs"):
        raise DirectUnavailable("envelope de malha genérica (STL): o motor direto precisa da fórmula da superfície")
    if float(edge_angle_deg) < EDGE_ANGLE_MIN_DEG:
        raise DirectUnavailable("o ângulo de suavização da borda externa é %.1f graus (o motor direto só conhece o quarto de "
                                "círculo, 90 graus)" % float(edge_angle_deg))
    try:
        length, width = float(outer["width"]), float(outer["height"])
        thickness = float(outer["z_max"]) - float(outer["z_min"])
        corner, edge = float(outer["corner_r"]), float(outer["edge_r"])
    except (KeyError, TypeError, ValueError):
        raise DirectUnavailable("medidas do envelope externo incompletas")
    if edge > corner + SHAPE_TOL_MM:
        raise DirectUnavailable("raio da borda (%.3f mm) maior que o raio do canto (%.3f mm): a fórmula do motor direto exige "
                                "borda <= canto. Reduza o \"Raio borda Z\" ou aumente o raio dos cantos." % (edge, corner))
    try:
        dims = bp.make_dims(length, width, thickness, corner, edge)
    except bp.BoxError as exc:
        raise DirectUnavailable(str(exc))
    if abs(dims["R"] - corner) > SHAPE_TOL_MM or abs(dims["e"] - edge) > SHAPE_TOL_MM:
        raise DirectUnavailable("o envelope precisaria ser corrigido para caber na fórmula (%s)" % "; ".join(dims["log"]))
    return dims


def wanted_outer_regions(settings):
    """Regiões EXTERNAS pedidas (ordem de apply.REGION_ORDER); levanta DirectUnavailable se houver região do lábio ou nenhuma região."""
    return split_regions(settings)[0] or _raise_none()


def _raise_none():
    raise DirectUnavailable("nenhuma região externa escolhida")


def unsupported_reason(outer, inner, outer_angle_deg, inner_angle_deg, settings):
    """
    "" se o motor direto atende estas medidas com as regiões escolhidas; senão o motivo, em português. Serve para avisar na
    janela Texturizar ANTES da exportação (mesmas verificações que a exportação faz).
    """
    try:
        outer_regions, inner_regions = split_regions(settings)
        if outer_regions:
            check_envelope(outer, outer_angle_deg)
        if inner_regions:
            check_pocket(inner, inner_angle_deg)
    except DirectUnavailable as exc:
        return str(exc)
    return ""


def split_regions(settings):
    """
    (externas, internas do bolso) pedidas, cada lista na ordem de apply.REGION_ORDER. As regiões do perfil do lábio saem em
    `lip_regions`. Levanta DirectUnavailable se nenhuma região (externa, do bolso ou do lábio) foi escolhida.
    """
    from texture_engine.apply import REGION_ORDER
    chosen = set((settings or {}).get("regions") or ())
    outer = [name for name in REGION_ORDER if name in chosen and name in OUTER_REGIONS]
    inner = [name for name in REGION_ORDER if name in chosen and name in INNER_BOX_REGIONS]
    if not outer and not inner and not lip_regions(settings):
        raise DirectUnavailable("nenhuma região escolhida")
    return outer, inner


def lip_regions(settings):
    """Regiões do PERFIL DO LÁBIO pedidas (Fase 3b), na ordem de apply.REGION_ORDER."""
    from texture_engine.apply import REGION_ORDER
    chosen = set((settings or {}).get("regions") or ())
    return [name for name in REGION_ORDER if name in chosen and name in LIP_PROFILE_REGIONS]


def check_pocket(inner, edge_angle_deg=90.0):
    """
    Medidas validadas do modelo analítico do BOLSO (caixa arredondada de largura/altura do bolso, do fundo `z_min` até o início do
    lábio `lip_z_start`) e z onde o relevo das paredes internas termina. Levanta DirectUnavailable quando a fórmula não descreve o
    bolso EXATAMENTE (ângulo da borda interna diferente de 90 graus, canto zero, raios que o make_dims corrigiria).
    """
    if inner is None:
        raise DirectUnavailable("o projeto não tem bolso para texturizar")
    if float(edge_angle_deg) < EDGE_ANGLE_MIN_DEG:
        raise DirectUnavailable("o ângulo de suavização da borda interna é %.1f graus (o motor direto só conhece o quarto de "
                                "círculo, 90 graus)" % float(edge_angle_deg))
    try:
        length, width = float(inner["width"]), float(inner["height"])
        z_bottom, z_lip = float(inner["z_min"]), float(inner["lip_z_start"])
        corner, edge = float(inner["corner_r"]), float(inner["edge_r"])
    except (KeyError, TypeError, ValueError):
        raise DirectUnavailable("medidas do bolso incompletas")
    if corner <= 0.0:
        raise DirectUnavailable("o canto do bolso tem raio zero: a fórmula do motor direto exige raio de canto maior que zero")
    if edge > corner + SHAPE_TOL_MM:
        raise DirectUnavailable("raio da borda interna (%.3f mm) maior que o raio do canto do bolso (%.3f mm)" % (edge, corner))
    try:
        dims = bp.make_dims(length, width, z_lip - z_bottom, corner, edge)
    except bp.BoxError as exc:
        raise DirectUnavailable("bolso: " + str(exc))
    if abs(dims["R"] - corner) > SHAPE_TOL_MM or abs(dims["e"] - edge) > SHAPE_TOL_MM:
        raise DirectUnavailable("o bolso precisaria ser corrigido para caber na fórmula (%s)" % "; ".join(dims["log"]))
    dims["z_top_relief"] = z_lip - dims["e"] - POCKET_TOP_MARGIN_MM      # as paredes internas só recebem relevo abaixo disto
    return dims


def box_mesh(x0, x1, y0, y1, z0, z1):
    """Paralelepípedo (verts (8, 3), tris (12, 3)) com a normal para fora: faixa usada para recortar camadas de Boolean."""
    v = np.array([[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
                  [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]], dtype=np.float64)
    t = np.array([[0, 3, 2], [0, 2, 1], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4],
                  [2, 3, 7], [2, 7, 6], [0, 4, 7], [0, 7, 3], [1, 2, 6], [1, 6, 5]], dtype=np.int64)
    return v, t


# ---------------------------------------------------------------------------
# Região de cada vértice
# ---------------------------------------------------------------------------

def classify_points(points, normals, specs):
    """
    Rótulo por PONTO: 0 = fora de qualquer região; k = índice (1..) da primeira região de `specs` que o contém. É a mesma regra de
    texture_engine.apply.classify_triangles (faixa de nz, zona do arredondamento, zona do canto), mas aplicada ao vértice e com a
    normal ANALÍTICA (os pontos já estão exatamente sobre a superfície, então não há tolerância de distância).
    `points`/`normals` no mesmo sistema das regiões (o do envelope da capinha).
    """
    from texture_engine import apply as ap

    points = np.asarray(points, dtype=np.float64)
    normals = np.asarray(normals, dtype=np.float64)
    label = np.zeros(len(points), dtype=np.int32)
    if not len(points) or not specs:
        return label
    zones = {}

    def zone_of(kind, frame):
        key = (kind,) + tuple(frame.get(n) for n in ("width", "height", "z_min", "z_max", "corner_r", "edge_r"))
        if key not in zones:
            zones[key] = ap.edge_arc_zone(points, frame) if kind == "arc" else ap.corner_zone(points, frame)
        return zones[key]

    for k, spec in enumerate(specs, start=1):
        free = np.nonzero(label == 0)[0]
        if not len(free):
            break
        lo_nz, hi_nz = spec["nz"]
        nz = spec["sign"] * normals[free, 2]
        keep = (nz >= lo_nz) & (nz <= hi_nz)
        if spec.get("z_top") is not None:                      # regiões do bolso: só abaixo do lábio (Fase 3a)
            keep &= points[free, 2] <= float(spec["z_top"])
        frame = spec.get("frame")
        zone = spec.get("zone")
        if zone and frame is not None:
            arc, top = (values[free] for values in zone_of("arc", frame))
            keep &= (~arc) if zone == "flat" else (arc & top if zone == "arc_top" else arc & ~top)
        xy_zone = spec.get("xy_zone")
        if xy_zone and frame is not None:
            corner = zone_of("corner", frame)[free]
            keep &= corner if xy_zone == "corner" else ~corner
        label[free[keep]] = k
    return label


# ---------------------------------------------------------------------------
# Rampas (Fase 2): distância à fronteira, em fórmulas
# ---------------------------------------------------------------------------

SIDE_REGIONS = ("walls_outer", "corners_outer")


def _smooth01(t):
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def profile_bounds(frame):
    """
    Fronteiras entre as regiões ao longo do PERFIL, em comprimento de arco (coordenada v de mapping.profile_param; 0 no meio da
    altura): B1 tampa plana | arredondamento de baixo, B2 arredondamento | parede, B3 parede | arredondamento de cima,
    B4 arredondamento | lábio plano.
    """
    hz = 0.5 * (float(frame["z_max"]) - float(frame["z_min"]))
    e = max(0.0, min(float(frame.get("edge_r", 0.0)), hz))
    arc = 0.5 * np.pi * e
    return {"B1": -(hz - e) - arc, "B2": -(hz - e), "B3": hz - e, "B4": hz - e + arc}


def side_boundary_distance(points, frame, in_corner):
    """
    Distância (mm, sobre a superfície) de cada ponto de parede/canto à fronteira entre PAREDE RETA e CANTO VERTICAL: na parede,
    o que falta andar em linha reta até o canto começar; no canto, o arco (no raio do ponto) até a ponta mais próxima.
    """
    p = np.asarray(points, dtype=np.float64)
    r = max(0.0, float(frame["corner_r"]))
    qx = np.abs(p[:, 0]) - (float(frame["width"]) / 2.0 - r)
    qy = np.abs(p[:, 1]) - (float(frame["height"]) / 2.0 - r)
    straight = np.where(qx >= qy, -qy, -qx)
    phi = np.arctan2(np.maximum(qy, 0.0), np.maximum(qx, 1e-12))
    arc = np.hypot(np.maximum(qx, 0.0), np.maximum(qy, 0.0)) * np.minimum(phi, 0.5 * np.pi - phi)
    return np.where(in_corner, arc, np.maximum(straight, 0.0))


def region_fade(name, points, frame, chosen, blend_mm, seam_blend, rim_mm=0.0, opening=None, z_end=None):
    """
    Fator 0..1 de cada ponto da região `name` (pontos no sistema da capinha): 0 colado numa fronteira com superfície lisa (ou
    com a abertura do lábio) e 1 a `blend_mm` / `rim_mm` ou mais. `chosen` = conjunto das regiões escolhidas. Fronteira com região
    escolhida de mapeamento CONTÍNUO (fita) não tem rampa; tampa x arredondamento só dispensa a rampa se `seam_blend` estiver ligado.
    """
    from texture_engine import apply as ap
    from texture_engine.mapping import outline_param, profile_param

    p = np.asarray(points, dtype=np.float64)
    fade = np.ones(len(p), dtype=np.float64)
    if not len(p):
        return fade
    want_blend = blend_mm > 0.0
    if name in INNER_BOX_REGIONS:                        # Fase 3a: o bolso (a fronteira de cima é onde o relevo termina: z_end)
        if not want_blend:
            return fade
        a, b, r = float(frame["width"]) / 2.0, float(frame["height"]) / 2.0, float(frame["corner_r"])
        _s, dist, _length = outline_param(p[:, 0], p[:, 1], a, b, r)
        v = profile_param(dist, p[:, 2], frame["z_min"], frame["z_max"], frame["edge_r"])
        bd = profile_bounds(frame)
        open_dist = []
        if name == "floor_inner":
            if "edge_floor_inner" not in chosen or not seam_blend:
                open_dist.append(np.abs(v - bd["B1"]))
        elif name == "edge_floor_inner":
            if "floor_inner" not in chosen or not seam_blend:
                open_dist.append(np.abs(v - bd["B1"]))
            if "walls_inner" not in chosen:
                open_dist.append(np.abs(v - bd["B2"]))
        else:                                            # walls_inner
            if "edge_floor_inner" not in chosen:
                open_dist.append(np.abs(v - bd["B2"]))
            if z_end is not None:
                open_dist.append(np.maximum(float(z_end) - p[:, 2], 0.0))
        for d in open_dist:
            fade = np.minimum(fade, _smooth01(d / float(blend_mm)))
        return fade
    want_rim = rim_mm > 0.0 and opening is not None and name in ("lip_outer", "edge_lip_outer")
    if not want_blend and not want_rim:
        return fade
    if want_blend:
        a, b, r = float(frame["width"]) / 2.0, float(frame["height"]) / 2.0, float(frame["corner_r"])
        _s, dist, _length = outline_param(p[:, 0], p[:, 1], a, b, r)
        v = profile_param(dist, p[:, 2], frame["z_min"], frame["z_max"], frame["edge_r"])
        bd = profile_bounds(frame)
        in_corner = ap.corner_zone(p, frame)
        inf = np.full(len(p), np.inf)
        open_dist = []                                   # distâncias às fronteiras ABERTAS (sem região escolhida contínua)

        def side_chosen():
            return np.where(in_corner, "corners_outer" in chosen, "walls_outer" in chosen)

        if name == "back_outer":
            if "edge_back_outer" not in chosen or not seam_blend:
                open_dist.append(np.abs(v - bd["B1"]))
        elif name == "edge_back_outer":
            if "back_outer" not in chosen or not seam_blend:
                open_dist.append(np.abs(v - bd["B1"]))
            open_dist.append(np.where(side_chosen(), inf, np.abs(v - bd["B2"])))
        elif name in SIDE_REGIONS:
            if "edge_back_outer" not in chosen:
                open_dist.append(np.abs(v - bd["B2"]))
            if "edge_lip_outer" not in chosen:
                open_dist.append(np.abs(v - bd["B3"]))
            other = "corners_outer" if name == "walls_outer" else "walls_outer"
            if other not in chosen:
                open_dist.append(side_boundary_distance(p, frame, in_corner))
        elif name == "edge_lip_outer":
            open_dist.append(np.where(side_chosen(), inf, np.abs(v - bd["B3"])))
            if "lip_outer" not in chosen:
                open_dist.append(np.abs(v - bd["B4"]))
        elif name == "lip_outer":
            if "edge_lip_outer" not in chosen:
                open_dist.append(np.abs(v - bd["B4"]))
        for d in open_dist:
            fade = np.minimum(fade, _smooth01(d / float(blend_mm)))
    if want_rim:
        _s, d_open, _length = outline_param(p[:, 0], p[:, 1], opening["a"], opening["b"], opening["r"])
        fade = np.minimum(fade, _smooth01(d_open / float(rim_mm)))      # d_open < 0 = sobre a abertura (será cortado): relevo 0
    return fade


def top_flat_end(inner, lip_thickness_mm):
    """
    Até que distância para dentro do bolso vai o TOPO PLANO do lábio: a espessura menos o bisel. Sem perfil, a espessura.
    Relevo positivo depois desse ponto ficaria suspenso sobre o bisel (aba de centésimos de mm).
    """
    info = (inner or {}).get("lip_profile")
    if info:
        points, kinds = info["points"], info["kinds"]
        ends = [points[k % len(points)][0] for i, kind in enumerate(kinds) if kind == "top" for k in (i, i + 1)]
        if ends:
            return min(float(lip_thickness_mm), float(max(ends)))
    return float(lip_thickness_mm)


def opening_outline(inner, lip_thickness_mm):
    """Contorno da ABERTURA do lábio em planta (a/b/r de mapping.outline_param): o bolso encolhido pela espessura do lábio."""
    if not inner:
        return None
    lip = max(0.0, float(lip_thickness_mm))
    a = float(inner["width"]) / 2.0 - lip
    b = float(inner["height"]) / 2.0 - lip
    if a <= 0.0 or b <= 0.0:
        return None
    return {"a": a, "b": b, "r": max(1e-9, min(float(inner["corner_r"]) - lip, a, b))}


# ---------------------------------------------------------------------------
# Altura injetada no render_box
# ---------------------------------------------------------------------------

def make_height_factory(specs, z_offset, max_inward_mm=None, surface_mapping=True, seamless=True, geodesic=True, stats=None,
                        blend_mm=0.0, seam_blend=False, rim_mm=0.0, opening=None, pocket_bias_mm=None, z_end=None):
    """
    Fábrica para o gancho `height_factory` de direct_engine.render_box. O render_box chama fabrica(mapa, tile_mm, passo_mm) com o
    mapa já preparado e recebe `altura(p, n)`. `p`/`n` vêm no sistema LOCAL da caixa (z de 0 a T); `z_offset` (= z_min do
    envelope ou do bolso) os leva ao sistema das regiões, que é o da capinha. `n` é a normal da CAIXA (gradiente do SDF, para fora
    da caixa); as regiões internas usam spec["sign"] = -1 para obter a normal para fora do MATERIAL.
      - região por vértice: classify_points; fora das regiões escolhidas a altura é 0 (a superfície fica lisa);
      - altura = geodesic.displacement_pixels (a MESMA função do motor antigo) com o antialias na escala da grade;
      - emendas (apply.SEAM_PAIRS: tampa x arredondamento e fundo do bolso x arredondamento) pelo peso de apply.seam_weights;
      - rampa até a fronteira com região lisa (blend_mm), rampa na abertura do lábio (rim_mm, `opening`) e, no bolso, o fim do
        relevo das paredes (z_end); tudo em fórmula (region_fade);
      - regiões INTERNAS só afundam (como o motor antigo: relevo positivo é cortado em 0);
      - limite de depressão: a altura nunca passa de -max_inward_mm (parede livre = espessura - espessura mínima).
    Modo BOLSO (`pocket_bias_mm` não é None): devolve a altura da caixa do bolso, que CRESCE onde o material afunda
    (h = profundidade) e fica encolhida `pocket_bias_mm` onde não há relevo (h = -bias, dentro do vazio real); a transição é suave
    até 2 x bias de profundidade, para a profundidade total valer a partir daí.
    `stats` (dict opcional) recebe contagens de vértices por região e de vértices com rampa/emenda (só informativo: soma também as
    amostras de verificação e não é exato com threads).
    """
    from texture_engine import antialias as aa
    from texture_engine import apply as ap
    from texture_engine.geodesic import displacement_pixels

    offset = np.array([0.0, 0.0, float(z_offset)])
    floor = None if max_inward_mm is None else -max(0.0, float(max_inward_mm))
    chosen = {spec["name"] for spec in specs}
    by_name = {spec["name"]: spec for spec in specs}
    seam_pairs = [(planar, ribbon) for planar, ribbon in ap.SEAM_PAIRS if planar in chosen and ribbon in chosen] if seam_blend else []
    seam_on = bool(seam_pairs)
    bias = None if pocket_bias_mm is None else max(1e-9, float(pocket_bias_mm))

    def to_box(depth):
        """Modo bolso: profundidade -> altura da caixa (função crescente; igual à profundidade a partir de 2 x bias)."""
        return depth - bias * (1.0 - _smooth01(depth / (2.0 * bias)))

    if bias is not None:
        table_depth = np.linspace(0.0, 2.0 * bias, 4097)
        table_box = to_box(table_depth)

    def to_relief(box_h):
        """Altura devolvida por height() -> o relevo que a suavização trabalha (no bolso, a profundidade, >= 0)."""
        if bias is None:
            return box_h
        return np.where(box_h >= 2.0 * bias, box_h, np.interp(box_h, table_box, table_depth))

    def from_relief(relief):
        return relief if bias is None else to_box(relief)

    limit_state = {"floor": None if floor is None else -floor, "reach": 0.0}     # reach: maior afundamento pedido
    reach_lock = threading.Lock()

    def note_reach(value):
        with reach_lock:
            limit_state["reach"] = max(limit_state["reach"], float(value))

    def clamp(relief):
        """Os mesmos limites de height(), aplicados de novo depois de suavizar."""
        if np.size(relief):
            note_reach(np.max(relief) if bias is not None else -np.min(relief))
        if bias is None:
            return relief if floor is None else np.maximum(relief, floor)
        return np.clip(relief, 0.0, None if floor is None else -floor)       # no bolso: nunca negativo (só afunda)

    def count(key, amount):
        if stats is not None and amount:
            stats[key] = stats.get(key, 0) + int(amount)

    def factory(depth_map, tile_mm, step_mm):
        mip = aa.MipDepth(depth_map)

        def displacement(spec, world, material_normals, footprint):
            return displacement_pixels(world, material_normals, spec, depth_map, tile_mm, surface_mapping, seamless, geodesic,
                                       footprint, mip)

        def height(points, normals):
            pts = np.asarray(points, dtype=np.float64)
            result = np.zeros(len(pts), dtype=np.float64)
            if not len(pts):
                return result
            world = pts + offset
            nrm = np.asarray(normals, dtype=np.float64)
            label = classify_points(world, nrm, specs)
            for k, spec in enumerate(specs, start=1):
                idx = np.nonzero(label == k)[0]
                if not len(idx):
                    continue
                w_idx = world[idx]
                n_idx = spec["sign"] * nrm[idx]                       # normal para fora do MATERIAL
                footprint = np.full(len(idx), float(step_mm), dtype=np.float64)
                values = displacement(spec, w_idx, n_idx, footprint)
                count(spec["name"], len(idx))
                for planar, ribbon in seam_pairs:
                    if spec["name"] not in (planar, ribbon):
                        continue
                    # emenda plano x fita: mistura os dois mapeamentos na faixa (mesma conta de apply.blend_seams)
                    w = ap.seam_weights(n_idx[:, 2], planar)
                    band = np.nonzero((w > 0.0) & (w < 1.0))[0]
                    if len(band):
                        d_plane = displacement(by_name[planar], w_idx[band], n_idx[band], footprint[band])
                        d_ribbon = displacement(by_name[ribbon], w_idx[band], n_idx[band], footprint[band])
                        values[band] = (1.0 - w[band]) * d_plane + w[band] * d_ribbon
                        count("emenda", len(band))
                if blend_mm > 0.0 or rim_mm > 0.0:
                    fade = region_fade(spec["name"], w_idx, spec["frame"], chosen, blend_mm, seam_on, rim_mm, opening, z_end)
                    count("rampa", np.count_nonzero(fade < 1.0))
                    values = values * fade
                if spec["name"] in INNER_BOX_REGIONS:
                    values = np.minimum(values, 0.0)                  # o bolso só afunda (relevo encostaria no aparelho)
                result[idx] = values
            note_reach(-result.min())
            if floor is not None:
                np.maximum(result, floor, out=result)
            if bias is not None:                                      # modo bolso: h_caixa = profundidade - encolhimento
                return to_box(-np.minimum(result, 0.0))
            return result

        def active(points, normals):
            """True onde a suavização pode mexer: região escolhida E rampa > 0 (altura zero dentro da região conta)."""
            pts = np.asarray(points, dtype=np.float64)
            world = pts + offset
            label = classify_points(world, np.asarray(normals, dtype=np.float64), specs)
            result = label > 0
            if blend_mm > 0.0 or rim_mm > 0.0:
                for k, spec in enumerate(specs, start=1):
                    idx = np.nonzero(label == k)[0]
                    if len(idx):
                        result[idx] = region_fade(spec["name"], world[idx], spec["frame"], chosen, blend_mm, seam_on, rim_mm,
                                                  opening, z_end) > 0.0
            return result

        height.active = active
        height.to_relief = to_relief
        height.from_relief = from_relief
        height.clamp = clamp
        return height

    # 0_47_15: tudo o que muda a altura, para a chave do ponto de retorno (o mapa e o passo entram pelo render_box)
    factory.cache_data = {
        "specs": specs, "z_offset": float(z_offset), "surface_mapping": surface_mapping,
        "seamless": seamless, "geodesic": geodesic, "blend_mm": blend_mm, "seam_blend": seam_blend, "rim_mm": rim_mm,
        "opening": opening, "bias": bias, "z_end": z_end}
    factory.stats = stats
    factory.limit = limit_state          # fora da chave: o cache vale enquanto o limite não cortar nada (direct_engine)
    return factory


# ---------------------------------------------------------------------------
# Envelope texturizado
# ---------------------------------------------------------------------------

def build_textured_envelope(depth, outer, settings, max_inward_mm=None, lip_thickness_mm=0.8, edge_angle_deg=90.0, workers=None,
                            progress=None, cancel_check=None, inner=None):
    """
    Malha do envelope externo da capinha com o relevo `depth` (H, W, mm; texture_engine.depth.depth_map) nas regiões externas
    escolhidas. Devolve {"verts", "tris", "info", "note", "regions"}: a malha já está no sistema do envelope da capinha
    (z_min a z_max), fechada, com a normal para fora; "regions" = vértices por região (informativo).
    `settings`: configurações efetivas (engine_options.overlay): tile_mm, quality, smoothing, regions, surface_mapping,
    seamless_wrap, geodesic_displacement, seam_blend, edge_blend_mm, holes_margin_mm. `inner` = bolso (texture_geometry), usado
    para achar a abertura do lábio (rampa holes_margin_mm). Levanta DirectUnavailable (motivo em português) quando o caso não é atendido, e
    test_model.Cancelled se `cancel_check()` ficar verdadeiro. Não faz Boolean: quem compõe com a casca é o case_builder.
    """
    from texture_engine import apply as ap
    from texture_engine import direct_engine

    dims = check_envelope(outer, edge_angle_deg)
    dims["warp"] = True                                    # 0_47_19: espaçamento uniforme nos arcos (box_param.warp_proxy)
    wanted = wanted_outer_regions(settings)
    depth = np.asarray(depth, dtype=np.float64)
    if depth.ndim != 2 or not depth.size or not np.any(depth):
        raise DirectUnavailable("imagem de relevo neutra (nada a deslocar)")
    specs = ap._region_specs(outer, None, set(wanted), float(lip_thickness_mm))
    if not specs:
        raise DirectUnavailable("nenhuma região externa disponível")
    stats = {}
    factory = make_height_factory(
        specs, float(outer["z_min"]), max_inward_mm=max_inward_mm,
        surface_mapping=bool(settings.get("surface_mapping", True)), seamless=bool(settings.get("seamless_wrap", True)),
        geodesic=bool(settings.get("geodesic_displacement", True)), stats=stats,
        blend_mm=max(0.0, float(settings.get("edge_blend_mm", 0.0) or 0.0)), seam_blend=bool(settings.get("seam_blend", True)),
        rim_mm=max(MIN_RIM_MM, float(settings.get("holes_margin_mm", 0.0) or 0.0)),
        opening=opening_outline(inner, top_flat_end(inner, lip_thickness_mm)))
    from texture_engine.quality import sanitize_quality
    cap = int(sanitize_quality(settings)["max_triangles"])
    out = direct_engine.render_box(
        dims, depth, settings, progress=progress, cancel_check=cancel_check, workers=workers,
        max_triangles=None if cap >= UNLIMITED_TRIANGLES else cap, height_factory=factory, z_offset=float(outer["z_min"]))
    out["regions"] = dict(stats)
    out["wanted"] = list(wanted)
    return out


# ---------------------------------------------------------------------------
# Bolso texturizado (Fase 3a)
# ---------------------------------------------------------------------------

def build_textured_pocket(depth, outer, inner, settings, max_inward_mm=None, lip_thickness_mm=0.8, edge_angle_deg=90.0,
                          workers=None, progress=None, cancel_check=None):
    """
    Duas malhas do BOLSO (caixa arredondada do fundo até o início do lábio), no sistema da capinha, para o case_builder compor por
    Boolean:   camada = tex - base;   casca_final = casca - (camada recortada em z <= z_crop).
      "tex"  = o bolso com o relevo INVERTIDO: cresce onde o material afunda, encolhido POCKET_BIAS_MM onde não há relevo;
      "base" = o bolso liso encolhido POCKET_BIAS_MM (mesma folga), para a camada só existir onde há relevo.
    O encolhimento põe as duas superfícies DENTRO do vazio real, então as diferenças de malha entre elas (e entre a caixa exata e o
    polígono inscrito do bolso real) caem no vazio e não deixam lâminas na casca. Regiões: fundo, arredondamento do fundo e
    paredes (até `z_top_relief`, abaixo do arredondamento do topo e do lábio); o lábio é feito à parte (case_lip).
    Devolve {"tex", "base" (cada um com verts, tris, info, note), "z_crop", "wanted", "regions", "dims"}.
    """
    from texture_engine import apply as ap
    from texture_engine import direct_engine
    from texture_engine.quality import sanitize_quality

    dims = check_pocket(inner, edge_angle_deg)
    dims["warp"] = True                                    # 0_47_19: espaçamento uniforme nos arcos (box_param.warp_proxy)
    _outer_regions, wanted = split_regions(settings)
    if not wanted:
        raise DirectUnavailable("nenhuma região do bolso escolhida")
    depth = np.asarray(depth, dtype=np.float64)
    if depth.ndim != 2 or not depth.size or not np.any(depth):
        raise DirectUnavailable("imagem de relevo neutra (nada a deslocar)")
    specs = [spec for spec in ap._region_specs(outer, inner, set(wanted), float(lip_thickness_mm))
             if spec["name"] in INNER_BOX_REGIONS]
    if not specs:
        raise DirectUnavailable("nenhuma região do bolso disponível")
    for spec in specs:
        spec["z_top"] = dims["z_top_relief"]
    z_bottom = float(inner["z_min"])
    stats = {}
    factory = make_height_factory(
        specs, z_bottom, max_inward_mm=max_inward_mm,
        surface_mapping=bool(settings.get("surface_mapping", True)), seamless=bool(settings.get("seamless_wrap", True)),
        geodesic=bool(settings.get("geodesic_displacement", True)), stats=stats,
        blend_mm=max(0.0, float(settings.get("edge_blend_mm", 0.0) or 0.0)), seam_blend=bool(settings.get("seam_blend", True)),
        pocket_bias_mm=POCKET_BIAS_MM, z_end=dims["z_top_relief"])

    def base_factory(_depth_map, _tile_mm, _step_mm):
        return lambda points, normals: np.full(len(points), -POCKET_BIAS_MM, dtype=np.float64)

    base_factory.cache_data = {"bolso_liso": POCKET_BIAS_MM}

    cap = int(sanitize_quality(settings)["max_triangles"])
    cap = None if cap >= UNLIMITED_TRIANGLES else cap

    def half(start, end):
        return None if progress is None else (lambda percent, text: progress(start + (end - start) * percent / 100.0, text))

    tex = direct_engine.render_box(dims, depth, settings, progress=half(0.0, 90.0), cancel_check=cancel_check, workers=workers,
                                   max_triangles=cap, height_factory=factory, z_offset=z_bottom)
    base = direct_engine.render_box(dims, depth, settings, progress=half(90.0, 100.0), cancel_check=cancel_check, workers=workers,
                                    max_triangles=cap, height_factory=base_factory, z_offset=z_bottom)
    return {"tex": tex, "base": base, "z_crop": float(dims["z_top_relief"]), "wanted": list(wanted), "regions": dict(stats),
            "dims": dims}
