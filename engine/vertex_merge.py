"""
União de vértices por proximidade (equivalente ao "Merge by Distance" do Blender), segura para texturização.

Substitui o algoritmo antigo (pares a menos de `tol` -> componentes conexas -> média das posições), que:
  - encadeava: A~B, B~C, C~D juntava A e D mesmo muito distantes. Em relevo fino de textura isso derrubava
    uma região inteira num vértice só (a textura sumia / a malha travava com tolerância acima de ~0,04 mm);
  - deslocava a geometria (média das posições);
  - não tinha validação nem volta atrás.

Como funciona (ver `merge_by_distance`):

  1. busca espacial (cKDTree) -> pares a menos de `tol` em distância euclidiana 3D real, confirmada por vértice;
  2. proteções por par: (a) detalhe: a distância precisa ser pequena frente ao tamanho local da malha (aresta
     média do vértice), então relevo fino e cantos de detalhe não colapsam; (b) paredes opostas: vértices com
     normais contrárias (superfícies só próximas no espaço, ex.: parede fina) não se unem, a menos que
     compartilhem uma aresta;
  3. grupos em ESTRELA: vértices em ordem determinística de prioridade (mais vizinhos primeiro, depois menor
     índice). Cada vértice ainda livre vira REPRESENTANTE e recolhe só os vizinhos livres dele (a menos de `tol`
     DELE). Nunca há encadeamento: todo membro fica a no máximo `tol` do representante (diâmetro do grupo <= 2*tol);
  4. o representante mantém a posição ORIGINAL (nada é calculado por média);
  5. proteção contra dobras: se unir inverteria a normal de uma face que sobrevive, os vértices dela saem do
     grupo (a união daquela parte é desfeita);
  6. faces remapeadas; faces degeneradas (índice repetido ou área ~0) e repetidas removidas; vértices sem uso
     removidos;
  7. validação (malha vazia, índices, perda excessiva de faces, caixa envolvente, arestas não manifold novas);
     se falhar, devolve a malha ORIGINAL e o motivo.
"""

from dataclasses import dataclass, field

import numpy as np
from engine.mesh_utils import sorted_unique

# --- limites de proteção -----------------------------------------------------------------------------------------
DETAIL_RATIO = 0.5              # distância do par <= 50% do tamanho local (aresta média) do menor dos dois vértices
OPPOSING_NORMAL_DOT = -0.5      # normais com produto escalar abaixo disso = paredes opostas (não unir)
MAX_PAIRS = 8_000_000           # acima disso a tolerância está grande demais para a malha: cancela
MAX_FACE_LOSS_FRACTION = 0.10   # perder mais que 10% das faces cancela a união ...
MIN_FACE_LOSS_ABS = 32          # ... mas só se forem pelo menos tantas faces (malhas minúsculas não disparam)
BBOX_SHRINK_TOL_FACTOR = 2.0    # caixa envolvente pode mudar até 2*tol em cada lado
NONMANIFOLD_SLACK_FRACTION = 0.001   # arestas não manifold novas toleradas: 0,1% das faces (mínimo 16)
FOLD_MAX_PASSES = 8
AREA2_EPS = 1e-14


@dataclass
class MergeResult:
    """Resultado de `merge_by_distance`. Em caso de falha `ok` é False e verts/tris são os ORIGINAIS."""
    verts: np.ndarray
    tris: np.ndarray
    ok: bool = True
    merged: int = 0                 # vértices que deixaram de existir por terem sido unidos
    removed_faces: int = 0          # faces degeneradas/repetidas removidas pela união
    groups: int = 0                 # grupos com 2+ vértices
    blocked_detail: int = 0         # pares barrados pela proteção de detalhe
    blocked_opposing: int = 0       # pares barrados pela proteção de paredes opostas
    folds_undone: int = 0           # vértices tirados dos grupos para não dobrar faces
    reason: str = ""                # motivo, se cancelado
    log: list = field(default_factory=list)


# ------------------------------------------------------------------------------------------------------------------
# utilidades
# ------------------------------------------------------------------------------------------------------------------

def _mark(n, t):
    mark = np.zeros(n, dtype=bool)
    if len(t):
        mark[np.asarray(t).ravel()] = True
    return mark


def _face_normals(v, t):
    return np.cross(v[t[:, 1]] - v[t[:, 0]], v[t[:, 2]] - v[t[:, 0]])


def _local_size(v, t, n):
    """Aresta média incidente em cada vértice (0 onde o vértice não é usado)."""
    e0 = np.concatenate([t[:, 0], t[:, 1], t[:, 2]])
    e1 = np.concatenate([t[:, 1], t[:, 2], t[:, 0]])
    length = np.linalg.norm(v[e0] - v[e1], axis=1)
    total = np.bincount(e0, weights=length, minlength=n) + np.bincount(e1, weights=length, minlength=n)
    count = np.bincount(e0, minlength=n) + np.bincount(e1, minlength=n)
    return np.divide(total, count, out=np.zeros(n), where=count > 0)


