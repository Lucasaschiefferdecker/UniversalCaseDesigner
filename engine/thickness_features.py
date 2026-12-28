"""
Amostragem GUIADA POR FEIÇÕES para a verificação de espessura mínima (sem Qt; numpy + scipy).

Por que existe
--------------
Medir a espessura em TODA a superfície da capinha é um desperdício: a tampa, o fundo e as paredes grandes
são planos, e entre dois planos paralelos a espessura é a mesma em qualquer ponto. Uma parede fina de
verdade só aparece perto de:

  - CANTOS (quinas vivas e arestas entre faces);
  - SUAVIZAÇÕES (bevels, raios, qualquer trecho curvo: as facetas vizinhas não são coplanares);
  - BURACOS (furos, rebaixos, recortes: a borda do furo é uma aresta entre a face e a parede do furo).

Em todas elas existe uma ARESTA ONDE OS TRIÂNGULOS VIZINHOS NÃO SÃO COPLANARES. O algoritmo:

  1. SOLDA os vértices (a malha da pré-visualização vem sem índices) e monta a tabela de arestas.
  2. Marca como ARESTA DE FEIÇÃO toda aresta cujos dois triângulos formam um ângulo maior que
     `flat_angle_deg` (ou que não tem exatamente dois triângulos: borda aberta / não-manifold).
  3. ZONA DE ATENÇÃO = tudo o que está a até `influence_mm` de uma aresta de feição (distância 3D, contando as
     arestas das DUAS paredes: um degrau do lado de fora também importa para o ponto de dentro). O alcance
     dos raios é `espessura mínima`, então nada além disso pode ser influenciado por uma feição.
     Aí os pontos são amostrados na densidade cheia (`spacing`).
  4. FORA da zona a superfície é plana (ou quase): vira uma malha ESPARSA, UM ponto por trecho plano e por
     célula de `flat_spacing_mm` (ex.: 10 mm). A tampa inteira cai nisso: poucas dezenas de pontos.
  5. REFINO EM CASCATA: se algum ponto esparso (ou da borda da zona) sair fino demais — por exemplo, dois planos
     quase paralelos que se aproximam devagar (cunha) —, os pontos vizinhos que tinham sido pulados são
     medidos também, rodada após rodada, até a região fina fechar. Assim nada é perdido: o resultado é o
     mesmo da varredura completa, só que sem medir o que é comprovadamente igual.

Garantia: a espessura entre duas superfícies planas é uma função afim da posição, então o mínimo fica na
BORDA do trecho (uma aresta de feição, dentro da zona) ou é constante (paralelos). Os dois casos são cobertos
pela zona + malha esparsa + refino.

    weld_vertices(v0, e1, e2)                       -> (ids (T,3), vértices (V,3))
    feature_edges(ids, verts, normals, cos_flat)    -> (pontos A (E,3), pontos B (E,3), triângulo com feição (T,))
    near_mask(points, seeds, radius)                -> máscara dos pontos a até `radius` de algum seed
    build_plan(...)                                 -> SamplingPlan (o que medir primeiro + o que sobrou para o refino)
"""

import math
from dataclasses import dataclass, field

import numpy as np

# SciPy é OBRIGATÓRIO (requirements.txt): distância exata e busca em todos os núcleos (cKDTree).
# Se não estiver instalado, o ImportError sobe e a caixa de erro do programa (error_dialog.py) mostra o motivo.
from scipy.spatial import cKDTree as _KDTree

_R2_A1, _R2_A2 = 0.7548776662466927, 0.5698402909980532      # sequência R2 (baixa discrepância)
WELD_TOL_MM = 1e-3            # vértices a menos disso são o mesmo vértice
_MAX_SEEDS = 3_000_000        # teto de pontos ao longo das arestas de feição

KIND_ZONE = 0                 # ponto da zona de atenção (densidade cheia)
KIND_FLAT = 1                 # ponto da malha esparsa dos trechos planos
KIND_REFINED = 2              # ponto trazido pelo refino em cascata


# ==================================================================
# Amostragem da superfície (por área)
# ==================================================================

