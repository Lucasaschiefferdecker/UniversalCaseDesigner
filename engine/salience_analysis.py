"""
Detecção de SALIÊNCIAS (pontas e arestas vivas) para impressão em TPU, por MEDIÇÃO DIRETA NA MALHA (sem Qt).

O TPU (filamento flexível) não gosta de pontos de saliência: pontas e quinas agudas que "saem" da superfície
saem da impressora com fiapos (stringing), não são reproduzidas pelo bico e rasgam com o uso. Este módulo varre a
malha FINAL e procura esses pontos, no mesmo espírito da verificação de espessura (os "pontos vermelhos"), mas o
resultado é mostrado em AZUL. Só LÊ a malha: nunca altera o projeto, os parâmetros nem o motor 3D.

Por que foi reescrito (0_27_2)
------------------------------
A versão anterior espalhava pontos de amostra por toda a superfície perto das arestas e decidia, PONTO A PONTO e
com um limiar duro, se cada um era agudo (olhando as normais de vizinhos sorteados num anel). O resultado dependia da
amostragem: pedaços de uma mesma crista passavam e outros não, o azul saía em pontos soltos e distantes, e foi
preciso um passo extra ("fechar buracos") para remendar. Agora NADA é amostrado ao acaso: a curvatura de uma malha
de triângulos mora em dois lugares exatos, e é lá que se mede.

  - ARESTAS: o ângulo diedral exato entre os dois triângulos que dividem a aresta (virada da superfície);
  - VÉRTICES: o defeito angular exato, 2*pi menos a soma dos ângulos dos triângulos em volta (curvatura de Gauss
    concentrada no vértice).

O que é uma saliência
---------------------
Um ponto é saliente quando a superfície à sua volta é CONVEXA e vira depressa demais: dentro de uma janela curta
`R` (em mm) ela muda de direção em `min_angle_deg` (60 graus) ou mais. Isso equivale a um raio de curvatura menor
que `min_radius_mm` (R = raio mínimo x ângulo em radianos). Um arredondamento (bevel) com raio igual ou maior que o
mínimo NÃO é saliência; uma quina viva de 90 graus é.

  - ARESTA VIVA (crista): numa faixa de arestas convexas PARALELAS (um bevel em facetas é uma faixa delas), soma-se
    a virada de todas as arestas que cabem numa janela de largura R, começando em cada uma e olhando para os dois
    lados. Uma quina viva é uma aresta só com 90 graus; um bevel suave espalha os 90 graus por uma faixa mais
    larga que R. A conta é feita em CADA trecho de aresta (a cada ~R/2 ao longo dela), todos com o mesmo critério:
    uma crista uniforme sai inteira, não aos pedaços.
  - PONTA: vértice onde se encontram 3 ou mais cristas agudas (canto vivo, bico de pirâmide), ou onde a curvatura de
    Gauss somada numa janela R passa da de um cone com `min_angle_deg` (ponta fina feita de muitas facetas pequenas,
    em que nenhuma aresta sozinha é aguda).

O que é ignorado
----------------
  - TAMANHO: regiões menores que `min_feature_mm` são desprezíveis para impressão 3D (a ponta é mais fina que o
    bico, ou é só ruído de malha de baixa resolução) e não entram.
  - FUROS: com `ignore_holes` ligado (padrão), o que está a até `hole_margin_mm` da caixa de um furo passante
    (laterais, tampa e tela) é ignorado. O furo é feito por um cutter conhecido; as quinas da boca do furo são
    esperadas e não são defeito da capa.

Resultado e pintura
-------------------
Cada trecho agudo vira pontos NA PRÓPRIA aresta, a no máximo ~0,25 mm um do outro (e nunca mais longe que um
terço do alcance do azul): a pintura (geometry/paint_field.py) fica contínua ao longo da crista.

    analyze_salience(triangles, config, hole_boxes=None, cancel_check=None) -> SalienceReport
    hole_boxes_from_data(data, margin_mm)                                    -> [(min xyz, max xyz)] dos furos passantes
"""

import math
import time
from dataclasses import dataclass, field

import numpy as np

from engine import thickness_features as tfe
from engine.thickness_analysis import AnalysisCancelled, _face_hint, prepare_triangles

# SciPy é OBRIGATÓRIO (requirements.txt): vizinhança por cKDTree e componentes conexos por scipy.sparse.csgraph.
# Se não estiver instalado, o ImportError sobe e a caixa de erro do programa (error_dialog.py) mostra o motivo.
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree as _KDTree

_PAIR_CHUNK = 8_000                # estações avaliadas por vez (memória dos pares vizinhos)
_MAX_RADIUS_WINDOW_MM = 6.0
_EPS = 1e-7
_MICRO_STEP_MM = 0.004             # degraus menores que isto (sobra de união de sólidos) não são medidos
KIND_TIP = "ponta"
KIND_EDGE = "aresta"


# ==================================================================
# Configuração e resultado
# ==================================================================

