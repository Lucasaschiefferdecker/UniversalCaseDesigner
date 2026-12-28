"""
Pintura de destaque como CAMPO VOLUMÉTRICO lido pixel a pixel (sem Qt).

O que havia antes: a malha da capa era refinada (triângulos divididos perto dos pontos) e cada VÉRTICE recebia uma
cor; a placa de vídeo interpolava essa cor dentro de cada triângulo. Resultado: a pintura dependia da triangulação
(leques, "raios" escorrendo pelos planos, pontilhado em volta dos furos).

O que há agora: a pintura é uma TEXTURA 3D das medições, independente da malha.

    1. Cada ponto medido (espessura) é uma amostra com valor, normal e um raio de célula proporcional ao
       espaçamento local da própria amostragem.
    2. Para cada voxel perto da superfície, estima-se a espessura por regressão de núcleo (média ponderada das 8
       amostras mais próximas, com pesos gaussianos): um MAPA CONTÍNUO de espessura, sem blocos nem células.
       Distância medida com a normal valendo o DOBRO: o campo é um disco fino que acompanha a parede e não "vaza"
       para o outro lado de uma parede fina. A pintura termina a uma célula da última amostra.
    3. Vermelho/amarelo são as curvas de nível desse mapa nos limites de espessura. O valor guardado em cada voxel é a
       DISTÂNCIA COM SINAL até a curva (0,5 = contorno exato), dividida pelo gradiente local da espessura: a transição
       tem sempre 2 voxels de largura, e como é linear a interpolação da placa de vídeo localiza a borda com precisão
       de sub-voxel: bordas nítidas e redondas em qualquer zoom, sem depender de triângulo nenhum.
    4. O campo vai para a GPU como uma textura 2D (atlas de fatias, funciona em OpenGL desktop e ES) e o shader da
       capa lê o campo na posição de CADA pixel da superfície.

AZUL (saliências) -- pintura SOBRE A SUPERFÍCIE (0_47_8): o azul não é mais uma bola 3D em volta dos pontos da quina.
Bola 3D pintava também a parede do outro lado de uma parede fina, as faces vizinhas da quina e, com o voxel grande de um
modelo inteiro, virava uma mancha borrada. Agora:
    a. só os triângulos da malha perto da quina entram, subdivididos em amostras de superfície (1 por voxel), que dizem
       qual plano está mais perto de cada voxel da casca;
    b. cada amostra mede a distância até os pontos da quina, mas só até os que ela "enxerga": a normal da amostra tem que
       caber no leque de normais da quina (a mesma face / o mesmo bevel). A parede oposta e as faces que viram para
       outro lado ficam com distância infinita;
    c. cada voxel da casca em volta da superfície recebe a distância medida a partir da projeção dele nesse plano
       (constante ao longo da normal), então a placa de vídeo localiza o contorno com precisão de sub-voxel e sem vazar para o outro lado.
Sem a malha e as normais, a pintura azul é recusada: não existe fallback volumétrico.

Canais do atlas (RGBA8): R = vermelho (espessura abaixo do mínimo), G = amarelo (perto do mínimo), B = azul
(saliência), A = 255. Prioridade na tela: vermelho > azul > amarelo (decidida no shader).

    thickness_samples(report) -> ThicknessSamples                 amostras do relatório de espessura
    salience_samples(report)  -> (pontos, raio_mm)                pontos das saliências
    build_paint_field(...)    -> PaintField | None
    PaintField.sample(pontos) -> pesos (N, 3): a MESMA conta do shader (referência para testes)

A busca do ponto mais próximo usa scipy.spatial.cKDTree e a dilatação usa scipy.ndimage (SciPy é obrigatório).
"""

from dataclasses import dataclass

import numpy as np
from scipy.ndimage import maximum_filter
from scipy.spatial import cKDTree

def mark_kind_mask(show_red=True, show_blue=True):
    """
    Máscara (R, G, B) que o shader multiplica pelos pesos do campo de pintura (item 11).

    Vermelho e amarelo são o MESMO assunto (espessura: abaixo do mínimo / perto do mínimo) e andam juntos;
    o azul é o das saliências. Esconder um tipo é só uma máscara de exibição: nada é recalculado.
    """
    red = 1.0 if show_red else 0.0
    return (red, red, 1.0 if show_blue else 0.0)


PAINT_RED = (1.0, 0.04, 0.06)
PAINT_YELLOW = (1.0, 0.86, 0.0)
PAINT_BLUE = (0.0, 0.45, 1.0)

CH_RED = 0
CH_YELLOW = 1
CH_BLUE = 2