def sample_surface(v0, e1, e2, normals, areas, spacing, max_samples):
    """
    Pontos distribuídos por área (determinístico). Todo triângulo tem >= 1 ponto
    (o centroide). Devolve (pontos (S,3), normais (S,3), triângulo de origem (S,), espaçamento usado).
    """
    spacing = float(spacing)
    for _ in range(4):
        counts = np.maximum(1, np.ceil(areas / (spacing * spacing)).astype(np.int64))
        total = int(counts.sum())
        if total <= max_samples:
            break
        spacing *= math.sqrt(total / float(max_samples)) * 1.02
    else:
        counts = np.ones(len(areas), dtype=np.int64)       # só o centroide de cada triângulo
        total = int(counts.sum())

    tri_id = np.repeat(np.arange(len(areas)), counts)
    start = np.cumsum(counts) - counts
    local = np.arange(total) - np.repeat(start, counts)

    u = np.mod((local + 0.5) * _R2_A1, 1.0)
    v = np.mod((local + 0.5) * _R2_A2, 1.0)
    fold = (u + v) > 1.0
    u = np.where(fold, 1.0 - u, u)
    v = np.where(fold, 1.0 - v, v)
    single = counts[tri_id] == 1
    u = np.where(single, 1.0 / 3.0, u)
    v = np.where(single, 1.0 / 3.0, v)

    pts = v0[tri_id] + u[:, None] * e1[tri_id] + v[:, None] * e2[tri_id]
    return pts, normals[tri_id], tri_id, spacing


# ==================================================================
# Nuvem uniforme (sistema PRECISO): densidade fixa, independente da malha
# ==================================================================

_CLOUD_BITS = 17
_CLOUD_OFFSET = 1 << (_CLOUD_BITS - 1)
_CLOUD_OVERSAMPLE = 0.45          # os candidatos são amostrados nesta fração do espaçamento final e depois afinados
_CLOUD_MAX_CANDIDATES = 5_000_000


_CLOUD_MIN_CANDIDATES = 100_000    # abaixo disso o recuo de memória desiste e deixa o erro subir