def _vertex_normals(v, t, n):
    """Normal média por área, normalizada (zero onde indefinida)."""
    fn = _face_normals(v, t)
    out = np.zeros((n, 3))
    for k in range(3):
        for axis in range(3):
            out[:, axis] += np.bincount(t[:, k], weights=fn[:, axis], minlength=n)
    length = np.linalg.norm(out, axis=1)
    np.divide(out, length[:, None], out=out, where=length[:, None] > 0)
    return out


def _edge_keys(t, n):
    e = np.concatenate([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]], axis=0)
    lo, hi = e.min(axis=1), e.max(axis=1)
    return lo.astype(np.int64) * n + hi


def _drop_duplicate_faces(t):
    if not len(t):
        return t, 0
    from engine.par_mesh import first_rows           # 0_28_14: várias threads
    from engine.par_mesh import sort_each_row
    first = first_rows(sort_each_row(t))
    return t[first], len(t) - len(first)


# ------------------------------------------------------------------------------------------------------------------
# etapas 1 a 5: plano de união
# ------------------------------------------------------------------------------------------------------------------

def plan_merge(v, t, tol, scope_tris=None, detail_ratio=DETAIL_RATIO, protect_opposing=True, max_pairs=MAX_PAIRS):
    """
    Calcula o remapeamento de vértices (nenhuma malha é alterada aqui).

    v, t        : malha completa (float64 (N,3), int64 (M,3)).
    scope_tris  : índices (ou máscara) dos triângulos cujos vértices PODEM ser unidos; None = todos.
                  Só os vértices desses triângulos entram na busca (união isolada em área de trabalho).
    Devolve (rep, stats) onde rep[i] é o representante de i (rep[i] == i: não muda), ou (None, stats) com
    stats["reason"] se a tolerância gerou pares demais.
    """
    n = len(v)
    stats = dict(blocked_detail=0, blocked_opposing=0, folds_undone=0, groups=0, reason="")
    rep = np.arange(n, dtype=np.int64)
    if n < 2 or len(t) == 0 or not (tol > 0.0):
        return rep, stats

    if scope_tris is None:
        tw = t
    else:
        tw = t[np.asarray(scope_tris)]
    if not len(tw):
        return rep, stats

    finite = np.isfinite(v).all(axis=1)
    ids = np.nonzero(_mark(n, tw) & finite)[0]
    if len(ids) < 2:
        return rep, stats

    from scipy.spatial import cKDTree

    # 0_47_13: árvore sem balanceamento monta bem mais rápido (a montagem usa um núcleo só) e acha os mesmos pares
    tree = cKDTree(v[ids], balanced_tree=False, compact_nodes=False)
    # 0_28_10: CONTA os pares antes de gerá-los (count_neighbors não aloca a lista). Antes o limite só era conferido depois
    # de query_pairs ter montado todos os pares: com tolerância grande numa malha densa isso consumia GB e minutos
    # em um núcleo só para então cancelar.
    # 0_28_14: count_neighbors segura o GIL (um núcleo só); query_ball_point(return_length=True) conta em paralelo
    # (workers) sem montar listas.
    from engine.parallel import resolve_workers
    ordered = int(np.sum(tree.query_ball_point(tree.data, float(tol), workers=resolve_workers(None), return_length=True),
                         dtype=np.int64))
    n_pairs = max(0, (ordered - len(ids)) // 2)               # remove os pares de cada vértice consigo mesmo
    if n_pairs == 0:
        return rep, stats
    if n_pairs > max_pairs:
        stats["reason"] = (f"a tolerância de {tol:g} mm gerou {n_pairs} pares de vértices próximos "
                           f"(limite {max_pairs}): grande demais para esta malha")
        return None, stats
    pairs = tree.query_pairs(r=float(tol), output_type="ndarray")
    if len(pairs) == 0:
        return rep, stats
    a, b = ids[pairs[:, 0]], ids[pairs[:, 1]]
    del pairs

    # (2a) proteção de detalhe: a distância tem de ser pequena frente ao tamanho local da malha
    keep = np.ones(len(a), dtype=bool)
    if detail_ratio:
        local = _local_size(v, tw, n)
        dist = np.linalg.norm(v[a] - v[b], axis=1)
        too_big = dist > float(detail_ratio) * np.minimum(local[a], local[b])
        stats["blocked_detail"] = int(too_big.sum())
        keep &= ~too_big

    # (2b) proteção de paredes opostas: normais contrárias só se unem se compartilham uma aresta
    if protect_opposing and keep.any():
        nrm = _vertex_normals(v, tw, n)
        cand = np.nonzero(keep)[0]
        dots = np.einsum("ij,ij->i", nrm[a[cand]], nrm[b[cand]])
        opposed = cand[dots < OPPOSING_NORMAL_DOT]
        if len(opposed):
            edges = sorted_unique(_edge_keys(tw, n))
            lo, hi = np.minimum(a[opposed], b[opposed]), np.maximum(a[opposed], b[opposed])
            adjacent = np.isin(lo.astype(np.int64) * n + hi, edges)
            blocked = opposed[~adjacent]
            stats["blocked_opposing"] = int(len(blocked))
            keep[blocked] = False

    a, b = a[keep], b[keep]
    if len(a) == 0:
        return rep, stats

    # (3) grupos em estrela, ordem determinística (mais vizinhos primeiro, depois menor índice)
    src = np.concatenate([a, b])
    dst = np.concatenate([b, a])
    order_edges = np.argsort(src, kind="stable")
    dst = dst[order_edges]
    deg = np.bincount(src, minlength=n)
    indptr = np.concatenate([[0], np.cumsum(deg)])
    cand = np.nonzero(deg)[0]
    order = cand[np.lexsort((cand, -deg[cand]))]

    taken = np.zeros(n, dtype=bool)
    for s in order.tolist():
        if taken[s]:
            continue
        taken[s] = True
        nb = dst[indptr[s]:indptr[s + 1]]
        free = nb[~taken[nb]]
        if len(free):
            rep[free] = s
            taken[free] = True

    # (5) proteção contra dobras: união que inverteria a normal de uma face que sobrevive é desfeita nela
    cand_mask = _mark(n, np.nonzero(rep != np.arange(n))[0]) | _mark(n, rep[rep != np.arange(n)])
    faces = np.nonzero(cand_mask[t].any(axis=1))[0]
    if len(faces):
        tf = t[faces]
        n0 = _face_normals(v, tf)
        big = np.einsum("ij,ij->i", n0, n0) > float(tol) ** 4        # só faces maiores que ~tol² contam
        for _ in range(FOLD_MAX_PASSES):
            moved = rep != np.arange(n)
            nt = rep[tf]
            alive = (nt[:, 0] != nt[:, 1]) & (nt[:, 1] != nt[:, 2]) & (nt[:, 0] != nt[:, 2])
            n1 = _face_normals(v, nt)
            flipped = alive & big & (np.einsum("ij,ij->i", n0, n1) < 0.0)
            if not flipped.any():
                break
            bad = sorted_unique(tf[flipped].ravel())
            bad = bad[moved[bad]]
            if not len(bad):
                break
            rep[bad] = bad
            stats["folds_undone"] += int(len(bad))

    moved = rep != np.arange(n)
    stats["groups"] = int(len(sorted_unique(rep[moved]))) if moved.any() else 0
    return rep, stats


# ------------------------------------------------------------------------------------------------------------------
# etapas 6 e 7: aplicação e validação
# ------------------------------------------------------------------------------------------------------------------

def _validate(v0, t0, v1, t1, tol, check_edges=True):
    """Devolve '' se a malha resultante é aceitável, senão o motivo."""
    if len(t1) == 0:
        return "a malha ficou vazia"
    if t1.min() < 0 or t1.max() >= len(v1):
        return "índices de vértice inválidos"
    if not np.isfinite(v1).all():
        return "coordenadas inválidas (NaN/inf)"
    lost = len(t0) - len(t1)
    if lost > MAX_FACE_LOSS_FRACTION * len(t0) and lost > MIN_FACE_LOSS_ABS:
        return f"perda excessiva de faces ({lost} de {len(t0)})"
    slack = BBOX_SHRINK_TOL_FACTOR * float(tol) + 1e-9
    if (np.abs(v1.min(axis=0) - v0.min(axis=0)) > slack).any() or (np.abs(v1.max(axis=0) - v0.max(axis=0)) > slack).any():
        return "as dimensões (caixa envolvente) da malha mudaram além da tolerância"
    if check_edges:
        from engine.mesh_utils import edge_report
        _o0, bad0 = edge_report(t0)
        _o1, bad1 = edge_report(t1)
        if bad1 > bad0 + max(16, int(NONMANIFOLD_SLACK_FRACTION * len(t0))):
            return f"a união criou arestas não manifold ({bad1 - bad0} novas)"
    return ""


def merge_by_distance(verts, tris, tol, detail_ratio=DETAIL_RATIO, protect_opposing=True, validate=True,
                      max_pairs=MAX_PAIRS):
    """
    Une vértices a menos de `tol` mm (distância euclidiana 3D) de forma segura. Ver o docstring do módulo.
    Devolve MergeResult; se a união for cancelada (`ok` False) verts/tris são os da entrada, sem alteração.
    """
    v = np.asarray(verts, dtype=np.float64)
    t = np.asarray(tris, dtype=np.int64)
    res = MergeResult(verts=v, tris=t)
    if len(v) == 0 or len(t) == 0 or not (tol > 0.0):
        return res

    rep, stats = plan_merge(v, t, tol, None, detail_ratio, protect_opposing, max_pairs)
    res.blocked_detail, res.blocked_opposing = stats["blocked_detail"], stats["blocked_opposing"]
    res.folds_undone = stats["folds_undone"]
    if rep is None:
        res.ok, res.reason = False, stats["reason"]
        return res
    moved = rep != np.arange(len(v))
    if not moved.any():
        return res

    new_t = rep[t]
    ok = (new_t[:, 0] != new_t[:, 1]) & (new_t[:, 1] != new_t[:, 2]) & (new_t[:, 0] != new_t[:, 2])
    new_t = new_t[ok]
    from engine.par_mesh import triangle_area2
    area2 = triangle_area2(v, new_t)
    new_t = new_t[area2 > AREA2_EPS]
    new_t, _dup = _drop_duplicate_faces(new_t)

    used = sorted_unique(new_t)
    remap = -np.ones(len(v), dtype=np.int64)
    remap[used] = np.arange(len(used))
    out_v, out_t = v[used], remap[new_t]

    if validate:
        reason = _validate(v, t, out_v, out_t, tol)
        if reason:
            res.ok, res.reason = False, reason
            return res

    res.verts, res.tris = out_v, out_t
    res.merged = int(moved.sum())
    res.groups = stats["groups"]
    res.removed_faces = len(t) - len(out_t)
    return res


# ------------------------------------------------------------------------------------------------------------------
# versão para a área de trabalho (correção isolada na região texturizada)
# ------------------------------------------------------------------------------------------------------------------

def merge_in_region(v, t, alive, work, tol, detail_ratio=DETAIL_RATIO, protect_opposing=True, max_pairs=MAX_PAIRS):
    """
    União isolada: só vértices dos triângulos vivos da área de trabalho (`work`) são candidatos. Os vértices
    mantêm a posição original (as faces de fora só trocam o índice dos vértices da costura, deslocamento <= tol).

    v, t  : malha completa; `t` NÃO é alterada aqui.
    alive : máscara dos triângulos ainda existentes; work: máscara da área de trabalho.
    Devolve (t_novo, alive_novo, MergeResult) com `t_novo`/`alive_novo` já aplicados, ou (t, alive, res) com
    res.ok False se a união foi cancelada (nada muda). `res.verts`/`res.tris` não são usados neste modo.
    """
    res = MergeResult(verts=v, tris=t)
    scope = np.nonzero(alive & work)[0]
    if len(scope) == 0 or not (tol > 0.0):
        return t, alive, res
    rep, stats = plan_merge(v, t, tol, scope, detail_ratio, protect_opposing, max_pairs)
    res.blocked_detail, res.blocked_opposing = stats["blocked_detail"], stats["blocked_opposing"]
    res.folds_undone = stats["folds_undone"]
    if rep is None:
        res.ok, res.reason = False, stats["reason"]
        return t, alive, res
    n = len(v)
    moved = rep != np.arange(n)
    if not moved.any():
        return t, alive, res

    touched = np.nonzero(moved[t].any(axis=1) & alive)[0]
    new_t = t.copy()
    new_t[touched] = rep[t[touched]]
    tt = new_t[touched]
    bad = (tt[:, 0] == tt[:, 1]) | (tt[:, 1] == tt[:, 2]) | (tt[:, 0] == tt[:, 2])
    good = ~bad
    if good.any():
        bad[np.nonzero(good)[0][np.linalg.norm(_face_normals(v, tt[good]), axis=1) <= AREA2_EPS]] = True
    new_alive = alive.copy()
    new_alive[touched[bad]] = False

    lost = int(bad.sum())
    survivors = int(new_alive[work].sum()) if work.any() else 0
    work_total = int(alive[work].sum())
    reason = ""
    if survivors == 0 and work_total:
        reason = "a área de trabalho ficou vazia"
    elif lost > MAX_FACE_LOSS_FRACTION * max(work_total, 1) and lost > MIN_FACE_LOSS_ABS:
        reason = f"perda excessiva de faces na área de trabalho ({lost} de {work_total})"
    if reason:
        res.ok, res.reason = False, reason
        return t, alive, res

    res.merged = int(moved.sum())
    res.groups = stats["groups"]
    res.removed_faces = lost
    return new_t, new_alive, res