NORMAL_STRETCH = 2.0          # distância ao longo da normal vale o dobro: o campo vira um disco fino na parede
CELL_FACTOR = 0.8             # raio da célula de uma amostra = 0,8 x espaçamento local (cobre a malha de pontos)
SIGMA_FACTOR = 0.7            # largura do núcleo gaussiano de uma amostra = 0,7 x espaçamento local
NEIGHBORS = 8                 # amostras que entram na média de cada voxel
YELLOW_FACTOR = 1.15          # amarelo: abaixo de 1,15 x espessura mínima
MIN_GRADIENT = 0.05           # mm de espessura por mm: piso do gradiente (evita dividir por ~0 em trechos planos)
THICK_CAP_FACTOR = 3.0        # espessura medida acima de 3 x o mínimo (ou infinita) conta como 3 x o mínimo
CELL_MIN_MM = 0.25
CELL_MAX_MM = 2.0
BLUE_CONTOUR = 0.72           # contorno do azul = 72 % do raio de pintura (mesmo tamanho visual de antes)
SOFT_VOXELS = 1.0             # meia largura da transição do contorno, em voxels (o valor vai de 0 a 1 em 2 voxels)
_CELL_BUCKETS = (0.40, 0.65, 1.00, 1.60, 99.0)     # faixas de raio de célula: cada uma dilata com o seu tamanho
_CHUNK = 160_000              # voxels calculados por vez (limita a memória)


class PaintCancelled(Exception):
    pass


@dataclass
class PaintField:
    origin: np.ndarray        # (3,) float64: canto mínimo do campo, no sistema da malha de pré-visualização (centralizada)
    voxel: float              # lado do voxel (mm)
    dims: tuple               # (nx, ny, nz) em voxels
    grid: tuple               # (colunas, linhas) de fatias no atlas
    atlas: np.ndarray         # (altura, largura, 4) uint8
    has_paint: bool = True

    @property
    def atlas_size(self):
        """(largura, altura) do atlas, em texels."""
        return int(self.atlas.shape[1]), int(self.atlas.shape[0])

    @property
    def nbytes(self):
        return int(self.atlas.nbytes)

    def sample(self, points):
        """
        Pesos (N, 3) em 0..1 -- vermelho, amarelo, azul -- nas posições dadas (sistema da malha de pré-visualização).
        É a mesma conta do shader (fieldWeights em ui/preview_3d.py): duas fatias vizinhas do atlas, cada uma com
        interpolação bilinear, e mistura linear entre elas. Fora do campo: zero.
        """
        p = np.asarray(points, dtype=np.float64).reshape(-1, 3)
        nx, ny, nz = self.dims
        cols, _rows = self.grid
        width, height = self.atlas_size
        g = (p - self.origin) / self.voxel
        inside = np.all((g >= 0.0) & (g <= np.asarray(self.dims, dtype=np.float64)), axis=1)
        gx = np.clip(g[:, 0], 0.5, nx - 0.5)
        gy = np.clip(g[:, 1], 0.5, ny - 0.5)
        gz = np.clip(g[:, 2], 0.5, nz - 0.5) - 0.5
        k0 = np.floor(gz)
        k1 = np.minimum(k0 + 1.0, nz - 1.0)
        t = (gz - k0)[:, None]
        atlas = self.atlas.astype(np.float64) / 255.0

        def tile(k):
            row = np.floor((k + 0.5) / cols)
            col = k - row * cols
            px = col * nx + gx - 0.5                 # centro do texel i em i + 0.5
            py = row * ny + gy - 0.5
            x0, y0 = np.floor(px), np.floor(py)
            wx, wy = (px - x0)[:, None], (py - y0)[:, None]
            x0i = np.clip(x0.astype(np.int64), 0, width - 1)
            x1i = np.clip(x0.astype(np.int64) + 1, 0, width - 1)
            y0i = np.clip(y0.astype(np.int64), 0, height - 1)
            y1i = np.clip(y0.astype(np.int64) + 1, 0, height - 1)
            top = atlas[y0i, x0i] * (1.0 - wx) + atlas[y0i, x1i] * wx
            bottom = atlas[y1i, x0i] * (1.0 - wx) + atlas[y1i, x1i] * wx
            return top * (1.0 - wy) + bottom * wy

        out = tile(k0) * (1.0 - t) + tile(k1) * t
        out[~inside] = 0.0
        return out[:, :3]


# ---------------------------------------------------------------- amostras vindas dos relatórios

@dataclass
class ThicknessSamples:
    points: np.ndarray        # (N, 3) coordenadas originais do modelo
    values: np.ndarray        # (N,) espessura medida (mm), já limitada a 3 x o mínimo
    normals: np.ndarray       # (N, 3) normais externas unitárias | None
    red_below: float          # vermelho: espessura abaixo disto (mínimo - tolerância)
    yellow_below: float       # amarelo: espessura abaixo disto (1,15 x mínimo)

    @property
    def has_hot(self):
        return bool((self.values < self.yellow_below).any())


