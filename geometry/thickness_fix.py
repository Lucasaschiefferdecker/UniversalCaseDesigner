"""
"Corrigir": engrossa, na malha da PRÉ-VISUALIZAÇÃO, os pontos que a verificação marcou em vermelho (sem Qt).

Fluxo (tudo em RAM, nada vai para o disco e o projeto nunca é tocado):

  1. MAPEAMENTO -- a verificação de espessura roda no modelo oculto (6 segmentos). Os pontos vermelhos dela
     (`report.violations` + normais) viram um `RedMap` guardado na RAM:   red_map_from_report(report)

  2. REANÁLISE (o "mapa interno") -- o modelo oculto e a malha mostrada não são iguais (segmentos, arcos). Então,
     com base no que o mapeamento apontou, só ESSES pontos são levados à superfície da malha atual e medidos de
     novo nela, nada mais é varrido. Quem já está OK na malha atual sai do mapa; o que sobra é o mapa interno:
                                                                          refine_map(red, triangles, config)
     Ela pode rodar antes do clique (Configurações Globais > pré-análise, com espera de 30 s) ou só no clique.

  3. CORREÇÃO -- a malha atual é refinada perto dos pontos do mapa interno (subdivisão que não abre fendas) e os
     vértices dessas áreas sobem ao longo da própria normal (para fora do material), com queda suave nas bordas
     da região. Depois de cada passada os pontos são medidos de novo na malha corrigida; repete até sumir o
     vermelho, não haver mais progresso ou acabar o limite de passadas:             fix_mesh(triangles, red, config)

Regras de segurança:
  * parede de BOLSO (a que encosta no aparelho) não anda: se o ponto fino está nela, quem sobe é a parede
    OPOSTA (o encontro entre as duas é o que define a espessura), ver `pocket_protector`;
  * nenhum vértice anda mais que `max_push_mm` no total (padrão 1 mm) e só em faces voltadas para o mesmo lado
    do ponto (nunca a parede oposta);
  * o modelo oculto nunca é alterado nem mostrado.

    RedMap, FixResult, FixConfig
    red_map_from_report(report) / refine_map(...) / fix_mesh(...) / pocket_protector(data)
    PrepareMonitor      -- quando rodar a pré-análise (espera injetável, sem relógio próprio nem Qt)
"""

import dataclasses
import time

import numpy as np

from engine.thickness_analysis import AnalysisCancelled, measure_points
from geometry import thickness_proxy as tpx

PREPARE_COOLDOWN_S = 30.0          # espera padrão antes da pré-análise (Configurações Globais)
GAIN = 0.6                         # fração do que falta que cada passada tenta fechar (as duas paredes andam)
MAX_PASSES = 4
MAX_PUSH_MM = 1.0                  # deslocamento total máximo de um vértice
NORMAL_DOT = 0.7                   # só anda vértice voltado para o mesmo lado do ponto fino
POCKET_PROBE_MM = 0.15
MAX_NEW_TRIANGLES = 600_000        # teto de triângulos que a subdivisão pode acrescentar
MAX_SPLIT_ROUNDS = 8
MAX_RED_POINTS = 40_000            # teto de pontos do mapa guardado na RAM


# ==================================================================
# Dados
# ==================================================================

@dataclasses.dataclass
class RedMap:
    """Pontos finos (vermelhos) na RAM. `points` em coordenadas do modelo, `normals` para FORA do material."""
    points: np.ndarray                    # (N, 3)
    normals: np.ndarray                   # (N, 3)
    thickness: np.ndarray                 # (N,) espessura medida
    required_mm: float                    # espessura mínima exigida
    spacing_mm: float = 0.8               # distância típica entre os pontos (define o raio da correção)
    source: str = "hidden"                # "hidden" = veio da análise do modelo oculto; "mesh" = reanalisado na malha atual
    opposite: np.ndarray = None           # (N, 3) ponto da parede oposta (só no mapa reanalisado)
    dropped: int = 0                      # pontos que saíram na reanálise (já OK na malha atual, ou sem superfície ali)
    notes: list = dataclasses.field(default_factory=list)

    def __len__(self):
        return len(self.points)


@dataclasses.dataclass
class FixConfig:
    gain: float = GAIN
    max_passes: int = MAX_PASSES
    max_push_mm: float = MAX_PUSH_MM
    radius_mm: float = 0.0                # 0 = automático (a partir do espaçamento dos pontos)
    method: str = "spheres"               # "spheres" = esferas UV achatadas + união (0_43_0); "pull" = só puxar vértices
    max_spheres: int = 4000               # teto de esferas por passada


