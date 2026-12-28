"""
Funções COMPARTILHADAS da texturização (sem Qt): envelope da capinha (SDF), regiões, amostragem da imagem, emendas e
divisão de contas em threads. O motor antigo (remalhagem e refino da malha final) foi removido na Fase 5; a malha é
construída por case_direct.py / case_lip.py / direct_engine.py.
"""


import numpy as np


from texture_engine import memory as mem

MIN_DETAIL_MM = 0.08
ENGINE_MIN_DETAIL_MM = 0.02      # 0_47_4: piso do MOTOR (os modos automáticos descem até aqui; predefinições e Personalizada seguem em MIN_DETAIL_MM)
DEFAULT_TOL_MM = 0.08


# ---------------------------------------------------------------------------
# Envelope externo (SDF)
# ---------------------------------------------------------------------------

def outer_sdf(points, width, height, z_min, z_max, corner_r, edge_r):
    """Distância com sinal (mm; negativa dentro) ao envelope: retângulo de cantos arredondados com bordas Z arredondadas."""

    p = np.asarray(points, dtype=np.float64)
    corner_r = max(0.0, float(corner_r))
    edge_r = max(0.0, float(edge_r))
    qx = np.abs(p[:, 0]) - (width / 2.0 - corner_r)
    qy = np.abs(p[:, 1]) - (height / 2.0 - corner_r)
    d2 = np.hypot(np.maximum(qx, 0), np.maximum(qy, 0)) + np.minimum(np.maximum(qx, qy), 0) - corner_r
    zc, hz = (z_min + z_max) / 2.0, (z_max - z_min) / 2.0
    dz = np.abs(p[:, 2] - zc) - hz
    a, b = d2 + edge_r, dz + edge_r
    return np.hypot(np.maximum(a, 0), np.maximum(b, 0)) + np.minimum(np.maximum(a, b), 0) - edge_r