def thickness_samples(report):
    """
    Amostras de TODA a análise de espessura (inclusive as OK, que seguram a média perto das finas). Sem parede oposta
    (infinito) conta como muito espesso. Coordenadas originais do modelo (quem chama passa o centro).
    None se o relatório não tem amostras.
    """
    if report is None or getattr(report, "sampled_points", None) is None \
            or getattr(report, "sampled_thickness", None) is None:
        return None
    pts = np.asarray(report.sampled_points, dtype=np.float64).reshape(-1, 3)
    vals = np.asarray(report.sampled_thickness, dtype=np.float64).reshape(-1)
    count = min(len(pts), len(vals))
    pts, vals = pts[:count], vals[:count]
    normals = getattr(report, "sampled_normals", None)
    if normals is not None:
        normals = np.asarray(normals, dtype=np.float64).reshape(-1, 3)
        normals = normals[:count] if len(normals) >= count else None
    valid = np.all(np.isfinite(pts), axis=1) & ~np.isnan(vals)
    pts, vals = pts[valid], vals[valid]
    minimum = float(report.min_required_mm)
    tolerance = float(getattr(report.config, "tolerance_mm", 0.02) or 0.0)
    if normals is not None:
        normals = normals[valid]
        norm = np.linalg.norm(normals, axis=1, keepdims=True)
        good = (norm[:, 0] > 1e-9) & np.all(np.isfinite(normals), axis=1)
        normals = np.where(good[:, None], normals / np.maximum(norm, 1e-12), 0.0)
    vals = np.minimum(vals, THICK_CAP_FACTOR * minimum)
    return ThicknessSamples(pts, vals, normals, minimum - tolerance, YELLOW_FACTOR * minimum)


def salience_samples(report):
    """
    (pontos, raio_mm, normais, viradas) das saliências mantidas pelo detector. None se não há nada.
    `normais` (N,3) e `viradas` (N,) vêm do detector (None se o relatório não os tem): com eles o azul segue a superfície.
    """
    pts = getattr(report, "points", None)
    if report is None or pts is None or len(pts) == 0:
        return None
    pts = np.asarray(pts, dtype=np.float64).reshape(-1, 3)
    normals = getattr(report, "point_normals", None)
    turns = getattr(report, "point_turn", None)
    if normals is None or turns is None or len(normals) != len(pts) or len(turns) != len(pts):
        normals = turns = None
    else:
        normals = np.asarray(normals, dtype=np.float64).reshape(-1, 3)
        turns = np.asarray(turns, dtype=np.float64).reshape(-1)
    return pts, float(report.config.paint_radius_mm), normals, turns


LINE_RADIUS_MM = 0.25          # 0_29_18: raio de pintura da linha azul (contorno = 72 % disto para cada lado)
CREST_WINDOW_MM = 0.7          # janela que define o "meio" de uma quina arredondada
CREST_ANGLE_DEG = 14.0         # quanto a normal de um ponto pode fugir da média da janela para ficar na linha


def crest_line(samples):
    """
    Só o DESENHO: reduz os pontos de cada saliência aos do meio da quina (normal = média das vizinhas) e afina o raio, para
    o azul sair como uma linha em vez de cobrir todo o arredondamento. Sem normais no relatório, só afina o raio.
    """
    if samples is None:
        return None
    pts, radius = samples[0], min(float(samples[1]), LINE_RADIUS_MM)
    if len(samples) < 4 or samples[2] is None:
        return (pts, radius) + tuple(samples[2:])
    normals, turns = samples[2], samples[3]
    _cells, keep = np.unique(np.floor(pts / 0.12).astype(np.int64), axis=0, return_index=True)
    p, n, t = pts[keep], normals[keep], turns[keep]
    k = min(128, len(p))
    _d, idx = cKDTree(p).query(p, k=k, distance_upper_bound=CREST_WINDOW_MM, workers=-1)
    idx = idx.reshape(len(p), k)
    near = np.vstack([n, np.zeros(3)])[idx]                       # índice len(p) = sem vizinho
    same_side = np.einsum("ijk,ik->ij", near, n) > -0.2           # não mistura o outro lado de uma parede fina
    mean = (near * same_side[..., None]).sum(axis=1)
    mean /= np.maximum(np.linalg.norm(mean, axis=1), 1e-9)[:, None]
    crest = np.einsum("ij,ij->i", mean, n) >= np.cos(np.radians(CREST_ANGLE_DEG))
    # nenhuma saliência some: onde não sobrou ponto de linha por perto, ficam os pontos originais
    if crest.any():
        far, _i = cKDTree(p[crest]).query(p, k=1, workers=-1)
        crest |= far > 1.0
    else:
        crest[:] = True
    return p[crest], radius, n[crest], t[crest]


def _split_salience(salience):
    """(pontos, raio, normais|None, viradas|None) a partir da tupla de 2 ou de 4 itens."""
    if salience is None:
        return None, 0.0, None, None
    if len(salience) >= 4:
        return salience[0], salience[1], salience[2], salience[3]
    return salience[0], salience[1], None, None


# ---------------------------------------------------------------- azul sobre a superfície

BLUE_SAMPLE_VOXEL_FRACTION = 1.0        # passo das amostras de superfície = 1 voxel (só escolhem o plano mais próximo)
BLUE_SAMPLE_MIN_MM = 0.1                # nunca mais fino que isto
BLUE_SHELL_VOXELS = 0.85                # espessura da casca de voxels em volta da superfície
BLUE_GATE_MARGIN_DEG = 15.0              # tolerância apenas para a faceta/bevel vizinho da crista
BLUE_GATE_MIN_DEG = 25.0
BLUE_GATE_MAX_DEG = 85.0                 # nunca aceitar uma face com normal oposta (hemisfério negativo)
BLUE_PLANE_SLACK_MM = 0.03               # folga (mm) do teste de mesmo plano
BLUE_MAX_SAMPLES = 2_000_000
_VOXEL_CHUNK = 100_000
_TRI_CHUNK = 500_000