@dataclasses.dataclass
class FixResult:
    triangles: np.ndarray                 # (T, 3, 3) malha corrigida (coordenadas do modelo)
    changed: bool
    initial_points: int                   # pontos vermelhos no mapa interno ao começar
    remaining_points: int                 # ainda finos ao terminar
    passes: int
    max_push_mm: float                    # maior deslocamento aplicado
    added_triangles: int
    seconds: float
    remaining: RedMap = None
    notes: list = dataclasses.field(default_factory=list)

    @property
    def fixed(self):
        return self.remaining_points == 0

    def summary(self):
        if not self.changed:
            return "Corrigir: nada a corrigir na malha atual."
        if self.fixed:
            return "Corrigido: %d ponto(s) engrossado(s) (até %.2f mm, %d passada(s))." % (
                self.initial_points, self.max_push_mm, self.passes)
        return ("Corrigido em parte: %d de %d ponto(s) ainda abaixo do mínimo (engrossado até %.2f mm, %d passada(s))."
                % (self.remaining_points, self.initial_points, self.max_push_mm, self.passes))


def _empty_map(required_mm, spacing=0.8, source="hidden"):
    return RedMap(np.empty((0, 3)), np.empty((0, 3)), np.empty(0), float(required_mm), float(spacing), source,
                  np.empty((0, 3)))


def _unit(v):
    v = np.asarray(v, dtype=np.float64).reshape(-1, 3)
    ln = np.linalg.norm(v, axis=1)
    ln[ln < 1e-12] = 1.0
    return v / ln[:, None]


# ==================================================================
# 1) Mapeamento -> RedMap
# ==================================================================

def red_map_from_report(report):
    """
    Guarda os pontos vermelhos de um ThicknessReport. Em `analyze_with_proxy` eles já foram levados à
    superfície da malha mostrada (o resto da pintura usa o mesmo conjunto).
    """
    required = float(getattr(report, "min_required_mm", 0.0) or 0.0)
    spacing = float(getattr(report, "sample_spacing_mm", 0.0) or 0.8)
    viol = getattr(report, "violations", None)
    nor = getattr(report, "violation_normals", None)
    if report is None or viol is None or nor is None or len(viol) == 0:
        return _empty_map(required, spacing)
    viol = np.asarray(viol, dtype=np.float64).reshape(-1, 4)
    nor = np.asarray(nor, dtype=np.float64).reshape(-1, 3)
    n = min(len(viol), len(nor))
    good = np.all(np.isfinite(viol[:n]), axis=1) & np.all(np.isfinite(nor[:n]), axis=1)
    pts, nrm, thick = viol[:n][good, :3], nor[:n][good], viol[:n][good, 3]
    notes = []
    if len(pts) > MAX_RED_POINTS:                     # região fina enorme: 1 a cada N; o espaçamento cresce por sqrt(N)
        step = int(np.ceil(len(pts) / float(MAX_RED_POINTS)))
        pts, nrm, thick = pts[::step], nrm[::step], thick[::step]
        spacing *= float(np.sqrt(step))
        notes.append("Mapa de pontos vermelhos reduzido: 1 a cada %d." % step)
    return RedMap(pts.copy(), _unit(nrm), thick.copy(), required, spacing, "hidden", None, 0, notes)


# ==================================================================
# Proteção da parede do bolso
# ==================================================================

def pocket_protector(data):
    """
    f(points, normals) -> bool (N,): True onde o ponto está na parede que encosta no aparelho (bolso). Ali a
    parede não anda: o aparelho precisa continuar cabendo. Sem dados do aparelho devolve None (nada protegido).
    O bolso é aproximado pela caixa do aparelho + folga (de dentro dela sempre sobra o bolso real).
    """
    try:
        dev = data["device"]
        cp = data.get("case_parameters", {}) or {}
        from geometry.case_parameters import DEFAULT_CLEARANCE_MM
        clr = float(cp.get("clearance_mm", DEFAULT_CLEARANCE_MM) or 0.0)      # mesmo padrão do projeto (0,0 mm)
        lip = float(cp.get("front_lip_height_mm", 0.8) or 0.0)
        half_w = float(dev["width_mm"]) / 2.0 + clr
        half_h = float(dev["height_mm"]) / 2.0 + clr
        z0 = -float(dev["thickness_mm"]) / 2.0
        z1 = float(dev["thickness_mm"]) / 2.0 + clr + lip
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    lo = np.array([-half_w, -half_h, z0]) - 0.02
    hi = np.array([half_w, half_h, z1]) + 0.02

    def protect(points, normals):
        probe = np.asarray(points, dtype=np.float64).reshape(-1, 3) \
            + POCKET_PROBE_MM * _unit(normals)          # um passo para FORA do material: dentro do bolso?
        return np.all((probe >= lo) & (probe <= hi), axis=1)

    return protect


