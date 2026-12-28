"""
Análise de espessura RÁPIDA com modelo oculto (sem Qt, só numpy).

A espessura mínima só depende das paredes, não de quão lisas são as quinas arredondadas. Mas o motor 3D
gasta a maior parte do tempo (e a malha cresce muito) com muitos segmentos nos arcos das bordas. Então:

  1. o modelo REAL (com `edge_segments` até 32) continua sendo o que aparece e o que é exportado;
  2. para MEDIR, é refeita a capa em memória com as arestas FIXAS em `PROXY_EDGE_SEGMENTS` (6) --
     o "modelo oculto": nunca é mostrado, salvo ou exportado, e some quando a análise termina;
  3. a medição roda nesse modelo pequeno (bem menos triângulos = bem menos pontos e raios);
  4. os pontos finos achados são levados para a superfície do modelo REAL (ponto mais próximo com a mesma
     orientação) e é nesse modelo que a pré-visualização pinta o resultado.

Um arco com 6 segmentos fica um pouco POR DENTRO do arco liso (corda), então a medição no modelo oculto é
igual ou levemente mais conservadora nas quinas: nunca esconde uma parede fina que o modelo real tem.
Se o modelo real já tem 6 segmentos ou menos, ou se o modelo oculto não puder ser gerado, mede-se
direto a malha real (nada muda).

    proxy_applies(data)                          -> o modelo real tem mais de 6 segmentos?
    proxy_data(data)                             -> cópia do dict CAD com as arestas em 6 segmentos
    build_proxy_triangles(data, builder=None)    -> (T, 3, 3) do modelo oculto
    snap_to_surface(points, normals, triangles)  -> pontos/normais levados à superfície real
    analyze_with_proxy(positions, center, data, config, ...) -> ThicknessReport (pontos na malha real)
"""

import copy
import dataclasses
import hashlib
import json
import logging
import threading
import time
from collections import OrderedDict

import numpy as np

from engine.thickness_analysis import AnalysisCancelled, analyze_thickness

logger = logging.getLogger("UniversalCaseDesigner")

PROXY_EDGE_SEGMENTS = 6
SNAP_MAX_DISTANCE_MM = 0.4      # um arco de 6 segmentos fica a menos de ~0,01 x raio da curva real; além disso o ponto não é levado
SNAP_MIN_NORMAL_DOT = 0.7       # só vale uma face real voltada para o mesmo lado (não a parede oposta)
_MAX_PAIRS = 1_500_000          # pares (ponto, triângulo) avaliados por vez
_MAX_CELLS_PER_TRI = 64         # triângulo maior que isso (faces planas grandes) vai para a lista "grandes"
_GRID_CELL_MM = 2.0             # teto da célula da grade (mas nunca menor que 2 x a distância máxima)
_BIG_BLOCK = 48                 # triângulos grandes conferidos juntos (matriz bloco x pontos)
MIN_SNAP_POINTS = 3_000         # piso do orçamento de pontos (o desbaste 1-a-cada-N pode ficar um pouco abaixo)
SNAP_PAIR_BUDGET = 1_200_000    # pares (ponto, triângulo) por projeção: malha densa usa menos pontos, com discos maiores
_CULL_MIN_MM = 2.0              # classes de tamanho de triângulo (2, 4, 8... mm) no descarte dos que estão longe dos pontos
MAX_SNAP_POINTS = 20_000        # pontos finos levados à malha real (a pintura cobre a mesma área com discos maiores)


# ==================================================================
# Modelo oculto
# ==================================================================

def real_edge_segments(data):
    try:
        return max(1, int((data or {}).get("case_parameters", {}).get("edge_segments", PROXY_EDGE_SEGMENTS)))
    except (TypeError, ValueError, AttributeError):
        return PROXY_EDGE_SEGMENTS