class RoundedBoxSDF:
    """
    0_28_16: SDF da caixa de cantos e bordas arredondadas (o envelope das capinhas) COM normal e curvatura em forma fechada.
    Antes: normal = 6 avaliações da SDF por ponto (diferenças finitas) e curvatura = 19 avaliações (Hessiana por diferenças) -
    juntas eram ~20 % do tempo da texturização. Aqui a normal é o gradiente exato (1 avaliação) e a curvatura é a Hessiana
    por diferenças CENTRAIS DO GRADIENTE EXATO (6 gradientes). O valor da SDF não muda (mesma função outer_sdf).
    Funciona como a SDF de antes (é chamável); `normals`/`curvature` são usados por apply.sdf_normals.
    """

    def __init__(self, width, height, z_min, z_max, corner_r, edge_r):
        self.args = (float(width), float(height), float(z_min), float(z_max), float(corner_r), float(edge_r))

    def __call__(self, pts):
        return outer_sdf(pts, *self.args)

    @property
    def cache_identity(self):
        """0_47_25: o que identifica esta SDF na chave da cache (é chamável, então mesh_cache não a lia sozinho)."""
        return ("RoundedBoxSDF",) + self.args

    def _zones(self, points):
        """Grandezas comuns à normal e à curvatura (ver outer_sdf): a, b, A, B, out (raio no canto), out2, gradiente no plano."""
        width, height, z_min, z_max, corner_r, edge_r = self.args
        p = np.asarray(points, dtype=np.float64)
        corner_r, edge_r = max(0.0, corner_r), max(0.0, edge_r)
        x, y, z = p[:, 0], p[:, 1], p[:, 2]
        qx = np.abs(x) - (width / 2.0 - corner_r)
        qy = np.abs(y) - (height / 2.0 - corner_r)
        mx, my = np.maximum(qx, 0.0), np.maximum(qy, 0.0)
        out = np.hypot(mx, my)
        sx, sy = np.where(x >= 0.0, 1.0, -1.0), np.where(y >= 0.0, 1.0, -1.0)
        safe = np.where(out > 1e-12, out, 1.0)
        corner = out > 1e-12
        side_x = qx >= qy
        gx = np.where(corner, sx * mx / safe, np.where(side_x, sx, 0.0))               # gradiente de d2 no plano (cantos e lados)
        gy = np.where(corner, sy * my / safe, np.where(side_x, 0.0, sy))
        d2 = out + np.minimum(np.maximum(qx, qy), 0.0) - corner_r
        zc, hz = (z_min + z_max) / 2.0, (z_max - z_min) / 2.0
        sz = np.where(z >= zc, 1.0, -1.0)
        a = d2 + edge_r
        b = np.abs(z - zc) - hz + edge_r
        A, B = np.maximum(a, 0.0), np.maximum(b, 0.0)
        radius = np.where((mx > 0.0) & (my > 0.0), out, 0.0)            # raio ao centro do arco SÓ no canto (nos lados retos é 0)
        return a, b, A, B, radius, np.hypot(A, B), gx, gy, sz

    def normals(self, points):
        """Gradiente exato (unitário) da SDF em cada ponto."""
        a, b, A, B, _radius, out2, gx, gy, sz = self._zones(points)
        safe2 = np.where(out2 > 0.0, out2, 1.0)
        outside = out2 > 0.0
        inside_a = a >= b
        nx = np.where(outside, A * gx / safe2, np.where(inside_a, gx, 0.0))
        ny = np.where(outside, A * gy / safe2, np.where(inside_a, gy, 0.0))
        nz = np.where(outside, B * sz / safe2, np.where(inside_a, 0.0, sz))
        n = np.stack([nx, ny, nz], axis=1)
        length = np.linalg.norm(n, axis=1, keepdims=True)
        length[length == 0] = 1.0
        return n / length

    def curvature(self, points):
        """
        Maior curvatura principal (1/mm) em forma FECHADA. A superfície é um perfil (raio da borda) varrido ao longo do contorno
        (raio do canto): autovalores da Hessiana = 1/out2 no perfil (só na borda arredondada, A>0 e B>0) e (A/out2)/out ao longo do
        contorno (só no canto, out>0); nos planos e nos lados retos é 0. Limitada a 1/CURVATURE_EPS_MM (o que a diferença finita
        antiga enxergava). Sem Hessiana numérica nem autovalores: ~10x mais rápida.
        """
        a, b, A, B, out, out2, _gx, _gy, _sz = self._zones(points)   # out = raio no canto (0 fora do canto)
        if not len(a):
            return np.zeros(0)
        cap = 1.0 / float(CURVATURE_EPS_MM)
        contour = np.where(out > 1e-12, 1.0 / np.maximum(out, 1e-12), 0.0)           # curvatura do contorno (canto)
        both = (A > 0.0) & (B > 0.0)
        edge = np.where(both, 1.0 / np.maximum(out2, 1e-12), 0.0)                      # curvatura do perfil (borda)
        lam = np.where(both, np.maximum(edge, (A / np.maximum(out2, 1e-12)) * contour),
                       np.where(A > 0.0, contour, np.where(B > 0.0, 0.0, np.where(a >= b, contour, 0.0))))
        return np.minimum(lam, cap)


def sdf_normals(points, sdf, eps=1e-3):
    """Normal unitária (gradiente numérico do SDF) em cada ponto. 0_28_11: um envelope de malha (envelope.MeshEnvelope) traz a própria."""

    own = getattr(sdf, "normals", None)
    if own is not None:
        return own(points)
    p = np.asarray(points, dtype=np.float64)
    g = np.empty_like(p)
    for axis in range(3):
        step = np.zeros(3)
        step[axis] = eps
        g[:, axis] = sdf(p + step) - sdf(p - step)
    length = np.linalg.norm(g, axis=1, keepdims=True)
    length[length == 0] = 1.0
    return g / length


# ---------------------------------------------------------------------------
# Seleção e refino
# ---------------------------------------------------------------------------