# ==================================================================
# 2) Reanálise só nos pontos apontados -> mapa interno
# ==================================================================

def refine_map(red, triangles, config, max_snap_mm=None, cancel_check=None, strict=False):
    """
    Leva os pontos do `red` à superfície da malha atual (`triangles` (T, 3, 3), coordenadas do modelo) e mede a
    espessura SÓ neles. Devolve o mapa interno (`source="mesh"`): só o que continua abaixo do mínimo nesta malha.
    `strict`: conta como fino tudo abaixo do mínimo exato (sem a tolerância); o "Corrigir" usa assim entre as
    passadas, para não parar em 1,481 mm onde outra amostra da verificação seguinte mediria 1,479.
    """
    required = float(red.required_mm)
    tris = _outward(triangles)
    out = _empty_map(required, red.spacing_mm, "mesh")
    if len(red) == 0 or len(tris) == 0:
        return out
    snap = tpx.SNAP_MAX_DISTANCE_MM if max_snap_mm is None else float(max_snap_mm)
    pts, nor, moved = tpx.snap_to_surface(red.points, red.normals, tris, max_distance=snap, cancel_check=cancel_check)
    out.dropped = int((~moved).sum())
    pts, nor = pts[moved], nor[moved]
    if len(pts) == 0:
        out.notes.append("Nenhum ponto do mapeamento encontrou superfície na malha atual.")
        return out
    if cancel_check is not None and cancel_check():
        raise AnalysisCancelled()
    thick, opp = measure_points(tris, pts, nor, config, cancel_check=cancel_check)
    limit = required if strict else required - float(getattr(config, "tolerance_mm", 0.02) or 0.0)
    bad = thick < limit
    out.dropped += int((~bad).sum())
    out.points, out.normals = pts[bad], _unit(nor[bad])
    out.thickness, out.opposite = thick[bad], opp[bad]
    out.notes.append("Reanálise na malha atual: %d de %d ponto(s) continuam finos."
                     % (int(bad.sum()), len(red)))
    return out


# ==================================================================
# 3) Correção
# ==================================================================

def _outward(triangles):
    """Triângulos (T, 3, 3) com as faces para FORA (inverte o sentido se o volume com sinal for negativo)."""
    tris = np.asarray(triangles, dtype=np.float64).reshape(-1, 3, 3)
    if len(tris) and float(np.einsum("ij,ij->i", tris[:, 0], np.cross(tris[:, 1], tris[:, 2])).sum()) < 0.0:
        tris = tris[:, [0, 2, 1], :]
    return tris


def _near_flags(points, centers, reach):
    return tpx._near_points_mask(centers, points, reach)