def _clamp(value, lo, hi, default):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    if v != v or v in (float("inf"), float("-inf")):
        return default
    return max(lo, min(hi, v))


@dataclass
class SalienceConfig:
    min_radius_mm: float = 0.4          # raio de curvatura abaixo do qual uma quina convexa é saliência
    min_angle_deg: float = 45.0         # virada da superfície, dentro da janela, que conta como aguda
    min_feature_mm: float = 0.6         # regiões menores que isto são finas demais para imprimir: ignoradas
    sample_spacing_mm: float = 0.0      # passo da medição ao longo das cristas, em mm (0 = automático: uma janela)
    max_samples: int = 1_500_000        # teto de trechos avaliados (o passo cresce sozinho se passar)
    flat_angle_deg: float = 0.5         # arestas com virada menor que isto são tratadas como plano
    ignore_holes: bool = True           # ignora a área dos furos passantes (laterais, tampa e tela)
    hole_margin_mm: float = 1.0         # folga em volta da caixa de cada furo
    include_edges: bool = True          # False = só pontas
    edge_min_length_mm: float = 3.0     # crista mais curta que isto conta como ponta
    paint_radius_mm: float = 0.5        # alcance da cor azul na pintura (ver geometry/paint_field.py); 0,5 (0_44_0) cola o azul na crista
    parallel_deg: float = 35.0          # arestas até este ângulo entre si contam como a mesma faixa (bevel)

    def normalized(self):
        c = SalienceConfig(**self.__dict__)
        c.min_radius_mm = _clamp(c.min_radius_mm, 0.05, 3.0, 0.4)
        c.min_angle_deg = _clamp(c.min_angle_deg, 20.0, 110.0, 45.0)
        c.min_feature_mm = _clamp(c.min_feature_mm, 0.0, 20.0, 0.6)
        c.sample_spacing_mm = _clamp(c.sample_spacing_mm, 0.0, 5.0, 0.0)
        c.max_samples = int(_clamp(c.max_samples, 1_000, 6_000_000, 1_500_000))
        c.flat_angle_deg = _clamp(c.flat_angle_deg, 0.1, 30.0, 0.5)
        c.ignore_holes = bool(c.ignore_holes)
        c.hole_margin_mm = _clamp(c.hole_margin_mm, 0.0, 30.0, 1.0)
        c.include_edges = bool(c.include_edges)
        c.edge_min_length_mm = _clamp(c.edge_min_length_mm, 0.5, 200.0, 3.0)
        c.paint_radius_mm = _clamp(c.paint_radius_mm, 0.2, 10.0, 0.5)
        c.parallel_deg = _clamp(c.parallel_deg, 1.0, 80.0, 35.0)
        return c

    def window_mm(self):
        """Janela R: distância em que a virada `min_angle_deg` equivale ao raio mínimo."""
        return min(_MAX_RADIUS_WINDOW_MM, max(0.05, self.min_radius_mm * math.radians(self.min_angle_deg)))

    def spacing_mm(self):
        """Passo da MEDIÇÃO ao longo das cristas: uma janela (a virada é a mesma ao longo de uma crista uniforme)."""
        if self.sample_spacing_mm > 0.0:
            return self.sample_spacing_mm
        return max(0.1, self.window_mm())

    def paint_step_mm(self):
        """Distância entre os pontos de pintura ao longo de um trecho agudo: no máximo 0,25 mm e 1/3 do alcance do azul."""
        return max(0.05, min(0.25, self.paint_radius_mm / 3.0))


@dataclass
class SalienceRegion:
    """Um trecho contínuo de ponta ou aresta viva."""
    index: int
    kind: str                       # "ponta" | "aresta"
    samples: int
    sharpest_deg: float             # a maior virada da superfície vista dentro da janela
    radius_mm: float                # raio de curvatura estimado no ponto mais agudo (limite superior)
    extent_mm: float                # maior dimensão da região
    width_mm: float                 # segunda dimensão (a largura)
    worst_point: tuple              # (x, y, z) do ponto mais agudo
    center: tuple
    bbox_min: tuple
    bbox_max: tuple
    face_hint: str


@dataclass
class SalienceReport:
    config: SalienceConfig
    regions: list = field(default_factory=list)
    points: np.ndarray = None       # (N, 3) pontos das regiões mantidas (para a pintura)
    point_kind: np.ndarray = None   # (N,) 1 = ponta, 0 = aresta
    point_normals: np.ndarray = None  # (N, 3) normal externa da superfície NO ponto (bissetriz da crista / normal do vértice)
    point_turn: np.ndarray = None   # (N,) virada medida (rad) no ponto: diz quão aberto é o leque de normais da quina
    samples: int = 0                # trechos de aresta e vértices medidos
    seconds: float = 0.0
    ignored_small: int = 0          # regiões finas/pequenas demais para imprimir
    ignored_holes: int = 0          # trechos/vértices ignorados por estarem em furos
    ignored_edges: int = 0          # regiões de aresta descartadas (só pontas)
    hole_count: int = 0             # furos passantes conhecidos
    notes: list = field(default_factory=list)

    @property
    def ok(self):
        return not self.regions

    @property
    def tips(self):
        return [r for r in self.regions if r.kind == KIND_TIP]

    @property
    def edges(self):
        return [r for r in self.regions if r.kind == KIND_EDGE]