def plan_edge_length(area_mm2, wanted_mm, max_new_triangles, regular=False, floor=MIN_DETAIL_MM):
    """
    Tamanho de aresta efetivo: o pedido (nunca menor que MIN_DETAIL_MM), aumentado se estourar o orçamento.
    regular=True (0_46_4): a malha será regular, então a estimativa é a da malha regular (bem menos triângulos).
    """

    edge = max(float(wanted_mm), float(floor))
    needed = estimate_triangles(area_mm2, edge, regular)
    if needed > max_new_triangles > 0:
        edge *= (needed / float(max_new_triangles)) ** 0.5
    return edge


CURVATURE_EPS_MM = 0.02        # limite da curvatura (RoundedBoxSDF.curvature)
REGULAR_TRIANGLES_PER_AREA = 4.0     # triângulos por mm² com aresta 1 mm (malha regular)
TRIANGLES_PER_AREA = 28.0      # medido: a divisão ao meio gera 7,6 a 15 x area/(0,433 L²) conforme o nível (limite alto)


def estimate_triangles(area_mm2, edge_mm, regular=False):
    """Estimativa (limite alto) de triângulos da região externa refinada até aresta <= edge_mm."""
    if regular:
        return REGULAR_TRIANGLES_PER_AREA * float(area_mm2) / (float(edge_mm) ** 2)
    return TRIANGLES_PER_AREA * float(area_mm2) / (float(edge_mm) ** 2)


# ---------------------------------------------------------------------------
# Mapeamento e amostragem
# ---------------------------------------------------------------------------

def box_uv(points, normals):
    """(u, v) em mm por projeção do eixo dominante da normal, sem espelhar vista de fora."""

    p, n = np.asarray(points), np.asarray(normals)
    axis = np.argmax(np.abs(n), axis=1)
    sign = np.where(np.take_along_axis(n, axis[:, None], 1)[:, 0] >= 0, 1.0, -1.0)
    x, y, z = p[:, 0], p[:, 1], p[:, 2]
    u = np.where(axis == 2, sign * x, np.where(axis == 0, sign * y, -sign * x))
    v = np.where(axis == 2, y, z)
    return u, v


def sample_bilinear(image, col, row):
    """Amostra bilinear com repetição (wrap). image (H, W) float; col/row em pixels (fracionários)."""

    h, w = image.shape
    c0 = np.floor(col).astype(np.int64)
    r0 = np.floor(row).astype(np.int64)
    fc, fr = col - c0, row - r0
    c0, c1 = c0 % w, (c0 + 1) % w
    r0, r1 = r0 % h, (r0 + 1) % h
    top = image[r0, c0] * (1 - fc) + image[r0, c1] * fc
    bottom = image[r1, c0] * (1 - fc) + image[r1, c1] * fc
    return top * (1 - fr) + bottom * fr


DEPTH_SAMPLING = "bicubic"        # 0_47_5: reconstrução da imagem ao entalhar ("bilinear" = antigo)


SAMPLE_BLOCK = 65_536                 # 0_28_27: pontos por bloco no amostrador bicúbico