def sample_cloud(v0, e1, e2, normals, areas, spacing, max_samples, cancel_check=None, cancelled_exc=RuntimeError):
    """
    Nuvem uniforme com RECUO DE MEMÓRIA (item 5: "unable to allocate ... float").

    Os candidatos são o trecho mais pesado do sistema preciso (milhões de pontos x vários vetores de 64 bits).
    Se o computador não tiver memória livre para o teto de candidatos, o teto cai pela metade e a nuvem sai
    um pouco mais espaçada (o espaçamento usado volta no resultado e vira aviso no relatório), em vez de
    a verificação falhar. Só desiste quando nem o teto mínimo cabe.
    """
    cap = int(min(_CLOUD_MAX_CANDIDATES, max(4 * max_samples, 200_000)))
    while True:
        try:
            return _sample_cloud_once(v0, e1, e2, normals, areas, spacing, max_samples, cap,
                                      cancel_check=cancel_check, cancelled_exc=cancelled_exc)
        except MemoryError:
            if cap <= _CLOUD_MIN_CANDIDATES:
                raise
            cap = max(_CLOUD_MIN_CANDIDATES, cap // 2)


def _sample_cloud_once(v0, e1, e2, normals, areas, spacing, max_samples, cand_cap, cancel_check=None,
                       cancelled_exc=RuntimeError):
    """
    NUVEM DE PONTOS de densidade uniforme (um ponto a cada ~`spacing` mm na superfície), sem depender de quantos
    triângulos a malha tem: nada de "um ponto por triângulo pequeno" nem de trechos planos grandes quase sem pontos.

    1. Candidatos bem mais densos que o necessário (por área, como `sample_surface`, mas com o triângulo mínimo sem peso);
    2. AFINAMENTO em grade 3D de célula `spacing`: sobra o candidato mais próximo do centro de cada célula, POR
       ORIENTAÇÃO da normal (as duas faces de uma parede fina ficam na mesma célula e precisam de um ponto cada).
    Se passar de `max_samples`, o espaçamento cresce sozinho. Devolve (pontos, normais, espaçamento usado).
    """
    spacing = float(spacing)
    cand_spacing = spacing * _CLOUD_OVERSAMPLE
    # a grade de candidatos não pode ser mais fina que o orçamento: sample_surface engrossa sozinho
    pts, nrm, _tri, used = sample_surface(v0, e1, e2, normals, areas, cand_spacing, cand_cap)
    if cancel_check is not None and cancel_check():
        raise cancelled_exc()
    if used > cand_spacing * 1.0001:
        spacing = max(spacing, used / _CLOUD_OVERSAMPLE)
    bucket = (((nrm > 0.5).astype(np.int64) - (nrm < -0.5).astype(np.int64) + 1)
              @ np.array([9, 3, 1], dtype=np.int64))
    for _ in range(6):
        cells = np.floor(pts / spacing).astype(np.int64)
        centers = (cells + 0.5) * spacing
        dist = np.einsum("ij,ij->i", pts - centers, pts - centers)
        q = cells + _CLOUD_OFFSET
        q = np.clip(q, 0, (1 << _CLOUD_BITS) - 1)
        key = (((q[:, 0] << (2 * _CLOUD_BITS)) | (q[:, 1] << _CLOUD_BITS) | q[:, 2]) << 5) | bucket
        order = np.lexsort((dist, key))
        first = np.ones(len(order), dtype=bool)
        first[1:] = key[order][1:] != key[order][:-1]
        keep = order[first]
        if len(keep) <= max_samples:
            break
        spacing *= math.sqrt(len(keep) / float(max_samples)) * 1.02
    keep.sort()
    return pts[keep], nrm[keep], spacing


def build_cloud_plan(v0, e1, e2, normals, areas, spacing, max_samples, cancel_check=None,
                     cancelled_exc=RuntimeError):
    """SamplingPlan do sistema preciso: a nuvem inteira, medida de uma vez (sem zona, sem pool, sem refino)."""
    pts, nrm, used = sample_cloud(v0, e1, e2, normals, areas, spacing, max_samples,
                                  cancel_check=cancel_check, cancelled_exc=cancelled_exc)
    empty3 = np.empty((0, 3))
    n = len(pts)
    return SamplingPlan(pts, nrm, np.full(n, KIND_ZONE, dtype=np.int8), np.full(n, used * used), empty3,
                        empty3.copy(), used, n,
                        {"triangles": len(v0), "feature_edges": 0, "flat_triangles": 0,
                         "zone": n, "flat": 0, "pool": 0, "cloud": True})


# ==================================================================
# Arestas de feição
# ==================================================================

def weld_vertices(v0, e1, e2, tol=WELD_TOL_MM):
    """
    Solda os vértices dos triângulos (T, 3, 3 soltos) e devolve (ids (T, 3), vértices únicos (V, 3)).
    Vértices a menos de `tol` mm viram o mesmo; a chave cabe num inteiro de 64 bits (21 bits por eixo).
    """
    corners = np.stack([v0, v0 + e1, v0 + e2], axis=1).reshape(-1, 3)
    low = corners.min(axis=0)
    tol = float(tol)
    while True:
        q = np.floor((corners - low) / tol + 0.5).astype(np.int64)
        if int(q.max()) < (1 << 21):
            break
        tol *= 2.0                                           # peça enorme: célula maior, mesma ideia
    key = q[:, 0] | (q[:, 1] << 21) | (q[:, 2] << 42)
    _unique, first, inverse = np.unique(key, return_index=True, return_inverse=True)
    return inverse.reshape(-1, 3).astype(np.int64), corners[first]


def feature_edges(ids, verts, normals, cos_flat):
    """
    Arestas onde a superfície NÃO é plana: ângulo entre os dois triângulos acima do limite (cos < cos_flat),
    ou aresta que não tem exatamente dois triângulos (borda aberta, não-manifold).

    Devolve (A (E,3), B (E,3) extremos das arestas, tri_feature (T,) bool: o triângulo toca uma aresta de feição).
    """
    count = len(ids)
    a = np.concatenate([ids[:, 0], ids[:, 1], ids[:, 2]])
    b = np.concatenate([ids[:, 1], ids[:, 2], ids[:, 0]])
    tri = np.tile(np.arange(count), 3)
    lo = np.minimum(a, b)
    hi = np.maximum(a, b)
    width = int(ids.max()) + 1
    key = lo.astype(np.int64) * width + hi
    order = np.argsort(key, kind="stable")
    key_s, tri_s, lo_s, hi_s = key[order], tri[order], lo[order], hi[order]

    starts = np.flatnonzero(np.r_[True, key_s[1:] != key_s[:-1]])
    counts = np.diff(np.r_[starts, len(key_s)])
    group = np.repeat(np.arange(len(starts)), counts)

    feature = counts != 2                                    # aberta ou não-manifold
    pair = np.flatnonzero(counts == 2)
    if len(pair):
        t1 = tri_s[starts[pair]]
        t2 = tri_s[starts[pair] + 1]
        dots = np.einsum("ij,ij->i", normals[t1], normals[t2])
        feature[pair] = dots < cos_flat                      # coplanar (ou quase) = não é feição
    feature &= lo_s[starts] != hi_s[starts]                  # aresta de comprimento zero não conta

    tri_feature = np.zeros(count, dtype=bool)
    tri_feature[tri_s[feature[group]]] = True
    idx = np.flatnonzero(feature)
    return verts[lo_s[starts[idx]]], verts[hi_s[starts[idx]]], tri_feature


def densify_edges(p0, p1, step, max_points=_MAX_SEEDS):
    """Pontos ao longo dos segmentos p0-p1, no máximo `step` mm entre eles (inclui as pontas)."""
    if len(p0) == 0:
        return np.empty((0, 3))
    step = max(float(step), 1e-4)
    delta = p1 - p0
    length = np.linalg.norm(delta, axis=1)
    while True:
        pieces = np.maximum(1, np.ceil(length / step).astype(np.int64))
        total = int((pieces + 1).sum())
        if total <= max_points:
            break
        step *= 1.5
    per_edge = pieces + 1
    edge = np.repeat(np.arange(len(p0)), per_edge)
    local = np.arange(total) - np.repeat(np.cumsum(per_edge) - per_edge, per_edge)
    t = local / pieces[edge]
    return p0[edge] + delta[edge] * t[:, None]


# ==================================================================
# Distância às feições
# ==================================================================

def near_mask(points, seeds, radius):
    """Máscara dos `points` a até `radius` de algum ponto de `seeds` (scipy cKDTree: distância exata, todos os núcleos)."""
    points = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    seeds = np.asarray(seeds, dtype=np.float64).reshape(-1, 3)
    if len(points) == 0 or len(seeds) == 0:
        return np.zeros(len(points), dtype=bool)
    radius = max(float(radius), 1e-6)
    dist, _ = _KDTree(seeds).query(points, k=1, distance_upper_bound=radius, workers=-1)
    return np.isfinite(dist)


# ==================================================================
# Malha esparsa dos trechos planos
# ==================================================================

def flat_lattice(points, tri_id, normals, v0, cell_mm):
    """
    Afina `points` (os que ficaram FORA da zona de atenção) para UM ponto por trecho plano e por célula de
    `cell_mm`. Trecho plano = mesma normal (a ~0,3°) e mesmo plano (a ~0,02 mm). Devolve os índices mantidos.
    """
    if len(points) == 0:
        return np.empty(0, dtype=np.int64)
    n = normals[tri_id]
    qn = np.floor(n * 200.0 + 0.5).astype(np.int64)
    offset = np.einsum("ij,ij->i", n, v0[tri_id])
    qd = np.floor(offset / 0.02 + 0.5).astype(np.int64)
    plane = np.stack([qn[:, 0], qn[:, 1], qn[:, 2], qd], axis=1)
    _u, plane_id = np.unique(plane, axis=0, return_inverse=True)
    plane_id = plane_id.reshape(-1).astype(np.int64)

    low = points.min(axis=0)
    cell = np.floor((points - low) / float(cell_mm)).astype(np.int64)
    dims = cell.max(axis=0) + 1
    linear = (cell[:, 0] * dims[1] + cell[:, 1]) * dims[2] + cell[:, 2]
    key = plane_id * int(dims[0] * dims[1] * dims[2]) + linear
    _k, first = np.unique(key, return_index=True)
    return np.sort(first)


# ==================================================================
# Plano de amostragem
# ==================================================================

@dataclass
class SamplingPlan:
    """O que medir primeiro (zona + malha esparsa) e o que fica de reserva para o refino em cascata."""
    pts: np.ndarray                    # (N, 3) pontos a medir de cara
    normals: np.ndarray                # (N, 3)
    kind: np.ndarray                   # (N,) KIND_ZONE | KIND_FLAT
    weight: np.ndarray                 # (N,) área (mm²) que cada ponto representa
    pool_pts: np.ndarray               # (P, 3) pontos da densidade cheia que NÃO foram medidos ainda
    pool_normals: np.ndarray           # (P, 3)
    spacing: float                     # espaçamento (mm) da densidade cheia efetivamente usado
    full_samples: int                  # quantos pontos a varredura completa mediria
    stats: dict = field(default_factory=dict)


def build_plan(v0, e1, e2, normals, areas, spacing, flat_spacing, influence, flat_angle_deg, max_samples,
               guided=True, zone_coarse=2.0, cancel_check=None, cancelled_exc=RuntimeError):
    """
    Monta o plano de amostragem (ver o texto do módulo). `guided=False` devolve a varredura completa
    (todos os pontos na densidade cheia, sem pool): serve de referência e para depuração.
    """
    def check():
        if cancel_check is not None and cancel_check():
            raise cancelled_exc()

    cand_pts, cand_nrm, cand_tri, spacing = sample_surface(v0, e1, e2, normals, areas, spacing, max_samples)
    full = len(cand_pts)
    check()
    empty3 = np.empty((0, 3))
    if not guided:
        return SamplingPlan(cand_pts, cand_nrm, np.full(full, KIND_ZONE, dtype=np.int8),
                            np.full(full, spacing * spacing), empty3, empty3.copy(), spacing, full,
                            {"triangles": len(v0), "feature_edges": 0, "flat_triangles": 0,
                             "zone": full, "flat": 0, "pool": 0})

    ids, verts = weld_vertices(v0, e1, e2)
    a, b, tri_feature = feature_edges(ids, verts, normals, math.cos(math.radians(flat_angle_deg)))
    check()
    seeds = densify_edges(a, b, max(influence * 0.35, 0.02))
    in_zone = near_mask(cand_pts, seeds, influence)
    check()

    zone_all = np.flatnonzero(in_zone)
    # Mesmo dentro da zona de atenção a primeira passada é GROSSA (um ponto por célula de `zone_coarse` x
    # espaçamento): a densidade cheia só é medida perto dos pontos finos achados (refino em cascata).
    if zone_coarse > 1.0 and len(zone_all):
        keep_zone = flat_lattice(cand_pts[zone_all], cand_tri[zone_all], normals, v0, spacing * zone_coarse)
        zone_mask = np.zeros(len(zone_all), dtype=bool)
        zone_mask[keep_zone] = True
        zone = zone_all[zone_mask]
        zone_rest = zone_all[~zone_mask]
    else:
        zone, zone_rest = zone_all, np.empty(0, dtype=np.int64)
    rest = np.flatnonzero(~in_zone)
    keep = flat_lattice(cand_pts[rest], cand_tri[rest], normals, v0, flat_spacing)
    lattice = rest[keep]
    pool_mask = np.ones(len(rest), dtype=bool)
    pool_mask[keep] = False
    pool = np.concatenate([zone_rest, rest[pool_mask]])

    pts = np.concatenate([cand_pts[zone], cand_pts[lattice]])
    nrm = np.concatenate([cand_nrm[zone], cand_nrm[lattice]])
    kind = np.concatenate([np.full(len(zone), KIND_ZONE, dtype=np.int8),
                           np.full(len(lattice), KIND_FLAT, dtype=np.int8)])
    weight = np.concatenate([np.full(len(zone), spacing * spacing),
                             np.full(len(lattice), float(flat_spacing) ** 2)])
    stats = {"triangles": len(v0), "feature_edges": int(len(a)), "flat_triangles": int((~tri_feature).sum()),
             "zone": int(len(zone)), "zone_dense": int(len(zone_all)), "flat": int(len(lattice)),
             "pool": int(len(pool))}
    return SamplingPlan(pts, nrm, kind, weight, cand_pts[pool], cand_nrm[pool], spacing, full, stats)