def _oriented_triangles(surface):
    """Triângulos (T,3,3) float64 sem os degenerados e com a orientação externa (sinal do volume), como no detector."""
    tris = np.asarray(surface).reshape(-1, 3, 3)
    volume = 0.0
    for lo in range(0, len(tris), _TRI_CHUNK):
        t = tris[lo:lo + _TRI_CHUNK].astype(np.float64)
        volume += float(np.einsum("ij,ij->i", t[:, 0], np.cross(t[:, 1], t[:, 2])).sum())
    return tris, volume < 0.0


def _select_triangles(tris, flip, tree, reach):
    """Triângulos a até `reach` mm (mais o próprio tamanho) de algum ponto da quina: (a, b, c, normal) float64."""
    parts = []
    for lo in range(0, len(tris), _TRI_CHUNK):
        t = tris[lo:lo + _TRI_CHUNK].astype(np.float64)
        if flip:
            t = t[:, [0, 2, 1], :]
        cen = t.mean(axis=1)
        rad = np.sqrt(((t - cen[:, None, :]) ** 2).sum(axis=2).max(axis=1))
        dist, _ = tree.query(cen, workers=-1)
        keep = dist <= reach + rad
        if keep.any():
            t = t[keep]
            raw = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
            ln = np.linalg.norm(raw, axis=1)
            good = ln > 1e-12
            parts.append((t[good], raw[good] / ln[good, None]))
    if not parts:
        return None
    tri = np.concatenate([p[0] for p in parts])
    nor = np.concatenate([p[1] for p in parts])
    return tri[:, 0], tri[:, 1], tri[:, 2], nor