def proxy_applies(data, proxy_segments=PROXY_EDGE_SEGMENTS):
    """Só vale a pena quando o modelo real tem MAIS segmentos que o modelo oculto."""
    return bool(data) and real_edge_segments(data) > int(proxy_segments)


def proxy_data(data, proxy_segments=PROXY_EDGE_SEGMENTS):
    """Cópia do dict `ucd_cad_export_v2` com as arestas fixas em `proxy_segments`. O original não é tocado."""
    out = copy.deepcopy(data)
    params = out.setdefault("case_parameters", {})
    params["edge_segments"] = max(1, int(proxy_segments))
    return out


_PROXY_CACHE = OrderedDict()           # resumo do modelo -> triângulos do modelo oculto (cache em RAM)
_PROXY_CACHE_BYTES = 192 * 2 ** 20
_proxy_lock = threading.Lock()


def clear_proxy_cache():
    with _proxy_lock:
        _PROXY_CACHE.clear()


def _proxy_key(small):
    try:
        text = json.dumps(small, sort_keys=True, default=str, separators=(",", ":"))
    except (TypeError, ValueError):
        return None
    return hashlib.blake2b(text.encode("utf-8"), digest_size=16).digest()


def build_proxy_triangles(data, proxy_segments=PROXY_EDGE_SEGMENTS, builder=None):
    """
    Triângulos (T, 3, 3) float64 do modelo oculto, em coordenadas do modelo (sem centralizar).
    `builder(dict) -> (vertices, triangles)` é injetável (testes); o padrão é o motor Python.

    Com o motor padrão o resultado fica em CACHE na RAM: se o modelo não mudou desde a última verificação
    (mesmos dados CAD), o modelo oculto não é refeito (refazer é uma conta de Boolean inteira).
    """
    small = proxy_data(data, proxy_segments)
    key = None
    if builder is None or getattr(builder, "cacheable", False):
        key = _proxy_key(small)
        if key is not None:
            key += getattr(builder, "cache_tag", b"")       # construtores diferentes não dividem o cache
    if key is not None:
        with _proxy_lock:
            hit = _PROXY_CACHE.get(key)
            if hit is not None:
                _PROXY_CACHE.move_to_end(key)
                return hit
    if builder is None:
        builder = _engine_builder
    verts, tris = builder(small)
    verts = np.asarray(verts, dtype=np.float64)
    tris = np.asarray(tris, dtype=np.int64)
    if len(tris) == 0:
        raise ValueError("O modelo oculto saiu vazio.")
    result = verts[tris]
    if key is not None and result.nbytes <= _PROXY_CACHE_BYTES:
        with _proxy_lock:
            _PROXY_CACHE[key] = result
            while sum(v.nbytes for v in _PROXY_CACHE.values()) > _PROXY_CACHE_BYTES and len(_PROXY_CACHE) > 1:
                _PROXY_CACHE.popitem(last=False)
    return result


def _engine_builder(small_data):
    from engine import build_case
    result = build_case(small_data)
    return result.vertices, result.triangles


# ==================================================================
# Projeção dos pontos na superfície real
# ==================================================================