class _IndexedMesh:
    """Malha com vértices soldados (por posição), para mover e subdividir sem abrir fendas."""

    def __init__(self, triangles):
        tris = np.asarray(triangles, dtype=np.float64).reshape(-1, 3, 3)
        flat = tris.reshape(-1, 3)
        key = np.round(flat * 1e4).astype(np.int64)
        _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
        inv = np.asarray(inv).reshape(-1)
        self.v = flat[first].copy()
        self.f = inv.reshape(-1, 3).astype(np.int64)
        keep = (self.f[:, 0] != self.f[:, 1]) & (self.f[:, 1] != self.f[:, 2]) & (self.f[:, 0] != self.f[:, 2])
        self.f = self.f[keep]
        t = self.v[self.f]
        volume = float(np.einsum("ij,ij->i", t[:, 0], np.cross(t[:, 1], t[:, 2])).sum())
        self.sign = -1.0 if volume < 0.0 else 1.0       # malha com as faces viradas para dentro: normal = -(winding)

    def triangles(self):
        return self.v[self.f]

    def vertex_normals(self):
        t = self.triangles()
        fn = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])                  # comprimento = 2 x área: pesa por área
        acc = np.zeros((len(self.v), 3))
        for k in range(3):
            np.add.at(acc, self.f[:, k], fn)
        return _unit(acc * self.sign)

    def refine_near(self, points, radius, edge_mm, max_new=MAX_NEW_TRIANGLES):
        """
        Parte, ao meio, as arestas maiores que `edge_mm` dos triângulos que ficam a menos de `radius` dos pontos
        (a decisão é por ARESTA, igual para os dois triângulos que a dividem: sem T-junção, sem fendas).
        Repete até não haver aresta grande por perto. Devolve quantos triângulos foram acrescentados.
        """
        start = len(self.f)
        for _ in range(MAX_SPLIT_ROUNDS):
            if len(self.f) - start > max_new:
                break
            t = self.triangles()
            e = np.stack([t[:, 1] - t[:, 0], t[:, 2] - t[:, 1], t[:, 0] - t[:, 2]], axis=1)
            elen = np.linalg.norm(e, axis=2)                                  # (T, 3)
            longest = elen.max(axis=1)
            cand = np.flatnonzero(longest > edge_mm)
            if len(cand) == 0:
                break
            centers = t[cand].mean(axis=1)
            near = np.zeros(len(cand), dtype=bool)
            lower, upper = 0.0, max(2.0 * edge_mm, 1.0)
            top = float(longest[cand].max())
            while lower < top:                                                # classes de tamanho (como _cull_triangles)
                sel = np.flatnonzero((longest[cand] > lower) & (longest[cand] <= upper))
                if len(sel):
                    near[sel] = _near_flags(points, centers[sel], upper + radius)
                lower, upper = upper, upper * 2.0
            todo = cand[near]
            if len(todo) == 0:
                break
            want = np.zeros((len(self.f), 3), dtype=bool)
            want[todo] = elen[todo] > edge_mm
            ends = np.stack([self.f, np.roll(self.f, -1, axis=1)], axis=2)    # (T, 3, 2): aresta k = (f[k], f[k+1])
            lo = ends.min(axis=2)
            hi = ends.max(axis=2)
            nv = len(self.v)
            ekey = lo * nv + hi
            uniq, inv = np.unique(ekey.reshape(-1), return_inverse=True)
            flagged = np.zeros(len(uniq), dtype=bool)
            flagged[inv[want.reshape(-1)]] = True                             # OR entre os dois triângulos da aresta
            if not flagged.any():
                break
            split = flagged[inv].reshape(-1, 3)
            mid_id = np.full(len(uniq), -1, dtype=np.int64)
            ids = np.flatnonzero(flagged)
            mid_id[ids] = nv + np.arange(len(ids))
            ev_lo = uniq[ids] // nv
            ev_hi = uniq[ids] % nv
            self.v = np.vstack([self.v, 0.5 * (self.v[ev_lo] + self.v[ev_hi])])
            mids = mid_id[inv].reshape(-1, 3)                                 # ponto médio da aresta k (ou -1)
            self.f = self._split(self.f, split, mids)
        return len(self.f) - start

    @staticmethod
    def _split(f, split, mids):
        a, b, c = f[:, 0], f[:, 1], f[:, 2]
        mab, mbc, mca = mids[:, 0], mids[:, 1], mids[:, 2]
        code = split[:, 0].astype(np.int64) + 2 * split[:, 1] + 4 * split[:, 2]
        parts = []

        def add(mask, *tris):
            if mask.any():
                for x, y, z in tris:
                    parts.append(np.stack([x[mask], y[mask], z[mask]], axis=1))

        m = code == 0
        add(m, (a, b, c))
        m = code == 1
        add(m, (a, mab, c), (mab, b, c))
        m = code == 2
        add(m, (a, b, mbc), (a, mbc, c))
        m = code == 4
        add(m, (a, b, mca), (mca, b, c))
        m = code == 3
        add(m, (mab, b, mbc), (a, mab, c), (mab, mbc, c))
        m = code == 6
        add(m, (mbc, c, mca), (a, b, mbc), (a, mbc, mca))
        m = code == 5
        add(m, (a, mab, mca), (mab, b, c), (mab, c, mca))
        m = code == 7
        add(m, (a, mab, mca), (mab, b, mbc), (mca, mbc, c), (mab, mbc, mca))
        return np.concatenate(parts, axis=0)