def sample_bicubic(image, col, row):
    """
    0_47_5: amostra bicúbica (Catmull-Rom) com repetição (wrap), limitada ao menor/maior valor dos 4 pixels centrais
    (sem "ondas" nas bordas nítidas). Suaviza a escadinha das texturas de baixa resolução sem borrar as bordas.
    """

    if np.ndim(col) == 1 and len(col) > SAMPLE_BLOCK:
        # 0_28_27 (RAM): cada ponto é amostrado sozinho; em blocos os ~30 temporários por ponto (4 colunas, 4 linhas, pesos,
        # 16 leituras) deixam de somar dezenas de MB em malhas de milhões de vértices. Resultado idêntico.
        col, row = np.asarray(col), np.asarray(row)
        out = np.empty(len(col), dtype=np.float64)
        for i in range(0, len(col), SAMPLE_BLOCK):
            out[i:i + SAMPLE_BLOCK] = sample_bicubic(image, col[i:i + SAMPLE_BLOCK], row[i:i + SAMPLE_BLOCK])
        return out
    h, w = image.shape
    c0 = np.floor(col).astype(np.int64)
    r0 = np.floor(row).astype(np.int64)
    fc = (col - c0)[:, None] if np.ndim(col) else np.asarray(col - c0)[None, None]
    fr = (row - r0)[:, None] if np.ndim(row) else np.asarray(row - r0)[None, None]

    def weights(t):
        t2, t3 = t * t, t * t * t
        return (-0.5 * t3 + t2 - 0.5 * t, 1.5 * t3 - 2.5 * t2 + 1.0, -1.5 * t3 + 2.0 * t2 + 0.5 * t, 0.5 * t3 - 0.5 * t2)

    wx, wy = weights(fc[:, 0]), weights(fr[:, 0])
    cols = [(c0 + i - 1) % w for i in range(4)]
    flat = np.ravel(image)                        # sem cópia quando o mapa já é contíguo
    out = 0.0
    low = high = None
    for j in range(4):
        start = (r0 + j - 1) % h * w
        line = 0.0
        for i in range(4):
            v = flat.take(start + cols[i])
            line = line + wx[i] * v
            if j in (1, 2) and i in (1, 2):
                low = v if low is None else np.minimum(low, v)
                high = v if high is None else np.maximum(high, v)
        out = out + wy[j] * line
    return np.clip(out, low, high)


def sample_depth(image, col, row):
    """Amostra o mapa de profundidade na reconstrução escolhida (DEPTH_SAMPLING)."""

    if DEPTH_SAMPLING == "bicubic":
        return sample_bicubic(image, np.asarray(col, dtype=np.float64), np.asarray(row, dtype=np.float64))
    return sample_bilinear(image, col, row)


TRIPLANAR_SHARPNESS = 4.0         # 0_28_8: expoente dos pesos da mistura triplanar (maior = zona de mistura mais estreita)
TRIPLANAR_MIN_WEIGHT = 0.02


def displacement_triplanar(points, normals, depth, tile_mm, sharpness=TRIPLANAR_SHARPNESS, footprint_mm=None, mip=None):
    """
    0_28_8: deslocamento para MALHAS GENERICAS (modelo de teste, STL). Em vez de escolher UM eixo por vertice (box_uv),
    que troca de projecao de repente quando a normal passa de ~45 graus e faz vertices vizinhos lerem partes sem relacao
    da textura (serrilhado em "zíper", estilhacos e linhas de vertices amontoados), mistura as 3 projecoes (X, Y, Z)
    com peso |n_eixo|^sharpness. O relevo muda de forma continua de uma projecao para a outra.
    """
    p = np.asarray(points, dtype=np.float64)
    n = np.asarray(normals, dtype=np.float64)
    h, w = depth.shape
    pixel = float(tile_mm) / w
    weights = np.abs(n) ** float(sharpness)
    total = np.maximum(weights.sum(axis=1), 1e-12)
    weights = weights / total[:, None]
    out = np.zeros(len(p))
    x, y, z = p[:, 0], p[:, 1], p[:, 2]
    for axis in range(3):
        sel = np.nonzero(weights[:, axis] > TRIPLANAR_MIN_WEIGHT)[0]
        if not len(sel):
            continue
        sign = np.where(n[sel, axis] >= 0, 1.0, -1.0)
        if axis == 2:
            u, v = sign * x[sel], y[sel]
        elif axis == 0:
            u, v = sign * y[sel], z[sel]
        else:
            u, v = -sign * x[sel], z[sel]
        col, row = u / pixel, -v / pixel
        if mip is not None and footprint_mm is not None:      # 0_28_18: anti-aliasing pela escala da malha
            sampled = mip.sample(col - 0.5, row - 0.5, np.asarray(footprint_mm)[sel] / pixel)
        else:
            sampled = sample_depth(depth, col - 0.5, row - 0.5)
        out[sel] += weights[sel, axis] * sampled
        kept = weights[sel, axis]
    # renormaliza (pesos abaixo do minimo foram descartados)
    kept_total = np.zeros(len(p))
    for axis in range(3):
        kept_total += np.where(weights[:, axis] > TRIPLANAR_MIN_WEIGHT, weights[:, axis], 0.0)
    return out / np.maximum(kept_total, 1e-12)