def _closest_on_triangles(p, a, b, c):
    """Ponto mais próximo de cada `p[i]` no triângulo (a[i], b[i], c[i]) -- Ericson, vetorizado. -> (N, 3)."""
    ab, ac, ap = b - a, c - a, p - a
    d1 = np.einsum("ij,ij->i", ab, ap)
    d2 = np.einsum("ij,ij->i", ac, ap)
    bp = p - b
    d3 = np.einsum("ij,ij->i", ab, bp)
    d4 = np.einsum("ij,ij->i", ac, bp)
    cp = p - c
    d5 = np.einsum("ij,ij->i", ab, cp)
    d6 = np.einsum("ij,ij->i", ac, cp)
    vc = d1 * d4 - d3 * d2
    vb = d5 * d2 - d1 * d6
    va = d3 * d6 - d5 * d4

    out = np.empty_like(p)
    done = np.zeros(len(p), dtype=bool)

    def put(mask, value):
        m = mask & ~done
        if m.any():
            out[m] = value[m]
            done[m] = True

    put((d1 <= 0) & (d2 <= 0), a)                                              # vértice A
    put((d3 >= 0) & (d4 <= d3), b)                                             # vértice B
    put((d6 >= 0) & (d5 <= d6), c)                                             # vértice C
    with np.errstate(divide="ignore", invalid="ignore"):
        v_ab = d1 / (d1 - d3)
        put((vc <= 0) & (d1 >= 0) & (d3 <= 0), a + v_ab[:, None] * ab)         # aresta AB
        w_ac = d2 / (d2 - d6)
        put((vb <= 0) & (d2 >= 0) & (d6 <= 0), a + w_ac[:, None] * ac)         # aresta AC
        w_bc = (d4 - d3) / ((d4 - d3) + (d5 - d6))
        put((va <= 0) & ((d4 - d3) >= 0) & ((d5 - d6) >= 0), b + w_bc[:, None] * (c - b))   # aresta BC
        denom = 1.0 / (va + vb + vc)
        v = vb * denom
        w = vc * denom
        inside = a + ab * v[:, None] + ac * w[:, None]                         # dentro da face
    out[~done] = inside[~done]
    return out


class _TriGrid:
    """Grade uniforme de triângulos da malha real (células de `cell` mm) para achar vizinhos de um ponto."""

    def __init__(self, tris, cell):
        self.cell = float(cell)
        self.a = tris[:, 0]
        self.b = tris[:, 1]
        self.c = tris[:, 2]
        nrm = np.cross(self.b - self.a, self.c - self.a)
        ln = np.linalg.norm(nrm, axis=1)
        ok = ln > 1e-14
        self.valid = ok
        ln[~ok] = 1.0
        self.n = nrm / ln[:, None]
        self.d = np.einsum("ij,ij->i", self.n, self.a)          # plano do triângulo: n . x = d
        lo = tris.min(axis=1)
        hi = tris.max(axis=1)
        self.origin = lo.min(axis=0) - 1e-6
        ilo = np.floor((lo - self.origin) / self.cell).astype(np.int64)
        ihi = np.floor((hi - self.origin) / self.cell).astype(np.int64)
        span = ihi - ilo + 1
        self.dims = (ihi.max(axis=0) + 2).astype(np.int64)         # +1 de folga para a vizinhança
        count = span[:, 0] * span[:, 1] * span[:, 2]
        small = ok & (count <= _MAX_CELLS_PER_TRI)
        self.big = np.flatnonzero(ok & ~small)
        idx = np.flatnonzero(small)
        keys, owners = [], []
        # Cada triângulo entra em todas as células que a caixa dele toca. A expansão é feita de uma vez (repeat),
        # em lotes: antes era um laço dx x dy x dz do tamanho do MAIOR triângulo sobre todos os outros, e isso
        # fazia a montagem custar muito mais com malha densa (tiras longas e finas dos arcos).
        if len(idx):
            cnt = count[idx]
            ends = np.cumsum(cnt)
            lot_start = 0
            while lot_start < len(idx):
                base = ends[lot_start - 1] if lot_start else 0
                lot_end = int(np.searchsorted(ends, base + 1_000_000, side="right"))
                lot_end = min(len(idx), max(lot_end, lot_start + 1))
                sel = idx[lot_start:lot_end]
                c = cnt[lot_start:lot_end]
                tot = int(c.sum())
                own = np.repeat(sel, c)
                off = np.arange(tot) - np.repeat(np.cumsum(c) - c, c)
                sy, sz = span[own, 1], span[own, 2]
                dz = off % sz
                dy = (off // sz) % sy
                dx = off // (sz * sy)
                keys.append(self._key(ilo[own, 0] + dx, ilo[own, 1] + dy, ilo[own, 2] + dz))
                owners.append(own)
                lot_start = lot_end
        if keys:
            keys = np.concatenate(keys)
            owners = np.concatenate(owners)
            order = np.argsort(keys, kind="stable")
            self.keys = keys[order]
            self.owners = owners[order]
        else:
            self.keys = np.empty(0, dtype=np.int64)
            self.owners = np.empty(0, dtype=np.int64)

    def _key(self, cx, cy, cz):
        # +1: células vizinhas das bordas (índice -1) continuam com chave válida (>= 0).
        return ((cx + 1) * (self.dims[1] + 2) + (cy + 1)) * (self.dims[2] + 2) + (cz + 1)

    def candidate_pairs(self, pts, radius):
        """
        (índice do ponto, índice do triângulo) dos triângulos nas células que a caixa [p - r, p + r] toca.
        Com célula >= 2r a caixa toca no máximo 2 células por eixo (até 8 no total, quase sempre 1 a 4).
        """
        lo = np.floor((pts - radius - self.origin) / self.cell).astype(np.int64)
        hi = np.floor((pts + radius - self.origin) / self.cell).astype(np.int64)
        pid, tid = [], []
        for dx in (0, 1):
            for dy in (0, 1):
                for dz in (0, 1):
                    ok = (lo[:, 0] + dx <= hi[:, 0]) & (lo[:, 1] + dy <= hi[:, 1]) & (lo[:, 2] + dz <= hi[:, 2])
                    idx = np.flatnonzero(ok)
                    if len(idx) == 0:
                        continue
                    k = self._key(lo[idx, 0] + dx, lo[idx, 1] + dy, lo[idx, 2] + dz)
                    first = np.searchsorted(self.keys, k, side="left")
                    last = np.searchsorted(self.keys, k, side="right")
                    cnt = last - first
                    total = int(cnt.sum())
                    if total == 0:
                        continue
                    pid.append(np.repeat(idx, cnt))
                    start = np.repeat(first - (np.cumsum(cnt) - cnt), cnt)
                    tid.append(self.owners[start + np.arange(total)])
        if not pid:
            return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.int64)
        return np.concatenate(pid), np.concatenate(tid)


