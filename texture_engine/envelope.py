"""
0_28_11: ENVELOPE DE MALHA - distância com sinal (SDF) e direção do relevo de qualquer malha fechada. Hoje é usado pela
prévia da textura dos modelos de teste (test_model.preview_test_model).

    env = MeshEnvelope(verts, tris)
    env(points)            -> distância com sinal (mm; negativa dentro), igual ao `outer_sdf`
    env.normals(points)    -> direção do relevo (normal suave: só suaviza arestas abaixo do ângulo de quina)
    env.project(points)    -> ponto mais próximo da malha original (a remalhagem mantém os pontos novos na superfície)
    env.curvature(points)  -> curvatura estimada (1/mm), para o campo de tamanho da malha adaptativa

Como a distância é calculada: a malha é amostrada em pontos com espaçamento <= `sample_mm` (cada amostra sabe de qual
triângulo veio); uma consulta pega as K amostras mais próximas (cKDTree) e calcula a distância EXATA aos triângulos
de origem delas. O sinal vem da normal da face. Só ponto perto da superfície (o caso de uso) é exato; longe dela vale
a distância à amostra mais próxima, o que não importa para a remalhagem.
"""

import hashlib

import numpy as np

from engine import parallel
from gpu_accel.compute import gpu as _gpu       # 0_28_36: GPU opcional (desligada por padrão)

SURFACE_REGION = "surface"
CREASE_DEG = 40.0                 # arestas com diedro maior que isto são QUINAS (normais não são misturadas através delas)
DEFAULT_SAMPLE_MM = 0.5           # espaçamento das amostras de busca (teto no tamanho/malha: ver MAX_SAMPLES)
MAX_SAMPLES = 2_500_000
NEIGHBORS = 8                     # amostras vizinhas consultadas
SAME_FEATURE_TOL_MM = 1e-4        # candidatos a no máximo isto da menor distância contam como o mesmo ponto de quina
CREASE_KAPPA = 1.0e3              # curvatura atribuída a um ponto EM cima de uma quina (1/mm): o refino vai ao mínimo
QUERY_BLOCK = 24_000                # 0_28_31: era 120_000; blocos menores = pico de RAM menor (e igual ou mais rápido), malha idêntica
PAR_QUERY_MIN_POINTS = 8_000     # 0_28_14: menos pontos que isso por bloco = não compensa dividir entre threads


# ---------------------------------------------------------------------------
# Geometria de triângulos (vetorizada)
# ---------------------------------------------------------------------------

def closest_on_triangles(p, a, b, c):
    """Ponto de cada triângulo (a, b, c) mais perto de `p` e suas coordenadas baricêntricas. Entradas (N, 3)."""

    if _gpu.enabled and _gpu.wants(len(p)):             # lotes grandes: GPU (precisão dupla, autotestada); None = CPU
        done = _gpu.closest(p, a, b, c)
        if done is not None:
            return done

    ab, ac, ap = b - a, c - a, p - a
    d1, d2 = (ab * ap).sum(1), (ac * ap).sum(1)
    bp = p - b
    d3, d4 = (ab * bp).sum(1), (ac * bp).sum(1)
    cp = p - c
    d5, d6 = (ab * cp).sum(1), (ac * cp).sum(1)
    vc, vb, va = d1 * d4 - d3 * d2, d5 * d2 - d1 * d6, d3 * d6 - d5 * d4

    denom = va + vb + vc
    safe = np.where(np.abs(denom) < 1e-30, 1.0, denom)
    v_in, w_in = vb / safe, vc / safe
    with np.errstate(divide="ignore", invalid="ignore"):
        t_ab = d1 / (d1 - d3)
        t_ac = d2 / (d2 - d6)
        t_bc = (d4 - d3) / ((d4 - d3) + (d5 - d6))
    zero, one = np.zeros_like(d1), np.ones_like(d1)
    conds = [
        (d1 <= 0) & (d2 <= 0),
        (d3 >= 0) & (d4 <= d3),
        (vc <= 0) & (d1 >= 0) & (d3 <= 0),
        (d6 >= 0) & (d5 <= d6),
        (vb <= 0) & (d2 >= 0) & (d6 <= 0),
        (va <= 0) & ((d4 - d3) >= 0) & ((d5 - d6) >= 0),
    ]
    vs = [zero, one, np.nan_to_num(t_ab), zero, zero, 1.0 - np.nan_to_num(t_bc)]
    ws = [zero, zero, zero, one, np.nan_to_num(t_ac), np.nan_to_num(t_bc)]
    v = np.select(conds, vs, default=v_in)
    w = np.select(conds, ws, default=w_in)
    v = np.where(np.isfinite(v), v, 0.0)
    w = np.where(np.isfinite(w), w, 0.0)
    q = a + ab * v[:, None] + ac * w[:, None]
    bary = np.stack([1.0 - v - w, v, w], axis=1)
    return q, bary


