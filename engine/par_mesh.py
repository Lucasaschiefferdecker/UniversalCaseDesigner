"""
Primitivas de malha em VÁRIOS NÚCLEOS (0_28_14, numpy + threads, sem Qt).

Por que existe: a correção de malha (engine/postprocess.py) gastava quase todo o tempo em ordenações grandes
(np.unique / np.argsort sobre milhões de arestas) e numa soma de volume, tudo em UM núcleo. O numpy solta o GIL nas
ordenações, comparações e somas; então dividir o trabalho em blocos e rodar cada bloco numa thread usa todos os núcleos.

Técnica ("sample sort"): sorteia-se uma amostra das chaves, dela saem separadores que dividem as chaves em P faixas
de tamanho parecido; cada faixa é ordenada/agrupada por uma thread. Como as faixas já estão em ordem, concatenar os
resultados dá EXATAMENTE a saída de np.unique/np.argsort (mesma ordem, mesmos índices): só o tempo muda.

Tudo cai no caminho de um núcleo (o do numpy puro) quando a entrada é pequena ou há 1 só worker.
"""

from concurrent.futures import ThreadPoolExecutor

import numpy as np

PAR_MIN_ELEMENTS = 400_000      # abaixo disso o custo de dividir não compensa
SAMPLE_SIZE = 32_768            # amostra para escolher os separadores das faixas
CHUNK_ROWS = 1 << 20            # blocos de soma/comparação (limita a RAM temporária)
VOLUME_ROWS = 1 << 18           # linhas por bloco no volume