class _PointGrid:
    """Grade de PONTOS (células grandes): dá os pontos perto de uma caixa, sem varrer todos."""

    def __init__(self, pts, cell=6.0):
        self.cell = float(cell)
        self.origin = pts.min(axis=0) - 1e-6
        c = np.floor((pts - self.origin) / self.cell).astype(np.int64)
        self.dims = c.max(axis=0) + 1
        keys = self._key(c[:, 0], c[:, 1], c[:, 2])
        self.order = np.argsort(keys, kind="stable")
        self.keys = keys[self.order]

    def _key(self, cx, cy, cz):
        return (cx * self.dims[1] + cy) * self.dims[2] + cz

    def near(self, lo, hi):
        a = np.floor((lo - self.origin) / self.cell).astype(np.int64)
        b = np.floor((hi - self.origin) / self.cell).astype(np.int64)
        a = np.maximum(a, 0)
        b = np.minimum(b, self.dims - 1)
        if np.any(b < a):
            return np.empty(0, dtype=np.int64)
        gx, gy, gz = np.meshgrid(np.arange(a[0], b[0] + 1), np.arange(a[1], b[1] + 1),
                                 np.arange(a[2], b[2] + 1), indexing="ij")
        k = self._key(gx.ravel(), gy.ravel(), gz.ravel())
        first = np.searchsorted(self.keys, k, side="left")
        last = np.searchsorted(self.keys, k, side="right")
        cnt = last - first
        total = int(cnt.sum())
        if total == 0:
            return np.empty(0, dtype=np.int64)
        start = np.repeat(first - (np.cumsum(cnt) - cnt), cnt)
        return self.order[start + np.arange(total)]