# ==================================================================
# Furos passantes (a área ignorada)
# ==================================================================

def hole_boxes_from_data(data, margin_mm=0.0):
    """
    Caixas (min, max) dos cutters de FURO PASSANTE do projeto (dict `ucd_cad_export_v2`), já com a folga.
    Usa as malhas dos cutters (antes do Boolean): não precisa do manifold3d. Sem dados, lista vazia.
    """
    if not data or not isinstance(data.get("objects"), dict):
        return []
    from engine import cutters as ct
    from engine.case_builder import build_cutter_meshes
    wanted = set()
    for face_objects in data["objects"].values():
        for obj in face_objects:
            uid = obj.get("uuid")
            if uid and (obj.get("role_operation") == ct.OP_FURO or obj.get("role") in ct.THROUGH_PATH_ROLES):
                wanted.add(uid)
    if not wanted:
        return []
    boxes = []
    for verts, _tris in build_cutter_meshes(data, uuids=wanted).values():
        v = np.asarray(verts, dtype=np.float64).reshape(-1, 3)
        if len(v) and np.all(np.isfinite(v)):
            boxes.append((v.min(axis=0) - margin_mm, v.max(axis=0) + margin_mm))
    return boxes


def _in_boxes(points, boxes):
    inside = np.zeros(len(points), dtype=bool)
    for lo, hi in boxes:
        inside |= np.all((points >= np.asarray(lo)) & (points <= np.asarray(hi)), axis=1)
    return inside


def _extents(pts):
    """Maior e segunda maiores dimensões (mm) da nuvem, pelos eixos principais."""
    if len(pts) < 2:
        return 0.0, 0.0
    centered = pts - pts.mean(axis=0)
    _w, vec = np.linalg.eigh(np.cov(centered.T) if len(pts) > 2 else np.eye(3))
    proj = centered @ vec[:, ::-1]                              # eixos do maior para o menor
    span = proj.max(axis=0) - proj.min(axis=0)
    return float(span[0]), float(span[1])


# ==================================================================
# Geometria exata da malha: arestas convexas e defeito angular dos vértices
# ==================================================================

@dataclass
class Ridges:
    """Arestas CONVEXAS (quina para fora) entre dois triângulos, com virada acima do limite de plano."""
    lo: np.ndarray        # (E,) vértice inicial (índice na malha soldada)
    hi: np.ndarray        # (E,) vértice final
    a: np.ndarray         # (E, 3) ponto inicial
    vec: np.ndarray       # (E, 3) b - a
    length: np.ndarray    # (E,)
    d: np.ndarray         # (E, 3) direção unitária
    turn: np.ndarray      # (E,) virada (diedro) exata, em radianos
    nbar: np.ndarray      # (E, 3) normal média das duas faces
    t: np.ndarray         # (E, 3) direção na superfície, perpendicular à aresta (para saber o lado)

    def __len__(self):
        return len(self.lo)


def _unit(v):
    return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-12)