# ---------------------------------------------------------------------------
# Paralelismo (0_46_0): as contas por vértice são independentes, então rodam em pedaços, em várias threads
# (numpy solta o GIL nas contas grandes). Malhas pequenas ficam numa thread só (começar threads custaria mais).
# ---------------------------------------------------------------------------

PARALLEL_MIN_VERTICES = 20_000      # 0_46_13: antes 200 mil - malhas médias rodavam inteiras em UMA thread
HEAVY_MIN_CHUNK = 1_000             # 0_46_13: nenhum bloco de conta cara fica menor que isto (o custo de começar a thread aparece)
CHUNK_CAP_ROWS = 250_000       # máximo de linhas por bloco (também sem threads): os temporários não crescem com a malha


def _parallel_threshold(min_items=None):
    """Quantos itens no mínimo para dividir entre threads (`min_items` = conta cara por item: limite menor)."""
    if min_items is None:
        return PARALLEL_MIN_VERTICES
    return max(1, min(PARALLEL_MIN_VERTICES, int(min_items)))


def _chunk_ranges(count, count_workers, min_items=None):
    if count_workers > 1 and count >= _parallel_threshold(min_items):
        step = min(mem.adaptive_rows(count_workers, CHUNK_CAP_ROWS), -(-count // (count_workers * 4)))
        if min_items is not None:
            step = max(step, min(HEAVY_MIN_CHUNK, -(-count // count_workers)))
    else:
        step = mem.adaptive_rows(1, CHUNK_CAP_ROWS)
    step = max(1, step)
    return [(lo, min(lo + step, count)) for lo in range(0, count, step)]


def for_chunks(func, count, workers=None, min_items=None):
    """
    func(lo, hi) para cada bloco de 0..count-1 (em threads quando vale a pena). Não junta resultados.
    0_46_13: `min_items` = a conta é CARA por item (ex.: consulta ao envelope): divide entre as threads a partir de poucos
    milhares de itens em vez de dezenas de milhares.
    """
    from concurrent.futures import ThreadPoolExecutor
    from engine.parallel import in_worker, resolve_workers
    count = int(count)
    count_workers = 1 if in_worker() else resolve_workers(workers)       # 0_28_14: sem threads sobre threads
    ranges = _chunk_ranges(count, count_workers, min_items)
    if count_workers <= 1 or count < _parallel_threshold(min_items) or len(ranges) <= 1:
        for lo, hi in ranges:
            func(lo, hi)
        return
    with ThreadPoolExecutor(max_workers=count_workers, thread_name_prefix="ucd-par") as pool:
        list(pool.map(lambda r: func(r[0], r[1]), ranges))


# ---------------------------------------------------------------------------
# Principal
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Suavização (Etapa 8)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Borda dos recortes (Etapa 11)
# ---------------------------------------------------------------------------

def _smooth(t):
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3 - 2 * t)


# ---------------------------------------------------------------------------
# 0_47_2: emenda entre regiões com mapeamentos diferentes
# ---------------------------------------------------------------------------

# (região plana, região em fita) vizinhas pelo arredondamento do fundo: a tampa usa (x, y) e a parede usa
# (comprimento de arco no contorno, perfil). São duas parametrizações que NÃO coincidem na fronteira, então a imagem
# "pula" ali. Mistura-se o deslocamento das duas numa faixa em volta da fronteira (a mesma conta dos dois lados).
# 0_28_29: o arredondamento da borda agora é uma região própria; a emenda plano x fita fica onde o plano termina e o
# arredondamento começa (normal quase vertical), não mais a 45 graus. (plano, fita)
SEAM_PAIRS = (("back_outer", "edge_back_outer"), ("floor_inner", "edge_floor_inner"))
SEAM_CENTER_NZ = 0.9       # |nz| no meio da faixa de mistura (plano: |nz| = 1)
SEAM_HALF_BAND = 0.1       # meia-largura da faixa de mistura, em nz


def seam_weights(nz, planar_name):
    """Peso da região em FITA (0 = só a plana, 1 = só a fita, 0,5 exatamente na fronteira) em função de nz."""

    nz = np.asarray(nz, dtype=np.float64)
    if planar_name == "back_outer":                  # normal para baixo: fundo nz -1, arredondamento sobe para 0
        t = (nz + SEAM_CENTER_NZ + SEAM_HALF_BAND) / (2.0 * SEAM_HALF_BAND)
    else:                                            # fundo do bolso: normal para cima, arredondamento desce para 0
        t = (SEAM_CENTER_NZ + SEAM_HALF_BAND - nz) / (2.0 * SEAM_HALF_BAND)
    return _smooth(t)


# ---------------------------------------------------------------------------
# Regiões (Etapa 7)
# ---------------------------------------------------------------------------

REGION_ORDER = ("back_outer", "edge_back_outer", "walls_outer", "corners_outer", "edge_lip_outer", "lip_outer",
                "floor_inner", "edge_floor_inner", "walls_inner", "lip_under", "lip_bevel", "lip_recess", "lip_inner")
REGION_LABELS = {
    "back_outer": "Tampa (fundo externo, parte plana)",
    "edge_back_outer": "Arredondamento tampa ↔ parede (externo)",
    "walls_outer": "Paredes externas (lados retos)",
    "corners_outer": "Cantos verticais (externo)",
    "edge_lip_outer": "Arredondamento parede ↔ topo (externo)",
    "lip_outer": "Lábio externo (topo, parte plana)",
    "floor_inner": "Fundo interno (bolso, parte plana)",
    "edge_floor_inner": "Arredondamento fundo ↔ parede (bolso)",
    "walls_inner": "Paredes internas (bolso)",
    "lip_inner": "Lábio interno (face reta)",
    "lip_under": "Lábio: face de baixo (só afunda)",
    "lip_bevel": "Lábio: biséis (arredondamentos)",
    "lip_recess": "Lábio: sulco/recesso",
}
# 0_28_30: o lábio interno foi dividido pelo perfil real (engine.case_builder.lip_profile_info): face reta, sulco, biséis e face
# de baixo; os cantos verticais saíram das paredes. LIP_PROFILE_REGIONS usam texture_engine.lip_field.LipField.
LIP_PROFILE_REGIONS = {"lip_inner": "face", "lip_under": "under", "lip_bevel": "bevel", "lip_recess": "recess"}
_XY_ZONE = {"walls_outer": "straight", "corners_outer": "corner"}   # parede reta x canto vertical (no contorno em planta)
# 0_28_29: antes o arredondamento da borda era dividido ao meio pela normal (metade "tampa", metade "parede"), então
# marcar só as paredes deixava metade do arredondamento sem textura. Agora ele é uma região própria em cada borda.
DEFAULT_REGIONS = ("edge_back_outer", "walls_outer", "corners_outer", "edge_lip_outer", "lip_outer")   # 0_28_39: padrão = preset "Laterais + suaves"; tampa (parte plana) e bolso começam desligados
INNER_REGIONS = ("floor_inner", "edge_floor_inner", "walls_inner", "lip_inner", "lip_under", "lip_bevel", "lip_recess")

# faixa de nz (normal para FORA do material) de cada região
_ALL_NZ = (-1.01, 1.01)
_NZ_RANGE = {
    "back_outer": (-1.01, -0.5), "edge_back_outer": _ALL_NZ, "walls_outer": (-0.5, 0.5), "edge_lip_outer": _ALL_NZ,
    "lip_outer": (0.5, 1.01), "floor_inner": (0.5, 1.01), "edge_floor_inner": _ALL_NZ, "walls_inner": (-0.5, 0.5),
    "lip_inner": _ALL_NZ, "corners_outer": (-0.5, 0.5), "lip_under": _ALL_NZ, "lip_bevel": _ALL_NZ, "lip_recess": _ALL_NZ,
}
# zona geométrica (além da normal): "flat"/"straight" = fora do arredondamento da borda; "arc_bottom"/"arc_top" = dentro dele
_ZONE = {"back_outer": "flat", "edge_back_outer": "arc_bottom", "walls_outer": "flat", "corners_outer": "flat", "edge_lip_outer": "arc_top",
         "lip_outer": "flat", "floor_inner": "flat", "edge_floor_inner": "arc_bottom", "walls_inner": "flat"}
ARC_EPS_MM = 1e-4


def corner_zone(points, frame):
    """True onde o ponto está no canto VERTICAL do contorno em planta (raio do canto), False nos lados retos."""
    p = np.asarray(points, dtype=np.float64)
    r = max(0.0, float(frame["corner_r"]))
    if r <= 0.0:
        return np.zeros(len(p), dtype=bool)
    qx = np.abs(p[:, 0]) - (frame["width"] / 2.0 - r)
    qy = np.abs(p[:, 1]) - (frame["height"] / 2.0 - r)
    return (qx > ARC_EPS_MM) & (qy > ARC_EPS_MM)


def edge_arc_zone(points, frame):
    """
    (no arredondamento, é o de cima) de cada ponto de uma superfície do envelope `frame` (width, height, z_min, z_max,
    corner_r, edge_r). Mesma conta de outer_sdf: o arredondamento é onde a distância ao contorno (a = d2 + r) e a distância ao
    plano de topo/fundo (b = dz + r) são as duas positivas; paredes retas têm b <= 0 e as partes planas têm a <= 0.
    """

    p = np.asarray(points, dtype=np.float64)
    edge_r = max(0.0, float(frame.get("edge_r", 0.0)))
    corner_r = max(0.0, float(frame["corner_r"]))
    qx = np.abs(p[:, 0]) - (frame["width"] / 2.0 - corner_r)
    qy = np.abs(p[:, 1]) - (frame["height"] / 2.0 - corner_r)
    d2 = np.hypot(np.maximum(qx, 0), np.maximum(qy, 0)) + np.minimum(np.maximum(qx, qy), 0) - corner_r
    zc, hz = (frame["z_min"] + frame["z_max"]) / 2.0, (frame["z_max"] - frame["z_min"]) / 2.0
    a = d2 + edge_r
    b = np.abs(p[:, 2] - zc) - hz + edge_r
    arc = (a > ARC_EPS_MM) & (b > ARC_EPS_MM) & (edge_r > 0.0)
    return arc, p[:, 2] > zc


def _region_specs(outer, inner, wanted, lip_thickness_mm):
    """Lista ordenada de dicts {name, sdf, sign, offset, z_min, nz}. Regiões internas exigem `inner`.
    0_28_11: `outer` pode ser um envelope de malha (envelope.MeshEnvelope): uma região só, a superfície inteira."""

    if hasattr(outer, "region_specs"):
        return outer.region_specs(wanted)

    outer_sdf_fn = RoundedBoxSDF(outer["width"], outer["height"], outer["z_min"], outer["z_max"],
                                 outer["corner_r"], outer["edge_r"])

    inner_sdf_fn = None
    if inner is not None:
        inner_sdf_fn = RoundedBoxSDF(inner["width"], inner["height"], inner["z_min"], inner["z_max"],
                                     inner["corner_r"], inner["edge_r"])

    lip_field = None
    if inner is not None and inner.get("lip_profile"):
        from texture_engine.lip_field import LipField
        lip_field = LipField.from_dict(inner["lip_profile"])

    specs = []
    for name in REGION_ORDER:
        if name not in wanted:
            continue
        is_inner = name in INNER_REGIONS
        if is_inner and inner_sdf_fn is None:
            continue
        spec = {"name": name, "nz": _NZ_RANGE[name], "offset": 0.0, "z_min": None, "zone": _ZONE.get(name),
                "xy_zone": _XY_ZONE.get(name)}
        if name in LIP_PROFILE_REGIONS:
            if lip_field is None:
                if name == "lip_inner":            # sem perfil (chamadas antigas/testes): a face reta pelo desvio do bolso
                    spec.update(sdf=inner_sdf_fn, sign=-1.0, frame=dict(inner), offset=-float(lip_thickness_mm),
                                z_min=float(inner.get("lip_z_start", inner["z_min"])), nz=(-0.5, 0.5))
                    spec["frame"]["inset"] = float(lip_thickness_mm)
                    specs.append(spec)
                continue
            spec.update(sdf=lip_field, sign=1.0, frame=dict(inner), kind=LIP_PROFILE_REGIONS[name])
            spec["frame"]["inset"] = float(lip_thickness_mm)
            specs.append(spec)
            continue
        if is_inner:
            spec.update(sdf=inner_sdf_fn, sign=-1.0, frame=dict(inner))   # normal para fora do material = para dentro do bolso
        else:
            spec.update(sdf=outer_sdf_fn, sign=1.0, frame=dict(outer))
        specs.append(spec)
    recipe = {"outer": dict(outer), "inner": None if inner is None else dict(inner), "wanted": sorted(wanted),
              "lip": float(lip_thickness_mm)}
    for spec in specs:
        spec["recipe"] = recipe          # 0_46_9: os processos auxiliares reconstroem as regiões (as funções SDF não viajam)
    return specs


def classify_triangles(verts, tris, specs, tol_mm=DEFAULT_TOL_MM):
    """Rótulo por triângulo: 0 = fora de qualquer região; k = índice (1..) da primeira região que o contém."""

    verts = np.asarray(verts, dtype=np.float64)
    tris = np.asarray(tris, dtype=np.int64)
    label = np.zeros(len(tris), dtype=np.int32)
    if not len(tris) or not specs:
        return label
    vz = verts[:, 2]
    for k, spec in enumerate(specs, start=1):
        d = np.abs(spec["sdf"](verts) - spec["offset"])
        lo_nz, hi_nz = spec["nz"]
        for lo, hi in mem.block_ranges(len(tris)):
            t = tris[lo:hi]
            ok = (d[t] <= tol_mm).all(axis=1) & (label[lo:hi] == 0)
            if spec["z_min"] is not None:
                ok &= vz[t].mean(axis=1) >= spec["z_min"]
            if not ok.any():
                continue
            idx = np.nonzero(ok)[0]
            centroid = verts[t[idx]].mean(axis=1)
            nz = (spec["sign"] * sdf_normals(centroid, spec["sdf"])[:, 2])
            keep = (nz >= lo_nz) & (nz <= hi_nz)
            zone = spec.get("zone")
            if zone and spec.get("frame") is not None:
                arc, top = edge_arc_zone(centroid, spec["frame"])
                keep &= (~arc) if zone == "flat" else (arc & top if zone == "arc_top" else arc & ~top)
            xy_zone = spec.get("xy_zone")
            if xy_zone and spec.get("frame") is not None:
                corner = corner_zone(centroid, spec["frame"])
                keep &= corner if xy_zone == "corner" else ~corner
            if spec.get("kind") is not None:
                keep &= (spec["sdf"].kind_at(centroid) == spec["kind"])
            label[lo + idx[keep]] = k
    return label


ISOLATE_MAX_FRACTION = 0.85      # área de trabalho maior que isto da malha: isolar não compensa (processa a malha inteira)