def _longest_edge(t):
    return np.maximum(np.maximum(np.linalg.norm(t[:, 1] - t[:, 0], axis=1),
                                 np.linalg.norm(t[:, 2] - t[:, 1], axis=1)),
                      np.linalg.norm(t[:, 0] - t[:, 2], axis=1))


def _near_points_mask(centers, points, reach):
    """True para cada centro que tem algum ponto a menos de `reach` (grade de células de `reach`; só erra para mais)."""
    reach = float(reach)
    origin = points.min(axis=0) - reach
    pc = np.floor((points - origin) / reach).astype(np.int64)
    dims = pc.max(axis=0) + 3
    cc = np.floor((centers - origin) / reach).astype(np.int64)
    inside = np.all((cc >= 0) & (cc < dims), axis=1)
    keys = np.unique((pc[:, 0] * dims[1] + pc[:, 1]) * dims[2] + pc[:, 2])
    occupied = np.unique(np.concatenate([keys + (dx * dims[1] + dy) * dims[2] + dz
                                         for dx in (-1, 0, 1) for dy in (-1, 0, 1) for dz in (-1, 0, 1)]))
    out = np.zeros(len(centers), dtype=bool)
    k = (cc[inside, 0] * dims[1] + cc[inside, 1]) * dims[2] + cc[inside, 2]
    pos = np.minimum(np.searchsorted(occupied, k), len(occupied) - 1)
    out[inside] = occupied[pos] == k
    return out


def _cull_triangles(tris, points, radius):
    """
    Fica só com os triângulos que podem ter um ponto a até `radius` mm: o resto não muda o resultado, mas
    custaria montar a grade (tempo proporcional ao total de triângulos da capa, mesmo com pouca área fina).
    Um triângulo de maior aresta L só pode estar perto de um ponto se o ponto estiver a menos de L + radius do
    centro dele, então o teste é feito por classes de tamanho (L <= 2, 4, 8... mm).
    """
    if len(tris) == 0 or len(points) == 0:
        return tris[:0]
    longest = _longest_edge(tris)
    centers = tris.mean(axis=1)
    keep = np.zeros(len(tris), dtype=bool)
    lower, upper = -1.0, _CULL_MIN_MM
    top = float(longest.max())
    while lower < top:
        idx = np.flatnonzero((longest > lower) & (longest <= upper))
        if len(idx):
            keep[idx] = _near_points_mask(centers[idx], points, upper + radius)
        lower, upper = upper, upper * 2.0
    return tris[keep]