def _displacement(mesh, src_points, src_normals, src_push, radius):
    """
    Deslocamento (N, 3) de cada vértice: média ponderada (queda suave até zero em `radius`) do quanto os pontos
    por perto pedem, ao longo da normal do vértice; fora do alcance dos pontos o vértice não anda.
    """
    n = len(mesh.v)
    if len(src_points) == 0 or n == 0:
        return np.zeros((n, 3))
    vn = mesh.vertex_normals()
    cell = float(radius)
    origin = mesh.v.min(axis=0) - cell
    vc = np.floor((mesh.v - origin) / cell).astype(np.int64)
    dims = vc.max(axis=0) + 3
    key = (vc[:, 0] * dims[1] + vc[:, 1]) * dims[2] + vc[:, 2]
    order = np.argsort(key, kind="stable")
    skey = key[order]
    sc = np.floor((src_points - origin) / cell).astype(np.int64)
    num = np.zeros(n)
    den = np.zeros(n)
    r2 = radius * radius
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            for dz in (-1, 0, 1):
                c = sc + np.array([dx, dy, dz])
                ok = np.all((c >= 0) & (c < dims), axis=1)
                idx = np.flatnonzero(ok)
                if len(idx) == 0:
                    continue
                k = (c[idx, 0] * dims[1] + c[idx, 1]) * dims[2] + c[idx, 2]
                first = np.searchsorted(skey, k, side="left")
                last = np.searchsorted(skey, k, side="right")
                cnt = last - first
                if int(cnt.sum()) == 0:
                    continue
                cs = np.cumsum(cnt)
                s0 = 0
                while s0 < len(idx):                                        # em lotes: limita a RAM
                    base = cs[s0 - 1] if s0 else 0
                    s1 = int(np.searchsorted(cs, base + 2_000_000, side="right"))
                    s1 = min(len(idx), max(s1, s0 + 1))
                    cc = cnt[s0:s1]
                    tot = int(cc.sum())
                    if tot:
                        pid = np.repeat(idx[s0:s1], cc)
                        offs = np.arange(tot) - np.repeat(np.cumsum(cc) - cc, cc)
                        vid = order[np.repeat(first[s0:s1], cc) + offs]
                        diff = mesh.v[vid] - src_points[pid]
                        d2 = np.einsum("ij,ij->i", diff, diff)
                        keep = (d2 < r2) & (np.einsum("ij,ij->i", vn[vid], src_normals[pid]) >= NORMAL_DOT)
                        if keep.any():
                            pid, vid, d2 = pid[keep], vid[keep], d2[keep]
                            w = (1.0 - d2 / r2) ** 2
                            np.add.at(num, vid, w * src_push[pid])
                            np.add.at(den, vid, w)
                    s0 = s1
    live = den > 1e-12
    mag = np.zeros(n)
    mag[live] = num[live] / den[live] * np.minimum(1.0, den[live])
    return vn * mag[:, None]


def _auto_radius(red, cfg):
    if cfg.radius_mm and cfg.radius_mm > 0:
        return float(cfg.radius_mm)
    return float(min(6.0, max(1.2, 1.8 * float(red.spacing_mm or 0.8))))


def _sources(red, tris, protect, gain, max_snap, tolerance=0.0):
    """Pontos que realmente empurram: os do mapa, e a parede oposta no lugar dos que estão em parede protegida.
    Mira um pouco acima do mínimo (+ tolerância): parar exatamente nele deixaria a próxima verificação, que
    amostra outros pontos, achar 1,499 mm onde o mapa interno mediu 1,500."""
    push = np.maximum(float(red.required_mm) + float(tolerance) - np.asarray(red.thickness, dtype=np.float64),
                      0.0) * gain
    pts, nor = red.points, red.normals
    if protect is None or len(pts) == 0:
        return pts, nor, push, 0
    held = np.asarray(protect(pts, nor), dtype=bool)
    if not held.any():
        return pts, nor, push, 0
    sp, sn, sk = [pts[~held]], [nor[~held]], [push[~held]]
    skipped = 0
    if red.opposite is not None and len(red.opposite) == len(pts):
        op, on, moved = tpx.snap_to_surface(red.opposite[held], -nor[held], tris, max_distance=max_snap)
        usable = moved & ~np.asarray(protect(op, on), dtype=bool)
        sp.append(op[usable])
        sn.append(_unit(on[usable]))
        sk.append(push[held][usable])
        skipped = int((~usable).sum())
    else:
        skipped = int(held.sum())
    return np.concatenate(sp), np.concatenate(sn), np.concatenate(sk), skipped