def _workers(requested, size):
    if size < PAR_MIN_ELEMENTS:
        return 1
    from engine.parallel import resolve_workers
    return max(1, min(resolve_workers(requested), 64, size // (PAR_MIN_ELEMENTS // 4)))


def _map(func, items, workers):
    items = list(items)
    if workers <= 1 or len(items) <= 1:
        return [func(x) for x in items]
    with ThreadPoolExecutor(max_workers=min(workers, len(items)), thread_name_prefix="ucd-mesh") as pool:
        return list(pool.map(func, items))


def block_ranges(n, workers, min_rows=PAR_MIN_ELEMENTS // 4):
    """Faixas contíguas (lo, hi) em número ~ 2 por worker (equilibra quando um núcleo está ocupado)."""
    if n <= 0:
        return []
    pieces = max(1, min(max(1, workers) * 2, n // max(1, min_rows)))
    pieces = max(pieces, -(-n // CHUNK_ROWS))
    step = -(-n // pieces)
    return [(lo, min(n, lo + step)) for lo in range(0, n, step)]


def partition_by_key(key, workers):
    """
    Divide os ÍNDICES de `key` em faixas de chave ordenadas (todas as chaves iguais caem na mesma faixa). Dentro de cada
    faixa os índices ficam em ordem crescente. Devolve lista de arrays de índices (faixas vazias descartadas).
    """
    n = len(key)
    if workers <= 1 or n == 0:
        return [np.arange(n, dtype=np.int64)]
    step = max(1, n // SAMPLE_SIZE)
    sample = np.sort(key[::step])
    cuts = np.linspace(0, len(sample), workers + 1)[1:-1].astype(np.int64)
    splitters = np.unique(sample[cuts])
    if not len(splitters):
        return [np.arange(n, dtype=np.int64)]
    dtype = np.uint8 if len(splitters) < 255 else np.uint16
    bucket = np.empty(n, dtype=dtype)

    def label(span):
        lo, hi = span
        bucket[lo:hi] = np.searchsorted(splitters, key[lo:hi], side="right")

    _map(label, block_ranges(n, workers), workers)
    parts = _map(lambda b: np.flatnonzero(bucket == b), range(len(splitters) + 1), workers)
    return [p for p in parts if len(p)]


def par_unique(key, return_index=False, return_inverse=False, return_counts=False, workers=None):
    """Igual a np.unique para um vetor 1D de chaves (mesma ordem e mesmos índices), usando vários núcleos."""
    key = np.asarray(key).reshape(-1)
    w = _workers(workers, len(key))
    if w <= 1:
        return np.unique(key, return_index=return_index, return_inverse=return_inverse, return_counts=return_counts)
    parts = partition_by_key(key, w)

    def work(idx):
        u, first, inv, cnt = np.unique(key[idx], return_index=True, return_inverse=True, return_counts=True)
        return u, idx[first], np.asarray(inv).reshape(-1), cnt

    res = _map(work, parts, w)
    out = [np.concatenate([r[0] for r in res])]
    if return_index:
        out.append(np.concatenate([r[1] for r in res]))
    if return_inverse:
        inverse = np.empty(len(key), dtype=np.int64)
        offset = 0
        for idx, r in zip(parts, res):
            inverse[idx] = r[2] + offset
            offset += len(r[0])
        out.append(inverse)
    if return_counts:
        out.append(np.concatenate([r[3] for r in res]))
    return out[0] if len(out) == 1 else tuple(out)


def pair_half_edges(key, workers=None):
    """
    `key[h]` = chave não direcionada da meia-aresta h. Devolve (h1, h2): pares de meias-arestas cuja chave aparece em
    EXATAMENTE 2 meias-arestas (arestas compartilhadas por duas faces). A ordem dos pares não é especificada.
    """
    key = np.asarray(key).reshape(-1)
    w = _workers(workers, len(key))
    parts = partition_by_key(key, w)

    def work(sel):
        sub = key[sel]
        order = np.argsort(sub, kind="stable")
        ks = sub[order]
        idx = np.nonzero(ks[1:] == ks[:-1])[0]
        if len(idx):
            keep = np.ones(len(idx), dtype=bool)
            after = idx + 2 < len(ks)
            keep[after] &= ks[np.minimum(idx + 2, len(ks) - 1)][after] != ks[idx][after]
            before = idx > 0
            keep[before] &= ks[np.maximum(idx - 1, 0)][before] != ks[idx][before]
            idx = idx[keep]
        return sel[order[idx]], sel[order[idx + 1]]

    res = _map(work, parts, w)
    if not res:
        empty = np.zeros(0, dtype=np.int64)
        return empty, empty
    return np.concatenate([r[0] for r in res]), np.concatenate([r[1] for r in res])


def signed_volume(verts, tris, workers=None):
    """Volume com sinal (mm³), somado em blocos de triângulos por várias threads."""
    v = np.asarray(verts, dtype=np.float64)
    t = np.asarray(tris, dtype=np.int64)
    w = _workers(workers, len(t))

    def part(span):
        lo, hi = span
        tt = t[lo:hi]
        a, b, c = v[tt[:, 0]], v[tt[:, 1]], v[tt[:, 2]]
        return float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum())

    spans = [(lo, min(len(t), lo + VOLUME_ROWS)) for lo in range(0, len(t), VOLUME_ROWS)]   # 0_47_9: blocos menores = menos RAM
    return sum(_map(part, spans, w)) / 6.0


def has_repeated(key, workers=None):
    """True se alguma chave aparece mais de uma vez (sem montar o resultado completo do np.unique)."""
    key = np.asarray(key).reshape(-1)
    w = _workers(workers, len(key))
    if w <= 1:
        from engine.mesh_utils import has_duplicates      # 0_28_17: np.unique(hash) era ~50x mais lento que ordenar
        return has_duplicates(key)
    parts = partition_by_key(key, w)

    def work(idx):
        s = np.sort(key[idx])
        return bool((s[1:] == s[:-1]).any())

    return any(_map(work, parts, w))


def first_rows(a, workers=None):
    """
    Índices (em ordem crescente) da PRIMEIRA ocorrência de cada linha distinta de uma matriz de inteiros (N, k).
    Substitui `unique_rows(a)[0]` + sort quando só interessa quem fica.
    """
    from engine.mesh_utils import unique_rows
    a = np.asarray(a)
    if a.ndim != 2 or len(a) < PAR_MIN_ELEMENTS or a.shape[1] == 0:
        first = unique_rows(a)[0]
        first.sort()
        return first
    lo = a.min(axis=0).astype(np.int64)
    span = [int(x) + 1 for x in (a.max(axis=0).astype(np.int64) - lo)]
    total = 1
    for s in span:
        total *= s
    if total >= (1 << 62):
        first = unique_rows(a)[0]
        first.sort()
        return first
    key = np.zeros(len(a), dtype=np.int64)
    for col in range(a.shape[1]):
        key *= span[col]
        key += a[:, col].astype(np.int64) - lo[col]
    _u, first = par_unique(key, return_index=True, workers=workers)
    first.sort()
    return first


def argsort_stable(key, workers=None):
    """Igual a np.argsort(key, kind="stable") (mesmos índices), com a ordenação dividida em faixas em várias threads."""
    key = np.asarray(key).reshape(-1)
    w = _workers(workers, len(key))
    if w <= 1:
        return np.argsort(key, kind="stable")
    parts = partition_by_key(key, w)          # faixas em ordem de chave; índices crescentes dentro da faixa => estável
    res = _map(lambda idx: idx[np.argsort(key[idx], kind="stable")], parts, w)
    return np.concatenate(res)


# ---------------------------------------------------------------------------
# 0_47_13: medidas por triângulo em vários núcleos (usadas na correção de malha)
# ---------------------------------------------------------------------------

def _blocks(func, rows):
    from engine.parallel import parallel_blocks
    parallel_blocks(func, [(lo, min(rows, lo + VOLUME_ROWS)) for lo in range(0, rows, VOLUME_ROWS)])


def triangle_area2(v, t):
    """|(b-a) x (c-a)| de cada triângulo (2x a área), em blocos."""
    out = np.empty(len(t))

    def work(span):
        lo, hi = span
        tt = t[lo:hi]
        a = v[tt[:, 0]]
        out[lo:hi] = np.linalg.norm(np.cross(v[tt[:, 1]] - a, v[tt[:, 2]] - a), axis=1)

    _blocks(work, len(t))
    return out


def sort_each_row(t):
    """np.sort(t, axis=1), em blocos."""
    t = np.asarray(t)
    out = np.empty_like(t)

    def work(span):
        lo, hi = span
        out[lo:hi] = np.sort(t[lo:hi], axis=1)

    _blocks(work, len(t))
    return out


def quantize(v, tol):
    """np.round(v / tol) em inteiros, em blocos."""
    out = np.empty(v.shape, dtype=np.int64)

    def work(span):
        lo, hi = span
        out[lo:hi] = np.round(v[lo:hi] / tol).astype(np.int64)

    _blocks(work, len(v))
    return out


# ---------------------------------------------------------------------------
# 0_29_26: soma por grupo e contagem de arestas em vários núcleos
# ---------------------------------------------------------------------------

class GroupSum:
    """
    Igual a np.bincount(target, weights=values, minlength=count), com o `target` fixo e a soma dividida entre threads
    (o np.bincount segura o GIL, então não paraleliza). Cada grupo é somado por inteiro numa única thread e sempre na
    mesma ordem: o resultado é o mesmo com qualquer número de núcleos.
    """

    def __init__(self, target, count, workers=None):
        target = np.asarray(target).reshape(-1)
        self.count = int(count)
        self.workers = _workers(workers, len(target))
        self.order = argsort_stable(target, self.workers)
        ordered = target[self.order]
        self.ptr = np.searchsorted(ordered, np.arange(self.count + 1))
        self.spans = block_ranges(self.count, self.workers)

    def __call__(self, values):
        values = np.asarray(values).reshape(-1)
        out = np.zeros(self.count, dtype=np.float64)

        def part(span):
            lo, hi = span
            ptr = self.ptr[lo:hi + 1]
            a, b = int(ptr[0]), int(ptr[-1])
            if a == b:
                return
            used = np.flatnonzero(ptr[1:] > ptr[:-1])            # reduceat não aceita grupo vazio
            picked = values[self.order[a:b]].astype(np.float64)
            out[lo + used] = np.add.reduceat(picked, ptr[used] - a)

        _map(part, self.spans, self.workers)
        return out


def edge_counts(tris, directed=False, workers=None):
    """
    (arestas abertas, arestas em 3+ faces) de uma malha; directed=True soma às não-manifold as arestas repetidas no MESMO
    sentido (igual a engine.mesh_utils.edge_report). As chaves são separadas em faixas e cada faixa é ordenada e contada
    por uma thread: chaves iguais caem sempre na mesma faixa, então a contagem é exata.
    """
    t = np.asarray(tris)
    n = len(t)
    if n == 0:
        return 0, 0
    base = np.int64(int(t.max()) + 1)
    w = _workers(workers, 3 * n)
    keys = np.empty(3 * n, dtype=np.int64)

    def build(one_way):
        for col, (i, j) in enumerate(((0, 1), (1, 2), (2, 0))):
            def fill(span, col=col, i=i, j=j):
                lo, hi = span
                a, b = t[lo:hi, i].astype(np.int64), t[lo:hi, j].astype(np.int64)
                if not one_way:
                    a, b = np.minimum(a, b), np.maximum(a, b)
                keys[col * n + lo:col * n + hi] = a * base + b
            _map(fill, block_ranges(n, w), w)

    def count():
        if w <= 1:
            ranges = [(None, None)]
        else:
            sample = np.sort(keys[::max(1, len(keys) // SAMPLE_SIZE)])
            cuts = np.unique(sample[np.linspace(0, len(sample), w * 2 + 1)[1:-1].astype(np.int64)])
            edges = [None] + list(cuts) + [None]
            ranges = list(zip(edges[:-1], edges[1:]))

        def part(limits):
            low, high = limits
            if low is None and high is None:
                s = keys.copy()
            else:
                mask = keys >= low if low is not None else np.ones(len(keys), dtype=bool)
                if high is not None:
                    mask &= keys < high
                s = keys[mask]
                del mask
            s.sort()
            starts = np.flatnonzero(np.concatenate([[True], s[1:] != s[:-1], [True]])) if len(s) else np.zeros(1, np.int64)
            sizes = np.diff(starts)
            return (int(np.count_nonzero(sizes == 1)), int(np.count_nonzero(sizes > 2)),
                    int(np.count_nonzero(sizes > 1)))

        res = _map(part, ranges, w)
        return [sum(r[k] for r in res) for k in range(3)]

    build(False)
    open_edges, triple, _ = count()
    bad = triple
    if directed:
        build(True)
        bad += count()[2]
    return open_edges, bad


def _block_concurrency(workers, parts, edges_per_block):
    """Quantas faixas cabem ao mesmo tempo: até 1 por núcleo, sem invadir o piso de RAM livre do computador."""
    from engine import resource_guard
    from engine.parallel import resolve_workers
    wanted = min(resolve_workers(workers), parts)
    free = resource_guard.available_ram_bytes()
    if free is not None:
        per_range = int(edges_per_block) * 48          # chaves + cópias da concatenação + máscaras de uma faixa
        wanted = min(wanted, int((free - resource_guard.min_free_ram_bytes()) // per_range))
    return max(1, wanted)


def edge_counts_blocks(tris, directed=False, edges_per_block=1_500_000, workers=None):
    """
    Mesmo resultado de edge_counts, com RAM fixa (0_47_9): as arestas são separadas pela faixa do menor vértice (cópias
    iguais caem sempre na mesma faixa) e cada faixa é montada, ordenada e contada separadamente.
    0_47_12: uma faixa por núcleo ao mesmo tempo (menos se a RAM livre não comportar); o resultado não muda.
    """
    t = np.asarray(tris)
    n = len(t)
    if n == 0:
        return 0, 0
    base = np.int64(int(t.max()) + 1)
    parts = max(1, -(-3 * n // int(edges_per_block)))
    sample = np.sort(t[::max(1, n // SAMPLE_SIZE)].min(axis=1))
    cuts = np.unique(sample[np.linspace(0, len(sample) - 1, parts + 1)[1:-1].astype(np.int64)])
    limits = [0] + [int(c) for c in cuts] + [int(base)]

    def repeats(chunks):
        s = np.concatenate(chunks)
        chunks.clear()
        s.sort()
        starts = np.flatnonzero(np.concatenate([[True], s[1:] != s[:-1], [True]])) if len(s) else np.zeros(1, np.int64)
        return np.diff(starts)

    def count_range(bounds):
        low, high = bounds
        plain, oriented = [], []
        for start in range(0, n, VOLUME_ROWS):
            block = np.asarray(t[start:start + VOLUME_ROWS])
            for i, j in ((0, 1), (1, 2), (2, 0)):
                a, b = block[:, i].astype(np.int64), block[:, j].astype(np.int64)
                lo = np.minimum(a, b)
                mine = (lo >= low) & (lo < high)
                plain.append(lo[mine] * base + np.maximum(a, b)[mine])
                if directed:
                    oriented.append(a[mine] * base + b[mine])
        sizes = repeats(plain)
        opened = int(np.count_nonzero(sizes == 1))
        wrong = int(np.count_nonzero(sizes > 2))
        del sizes
        if directed:
            wrong += int(np.count_nonzero(repeats(oriented) > 1))
        return opened, wrong

    ranges = list(zip(limits[:-1], limits[1:]))
    res = _map(count_range, ranges, _block_concurrency(workers, len(ranges), edges_per_block))
    return sum(r[0] for r in res), sum(r[1] for r in res)