class _SnapSurface:
    """Malha real já descartada (só o que está perto dos pontos) e indexada; serve a medir o custo e a projetar."""

    def __init__(self, triangles, points, max_distance=SNAP_MAX_DISTANCE_MM):
        tris = np.asarray(triangles, dtype=np.float64).reshape(-1, 3, 3)
        pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
        self.max_distance = float(max_distance)
        self.grid = None
        if len(tris) and len(pts):
            tris = _cull_triangles(tris, pts, self.max_distance)
            if len(tris):
                typical = float(np.median((tris.max(axis=1) - tris.min(axis=1)).max(axis=1)))
                cell = max(2.0 * self.max_distance, min(_GRID_CELL_MM, 1.5 * typical))     # >= 2 x raio de busca
                self.grid = _TriGrid(tris, cell)
                big = self.grid.big
                self.big_lo = np.minimum(np.minimum(self.grid.a[big], self.grid.b[big]),
                                         self.grid.c[big]) - self.max_distance
                self.big_hi = np.maximum(np.maximum(self.grid.a[big], self.grid.b[big]),
                                         self.grid.c[big]) + self.max_distance

    def pairs_per_point(self, points, sample=400):
        """Triângulos candidatos que cada ponto avalia, em média (numa amostra): é o custo da projeção."""
        pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
        if self.grid is None or len(pts) == 0:
            return 0.0
        pick = pts[::max(1, len(pts) // sample)]
        pid, _ = self.grid.candidate_pairs(pick, self.max_distance)
        total = len(pid)
        for s0 in range(0, len(self.grid.big), 256):                  # triângulos grandes: caixa que contém o ponto
            lo, hi = self.big_lo[s0:s0 + 256], self.big_hi[s0:s0 + 256]
            total += int(np.all((pick[None, :, :] >= lo[:, None, :]) & (pick[None, :, :] <= hi[:, None, :]),
                                axis=2).sum())
        return total / float(len(pick))


def snap_to_surface(points, normals, triangles, max_distance=SNAP_MAX_DISTANCE_MM,
                    min_normal_dot=SNAP_MIN_NORMAL_DOT, cancel_check=None, surface=None):
    """
    Leva cada ponto (e sua normal) para o ponto mais próximo da malha real `triangles` (T, 3, 3), olhando só
    faces voltadas para o mesmo lado (normal da face · normal do ponto >= `min_normal_dot`) e a até
    `max_distance` mm. A parede oposta (normal contrária) nunca é escolhida, mesmo estando perto.

    Devolve (pontos (N, 3), normais (N, 3), levado (N,) bool). Quem não achou face fica como estava.
    `surface`: um `_SnapSurface` já montado (para estes triângulos e um conjunto de pontos que contenha estes).
    """
    pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    nor = np.asarray(normals, dtype=np.float64).reshape(-1, 3)
    n = min(len(pts), len(nor))
    pts, nor = pts[:n].copy(), nor[:n].copy()
    snapped = np.zeros(n, dtype=bool)
    tris = np.asarray(triangles, dtype=np.float64).reshape(-1, 3, 3)
    if n == 0 or len(tris) == 0:
        return pts, nor, snapped
    ln = np.linalg.norm(nor, axis=1)
    ln[ln < 1e-12] = 1.0
    unit = nor / ln[:, None]

    if surface is None or surface.max_distance != float(max_distance):
        surface = _SnapSurface(tris, pts, max_distance)
    grid = surface.grid
    if grid is None:                                    # nenhum triângulo perto de nenhum ponto
        return pts, nor, snapped
    best_d = np.full(n, float(max_distance))
    best_p = pts.copy()
    best_n = nor.copy()

    def consider(pid, tid):
        if len(pid) == 0:
            return
        nt = grid.n[tid]
        facing = np.einsum("ij,ij->i", nt, unit[pid]) >= min_normal_dot
        pid, tid, nt = pid[facing], tid[facing], nt[facing]
        if len(pid) == 0:
            return
        # Barato antes do ponto mais próximo: o plano do triângulo precisa estar a menos de `best_d` do ponto.
        plane = np.abs(np.einsum("ij,ij->i", nt, pts[pid]) - grid.d[tid])
        near = plane <= best_d[pid]
        pid, tid = pid[near], tid[near]
        if len(pid) == 0:
            return
        cp = _closest_on_triangles(pts[pid], grid.a[tid], grid.b[tid], grid.c[tid])
        d = np.linalg.norm(cp - pts[pid], axis=1)
        keep = d <= best_d[pid]
        pid, tid, cp, d = pid[keep], tid[keep], cp[keep], d[keep]
        if len(pid) == 0:
            return
        order = np.lexsort((d, pid))                     # por ponto, o mais perto primeiro
        pid, tid, cp, d = pid[order], tid[order], cp[order], d[order]
        first = np.concatenate([[True], pid[1:] != pid[:-1]])
        pid, tid, cp, d = pid[first], tid[first], cp[first], d[first]
        better = d < best_d[pid]
        pid, tid, cp, d = pid[better], tid[better], cp[better], d[better]
        best_d[pid] = d
        best_p[pid] = cp
        best_n[pid] = grid.n[tid]
        snapped[pid] = True

    chunk = max(1, _MAX_PAIRS // 32)
    for s in range(0, n, chunk):
        if cancel_check is not None and cancel_check():
            raise AnalysisCancelled()
        e = min(n, s + chunk)
        pid, tid = grid.candidate_pairs(pts[s:e], max_distance)
        pid = pid + s
        for q in range(0, len(pid), _MAX_PAIRS):
            consider(pid[q:q + _MAX_PAIRS], tid[q:q + _MAX_PAIRS])

    # Triângulos grandes (faces planas inteiras, tiras longas dos arcos) não cabem na grade de triângulos.
    # Vão em BLOCOS: uma comparação vetorizada "ponto dentro da caixa do triângulo" para o bloco inteiro
    # (antes era um laço Python, com ~10 chamadas numpy por triângulo, e o número deles cresce com os segmentos).
    if len(grid.big):
        order_x = np.argsort(pts[:, 0], kind="stable")
        xs = pts[order_x, 0]
        big = grid.big
        lo_all, hi_all = surface.big_lo, surface.big_hi
        by_x = np.argsort(lo_all[:, 0], kind="stable")      # caixas vizinhas no mesmo bloco: faixa de x curta
        s0 = 0
        while s0 < len(big):
            if cancel_check is not None and cancel_check():
                raise AnalysisCancelled()
            sel = by_x[s0:s0 + _BIG_BLOCK]
            s0 += _BIG_BLOCK
            lo, hi = lo_all[sel], hi_all[sel]
            lo_i = int(np.searchsorted(xs, lo[:, 0].min(), side="left"))
            hi_i = int(np.searchsorted(xs, hi[:, 0].max(), side="right"))
            if hi_i <= lo_i:
                continue
            cand = order_x[lo_i:hi_i]
            cp = pts[cand]
            inside = np.all((cp[None, :, :] >= lo[:, None, :]) & (cp[None, :, :] <= hi[:, None, :]), axis=2)
            ti, pi = np.nonzero(inside)
            if len(ti) == 0:
                continue
            pid = cand[pi]
            tid = big[sel[ti]]
            for q in range(0, len(pid), _MAX_PAIRS):
                consider(pid[q:q + _MAX_PAIRS], tid[q:q + _MAX_PAIRS])

    return best_p, best_n, snapped


# ==================================================================
# Análise completa
# ==================================================================

def analyze_with_proxy(positions, center, data, config=None, cancel_check=None, progress=None,
                       builder=None, proxy_segments=PROXY_EDGE_SEGMENTS):
    """
    Mede a espessura no modelo oculto (arestas em `proxy_segments`) e devolve um ThicknessReport cujos
    pontos já estão na malha REAL (`positions` (T*3, 3) da pré-visualização + `center`).

    Se não houver ganho (o modelo real já tem <= segmentos) ou o modelo oculto não puder ser gerado,
    mede direto a malha real e diz isso em `report.notes`.
    """
    real = np.asarray(positions, dtype=np.float64).reshape(-1, 3, 3) + np.asarray(center, dtype=np.float64)

    def whole(f):                       # dá a fatia [lo, hi] do progresso total a cada etapa
        lo, hi = f
        return None if progress is None else (lambda x: progress(lo + (hi - lo) * x))

    if not proxy_applies(data, proxy_segments):
        return analyze_thickness(real, config, cancel_check=cancel_check, progress=progress)

    t_start = time.perf_counter()
    try:
        small = build_proxy_triangles(data, proxy_segments, builder)
    except AnalysisCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - sem modelo oculto, mede o real (resultado igual, só mais lento)
        logger.warning("Modelo oculto de %d segmentos indisponível; a espessura será medida na malha real: %s",
                       proxy_segments, exc)
        report = analyze_thickness(real, config, cancel_check=cancel_check, progress=progress)
        report.notes.append("Modelo oculto indisponível (%s): a medição usou a malha real."
                            % (str(exc).strip().splitlines() or [type(exc).__name__])[0])
        return report
    t_built = time.perf_counter()
    if cancel_check is not None and cancel_check():
        raise AnalysisCancelled()
    if progress is not None:
        progress(0.1)

    report = analyze_thickness(small, config, cancel_check=cancel_check, progress=whole((0.1, 0.9)))
    t_measured = time.perf_counter()
    real_segments = real_edge_segments(data)
    report.notes.append(
        "Análise rápida: medida no modelo oculto com %d segmentos nas arestas (o modelo real tem %d; "
        "%d x menos triângulos: %d contra %d)."
        % (proxy_segments, real_segments, max(1, round(len(real) / max(len(small), 1))), len(small), len(real)))

    if not report.ok and report.violations is not None and len(report.violations) \
            and report.violation_normals is not None:
        _thin_violations(report)
        # Só entram na grade os triângulos perto dos pontos finos, e o número de pontos projetados segue o custo
        # real (triângulos candidatos por ponto): malha densa projeta menos pontos, com discos maiores, e o
        # tempo fica perto do de uma malha de poucos segmentos.
        surface = _SnapSurface(real, report.violations[:, :3])
        density = surface.pairs_per_point(report.violations[:, :3])
        if density > 0:
            _thin_violations(report, limit=int(max(MIN_SNAP_POINTS, min(MAX_SNAP_POINTS, SNAP_PAIR_BUDGET / density))))
        if cancel_check is not None and cancel_check():
            raise AnalysisCancelled()
        pts, nor, moved = snap_to_surface(report.violations[:, :3], report.violation_normals, real,
                                          cancel_check=cancel_check, surface=surface)
        original = report.violations[:, :3].copy()
        report.violations = np.column_stack([pts, report.violations[:, 3]])
        report.violation_normals = nor
        _move_regions(report, original, pts)
        report.notes.append("Resultado pintado no modelo real: %d de %d pontos levados à sua superfície."
                            % (int(moved.sum()), len(moved)))
    report.triangles = len(real)
    t_end = time.perf_counter()
    report.notes.append("Tempo: modelo oculto %.1f s, medição %.1f s, projeção no modelo real %.1f s."
                        % (t_built - t_start, t_measured - t_built, t_end - t_measured))
    if progress is not None:
        progress(1.0)
    return report


def _thin_violations(report, limit=MAX_SNAP_POINTS):
    """
    A pintura só desenha `limit` pontos; projetar centenas de milhares na malha real seria trabalho jogado fora.
    Fica 1 a cada `step` (e o pior ponto de cada região); o espaçamento da amostra cresce por sqrt(step), então
    o disco pintado continua cobrindo a mesma área. `violating_samples` continua com a contagem completa.
    """
    count = len(report.violations)
    if count <= limit:
        return
    step = int(np.ceil(count / float(limit)))
    keep = np.zeros(count, dtype=bool)
    keep[::step] = True
    for region in report.regions:
        hit = np.flatnonzero(np.all(report.violations[:, :3] == np.asarray(region.worst_point), axis=1))
        if len(hit):
            keep[hit[0]] = True
    report.violations = report.violations[keep]
    report.violation_normals = report.violation_normals[keep]
    report.sample_spacing_mm = float(report.sample_spacing_mm or 0.6) * float(np.sqrt(step))
    report.notes.append("Pintura: 1 a cada %d pontos finos (de %d) para ficar leve." % (step, count))


def _move_regions(report, original, snapped):
    """Os pontos de cada região (pior ponto etc.) passam a apontar para a superfície real."""
    if not report.regions or len(original) == 0:
        return
    updated = []
    for region in report.regions:
        worst = np.asarray(region.worst_point, dtype=np.float64)
        hit = np.flatnonzero(np.all(original == worst, axis=1))
        if len(hit):
            region = dataclasses.replace(region, worst_point=tuple(float(x) for x in snapped[hit[0]]))
        updated.append(region)
    report.regions = updated