def fix_mesh(triangles, red, config, fix=None, protect=None, cancel_check=None, progress=None, backend=None):
    """
    Engrossa a malha `triangles` (T, 3, 3) nos pontos do `red`. `red` pode ser o mapa do modelo oculto
    (`source="hidden"`) ou o mapa interno já reanalisado (`source="mesh"`, de `refine_map`); no primeiro caso a
    reanálise acontece aqui. `protect(points, normals)` marca a parede que não pode andar (`pocket_protector`).
    Não altera os argumentos. Devolve FixResult com a malha nova e o mapa que sobrou.
    """
    started = time.perf_counter()
    fix = fix or FixConfig()
    tris0 = _outward(triangles)
    notes = []
    tol = float(getattr(config, "tolerance_mm", 0.02) or 0.0)
    current = red if red.source == "mesh" else refine_map(red, tris0, config, cancel_check=cancel_check)
    initial = len(current)
    if progress:
        progress(0.1)
    if initial == 0:
        return FixResult(tris0, False, 0, 0, 0, 0.0, 0, time.perf_counter() - started, current, notes)

    if getattr(fix, "method", "pull") == "spheres":
        try:
            spheres = _fix_with_spheres(tris0, current, config, fix, protect, cancel_check, progress, notes, started,
                                        backend)
        except AnalysisCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - qualquer falha da booleana cai no método antigo
            notes.append("Esferas + união indisponível (%s: %s); usando o método de puxar vértices."
                         % (type(exc).__name__, exc))
            spheres = None
        if spheres is not None:
            return spheres

    mesh = _IndexedMesh(tris0)
    base_v = mesh.v.copy()                      # para o teto de deslocamento total (os índices não mudam ao mover)
    radius = _auto_radius(current, fix)
    added = 0
    passes = 0
    best = float(np.max(current.required_mm - current.thickness))     # pior falta de espessura
    stalled = 0
    while len(current) and passes < fix.max_passes:
        if cancel_check is not None and cancel_check():
            raise AnalysisCancelled()
        tris = mesh.triangles()
        sp, sn, push, skipped = _sources(current, tris, protect, fix.gain, 0.3 + fix.max_push_mm, tol)
        if skipped and passes == 0:
            notes.append("%d ponto(s) na parede do bolso sem parede oposta para engrossar: ficaram como estão."
                         % skipped)
        if len(sp) == 0:
            break
        added += mesh.refine_near(sp, radius, radius / 3.0)
        disp = _displacement(mesh, sp, sn, push, radius)
        n_old = len(base_v)
        # vértices novos (subdivisão) nascem no meio de arestas: o teto vale contra a posição "de origem" deles
        if len(mesh.v) > n_old:
            base_v = np.vstack([base_v, mesh.v[n_old:]])
        proposed = mesh.v + disp
        total = proposed - base_v
        size = np.linalg.norm(total, axis=1)
        over = size > fix.max_push_mm
        if over.any():
            proposed[over] = base_v[over] + total[over] * (fix.max_push_mm / size[over])[:, None]
        if float(np.linalg.norm(proposed - mesh.v, axis=1).max()) < 1e-4:
            break                                         # nada se move mais (teto atingido ou sem vértices por perto)
        mesh.v = proposed
        passes += 1
        if progress:
            progress(0.1 + 0.8 * passes / float(fix.max_passes))
        current = refine_map(current, mesh.triangles(), config,
                             max_snap_mm=tpx.SNAP_MAX_DISTANCE_MM + fix.max_push_mm, cancel_check=cancel_check,
                             strict=True)
        if len(current) == 0:
            break
        worst = float(np.max(current.required_mm - current.thickness))
        if worst > 0.9 * best:                         # a pior falta quase não diminuiu
            stalled += 1
            if stalled >= 2:
                break
        else:
            stalled = 0
        best = min(best, worst)

    if passes and len(current):                       # o que conta como "ainda vermelho" é o mesmo critério da pintura
        still = current.thickness < current.required_mm - tol
        current = dataclasses.replace(
            current, points=current.points[still], normals=current.normals[still], thickness=current.thickness[still],
            opposite=None if current.opposite is None else current.opposite[still])
    moved = float(np.linalg.norm(mesh.v[:len(base_v)] - base_v, axis=1).max()) if len(base_v) else 0.0
    out = mesh.triangles()
    if progress:
        progress(1.0)
    return FixResult(out, passes > 0, initial, len(current), passes, moved, int(added),
                     time.perf_counter() - started, current, notes)


# ==================================================================
# Esferas UV achatadas + união (0_43_0, item 2)
# ==================================================================

SPHERE_LAT = 8                        # anéis de latitude
SPHERE_LON = 14                       # meridianos
MAX_BELOW_MM = 0.3                    # quanto a esfera pode afundar no material (nunca passa da parede fina)