def build_ridges(ids, verts, normals, flat_angle_rad):
    """
    Tabela de arestas da malha soldada. Devolve (Ridges, aberto (V,) bool): `aberto` marca os vértices que tocam
    uma aresta que não tem exatamente dois triângulos (borda aberta / não-manifold): neles não há curvatura exata.
    Só entram como crista as arestas CONVEXAS com virada de pelo menos `flat_angle_rad`.
    """
    count = len(ids)
    a = np.concatenate([ids[:, 0], ids[:, 1], ids[:, 2]])
    b = np.concatenate([ids[:, 1], ids[:, 2], ids[:, 0]])
    tri = np.tile(np.arange(count), 3)
    lo, hi = np.minimum(a, b), np.maximum(a, b)
    width = int(ids.max()) + 1
    key = lo.astype(np.int64) * width + hi
    order = np.argsort(key, kind="stable")
    key_s, tri_s, lo_s, hi_s = key[order], tri[order], lo[order], hi[order]
    starts = np.flatnonzero(np.r_[True, key_s[1:] != key_s[:-1]])
    counts = np.diff(np.r_[starts, len(key_s)])

    open_v = np.zeros(len(verts), dtype=bool)
    bad = starts[counts != 2]
    open_v[lo_s[bad]] = True
    open_v[hi_s[bad]] = True

    pair = np.flatnonzero(counts == 2)
    empty = Ridges(*(np.empty(0, dtype=np.int64),) * 2, *(np.empty((0, 3)),) * 2, np.empty(0), np.empty((0, 3)),
                   np.empty(0), np.empty((0, 3)), np.empty((0, 3)))
    if not len(pair):
        return empty, open_v
    s = starts[pair]
    t1, t2 = tri_s[s], tri_s[s + 1]
    e_lo, e_hi = lo_s[s], hi_s[s]
    third = ids[t2].sum(axis=1) - e_lo - e_hi                      # vértice de t2 fora da aresta
    dots = np.clip(np.einsum("ij,ij->i", normals[t1], normals[t2]), -1.0, 1.0)
    below = np.einsum("ij,ij->i", normals[t1], verts[third] - verts[e_lo])
    turn = np.arccos(dots)
    keep = (below < -1e-9) & (turn >= flat_angle_rad) & (e_lo != e_hi)
    t1, t2, e_lo, e_hi, turn = t1[keep], t2[keep], e_lo[keep], e_hi[keep], turn[keep]
    if not len(e_lo):
        return empty, open_v
    pa, pb = verts[e_lo], verts[e_hi]
    vec = pb - pa
    length = np.linalg.norm(vec, axis=1)
    good = length > 1e-9
    t1, t2, e_lo, e_hi, turn, pa, vec, length = (x[good] for x in (t1, t2, e_lo, e_hi, turn, pa, vec, length))
    d = vec / length[:, None]
    nsum = normals[t1] + normals[t2]
    nbar = np.where(np.linalg.norm(nsum, axis=1, keepdims=True) > 1e-9, _unit(nsum), normals[t1])
    return Ridges(e_lo, e_hi, pa, vec, length, d, turn, nbar, _unit(np.cross(d, nbar))), open_v


def collapse_micro_steps(ids, verts, tol=_MICRO_STEP_MM):
    """
    Junta, SÓ PARA A MEDIÇÃO, os vértices a até `tol` mm um do outro. Um degrau de micrômetros (sobra de um Boolean)
    tem faces a 90 graus da superfície, mas não existe na peça impressa: sem isto ele conta como quina viva.
    Devolve (ids (T,3), bool (T,) dos triângulos que continuam com 3 vértices distintos).
    """
    pairs = _KDTree(verts).query_pairs(tol, output_type="ndarray")
    if len(pairs):
        labels = _labels(len(verts), pairs[:, 0], pairs[:, 1])
        _u, first = np.unique(labels, return_index=True)
        ids = first[labels][ids]
    keep = (ids[:, 0] != ids[:, 1]) & (ids[:, 1] != ids[:, 2]) & (ids[:, 2] != ids[:, 0])
    return ids, keep


def vertex_defect(ids, verts, open_v):
    """
    Defeito angular de cada vértice (curvatura de Gauss concentrada nele): 2*pi - soma dos ângulos dos triângulos que
    o cercam. Positivo = ponta/cúpula (convexo nos dois sentidos); zero = plano ou cilíndrico; negativo = sela.
    Vértices em borda aberta valem 0.
    """
    p = verts[ids]                                                  # (T, 3, 3)
    angles = np.empty(ids.shape)
    for i in range(3):
        u, w = p[:, (i + 1) % 3] - p[:, i], p[:, (i + 2) % 3] - p[:, i]
        cosv = np.einsum("ij,ij->i", u, w) / np.maximum(np.linalg.norm(u, axis=1) * np.linalg.norm(w, axis=1), 1e-18)
        angles[:, i] = np.arccos(np.clip(cosv, -1.0, 1.0))
    total = np.bincount(ids.ravel(), weights=angles.ravel(), minlength=len(verts))
    defect = 2.0 * math.pi - total
    defect[open_v] = 0.0
    return defect


def vertex_normals(ids, normals, areas, count):
    out = np.stack([np.bincount(ids.ravel(), weights=np.repeat(normals[:, k] * areas, 3), minlength=count)
                    for k in range(3)], axis=1)
    return _unit(out)


# ==================================================================
# Estações: o trecho de cada crista que é medido (cobrem a aresta inteira, sem buracos)
# ==================================================================

def make_stations(ridges, spacing, max_samples):
    """
    Divide cada crista em trechos iguais de no máximo `spacing` mm e devolve o ponto do meio de cada um:
    (pontos (S,3), crista de cada um (S,), primeiro trecho de cada crista (E,), quantos trechos tem (E,), passo).
    Os trechos COBREM a aresta inteira: não há buraco entre dois pontos medidos.
    """
    length = ridges.length
    spacing = float(spacing)
    while True:
        k = np.maximum(1, np.ceil(length / spacing)).astype(np.int64)
        if int(k.sum()) <= max_samples:
            break
        spacing *= max(1.1, float(k.sum()) / max_samples)
    offs = np.concatenate([[0], np.cumsum(k)[:-1]]).astype(np.int64)
    ridge_of = np.repeat(np.arange(len(length)), k)
    local = np.arange(int(k.sum())) - np.repeat(offs, k)
    frac = (local + 0.5) / np.repeat(k, k)
    pts = ridges.a[ridge_of] + ridges.vec[ridge_of] * frac[:, None]
    return pts, ridge_of, offs, k, spacing