def _surface_samples(a, b, c, normal, tree, reach, step, cap, check):
    """
    Amostras da superfície a até `reach` mm da quina, a cada `step` mm mais ou menos.
    1) triângulos grandes são divididos pela maior aresta até terem no máximo 12 passos, descartando a cada rodada os
       pedaços longe da quina (a face inteira da capa nunca vira amostra);
    2) cada pedaço vira uma grade (base x altura) de amostras, no máximo `step` mm entre elas: um triângulo fino e
       comprido gera só as amostras ao longo dele, sem desperdício;
    3) amostras mais longe que `reach` da quina saem.
    Devolve (pontos (S,3), normais (S,3)) ou None se passou de `cap` amostras (quem chama usa um passo maior).
    """
    coarse = 12.0 * step
    for _ in range(96):
        check()
        cen = (a + b + c) / 3.0
        rad = np.sqrt(np.maximum(((a - cen) ** 2).sum(1), np.maximum(((b - cen) ** 2).sum(1), ((c - cen) ** 2).sum(1))))
        dist, _ = tree.query(cen, workers=-1)
        keep = dist <= reach + rad
        if not keep.all():
            a, b, c, normal = a[keep], b[keep], c[keep], normal[keep]
        if len(a) == 0:
            return np.empty((0, 3)), np.empty((0, 3))
        ab, bc, ca = (np.linalg.norm(b - a, axis=1), np.linalg.norm(c - b, axis=1), np.linalg.norm(a - c, axis=1))
        big = np.maximum(ab, np.maximum(bc, ca)) > coarse
        if not big.any():
            break
        if len(a) + int(big.sum()) > cap:
            return None
        k = np.where(ab >= np.maximum(bc, ca), 0, np.where(bc >= ca, 1, 2))
        pa = np.where((k == 0)[:, None], a, np.where((k == 1)[:, None], b, c))
        pb = np.where((k == 0)[:, None], b, np.where((k == 1)[:, None], c, a))
        pr = np.where((k == 0)[:, None], c, np.where((k == 1)[:, None], a, b))
        mid = 0.5 * (pa + pb)
        a = np.concatenate([a[~big], pa[big], mid[big]])
        b = np.concatenate([b[~big], mid[big], pb[big]])
        c = np.concatenate([c[~big], pr[big], pr[big]])
        normal = np.concatenate([normal[~big], normal[big], normal[big]])
    else:
        return None

    # grade de amostras de cada pedaço: base = maior aresta, altura = a do vértice oposto
    ab, bc, ca = (np.linalg.norm(b - a, axis=1), np.linalg.norm(c - b, axis=1), np.linalg.norm(a - c, axis=1))
    k = np.where(ab >= np.maximum(bc, ca), 0, np.where(bc >= ca, 1, 2))
    p = np.where((k == 0)[:, None], a, np.where((k == 1)[:, None], b, c))
    q = np.where((k == 0)[:, None], b, np.where((k == 1)[:, None], c, a))
    r = np.where((k == 0)[:, None], c, np.where((k == 1)[:, None], a, b))
    base = np.linalg.norm(q - p, axis=1)
    area2 = np.linalg.norm(np.cross(q - p, r - p), axis=1)
    height = area2 / np.maximum(base, 1e-12)
    nu = np.maximum(1, np.ceil(base / step)).astype(np.int64)
    nv = np.maximum(1, np.ceil(height / step)).astype(np.int64)
    count = nu * nv
    if int(count.sum()) > 4 * cap:
        return None
    out_pts, out_nrm = [], []
    for lo in range(0, len(a), 20_000):                      # em blocos: limita a memória dos temporários
        check()
        sl = slice(lo, lo + 20_000)
        cnt = count[sl]
        owner = np.repeat(np.arange(len(cnt)), cnt)
        first = np.concatenate([[0], np.cumsum(cnt)[:-1]])
        local = np.arange(int(cnt.sum())) - np.repeat(first, cnt)
        nu_o, nv_o = nu[sl][owner], nv[sl][owner]
        t = ((local % nu_o) + 0.5) / nu_o
        sv = ((local // nu_o) + 0.5) / nv_o
        pp, qq, rr = p[sl][owner], q[sl][owner], r[sl][owner]
        pts = (1.0 - sv)[:, None] * (pp + t[:, None] * (qq - pp)) + sv[:, None] * rr
        near, _ = tree.query(pts, workers=-1)
        ok = near <= reach
        out_pts.append(pts[ok])
        out_nrm.append(normal[sl][owner][ok])
        if sum(len(x) for x in out_pts) > cap:
            return None
    return np.concatenate(out_pts), np.concatenate(out_nrm)


def _gated_distance(samples, sample_normals, points, point_normals, point_turn, reach, check, k=16):
    """
    Distância angularmente normalizada (mm) de cada amostra até o ponto da quina mais próximo QUE ELA ENXERGA;
    infinito se nenhum.

    A amostra enxerga o ponto somente se a normal aponta para o MESMO HEMISFÉRIO e o ângulo cabe
    na metade da virada + 15 graus (limitado a 25..85). A tolerância cobre a faceta/bevel adjacente,
    mas nunca permite a face oposta nem uma face quase invertida.

    IMPORTANTE: a largura da região pintada NÃO é igual para todas as faces. Ela é modulada pelo
    alinhamento angular entre a normal local da face e a normal-bissetriz da crista. Quanto mais a
    face se inclina em relação à bissetriz, menor a faixa azul permitida nessa face:
        distancia_efetiva = distancia_na_face / cos(angulo_normal)
    Assim, o algoritmo pinta uma FAIXA LOCAL da face, não colore a face inteira. Uma face alinhada
    à bissetriz recebe a largura máxima; faces inclinadas recebem uma faixa proporcionalmente menor.

    Também precisa estar no MESMO PLANO (subida por mm andado <= seno de metade da virada):
    um degrau paralelo mais baixo, com a mesma normal, fica de fora.
    """
    gate = np.clip(0.5 * point_turn + np.radians(BLUE_GATE_MARGIN_DEG),
                   np.radians(BLUE_GATE_MIN_DEG), np.radians(BLUE_GATE_MAX_DEG))
    cos_gate = np.cos(gate)
    slope = np.sin(np.clip(0.5 * point_turn, 0.0, 0.5 * np.pi))      # quanto o plano pode "subir" por mm andado
    tree = cKDTree(points)
    kk = min(k, len(points))
    out = np.full(len(samples), np.inf)
    for lo in range(0, len(samples), 100_000):
        check()
        sl = slice(lo, lo + 100_000)
        dist, idx = tree.query(samples[sl], k=kk, distance_upper_bound=reach, workers=-1)
        if kk == 1:
            dist, idx = dist[:, None], idx[:, None]
        found = np.isfinite(dist)
        idx = np.where(found, idx, 0)
        dots = np.einsum("nkj,nj->nk", point_normals[idx], sample_normals[sl])
        # Mesmo plano: o vetor do ponto da quina até a amostra tem que correr ao longo da face (da amostra). Uma face
        # paralela mais baixa (degrau, parede do outro lado) tem a normal certa mas fica FORA do plano e não conta.
        rise = np.abs(np.einsum("nkj,nj->nk", samples[sl][:, None, :] - points[idx], sample_normals[sl]))
        # O teste explícito de hemisfério impede aceitar a face do verso, mesmo em quinas extremas.
        same_hemisphere = dots > 1e-6
        angular_ok = dots >= cos_gate[idx]
        same_plane = rise <= slope[idx] * dist + BLUE_PLANE_SLACK_MM
        ok = found & same_hemisphere & angular_ok & same_plane
        # O alcance físico da tinta depende do ângulo da face. Normal alinhada à bissetriz
        # mantém 100% do alcance; quanto maior a inclinação, menor a região pintada.
        angular_scale = np.clip(dots, 1e-6, 1.0)
        effective_dist = dist / angular_scale
        out[sl] = np.where(ok, effective_dist, np.inf).min(axis=1)
    return out


def _paint_blue_on_surface(atlas, grid, dims, lo, voxel, soft, points, radius, normals, turns, surface, check):
    """
    Escreve o canal azul do atlas seguindo a superfície (ver o cabeçalho do módulo). Devolve False se não deu.

    As amostras de superfície (1 por voxel) só dizem QUAL PLANO (ponto + normal) é o mais próximo de cada voxel da
    casca. A distância em si é medida a partir da projeção do centro do voxel nesse plano, então não depende do
    espaçamento das amostras: o contorno cai onde deve, com precisão de sub-voxel. A largura da faixa é modulada
    pelo ângulo entre a normal local da face e a bissetriz da crista; nenhuma face é preenchida por inteiro.
    """
    contour = BLUE_CONTOUR * radius
    reach_sample = contour + soft + BLUE_SHELL_VOXELS * voxel + voxel     # amostras úteis: da quina até aqui
    point_tree = cKDTree(points)
    tris, flip = _oriented_triangles(surface)
    picked = _select_triangles(tris, flip, point_tree, reach_sample + voxel)
    if picked is None:
        return True                                                      # nenhuma superfície perto: nada a pintar
    step = max(BLUE_SAMPLE_VOXEL_FRACTION * voxel, BLUE_SAMPLE_MIN_MM)
    samples = None
    for _attempt in range(6):
        samples = _surface_samples(*picked, point_tree, reach_sample, step, BLUE_MAX_SAMPLES, check)
        if samples is not None:
            break
        step *= 1.4
    del picked
    if samples is None:
        return False
    spts, snor = samples
    if not len(spts):
        return True
    check()

    # Casca de voxels perto da superfície amostrada; cada voxel usa o plano da amostra mais próxima.
    reach_voxel = BLUE_SHELL_VOXELS * voxel
    occ = _occupancy(spts, lo, voxel, dims, reach_voxel + step)
    iz, iy, ix = np.nonzero(occ)
    del occ
    sample_tree = cKDTree(spts)
    for start in range(0, len(iz), _VOXEL_CHUNK):
        check()
        sl = slice(start, start + _VOXEL_CHUNK)
        centers = lo + (np.stack([ix[sl], iy[sl], iz[sl]], axis=1) + 0.5) * voxel
        d, near = sample_tree.query(centers, k=1, distance_upper_bound=reach_voxel + 0.5 * step, workers=-1)
        hit = np.isfinite(d)
        if not hit.any():
            continue
        centers, near = centers[hit], near[hit]
        plane_n = snor[near]
        offset = np.einsum("ij,ij->i", centers - spts[near], plane_n)
        foot = centers - offset[:, None] * plane_n                      # pé da perpendicular no plano da amostra
        dist = _gated_distance(foot, plane_n, points, normals, turns, contour + soft + voxel, check)
        value = np.zeros(len(foot))
        finite = np.isfinite(dist)
        value[finite] = 0.5 + (contour - dist[finite]) / (2.0 * soft)
        keep = value > 0.0
        if keep.any():
            _write(atlas, grid, dims, iz[sl][hit][keep], iy[sl][hit][keep], ix[sl][hit][keep], CH_BLUE,
                   np.clip(value[keep], 0.0, 1.0))
    return True


class _Estimator:
    """Mapa contínuo de espessura: regressão de núcleo sobre as amostras (uma árvore, raio e largura por amostra)."""

    def __init__(self, points, values, normals):
        self.points = points
        self.values = values
        self.normals = normals
        count = len(points)
        self.tree = cKDTree(points)
        kq = min(4, count)
        if kq >= 2:
            dist, _ = self.tree.query(points, k=kq, workers=-1)
            spacing = dist[:, 1:].mean(axis=1)
        else:
            spacing = np.full(count, 0.7)
        self.cell = np.clip(CELL_FACTOR * spacing, CELL_MIN_MM, CELL_MAX_MM)
        self.sigma = np.clip(SIGMA_FACTOR * spacing, 0.5 * CELL_MIN_MM, CELL_MAX_MM)
        self.k = min(NEIGHBORS, count)

    def evaluate(self, centers):
        """(espessura estimada (M,), folga de cobertura em mm (M,)): folga > 0 = dentro da célula da amostra mais próxima."""
        dist, near = self.tree.query(centers, k=self.k, workers=-1)
        if self.k == 1:
            dist, near = dist[:, None], near[:, None]
        if self.normals is None:
            eff = dist
        else:
            v = centers[:, None, :] - self.points[near]
            dn = np.einsum("mkj,mkj->mk", v, self.normals[near])
            d2 = np.einsum("mkj,mkj->mk", v, v)
            eff = np.sqrt(np.maximum(d2 - dn * dn, 0.0) + (NORMAL_STRETCH * dn) ** 2)
        kernel = np.exp(-(eff / self.sigma[near]) ** 2)
        mass = kernel.sum(axis=1)
        nearest = np.argmin(eff, axis=1)
        rows = np.arange(len(centers))
        # Longe de tudo o núcleo some (massa ~ 0): usa a amostra mais próxima, que a cobertura descarta de qualquer jeito.
        weighted = (kernel * self.values[near]).sum(axis=1) / np.maximum(mass, 1e-12)
        thickness = np.where(mass > 1e-9, weighted, self.values[near[rows, nearest]])
        slack = self.cell[near[rows, nearest]] - eff[rows, nearest]
        return thickness, slack


def _plan_grid(lo, hi, voxel, max_voxels, max_atlas):
    """Escolhe voxel, dimensões e disposição das fatias no atlas (quase quadrado, dentro do limite de textura)."""
    for _ in range(80):
        dims = np.maximum(np.ceil((hi - lo) / voxel).astype(np.int64), 2)
        nx, ny, nz = (int(v) for v in dims)
        if nx * ny * nz <= max_voxels and nx <= max_atlas and ny <= max_atlas:
            cols = max(1, int(round(np.sqrt(nz * ny / float(nx)))))
            cols = min(cols, max(1, max_atlas // nx), nz)
            rows = int(np.ceil(nz / float(cols)))
            if cols * nx <= max_atlas and rows * ny <= max_atlas:
                return voxel, (nx, ny, nz), (cols, rows)
        voxel *= 1.12
    raise ValueError("o campo de pintura não cabe na textura mesmo com voxels grandes")


def _occupancy(points, lo, voxel, dims, radius_mm):
    """Grade (nz, ny, nx) uint8: 1 nos voxels a até `radius_mm` (dilatação em caixa) de algum ponto."""
    nx, ny, nz = dims
    occ = np.zeros((nz, ny, nx), dtype=np.uint8)
    if not len(points):
        return occ
    idx = np.floor((points - lo) / voxel).astype(np.int64)
    idx[:, 0] = np.clip(idx[:, 0], 0, nx - 1)
    idx[:, 1] = np.clip(idx[:, 1], 0, ny - 1)
    idx[:, 2] = np.clip(idx[:, 2], 0, nz - 1)
    occ[idx[:, 2], idx[:, 1], idx[:, 0]] = 1
    m = int(np.ceil(radius_mm / voxel))
    if m > 0:
        occ = maximum_filter(occ, size=2 * m + 1, mode="constant", cval=0)
    return occ


def _to_u8(value):
    return np.rint(np.clip(value, 0.0, 1.0) * 255.0).astype(np.uint8)


def _write(atlas, grid, dims, iz, iy, ix, channel, value):
    cols, _rows = grid
    nx, ny, _nz = dims
    row, col = iz // cols, iz % cols
    ay, ax = row * ny + iy, col * nx + ix
    atlas[ay, ax, channel] = np.maximum(atlas[ay, ax, channel], _to_u8(value))


def _gradient_norm(dense, iz, iy, ix, voxel):
    """|grad| da espessura (mm/mm) nos voxels dados, por diferenças centrais na grade densa (bordas: unilateral)."""
    nz, ny, nx = dense.shape
    xp, xm = np.minimum(ix + 1, nx - 1), np.maximum(ix - 1, 0)
    yp, ym = np.minimum(iy + 1, ny - 1), np.maximum(iy - 1, 0)
    zp, zm = np.minimum(iz + 1, nz - 1), np.maximum(iz - 1, 0)
    gx = (dense[iz, iy, xp] - dense[iz, iy, xm]) / ((xp - xm).clip(1) * voxel)
    gy = (dense[iz, yp, ix] - dense[iz, ym, ix]) / ((yp - ym).clip(1) * voxel)
    gz = (dense[zp, iy, ix] - dense[zm, iy, ix]) / ((zp - zm).clip(1) * voxel)
    return np.sqrt(gx * gx + gy * gy + gz * gz)


def build_paint_field(thickness=None, salience=None, center=(0.0, 0.0, 0.0), voxel_mm=0.2, max_voxels=8_000_000,
                      max_atlas=8192, max_candidates=3_000_000, cancel_check=None, surface=None):
    """
    `thickness` = ThicknessSamples; `salience` = salience_samples() com pontos, raio, normais e viradas.
    `surface` = triângulos da malha de pré-visualização no mesmo sistema de coordenadas.
    Toda pintura azul exige malha e orientação válidas e é rasterizada exclusivamente na casca da superfície.
    Falhas são propagadas ao chamador; nunca existe fallback volumétrico.
    """
    if cancel_check is not None and cancel_check():
        raise PaintCancelled()
    if salience is not None:
        bpts, _radius, bnormals, bturns = _split_salience(salience)
        if len(bpts) and _radius > 0.0:
            if surface is None:
                raise ValueError("pintura azul exige a malha da superfície; método volumétrico removido")
            if bnormals is None or bturns is None:
                raise ValueError("pintura azul exige normais e ângulos das saliências; relatório incompleto")
    return _build_paint_field(thickness, salience, center, voxel_mm, max_voxels, max_atlas, max_candidates,
                              cancel_check, surface)


def _build_paint_field(thickness, salience, center, voxel_mm, max_voxels, max_atlas, max_candidates, cancel_check,
                       surface):
    def check():
        if cancel_check is not None and cancel_check():
            raise PaintCancelled()

    center = np.asarray(center, dtype=np.float64)

    est = None
    hot_idx = np.zeros(0, dtype=np.int64)
    if thickness is not None and len(thickness.points) and thickness.has_hot:
        pts = np.asarray(thickness.points, dtype=np.float64).reshape(-1, 3) - center
        normals = thickness.normals
        est = _Estimator(pts, np.asarray(thickness.values, dtype=np.float64), normals)
        hot_idx = np.flatnonzero(est.values < thickness.yellow_below)
    blue = None
    blue_radius = 0.0
    blue_normals = blue_turns = None
    if salience is not None:
        bpts, blue_radius, blue_normals, blue_turns = _split_salience(salience)
        bpts = np.asarray(bpts, dtype=np.float64).reshape(-1, 3) - center
        blue_radius = float(blue_radius)
        if len(bpts) and blue_radius > 0.0:
            blue = bpts
            if blue_normals is not None:
                blue_normals = np.asarray(blue_normals, dtype=np.float64).reshape(-1, 3)
                blue_turns = np.asarray(blue_turns, dtype=np.float64).reshape(-1)
    on_surface = blue is not None
    if on_surface:
        if surface is None or blue_normals is None or blue_turns is None:
            raise ValueError("pintura azul requer superfície e orientação completas")
        if len(blue_normals) != len(blue) or len(blue_turns) != len(blue):
            raise ValueError("quantidade de normais/ângulos não corresponde aos pontos azuis")
        if not np.all(np.isfinite(blue_normals)) or not np.all(np.isfinite(blue_turns)):
            raise ValueError("orientação inválida nas amostras azuis")
        norms = np.linalg.norm(blue_normals, axis=1)
        if np.any(norms < 1e-9):
            raise ValueError("normal nula nas amostras azuis")
        blue_normals = blue_normals / norms[:, None]
        blue_turns = np.clip(blue_turns, 0.0, np.pi)
    if est is None and blue is None:
        return None
    check()

    painted = []                       # pontos que definem a extensão do campo
    reach = 0.0
    if est is not None:
        painted.append(est.points[hot_idx])
        reach = max(reach, 1.25 * float(est.cell[hot_idx].max()))
    if blue is not None:
        painted.append(blue)
        reach = max(reach, BLUE_CONTOUR * blue_radius)
    everything = np.concatenate(painted)

    voxel = float(voxel_mm)
    for _attempt in range(8):
        soft = SOFT_VOXELS * voxel
        margin = reach + 3.0 * soft + 2.0 * voxel
        lo = everything.min(axis=0) - margin
        hi = everything.max(axis=0) + margin
        voxel, dims, grid = _plan_grid(lo, hi, voxel, max_voxels, max_atlas)
        soft = SOFT_VOXELS * voxel
        nx, ny, nz = dims

        # Voxels candidatos: a até (1,25 x raio da célula + transição) de um ponto fino; cada faixa de raio dilata
        # com o seu (célula pequena em volta de furos, grande nos planos esparsos).
        occ = np.zeros((nz, ny, nx), dtype=np.uint8)
        if est is not None:
            cells = est.cell[hot_idx]
            low = 0.0
            for high in _CELL_BUCKETS:
                pick = hot_idx[(cells > low) & (cells <= high)]
                if len(pick):
                    bucket_r = 1.25 * float(est.cell[pick].max()) + 2.0 * soft
                    occ |= _occupancy(est.points[pick], lo, voxel, dims, bucket_r)
                low = high
        if int(occ.sum()) <= max_candidates:
            break
        voxel *= 1.25                                     # candidatos demais: voxel maior (mais leve, bordas mais macias)
        check()
    else:
        raise ValueError("pintura com pontos demais para o campo")

    width, height = grid[0] * nx, grid[1] * ny
    atlas = np.zeros((height, width, 4), dtype=np.uint8)
    atlas[..., 3] = 255

    iz, iy, ix = np.nonzero(occ)
    del occ

    thick = slack = dense = None
    if est is not None:
        # 1ª passada: espessura estimada e folga de cobertura em todos os voxels candidatos.
        thick = np.empty(len(iz), dtype=np.float32)
        slack = np.empty(len(iz), dtype=np.float32)
        for start in range(0, len(iz), _CHUNK):
            check()
            sl = slice(start, start + _CHUNK)
            centers = lo + (np.stack([ix[sl], iy[sl], iz[sl]], axis=1) + 0.5) * voxel
            t, sk = est.evaluate(centers)
            thick[sl], slack[sl] = t, sk
        # Grade densa da espessura (fora dos candidatos: "espesso"), só para o gradiente.
        dense = np.full((nz, ny, nx), THICK_CAP_FACTOR * max(thickness.yellow_below, 1e-3), dtype=np.float32)
        dense[iz, iy, ix] = thick

    # 2ª passada: valor de cada canal = distância com sinal até a curva de nível, em mm, na escala de 2 voxels.
    for start in range(0, len(iz), _CHUNK):
        check()
        sl = slice(start, start + _CHUNK)
        cz, cy, cx = iz[sl], iy[sl], ix[sl]
        if est is not None:
            grad = np.maximum(_gradient_norm(dense, cz, cy, cx, voxel), MIN_GRADIENT)
            cover = slack[sl].astype(np.float64)
            for limit, channel in ((thickness.red_below, CH_RED), (thickness.yellow_below, CH_YELLOW)):
                depth = np.minimum((limit - thick[sl]) / grad, cover)
                value = 0.5 + depth / (2.0 * soft)
                keep = value > 0.0
                if keep.any():
                    _write(atlas, grid, dims, cz[keep], cy[keep], cx[keep], channel, value[keep])
    if on_surface:
        tris = np.asarray(surface).reshape(-1, 3, 3)
        if not _paint_blue_on_surface(atlas, grid, dims, lo, voxel, soft, blue, blue_radius, blue_normals, blue_turns,
                                      tris, check):
            raise ValueError("não foi possível rasterizar a pintura azul na superfície dentro do limite de amostras")
    check()
    has_paint = bool((atlas[..., :3] >= 128).any())
    return PaintField(origin=lo, voxel=float(voxel), dims=(nx, ny, nz), grid=grid, atlas=atlas, has_paint=has_paint)