def _face_normals(verts, tris):
    cr = np.cross(verts[tris[:, 1]] - verts[tris[:, 0]], verts[tris[:, 2]] - verts[tris[:, 0]])
    ln = np.linalg.norm(cr, axis=1)
    return cr / np.where(ln > 0, ln, 1.0)[:, None], 0.5 * ln


def _corner_normals(verts, tris, face_n, area, crease_cos):
    """
    Normal de cada CANTO de cada triângulo: média (por área) das normais das faces que dividem o vértice e que estão a
    menos do ângulo de quina da face do canto. Face plana vizinha de uma quina fica com a normal da própria face.
    """
    m = len(tris)
    nverts = len(verts)
    corner_v = tris.reshape(-1)                                        # (3m,)
    corner_f = np.repeat(np.arange(m), 3)
    order = np.argsort(corner_v, kind="stable")
    sorted_v = corner_v[order]
    starts = np.searchsorted(sorted_v, np.arange(nverts))
    deg = np.bincount(corner_v, minlength=nverts)
    star = corner_f[order]                                             # faces agrupadas por vértice
    maxdeg = int(deg.max()) if len(deg) else 0
    out = np.empty((3 * m, 3))
    block = max(1, 3_000_000 // max(maxdeg, 1))
    cols = np.arange(maxdeg)
    for lo in range(0, 3 * m, block):
        hi = min(3 * m, lo + block)
        v = corner_v[lo:hi]
        f = corner_f[lo:hi]
        idx = starts[v][:, None] + cols[None, :]
        valid = cols[None, :] < deg[v][:, None]
        nb = star[np.where(valid, idx, 0)]                             # (B, maxdeg)
        dots = (face_n[nb] * face_n[f][:, None, :]).sum(axis=2)
        use = valid & (dots >= crease_cos)
        wgt = np.where(use, area[nb], 0.0)
        acc = (face_n[nb] * wgt[:, :, None]).sum(axis=1)
        ln = np.linalg.norm(acc, axis=1)
        acc = np.where((ln > 1e-12)[:, None], acc / np.where(ln > 1e-12, ln, 1.0)[:, None], face_n[f])
        out[lo:hi] = acc
    return out.reshape(m, 3, 3)


def _samples(verts, tris, h, max_samples):
    """Pontos sobre a superfície (espaçamento <= h) e o triângulo de origem de cada um."""
    a, b, c = verts[tris[:, 0]], verts[tris[:, 1]], verts[tris[:, 2]]
    edges = np.stack([np.linalg.norm(b - a, axis=1), np.linalg.norm(c - b, axis=1), np.linalg.norm(a - c, axis=1)], 1)
    longest = edges.argmax(axis=1)
    rot = np.stack([longest, (longest + 1) % 3, (longest + 2) % 3], 1)      # (m, 3): P0P1 e a maior aresta
    tri_pts = np.stack([a, b, c], axis=1)
    p0 = np.take_along_axis(tri_pts, rot[:, 0, None, None].repeat(3, 2), 1)[:, 0]
    p1 = np.take_along_axis(tri_pts, rot[:, 1, None, None].repeat(3, 2), 1)[:, 0]
    p2 = np.take_along_axis(tri_pts, rot[:, 2, None, None].repeat(3, 2), 1)[:, 0]
    length = edges.max(axis=1)
    area2 = np.linalg.norm(np.cross(p1 - p0, p2 - p0), axis=1)
    height = area2 / np.maximum(length, 1e-12)
    while True:
        nu = np.where(length > h, np.ceil(length / h), 1).astype(np.int64)
        nv = np.where(length > h, np.maximum(1, np.ceil(height / h)), 1).astype(np.int64)
        total = int((nu * nv).sum())
        if total <= max_samples:
            break
        h *= (total / float(max_samples)) ** 0.5 * 1.05
    count = nu * nv
    owner = np.repeat(np.arange(len(tris)), count)
    start = np.cumsum(count) - count
    local = np.arange(total) - np.repeat(start, count)
    iu = local % np.repeat(nu, count)
    iv = local // np.repeat(nu, count)
    u = (iu + 0.5) / np.repeat(nu, count)
    v = (iv + 0.5) / np.repeat(nv, count)
    single = np.repeat(count == 1, count)
    base = p0[owner] + (p1[owner] - p0[owner]) * u[:, None]
    pts = base * (1.0 - v)[:, None] + p2[owner] * v[:, None]
    centroid = (p0 + p1 + p2)[owner] / 3.0
    pts = np.where(single[:, None], centroid, pts)
    # arestas e vértices dos triângulos grandes: sem isto, o bico de um triângulo fino e comprido fica longe das amostras
    # e as amostras DENSAS de um vizinho coplanar ganham a consulta (distância 0,05-0,25 mm errada em 2% dos pontos)
    big = np.nonzero(length > h)[0]
    if len(big):
        ep0 = np.concatenate([a[big], b[big], c[big]])
        ep1 = np.concatenate([b[big], c[big], a[big]])
        eown = np.concatenate([big, big, big])
        elen = np.linalg.norm(ep1 - ep0, axis=1)
        keep = elen > h
        ep0, ep1, eown, elen = ep0[keep], ep1[keep], eown[keep], elen[keep]
        ecount = np.ceil(elen / h).astype(np.int64) + 1
        etotal = int(ecount.sum())
        if etotal <= max_samples // 2:
            eowner = np.repeat(eown, ecount)
            estart = np.cumsum(ecount) - ecount
            elocal = np.arange(etotal) - np.repeat(estart, ecount)
            frac = elocal / np.repeat(ecount - 1, ecount)
            epts = np.repeat(ep0, ecount, axis=0) + (np.repeat(ep1 - ep0, ecount, axis=0)) * frac[:, None]
            pts = np.concatenate([pts, epts])
            owner = np.concatenate([owner, eowner])
    return pts, owner, h


# ---------------------------------------------------------------------------
# O envelope
# ---------------------------------------------------------------------------

class MeshEnvelope:
    """Envelope de uma malha fechada (verts, tris), com normais para fora. Não altera os argumentos."""

    needs_crease_fade = True
    region_name = SURFACE_REGION

    def __init__(self, verts, tris, sample_mm=None, crease_deg=CREASE_DEG):
        from scipy.spatial import cKDTree

        self.verts = np.ascontiguousarray(verts, dtype=np.float64)
        self.tris = np.ascontiguousarray(tris, dtype=np.int64)
        if not len(self.tris):
            raise ValueError("Malha sem triângulos.")
        self.crease_deg = float(crease_deg)
        crease_cos = float(np.cos(np.radians(self.crease_deg)))
        self.face_n, self.area = _face_normals(self.verts, self.tris)
        self.corner_n = _corner_normals(self.verts, self.tris, self.face_n, self.area, crease_cos)
        extent = float(np.ptp(self.verts, axis=0).max())
        self.sample_mm = float(sample_mm) if sample_mm else min(DEFAULT_SAMPLE_MM, max(extent / 200.0, 0.02))
        pts, owner, used = _samples(self.verts, self.tris, self.sample_mm, MAX_SAMPLES)
        self.sample_mm = used
        self._owner = owner
        self._tree = cKDTree(pts)
        self._k = int(min(NEIGHBORS, len(pts)))
        self._tri_kappa = None
        self._signature = None

    # -- consulta ---------------------------------------------------------

    def _query(self, points, need=("side", "bary", "q")):
        """
        Para cada ponto: (distância assinada, índice do triângulo, baricêntricas, distâncias dos K candidatos, candidatos).
        0_28_14: chamada de FORA de um worker com muitos pontos = os pontos são divididos em blocos e consultados em várias
        threads (a busca na árvore e as contas do numpy soltam o GIL). Antes só 1 núcleo trabalhava aqui: é por esta
        consulta que passam a remalhagem, a projeção dos pontos novos, as normais e o tamanho adaptativo.
        """
        p = np.asarray(points, dtype=np.float64)
        n = len(p)
        if n >= 2 * PAR_QUERY_MIN_POINTS and not parallel.in_worker() and parallel.resolve_workers(None) > 1:
            count = parallel.resolve_workers(None)
            step = max(PAR_QUERY_MIN_POINTS, -(-n // (count * 2)))
            spans = [(lo, min(n, lo + step)) for lo in range(0, n, step)]
            parts = parallel.parallel_blocks(lambda span: self._query_block(p[span[0]:span[1]], 1, need), spans)
            return tuple(None if parts[0][i] is None else np.concatenate([part[i] for part in parts]) for i in range(5))
        tree_workers = 1 if (parallel.in_worker() or n < PAR_QUERY_MIN_POINTS) else parallel.resolve_workers(None)
        return self._query_block(p, tree_workers, need)

    def _query_block(self, p, tree_workers, need=("side", "bary", "q")):
        """
        0_28_31: a distância EXATA só é calculada para triângulos DISTINTOS de cada ponto. Antes os K candidatos eram
        todos calculados e os repetidos (mesmo triângulo vindo de várias amostras) descartados depois; numa malha de
        triângulos grandes e planos, em média só ~2,3 dos 8 candidatos são triângulos diferentes, então a parte mais
        cara (closest_on_triangles + temporários de (n*k, 3)) trabalha em ~30% dos pares. Os pares repetidos recebem
        uma CÓPIA do valor da primeira ocorrência (dist = inf, como antes), então o resultado é idêntico bit a bit.
        `need`: o que mais o chamador usa além de dist/cand ("side", "bary", "q"); o que não for pedido volta None
        e nem é montado (menos memória e cópias).
        """
        n = len(p)
        k = self._k
        _d, idx = self._tree.query(p, k=k, workers=tree_workers)
        idx = idx.reshape(n, k)
        cand = self._owner[idx]                                        # (n, k) triângulos candidatos
        del idx
        # primeira ocorrência de cada triângulo na linha do ponto (as repetições apontam para ela)
        first = np.tile(np.arange(k), (n, 1))
        for j in range(1, k):
            eq = cand[:, j:j + 1] == cand[:, :j]
            hit = eq.any(axis=1)
            first[hit, j] = eq[hit].argmax(axis=1)
        uniq = first == np.arange(k)[None, :]
        rows, cols = np.nonzero(uniq)
        slot = np.cumsum(uniq.reshape(-1)) - 1                         # posição de cada par distinto na lista compacta
        src = slot.reshape(n, k)[np.arange(n)[:, None], first].reshape(-1)    # (n*k,) par distinto que vale por cada par
        cu = cand[rows, cols]
        pu = p[rows]
        tri = self.tris[cu]
        q, bary = closest_on_triangles(pu, self.verts[tri[:, 0]], self.verts[tri[:, 1]], self.verts[tri[:, 2]])
        del tri
        diff = pu - q
        dist_u = np.sqrt((diff * diff).sum(axis=1))
        dist = dist_u[src].reshape(n, k)
        dist[~uniq] = np.inf
        side = None
        if "side" in need:
            side_u = (diff * self.face_n[cu]).sum(axis=1)
            side = side_u[src].reshape(n, k)
        del diff
        return (dist, side, cand,
                bary[src].reshape(n, k, 3) if "bary" in need else None,
                q[src].reshape(n, k, 3) if "q" in need else None)

    def _spans(self, n):
        """Blocos de pontos: até QUERY_BLOCK cada; fora de worker, ~2 por thread (mínimo PAR_QUERY_MIN_POINTS)."""
        count = parallel.resolve_workers(None)
        if parallel.in_worker() or count <= 1 or n < 2 * PAR_QUERY_MIN_POINTS:
            step = QUERY_BLOCK
        else:
            step = min(QUERY_BLOCK, max(PAR_QUERY_MIN_POINTS, -(-n // (count * 2))))
        return [(lo, min(n, lo + step)) for lo in range(0, n, step)]

    def _run_blocks(self, p, work):
        """0_28_14: work(lo, hi) por bloco, em várias threads (cada bloco escreve numa faixa própria da saída)."""
        parallel.parallel_blocks(lambda span: work(span[0], span[1]), self._spans(len(p)))

    def __call__(self, points):
        p = np.asarray(points, dtype=np.float64)
        out = np.empty(len(p))

        def work(lo, hi):
            part = p[lo:hi]
            dist, side, _c, _b, _q = self._query(part, ("side",))
            best = dist.argmin(axis=1)
            rows = np.arange(len(part))
            sign = np.where(side[rows, best] < 0.0, -1.0, 1.0)
            out[lo:hi] = sign * dist[rows, best]

        self._run_blocks(p, work)
        return out

    def normals(self, points):
        """Normal de relevo em cada ponto: a do ponto mais próximo da malha (média nas quinas, como o gradiente do SDF)."""
        p = np.asarray(points, dtype=np.float64)
        out = np.empty((len(p), 3))

        def work(lo, hi):
            part = p[lo:hi]
            dist, _side, cand, bary, _q = self._query(part, ("bary",))
            out[lo:hi] = self._normals_from_query(len(part), dist, cand, bary)

        self._run_blocks(p, work)
        return out

    def normals_and_curvature(self, points):
        """
        0_28_31: normal E curvatura dos mesmos pontos com UMA consulta (o campo de tamanho da malha pedia as duas em
        separado, 2 buscas na árvore + 2 distâncias exatas para os mesmos pontos). Mesmos valores de normals()/curvature().
        """
        p = np.asarray(points, dtype=np.float64)
        nrm = np.empty((len(p), 3))
        kap = np.empty(len(p))
        kappa_tri = self._triangle_kappa()
        crease_cos = float(np.cos(np.radians(self.crease_deg)))

        def work(lo, hi):
            part = p[lo:hi]
            dist, _side, cand, bary, _q = self._query(part, ("bary",))
            nrm[lo:hi] = self._normals_from_query(len(part), dist, cand, bary)
            kap[lo:hi] = self._curvature_from_query(len(part), dist, cand, kappa_tri, crease_cos)

        self._run_blocks(p, work)
        return nrm, kap

    def _normals_from_query(self, n, dist, cand, bary):
        """
        0_28_31: a normal só usa os candidatos "do mesmo ponto" (`same`, em geral 1 por ponto). Antes montava
        corner_n[cand] * bary para TODOS os K candidatos, um array (n, K, 3, 3) de ~570 bytes por ponto (69 MB por bloco de
        120 mil pontos) e quase tudo era multiplicado por zero. Agora só os pares `same` são calculados, somados na mesma
        ordem de antes (resultado idêntico bit a bit).
        """
        dmin = dist.min(axis=1, keepdims=True)
        same = dist <= dmin + SAME_FEATURE_TOL_MM
        rows, cols = np.nonzero(same)
        interp = (self.corner_n[cand[rows, cols]] * bary[rows, cols][:, :, None]).sum(axis=1)      # (m, 3)
        acc = np.empty((n, 3))
        for axis in range(3):
            acc[:, axis] = np.bincount(rows, weights=interp[:, axis], minlength=n)
        ln = np.linalg.norm(acc, axis=1)
        best = dist.argmin(axis=1)
        r = np.arange(n)
        fallback = (self.corner_n[cand[r, best]] * bary[r, best][:, :, None]).sum(axis=1)
        return np.where((ln > 1e-9)[:, None], acc / np.where(ln > 1e-9, ln, 1.0)[:, None], fallback)

    def project(self, points):
        """Ponto da malha original mais perto de cada ponto."""
        p = np.asarray(points, dtype=np.float64)
        out = np.empty_like(p)

        def work(lo, hi):
            part = p[lo:hi]
            dist, _side, _c, _b, q = self._query(part, ("q",))
            out[lo:hi] = q[np.arange(len(part)), dist.argmin(axis=1)]

        self._run_blocks(p, work)
        return out

    def _triangle_kappa(self):
        if self._tri_kappa is None:
            v, t, cn = self.verts, self.tris, self.corner_n
            kappa = np.zeros(len(t))
            for i, j in ((0, 1), (1, 2), (2, 0)):
                length = np.linalg.norm(v[t[:, i]] - v[t[:, j]], axis=1)
                turn = np.linalg.norm(cn[:, i] - cn[:, j], axis=1)
                kappa = np.maximum(kappa, turn / np.maximum(length, 1e-9))
            self._tri_kappa = kappa
        return self._tri_kappa

    def curvature(self, points):
        """Curvatura estimada (1/mm): variação da normal ao longo das arestas do triângulo mais próximo; quina = CREASE_KAPPA."""
        p = np.asarray(points, dtype=np.float64)
        kappa_tri = self._triangle_kappa()
        crease_cos = float(np.cos(np.radians(self.crease_deg)))
        out = np.empty(len(p))

        def work(lo, hi):
            part = p[lo:hi]
            dist, _side, cand, _b, _q = self._query(part, ())
            out[lo:hi] = self._curvature_from_query(len(part), dist, cand, kappa_tri, crease_cos)

        self._run_blocks(p, work)
        return out

    def _curvature_from_query(self, n, dist, cand, kappa_tri, crease_cos):
        """0_28_31: só os candidatos `same` entram no teste de quina (antes: face_n[cand] de todos os K, (n, K, 3))."""
        dmin = dist.min(axis=1, keepdims=True)
        same = dist <= dmin + SAME_FEATURE_TOL_MM
        r = np.arange(n)
        best = dist.argmin(axis=1)
        kap = kappa_tri[cand[r, best]]
        ref = self.face_n[cand[r, best]]
        rows, cols = np.nonzero(same)
        dots = (self.face_n[cand[rows, cols]] * ref[rows]).sum(axis=1)
        on_crease = np.zeros(n, dtype=bool)
        on_crease[rows[dots < crease_cos]] = True
        return np.where(on_crease, CREASE_KAPPA, kap)

    # -- integração com o motor da capinha --------------------------------

    def signature(self):
        """Identificador estável do conteúdo (entra na chave do cache em disco)."""
        if self._signature is None:
            h = hashlib.blake2b(digest_size=16)
            h.update(np.round(self.verts, 4).astype(np.float32).tobytes())
            h.update(self.tris.astype(np.int64).tobytes())
            h.update(("%.3f" % self.crease_deg).encode())
            self._signature = h.hexdigest()
        return {"mesh_envelope": self._signature}

    def region_specs(self, wanted):
        """Lista de regiões no formato de apply._region_specs: uma só, a superfície inteira."""
        if SURFACE_REGION not in set(wanted or ()):
            return []
        return [{"name": SURFACE_REGION, "nz": (-1.01, 1.01), "offset": 0.0, "z_min": None, "sdf": self, "sign": 1.0,
                 "frame": {}}]


# ---------------------------------------------------------------------------
# Quinas vivas
# ---------------------------------------------------------------------------

CREASE_COS_LO = 0.80      # normal do vértice a mais de ~37 graus de alguma face vizinha = quina viva: sem relevo
CREASE_COS_HI = 0.97      # abaixo de ~14 graus de desvio = superfície suave: relevo inteiro
CREASE_SPREAD = 2         # passadas de espalhamento (mínimo e depois média) para a quina não ter degrau


def crease_fade(verts, tris, normals):
    """
    Fator 0..1 por vértice que apaga o relevo nas QUINAS VIVAS. Nas quinas a normal média do vértice aponta pela
    diagonal; vértices vizinhos andam em direções diferentes e as faces se cruzam (dobras e estilhaços que a malha de
    origem não tinha). Perto da quina o relevo some de forma gradual; no resto fica 100%.
    """
    v = np.asarray(verts, dtype=np.float64)
    t = np.asarray(tris, dtype=np.int64)
    n = len(v)
    fn = np.cross(v[t[:, 1]] - v[t[:, 0]], v[t[:, 2]] - v[t[:, 0]])
    ln = np.linalg.norm(fn, axis=1)
    fn = fn / np.where(ln > 0, ln, 1.0)[:, None]
    worst = np.ones(n)
    for k in range(3):
        np.minimum.at(worst, t[:, k], (fn * normals[t[:, k]]).sum(axis=1))
    fade = np.clip((worst - CREASE_COS_LO) / (CREASE_COS_HI - CREASE_COS_LO), 0.0, 1.0)
    if not np.any(fade < 1.0):
        return fade
    e = np.concatenate([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]])
    from engine.par_mesh import par_unique                   # 0_28_14: ordenação em várias threads
    keys = par_unique(np.minimum(e[:, 0], e[:, 1]) * n + np.maximum(e[:, 0], e[:, 1]))
    lo, hi = keys // n, keys % n
    deg = np.maximum((np.bincount(lo, minlength=n) + np.bincount(hi, minlength=n)).astype(np.float64), 1.0)
    for _ in range(CREASE_SPREAD):
        low = fade.copy()
        np.minimum.at(low, lo, fade[hi])
        np.minimum.at(low, hi, fade[lo])
        fade = low
    for _ in range(CREASE_SPREAD):
        fade = 0.5 * fade + 0.5 * (np.bincount(lo, weights=fade[hi], minlength=n)
                                   + np.bincount(hi, weights=fade[lo], minlength=n)) / deg
    return fade