def _pairs(points, tree, lo, hi, radius):
    sub = _KDTree(points[lo:hi])
    m = sub.sparse_distance_matrix(tree, radius, output_type="ndarray")
    return m["i"].astype(np.int64) + lo, m["j"].astype(np.int64), np.asarray(m["v"], dtype=np.float64)


def band_turn(points, ridge_of, ridges, pieces, first_station, window, spacing, parallel_deg, cancel_check=None,
              progress=None):
    """
    Virada somada numa JANELA de largura `window`, em cada estação, olhando para os dois lados.

    A janela começa na crista da estação e cobre as cristas PARALELAS (até `parallel_deg`) da mesma faixa que ficam
    a até `window` mm dela, de um lado. Só conta a crista cujo PÉ da perpendicular cai dentro dela (assim, duas
    arestas de uma mesma crista, uma depois da outra, nunca são somadas duas vezes) e cada crista é contada UMA vez
    por estação. Devolve (virada do lado + (S,), do lado - (S,), pares de cristas ligadas (K, 2)).
    """
    n = len(points)
    n_ridges = len(ridges)
    side_pos = np.zeros(n)
    side_neg = np.zeros(n)
    links = []
    radius = math.hypot(window * (1.0 + 1e-6), 0.5 * spacing) + 1e-9
    cos_par = math.cos(math.radians(parallel_deg))
    tree = _KDTree(points)
    for lo in range(0, n, _PAIR_CHUNK):
        if cancel_check is not None and cancel_check():
            raise AnalysisCancelled()
        hi = min(lo + _PAIR_CHUNK, n)
        i, j, _d = _pairs(points, tree, lo, hi, radius)
        ei, ej = ridge_of[i], ridge_of[j]
        ok = ei != ej
        i, j, ei, ej = i[ok], j[ok], ei[ok], ej[ok]
        if len(i):
            par = np.abs(np.einsum("ij,ij->i", ridges.d[ei], ridges.d[ej])) >= cos_par
            i, j, ei, ej = i[par], j[par], ei[par], ej[par]
        if len(i):
            w0 = points[i] - ridges.a[ej]
            foot = np.einsum("ij,ij->i", w0, ridges.d[ej])
            perp = w0 - foot[:, None] * ridges.d[ej]
            dist = np.linalg.norm(perp, axis=1)
            ok = (foot >= -_EPS) & (foot < ridges.length[ej] - _EPS) & (dist <= window * (1.0 + 1e-6)) & (dist > 1e-4)
            # Cada crista entra UMA vez por estação: só vale o par cuja estação `j` é o trecho que contém o pé da
            # perpendicular (os outros trechos da mesma crista, também perto, são repetidos).
            piece = np.clip(np.floor(foot / ridges.length[ej] * pieces[ej]).astype(np.int64), 0, pieces[ej] - 1)
            ok &= (j - first_station[ej]) == piece
            i, ei, ej, perp, dist = i[ok], ei[ok], ej[ok], perp[ok], dist[ok]
        if len(i):
            positive = -np.einsum("ij,ij->i", perp, ridges.t[ei]) > 0         # de que lado da estação ela fica
            # Peso de cada crista na janela: 1 até a janela, rampa até zero no último passo da faixa. Uma faixa de
            # facetas é uma curva amostrada: a virada de cada crista está espalhada pelo passo da faixa, e a janela
            # corta a última crista no meio. Sem a rampa, um bevel de poucas facetas era contado com até 1 faceta
            # a mais do que a curva real (raio 0,5 lido como 0,4).
            group = i * 2 + positive.astype(np.int64)
            order = np.lexsort((dist, group))
            i, ej, dist, positive, group = i[order], ej[order], dist[order], positive[order], group[order]
            fresh = np.r_[True, group[1:] != group[:-1]]
            gap = dist - np.where(fresh, 0.0, np.r_[0.0, dist[:-1]])
            weight = np.where(gap > 1e-6, np.clip((window - dist) / np.maximum(gap, 1e-6), 0.0, 1.0), 1.0)
            turn = ridges.turn[ej] * weight
            side_pos[lo:hi] += np.bincount(i[positive] - lo, weights=turn[positive], minlength=hi - lo)
            side_neg[lo:hi] += np.bincount(i[~positive] - lo, weights=turn[~positive], minlength=hi - lo)
            ei = ridge_of[i]
            a, b = np.minimum(ei, ej), np.maximum(ei, ej)
            links.append(np.unique(a * n_ridges + b))
        if progress is not None:
            progress(hi / float(n))
    if links:
        keys = np.unique(np.concatenate(links))
        pairs = np.stack([keys // n_ridges, keys % n_ridges], axis=1)
    else:
        pairs = np.empty((0, 2), dtype=np.int64)
    return side_pos, side_neg, pairs


def gauss_window(points, weights, window, cancel_check=None):
    """Soma, para cada ponto, o defeito angular dos pontos a até `window` (ele mesmo incluído)."""
    out = np.zeros(len(points))
    if not len(points):
        return out
    tree = _KDTree(points)
    for lo in range(0, len(points), _PAIR_CHUNK * 4):
        if cancel_check is not None and cancel_check():
            raise AnalysisCancelled()
        hi = min(lo + _PAIR_CHUNK * 4, len(points))
        i, j, _d = _pairs(points, tree, lo, hi, window * (1.0 + 1e-6))
        out[lo:hi] += np.bincount(i - lo, weights=weights[j], minlength=hi - lo)
    return out


def _labels(n, a, b):
    """Rótulos de componentes conexos de um grafo com `n` nós e arestas (a[k], b[k])."""
    if n == 0:
        return np.empty(0, dtype=np.int64)
    graph = coo_matrix((np.ones(len(a), dtype=np.int8), (a, b)), shape=(n, n))
    return connected_components(graph, directed=False)[1].astype(np.int64)


# ==================================================================
# Análise
# ==================================================================

def _make_region(kind, pts, sharp_rad, worst_idx, worst_point, hint, cfg, spacing, window):
    length, width = _extents(pts)
    length += spacing
    width += spacing
    radius = window / max(float(sharp_rad), 1e-6)
    return SalienceRegion(
        index=0, kind=kind, samples=len(pts), sharpest_deg=float(math.degrees(sharp_rad)), radius_mm=float(radius),
        extent_mm=float(length), width_mm=float(width), worst_point=tuple(float(x) for x in worst_point),
        center=tuple(float(x) for x in pts.mean(axis=0)), bbox_min=tuple(float(x) for x in pts.min(axis=0)),
        bbox_max=tuple(float(x) for x in pts.max(axis=0)), face_hint=hint)


def _paint_points_owner(stations, pts, ridge_of, offs, k, ridges, step):
    """
    Pontos de pintura NA aresta: cada trecho medido vira pontos a no máximo `step` mm um do outro.
    Devolve (pontos (M,3), dono (M,)): `dono` é a posição, dentro de `stations`, do trecho que gerou cada ponto
    (serve para herdar a normal e a virada do trecho).
    """
    if not len(stations):
        return np.empty((0, 3)), np.empty(0, dtype=np.int64)
    r = ridge_of[stations]
    piece_len = ridges.length[r] / k[r]
    m = np.maximum(1, np.ceil(piece_len / step)).astype(np.int64)
    owner = np.repeat(np.arange(len(stations)), m)
    first = np.concatenate([[0], np.cumsum(m)[:-1]])
    j = np.arange(int(m.sum())) - np.repeat(first, m)
    local = (stations - offs[r]).astype(np.float64)
    u = (local[owner] + (j + 0.5) / m[owner]) / k[r][owner]
    return ridges.a[r][owner] + ridges.vec[r][owner] * u[:, None], owner


def _paint_points(stations, pts, ridge_of, offs, k, ridges, step):
    """Só os pontos de `_paint_points_owner` (compatibilidade)."""
    return _paint_points_owner(stations, pts, ridge_of, offs, k, ridges, step)[0]


def analyze_salience(triangles, config=None, hole_boxes=None, cancel_check=None, progress=None):
    """
    Procura saliências na malha (T, 3, 3). `hole_boxes` = [(min, max)] das áreas de furo (já com folga) que
    devem ser ignoradas; só vale com `config.ignore_holes`. Só lê `triangles`.
    """
    t0 = time.perf_counter()
    cfg = (config or SalienceConfig()).normalized()

    def check():
        if cancel_check is not None and cancel_check():
            raise AnalysisCancelled()

    def step(frac):
        if progress is not None:
            progress(max(0.0, min(1.0, frac)))

    window, spacing = cfg.window_mm(), cfg.spacing_mm()
    theta = math.radians(cfg.min_angle_deg)
    paint_step = cfg.paint_step_mm()
    report = SalienceReport(config=cfg)
    boxes = list(hole_boxes or []) if cfg.ignore_holes else []
    report.hole_count = len(boxes)
    report.points = np.empty((0, 3))
    report.point_kind = np.empty(0, dtype=np.int8)
    report.point_normals = np.empty((0, 3))
    report.point_turn = np.empty(0)

    # Os degraus microscópicos são juntados ANTES de prepare_triangles: ele descarta triângulos minúsculos, o que
    # abriria a malha justamente em volta do degrau.
    raw = np.asarray(triangles, dtype=np.float64).reshape(-1, 3, 3)
    ids, verts = tfe.weld_vertices(raw[:, 0], raw[:, 1] - raw[:, 0], raw[:, 2] - raw[:, 0])
    ids, alive = collapse_micro_steps(ids, verts)
    v0, e1, e2, normals, _raw, areas = prepare_triangles(verts[ids[alive]])
    ids, verts = tfe.weld_vertices(v0, e1, e2)
    ridges, open_v = build_ridges(ids, verts, normals, math.radians(cfg.flat_angle_deg))
    defect = vertex_defect(ids, verts, open_v)
    check()
    step(0.1)
    if open_v.any():
        report.notes.append("Malha com %d vértice(s) em borda aberta ou aresta repetida: neles não há curvatura "
                            "exata e eles não foram medidos." % int(open_v.sum()))

    # ---- 1. cristas: virada somada numa janela, em cada trecho de aresta convexa -------------------------------
    n_st = 0
    flag = np.zeros(0, dtype=bool)
    turn_st = np.zeros(0)
    pts = np.empty((0, 3))
    ridge_of = np.empty(0, dtype=np.int64)
    offs = k = np.empty(0, dtype=np.int64)
    links = np.empty((0, 2), dtype=np.int64)
    if len(ridges):
        pts, ridge_of, offs, k, used = make_stations(ridges, spacing, cfg.max_samples)
        if used > spacing * 1.001:
            report.notes.append("Muitas arestas: o passo de medição ao longo delas subiu de %.2f para %.2f mm."
                                % (spacing, used))
        spacing = used
        n_st = len(pts)
        side_pos, side_neg, links = band_turn(pts, ridge_of, ridges, k, offs, window, spacing, cfg.parallel_deg,
                                              cancel_check, lambda f: step(0.1 + 0.6 * f))
        turn_st = ridges.turn[ridge_of] + np.maximum(side_pos, side_neg)
        flag = turn_st >= theta - 1e-9
    check()
    step(0.75)

    # ---- 2. pontas: cantos com 3+ cristas agudas, e cones finos (curvatura de Gauss na janela) ---------------------
    n_v = len(verts)
    ridge_end_turn = np.zeros(n_v)                    # maior virada medida numa ponta de crista aguda que chega ao vértice
    ridge_end_len = np.zeros(n_v)                     # comprimento da maior crista aguda que chega ao vértice
    degree = np.zeros(n_v, dtype=np.int64)
    if len(ridges):
        first, last = offs, offs + k - 1
        for ends, vertex in ((first, ridges.lo), (last, ridges.hi)):
            on = flag[ends]
            vtx = vertex[on]
            degree += np.bincount(vtx, minlength=n_v)
            np.maximum.at(ridge_end_turn, vtx, turn_st[ends][on])
            np.maximum.at(ridge_end_len, vtx, ridges.length[on])
    corner = degree >= 3

    positive = np.flatnonzero(defect > 1e-6)
    gauss = np.zeros(n_v)
    if len(positive):
        gauss[positive] = gauss_window(verts[positive], defect[positive], window, cancel_check)
    cone_limit = 2.0 * math.pi * (1.0 - math.cos(theta))      # curvatura de Gauss de uma calota de `min_angle` graus
    cone = gauss >= cone_limit - 1e-9
    cone_turn = np.arccos(np.clip(1.0 - gauss / (2.0 * math.pi), -1.0, 1.0))
    tip_vertex = corner | cone
    check()
    step(0.85)

    # ---- 3. furos: o que está dentro da caixa de um furo passante sai --------------------------------------------
    if boxes:
        in_st = _in_boxes(pts, boxes) if n_st else np.zeros(0, dtype=bool)
        in_vx = _in_boxes(verts, boxes)
        report.ignored_holes = int((flag & in_st).sum() + (tip_vertex & in_vx).sum())
        flag = flag & ~in_st
        tip_vertex = tip_vertex & ~in_vx
    report.samples = int(n_st + n_v)

    # ---- 4. regiões de PONTA: vértices agudos vizinhos viram uma só ---------------------------------------------------
    keep_pts, keep_kind, keep_nrm, keep_turn = [], [], [], []
    tip_idx = np.flatnonzero(tip_vertex)
    vnormal = vertex_normals(ids, normals, areas, n_v) if len(tip_idx) else None
    near_tip = np.zeros(n_st, dtype=bool)
    stub_label = np.full(n_st, -1, dtype=np.int64)
    tip_clusters = []                     # (membros, pontos, ...) por rótulo
    kept_tip_label = set()
    if len(tip_idx):
        tp = verts[tip_idx]
        link = max(window, 0.3)
        pairs = _KDTree(tp).query_pairs(link, output_type="ndarray")
        labels = _labels(len(tip_idx), pairs[:, 0], pairs[:, 1])
        flagged_st = np.flatnonzero(flag)
        if len(flagged_st):
            dist, nn = _KDTree(tp).query(pts[flagged_st], k=1, distance_upper_bound=window * (1.0 + 1e-6), workers=-1)
            hit = np.isfinite(dist)
            near_tip[flagged_st[hit]] = True
            stub_label[flagged_st[hit]] = labels[nn[hit]]
        for lab in range(int(labels.max()) + 1):
            m = tip_idx[labels == lab]
            size = np.where(cone[m], np.inf, ridge_end_len[m]).max()
            if size + 1e-9 < cfg.min_feature_mm:
                report.ignored_small += 1
                continue
            stubs = np.flatnonzero(stub_label == lab)
            region_pts = np.concatenate([verts[m], pts[stubs]]) if len(stubs) else verts[m]
            sharp = np.maximum(ridge_end_turn[m], np.where(cone[m], cone_turn[m], 0.0))
            out_pts, out_nrm, out_turn = verts[m], vnormal[m], sharp
            if len(stubs):
                stub_pts, stub_owner = _paint_points_owner(stubs, pts, ridge_of, offs, k, ridges, paint_step)
                stub_st = stubs[stub_owner]
                out_pts = np.concatenate([out_pts, stub_pts])
                out_nrm = np.concatenate([out_nrm, ridges.nbar[ridge_of[stub_st]]])
                out_turn = np.concatenate([out_turn, turn_st[stub_st]])
            worst = int(np.argmax(sharp))
            tip_clusters.append(_make_region(
                KIND_TIP, region_pts, sharp[worst], worst, verts[m[worst]], _face_hint(vnormal[m[worst]]), cfg,
                spacing, window))
            keep_nrm.append(out_nrm)
            keep_turn.append(out_turn)
            keep_pts.append(out_pts)
            keep_kind.append(np.ones(len(out_pts), dtype=np.int8))
            kept_tip_label.add(lab)
        # trechos de crista junto de uma ponta que foi descartada por pequena: saem junto com ela
        dropped = near_tip & ~np.isin(stub_label, list(kept_tip_label))
        flag = flag & ~dropped
        near_tip = near_tip & ~dropped
    report.regions.extend(tip_clusters)
    check()
    step(0.92)

    # ---- 5. regiões de ARESTA: cristas ligadas (lado a lado ou ponta a ponta) viram uma só ---------------------------
    edge_st = np.flatnonzero(flag & ~near_tip)
    if len(edge_st):
        alive_ridges = np.unique(ridge_of[edge_st])
        node = np.full(len(ridges), -1, dtype=np.int64)
        node[alive_ridges] = np.arange(len(alive_ridges))
        src, dst = [], []
        if len(links):
            both = (node[links[:, 0]] >= 0) & (node[links[:, 1]] >= 0)
            src.append(node[links[both, 0]])
            dst.append(node[links[both, 1]])
        ends_v = np.concatenate([ridges.lo[alive_ridges], ridges.hi[alive_ridges]])
        ends_r = np.concatenate([np.arange(len(alive_ridges))] * 2)
        smooth = ~tip_vertex[ends_v]                         # numa ponta as cristas se separam em regiões próprias
        ends_v, ends_r = ends_v[smooth], ends_r[smooth]
        order = np.argsort(ends_v, kind="stable")
        ends_v, ends_r = ends_v[order], ends_r[order]
        same = ends_v[1:] == ends_v[:-1]
        src.append(ends_r[:-1][same])
        dst.append(ends_r[1:][same])
        labels = _labels(len(alive_ridges), np.concatenate(src), np.concatenate(dst))
        st_label = labels[node[ridge_of[edge_st]]]
        for lab in np.unique(st_label):
            members = edge_st[st_label == lab]
            mp = pts[members]
            worst = int(np.argmax(turn_st[members]))
            sharp = float(turn_st[members[worst]])
            region = _make_region(KIND_EDGE, mp, sharp, worst, mp[worst], _face_hint(ridges.nbar[ridge_of[members[worst]]]),
                                  cfg, spacing, window)
            if region.extent_mm + 1e-9 < cfg.min_feature_mm:
                report.ignored_small += 1
                continue
            if region.extent_mm < cfg.edge_min_length_mm:
                region.kind = KIND_TIP                      # trecho curto de crista é uma saliência compacta
            if region.kind == KIND_EDGE and not cfg.include_edges:
                report.ignored_edges += 1
                continue
            report.regions.append(region)
            dense, dense_owner = _paint_points_owner(members, pts, ridge_of, offs, k, ridges, paint_step)
            keep_pts.append(dense)
            keep_nrm.append(ridges.nbar[ridge_of[members[dense_owner]]])
            keep_turn.append(turn_st[members[dense_owner]])
            keep_kind.append(np.full(len(dense), 1 if region.kind == KIND_TIP else 0, dtype=np.int8))

    # Mais agudas primeiro; pontas antes de arestas.
    report.regions.sort(key=lambda r: (r.kind != KIND_TIP, -r.sharpest_deg))
    for i, r in enumerate(report.regions, 1):
        r.index = i
    if keep_pts:
        report.points = np.concatenate(keep_pts)
        report.point_kind = np.concatenate(keep_kind)
        report.point_normals = np.concatenate(keep_nrm)
        report.point_turn = np.concatenate(keep_turn)
    report.seconds = time.perf_counter() - t0
    step(1.0)
    return report