def build_flat_sphere(center, normal, radius, height_up, depth_down, lat=SPHERE_LAT, lon=SPHERE_LON):
    """
    Elipsoide UV achatado (esfera UV com um eixo menor ao longo de `normal`), faces para fora.
    Sobe `height_up` mm acima do ponto `center` (na direção da normal) e desce `depth_down` mm abaixo dele;
    `radius` é o raio lateral. Devolve (verts, tris).
    """

    n = np.asarray(normal, dtype=np.float64)
    n = n / max(np.linalg.norm(n), 1e-12)
    helper = np.array([1.0, 0.0, 0.0]) if abs(n[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    u = np.cross(n, helper)
    u /= np.linalg.norm(u)
    v = np.cross(n, u)
    c_axis = 0.5 * (float(height_up) + float(depth_down))               # semi-eixo ao longo da normal
    mid = 0.5 * (float(height_up) - float(depth_down))                  # centro acima do ponto
    r = max(float(radius), 1e-6)
    center = np.asarray(center, dtype=np.float64)

    verts = [center + n * (mid + c_axis)]                                # polo de cima
    for i in range(1, lat):
        theta = np.pi * i / lat
        ring_r, ring_h = r * np.sin(theta), c_axis * np.cos(theta)
        for j in range(lon):
            phi = 2.0 * np.pi * j / lon
            verts.append(center + u * (ring_r * np.cos(phi)) + v * (ring_r * np.sin(phi)) + n * (mid + ring_h))
    verts.append(center + n * (mid - c_axis))                            # polo de baixo
    verts = np.asarray(verts)
    tris = []
    for j in range(lon):
        tris.append((0, 1 + j, 1 + (j + 1) % lon))
    for i in range(lat - 2):
        a0, b0 = 1 + i * lon, 1 + (i + 1) * lon
        for j in range(lon):
            j2 = (j + 1) % lon
            tris.append((a0 + j, b0 + j, b0 + j2))
            tris.append((a0 + j, b0 + j2, a0 + j2))
    last = len(verts) - 1
    base = 1 + (lat - 2) * lon
    for j in range(lon):
        tris.append((last, base + (j + 1) % lon, base + j))
    tris = np.asarray(tris, dtype=np.int64)
    a, b, c = verts[tris[:, 0]], verts[tris[:, 1]], verts[tris[:, 2]]
    if float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum()) < 0.0:      # garante faces para fora
        tris = tris[:, ::-1].copy()
    return verts, tris


def cluster_sources(points, normals, push, cell_mm):
    """Uma fonte por célula de `cell_mm`: fica a de maior `push` (evita milhares de esferas empilhadas)."""

    pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    if len(pts) == 0:
        return np.empty(0, dtype=np.int64)
    key = np.floor(pts / max(float(cell_mm), 1e-6)).astype(np.int64)
    order = np.argsort(-np.asarray(push, dtype=np.float64), kind="stable")
    _, first = np.unique(key[order], axis=0, return_index=True)
    return np.sort(order[first])


def spheres_for_sources(points, normals, push, thickness, radius, max_spheres):
    """Malha única (verts, tris) com uma esfera achatada por fonte; None se não houver nenhuma."""

    idx = cluster_sources(points, normals, push, 0.8 * radius)
    if len(idx) > int(max_spheres):
        idx = idx[np.argsort(-np.asarray(push)[idx], kind="stable")[: int(max_spheres)]]
    all_v, all_t, offset = [], [], 0
    for i in idx:
        height = float(push[i])
        if height <= 1e-4:
            continue
        down = max(0.05, min(MAX_BELOW_MM, 0.5 * float(thickness[i])))
        v, t = build_flat_sphere(points[i], normals[i], radius, height, down)
        all_v.append(v)
        all_t.append(t + offset)
        offset += len(v)
    if not all_v:
        return None
    return np.vstack(all_v), np.vstack(all_t)


def _union_with_spheres(tris, sphere_mesh, backend):
    """Une as esferas à malha com o backend de Boolean e devolve triângulos (T, 3, 3) com faces para fora."""

    if backend is None:
        from engine.booleans import get_backend
        backend = get_backend()
    mesh = _IndexedMesh(tris)
    faces = mesh.f if mesh.sign > 0 else mesh.f[:, ::-1]
    base = backend.solid(mesh.v, faces, "malha da pré-visualização")
    spheres = backend.solid(sphere_mesh[0], sphere_mesh[1], "esferas de correção")
    merged = backend.union([base, spheres])
    verts, out = backend.export(merged)
    if len(out) == 0:
        raise ValueError("a união devolveu uma malha vazia")
    return np.asarray(verts, dtype=np.float64)[np.asarray(out)]


def _fix_with_spheres(tris0, current, config, fix, protect, cancel_check, progress, notes, started, backend):
    """
    Corrigir com esferas: cada passada coloca uma esfera UV achatada em cada ponto fino (agrupados) e UNE à malha;
    depois mede de novo só esses pontos. Devolve FixResult ou None (nada a fazer / sem progresso: quem chama
    segue para o método de puxar vértices).
    """

    tol = float(getattr(config, "tolerance_mm", 0.02) or 0.0)
    radius_base = _auto_radius(current, fix)
    radius = max(0.8, min(radius_base * 0.5, 3.0))
    tris = tris0
    initial = len(current)
    passes = 0
    added = 0
    best = float(np.max(current.required_mm - current.thickness))
    stalled = 0
    max_push = 0.0
    while len(current) and passes < fix.max_passes:
        if cancel_check is not None and cancel_check():
            raise AnalysisCancelled()
        sp, sn, push, skipped = _sources(current, tris, protect, 1.0, 0.3 + fix.max_push_mm, tol)
        if skipped and passes == 0:
            notes.append("%d ponto(s) na parede do bolso sem parede oposta para engrossar: ficaram como estão." % skipped)
        if len(sp) == 0:
            break
        push = np.minimum(push, fix.max_push_mm)
        thick = np.asarray(current.thickness, dtype=np.float64)
        if len(thick) != len(sp):                     # fontes da parede oposta: espessura desconhecida, usa a menor
            thick = np.full(len(sp), float(np.min(thick)) if len(thick) else 0.3)
        sphere_mesh = spheres_for_sources(sp, sn, push, thick, radius, fix.max_spheres)
        if sphere_mesh is None:
            break
        new_tris = _union_with_spheres(tris, sphere_mesh, backend)
        added += max(0, len(new_tris) - len(tris))
        max_push = max(max_push, float(np.max(push)))
        tris = new_tris
        passes += 1
        if progress:
            progress(0.1 + 0.8 * passes / float(fix.max_passes))
        current = refine_map(current, tris, config, max_snap_mm=tpx.SNAP_MAX_DISTANCE_MM + fix.max_push_mm,
                             cancel_check=cancel_check, strict=True)
        if len(current) == 0:
            break
        worst = float(np.max(current.required_mm - current.thickness))
        if worst > 0.9 * best:
            stalled += 1
            if stalled >= 2:
                break
        else:
            stalled = 0
        best = min(best, worst)
    if not passes:
        return None
    if len(current):
        still = current.thickness < current.required_mm - tol
        current = dataclasses.replace(
            current, points=current.points[still], normals=current.normals[still], thickness=current.thickness[still],
            opposite=None if current.opposite is None else current.opposite[still])
    notes.append("Correção por esferas UV achatadas + união (%d passada(s))." % passes)
    if progress:
        progress(1.0)
    return FixResult(tris, True, initial, len(current), passes, max_push, int(added),
                     time.perf_counter() - started, current, notes)


# ==================================================================
# Malha de pré-visualização
# ==================================================================

def corrected_preview_mesh(mesh, triangles):
    """PreviewMesh nova com `triangles` (coordenadas do modelo): mesmo centro, normais planas recalculadas."""
    from geometry.preview_mesh import PreviewMesh
    center = np.asarray(mesh.center, dtype=np.float64)
    tris = np.asarray(triangles, dtype=np.float64).reshape(-1, 3, 3)
    fn = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    ln = np.linalg.norm(fn, axis=1)
    ok = ln > 1e-12
    tris, fn, ln = tris[ok], fn[ok], ln[ok]
    fn = fn / ln[:, None]
    corners = (tris - center).reshape(-1, 3)
    lo, hi = tris.reshape(-1, 3).min(axis=0), tris.reshape(-1, 3).max(axis=0)
    return PreviewMesh(
        positions=np.ascontiguousarray(corners, dtype=np.float32),
        normals=np.ascontiguousarray(np.repeat(fn, 3, axis=0), dtype=np.float32),
        radius=max(float(np.linalg.norm(corners, axis=1).max()), 1e-6),
        size=tuple(float(v) for v in (hi - lo)),
        center=tuple(float(v) for v in center),
    )


# ==================================================================
# Quando rodar a pré-análise
# ==================================================================

class PrepareMonitor:
    """
    Decide, sem relógio próprio nem Qt, quando rodar a pré-análise (o `refine_map` antes do clique em "Corrigir").
    Roda quando: está ligada, há um mapeamento com pontos vermelhos para a malha atual, ainda não foi feita para ela,
    nada está rodando e já passaram `cooldown_s` desde que o mapeamento ficou pronto (espera de 30 s por padrão).
    """

    def __init__(self, cooldown_s=PREPARE_COOLDOWN_S, clock=time.monotonic):
        self._clock = clock
        self.cooldown_s = float(cooldown_s)
        self.enabled = True
        self.busy = False
        self.signature = None
        self.ready_at = None
        self.done_signature = None

    def set_cooldown(self, seconds):
        try:
            value = float(seconds)
        except (TypeError, ValueError):
            return
        if value == value and 0.0 <= value < float("inf"):
            self.cooldown_s = value

    def offer(self, signature):
        """Chamado quando um mapeamento com pontos vermelhos ficou pronto para a malha `signature`."""
        self.signature = signature
        self.ready_at = self._clock()
        self.done_signature = None

    def clear(self):
        self.signature = None
        self.ready_at = None
        self.done_signature = None

    def seconds_left(self):
        if self.ready_at is None:
            return 0.0
        return max(0.0, self.cooldown_s - (self._clock() - self.ready_at))

    def should_run(self):
        if not self.enabled or self.busy or self.signature is None:
            return False
        if self.done_signature == self.signature:
            return False
        return self.seconds_left() <= 0.0

    def started(self):
        self.busy = True
        return self.signature

    def finished(self, signature, ok):
        self.busy = False
        if ok:
            self.done_signature = signature
        # falha/cancelamento: não repete em loop; o clique em "Corrigir" faz tudo na hora
