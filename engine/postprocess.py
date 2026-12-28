"""
Pós-processamento da malha final no motor Python (numpy puro).

Controlado pelas 3 caixas do diálogo de exportação:

    repair          "Consertar malha": solda vértices, remove triângulos repetidos
                    e fecha buracos pequenos
    remove_bad      "Remover vértices/arestas/faces ruins": coordenadas inválidas
                    (NaN/inf), triângulos degenerados e vértices órfãos
    recalc_normals  "Recalcular normais": orientação consistente em toda a malha
                    e voltada para FORA
    weld_close      "Unir vértices e faces a menos de X mm" (padrão ligado; X editável, padrão 0,03 mm).
                    Algoritmo em engine/vertex_merge.py (grupos em estrela, sem encadeamento, posição original,
                    proteções de detalhe/paredes opostas/dobras, validação e volta atrás se a malha ficar inválida)
"""

from collections import deque

import numpy as np

from engine.mesh_utils import (clean_mesh, edge_report, has_duplicates, orient_outward, signed_volume, sorted_unique,
                               unique_rows)
from engine.vertex_merge import merge_by_distance, merge_in_region

WELD_CLOSE_TOL_MM = 0.03       # vértices a menos disso são fundidos (opção "Unir vértices e faces")
MAX_HOLE_EDGES = 12          # buracos maiores que isso não são fechados automaticamente


def _drop_invalid(verts, tris):
    v = np.asarray(verts, dtype=np.float64)
    t = np.asarray(tris, dtype=np.int64)
    finite = np.isfinite(v).all(axis=1)
    if not finite.all():
        t = t[finite[t].all(axis=1)]
    n_before = len(t)
    ok = (t[:, 0] != t[:, 1]) & (t[:, 1] != t[:, 2]) & (t[:, 0] != t[:, 2])
    t = t[ok]
    from engine import par_mesh
    t = t[par_mesh.triangle_area2(v, t) > 1e-14]
    used = sorted_unique(t)
    remap = -np.ones(len(v), dtype=np.int64)
    remap[used] = np.arange(len(used))
    return v[used], remap[t], (n_before - len(t)) + int((~finite).sum())


def _drop_duplicate_triangles(tris):
    from engine import par_mesh
    key = par_mesh.sort_each_row(tris)
    first = par_mesh.first_rows(key)               # 0_28_14: várias threads
    return tris[first], len(tris) - len(first)


def _boundary_loops(tris, max_len=None):
    """
    Laços de arestas abertas (cada aresta aparece uma vez, na direção em que existe).
    0_28_10: `max_len` (opcional) para de seguir um laço depois de tantas arestas: só os laços curtos interessam
    (fechar buracos pequenos) e o contorno da área texturizada pode ter milhares de arestas.
    """
    t = np.asarray(tris, dtype=np.int64)
    if len(t) == 0:
        return []
    e = np.concatenate([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]], axis=0)
    und = np.sort(e, axis=1)
    _first, inv = unique_rows(und)
    inv = np.asarray(inv).reshape(-1)
    counts = np.bincount(inv)
    open_edges = e[counts[inv] == 1]
    if len(open_edges) == 0:
        return []
    src = open_edges[:, 0]
    if has_duplicates(src):        # vértice com 2 saídas: ambíguo, não mexe
        return []
    nxt = dict(zip(src.tolist(), open_edges[:, 1].tolist()))
    limit = None if max_len is None else int(max_len) + 1
    loops, seen = [], set()
    for start in nxt:
        if start in seen:
            continue
        loop, cur, steps = [], start, 0
        while cur in nxt and cur not in seen:
            if limit is not None and steps >= limit:
                break
            seen.add(cur)
            loop.append(cur)
            cur = nxt[cur]
            steps += 1
        if cur == start and len(loop) >= 3:
            loops.append(loop)
    return loops


def fill_small_holes(verts, tris, max_edges=MAX_HOLE_EDGES):
    """Fecha buracos pequenos com um leque de triângulos. Devolve (tris, buracos_fechados)."""
    loops = [l for l in _boundary_loops(tris, max_len=max_edges) if len(l) <= max_edges]
    if not loops:
        return tris, 0
    new = []
    for loop in loops:
        # a aresta aberta a->b pertence a um triângulo; o fecho percorre o laço ao contrário
        rev = loop[::-1]
        for i in range(1, len(rev) - 1):
            new.append([rev[0], rev[i], rev[i + 1]])
    return np.vstack([tris, np.array(new, dtype=np.int64)]), len(loops)


def orientation_conflicts(tris):
    """
    0_28_17: True se ALGUMA aresta é percorrida duas vezes no mesmo sentido (= há vizinhos incoerentes). Numa malha
    coerente cada aresta direcionada a->b aparece uma única vez (a vizinha percorre b->a). Custa UMA ordenação de 3
    chaves por triângulo (~0,1 s em 2 M de triângulos) e dispensa o pareamento e o grafo de make_consistent quando
    tudo já está certo, que é o caso da malha que sai do Boolean (manifold3d). Falso positivo possível (aresta com 3+
    faces): só custa rodar o conserto completo à toa; nunca deixa um conflito passar.
    """
    t = np.asarray(tris, dtype=np.int64)
    if not len(t):
        return False
    n = int(t.max()) + 1
    keys = np.concatenate([t[:, 0] * n + t[:, 1], t[:, 1] * n + t[:, 2], t[:, 2] * n + t[:, 0]])
    from engine import par_mesh
    return par_mesh.has_repeated(keys)


def make_consistent(tris):
    """
    Inverte os triângulos necessários para que arestas vizinhas fiquem em sentidos
    opostos (orientação coerente). Devolve (tris, triângulos_invertidos).

    0_28_10: vetorizado (numpy + scipy.sparse.csgraph). A versão anterior montava um dicionário Python de arestas e
    andava face a face numa fila (~600 bytes e vários microssegundos por triângulo: minutos e GB em malha de milhões,
    sempre em um núcleo). Aqui: (1) as arestas compartilhadas por EXATAMENTE 2 faces ligam as faces; (2) cada ligação
    diz se as faces estão coerentes (sentidos opostos) ou não (mesmo sentido); (3) o grafo é duplicado (cada face tem o
    estado "como está" e "invertida") e as componentes conexas resolvem a paridade de todas as faces de uma vez;
    (4) em cada componente a face de MENOR índice fica como está (mesmo resultado do algoritmo antigo).
    """
    t = np.asarray(tris, dtype=np.int64).copy()
    n = len(t)
    if n == 0:
        return t, 0
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    from engine import par_mesh

    a = t.reshape(-1)                                   # meia-aresta h = 3*face + k vai de a[h] até b[h]
    b = t[:, [1, 2, 0]].reshape(-1)
    nv = int(t.max()) + 1
    key = np.minimum(a, b) * nv + np.maximum(a, b)
    # 0_28_14: o pareamento das meias-arestas (a ordenação de milhões de chaves) roda em várias threads
    # (engine/par_mesh.py); só arestas com exatamente 2 faces ligam as faces.
    h1, h2 = par_mesh.pair_half_edges(key)
    f1, f2 = h1 // 3, h2 // 3
    distinct = f1 != f2
    h1, h2, f1, f2 = h1[distinct], h2[distinct], f1[distinct], f2[distinct]
    if not len(f1):
        return t, 0
    conflict = a[h1] == a[h2]                           # mesmo sentido = vizinhos incoerentes
    if not conflict.any():                              # 0_28_17: tudo coerente = nada a inverter (pula grafo e componentes)
        return t, 0
    other0 = np.where(conflict, f2 + n, f2)             # (f,0) liga a (g,0) se coerentes, a (g,1) se não
    other1 = np.where(conflict, f2, f2 + n)             # (f,1) liga ao estado oposto
    graph2 = coo_matrix((np.ones(2 * len(f1), dtype=np.int8),
                         (np.concatenate([f1, f1 + n]), np.concatenate([other0, other1]))), shape=(2 * n, 2 * n))
    graph1 = coo_matrix((np.ones(len(f1), dtype=np.int8), (f1, f2)), shape=(n, n))
    if n >= par_mesh.PAR_MIN_ELEMENTS:               # os dois grafos são independentes: um em cada thread
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="ucd-mesh") as pool:
            fut2 = pool.submit(connected_components, graph2, False)
            fut1 = pool.submit(connected_components, graph1, False)
            (_c2, lab2), (_c1, comp) = fut2.result(), fut1.result()
    else:
        _c2, lab2 = connected_components(graph2, directed=False)
        _c1, comp = connected_components(graph1, directed=False)
    root_of_comp = np.empty(int(comp.max()) + 1, dtype=np.int64)       # face de menor índice de cada componente (O(n), sem ordenar)
    root_of_comp[comp[::-1]] = np.arange(n - 1, -1, -1)
    root = root_of_comp[comp]
    flipped = lab2[:n] != lab2[root]
    out = t.copy()
    out[flipped] = out[flipped][:, ::-1]
    return out, int(flipped.sum())


def make_consistent_reference(tris):
    """
    (0_28_10: versão ANTIGA, em Python puro com dicionários e fila; só para os testes compararem.)
    Inverte os triângulos necessários para que arestas vizinhas fiquem em sentidos
    opostos (orientação coerente). Devolve (tris, triângulos_invertidos).
    """
    t = np.asarray(tris, dtype=np.int64).copy()
    n = len(t)
    if n == 0:
        return t, 0
    edge_faces = {}
    for f in range(n):
        for k in range(3):
            a, b = int(t[f, k]), int(t[f, (k + 1) % 3])
            edge_faces.setdefault((min(a, b), max(a, b)), []).append(f)
    flipped = np.zeros(n, dtype=bool)
    visited = np.zeros(n, dtype=bool)

    def direction(f, a, b):
        """+1 se o triângulo f (com a inversão atual) percorre a->b."""
        row = t[f][::-1] if flipped[f] else t[f]
        for k in range(3):
            if int(row[k]) == a and int(row[(k + 1) % 3]) == b:
                return 1
        return -1

    for seed in range(n):
        if visited[seed]:
            continue
        visited[seed] = True
        queue = deque([seed])
        while queue:
            f = queue.popleft()
            for k in range(3):
                a, b = int(t[f, k]), int(t[f, (k + 1) % 3])
                faces = edge_faces[(min(a, b), max(a, b))]
                if len(faces) != 2:
                    continue
                g = faces[0] if faces[1] == f else faces[1]
                if visited[g]:
                    continue
                d_f = direction(f, a, b)
                d_g = direction(g, a, b)
                if d_f == d_g:           # mesma direção = vizinhos incoerentes
                    flipped[g] = True
                visited[g] = True
                queue.append(g)
    out = t.copy()
    out[flipped] = out[flipped][:, ::-1]
    return out, int(flipped.sum())


def weld_close_vertices(verts, tris, tol=WELD_CLOSE_TOL_MM):
    """
    Funde vértices a menos de `tol` mm (distância euclidiana real) e limpa o que sobra.
    Devolve (verts, tris, vertices_unidos, faces_removidas).

    Usa engine.vertex_merge.merge_by_distance (grupos em estrela com diâmetro limitado, representante com posição
    original, proteções e validação). Se a união ficar inválida (malha vazia, perda excessiva de faces...) devolve
    a malha ORIGINAL sem alteração (0, 0); para saber o motivo use merge_by_distance diretamente.
    """
    v = np.asarray(verts, dtype=np.float64)
    t = np.asarray(tris, dtype=np.int64)
    res = merge_by_distance(v, t, float(tol))
    if not res.ok:
        return v, t, 0, 0
    return res.verts, res.tris, res.merged, res.removed_faces


def _weld_log(res, tol):
    """Linhas de relatório de um MergeResult (iguais para a malha inteira e para a área isolada)."""
    out = []
    if not res.ok:
        out.append(f"pós-processamento: união de vértices a menos de {float(tol):g} mm CANCELADA "
                   f"(malha anterior mantida): {res.reason}")
        return out
    if res.merged or res.removed_faces:
        out.append(f"pós-processamento: {res.merged} vértice(s) a menos de {float(tol):g} mm unidos "
                   f"em {res.groups} grupo(s), {res.removed_faces} face(s) degenerada(s)/repetida(s) removidas")
    extra = []
    if res.blocked_detail:
        extra.append(f"{res.blocked_detail} par(es) preservados por serem detalhe da malha")
    if res.blocked_opposing:
        extra.append(f"{res.blocked_opposing} par(es) de paredes opostas não unidos")
    if res.folds_undone:
        extra.append(f"{res.folds_undone} vértice(s) fora do grupo para não dobrar faces")
    if extra:
        out.append("pós-processamento: proteção da união: " + "; ".join(extra))
    return out


class PostprocessCancelled(Exception):
    """O chamador pediu para parar (cancel_check devolveu True) entre dois passos da correção."""


def _step(progress, cancel_check, text):
    """0_28_10: avisa a etapa em andamento (a barra deixa de ficar parada) e respeita o cancelamento entre passos."""
    if cancel_check is not None and cancel_check():
        raise PostprocessCancelled(text)
    if progress is not None:
        try:
            progress(text)
        except Exception:  # noqa: BLE001 - o aviso nunca derruba a correção
            pass


def postprocess_mesh(verts, tris, repair=True, remove_bad=True, recalc_normals=True, weld_close=False,
                     weld_tol=WELD_CLOSE_TOL_MM, work_mask=None, progress=None, cancel_check=None):
    """
    Devolve (verts, tris, log) com os passos ligados aplicados nesta ordem.
    work_mask (0_46_7): máscara de triângulos; com ela a correção roda SÓ nessa área (postprocess_mesh_region).
    progress (0_28_10): callable(texto) chamado ao começar cada passo; cancel_check: callable() -> bool (levanta
    PostprocessCancelled entre passos).
    """
    if work_mask is not None:
        return postprocess_mesh_region(verts, tris, work_mask, repair=repair, remove_bad=remove_bad,
                                       recalc_normals=recalc_normals, weld_close=weld_close, weld_tol=weld_tol,
                                       progress=progress, cancel_check=cancel_check)
    log = []
    v = np.asarray(verts, dtype=np.float64)
    t = np.asarray(tris, dtype=np.int64)

    if remove_bad:
        _step(progress, cancel_check, "removendo faces inválidas (%d triângulos)" % len(t))
        v, t, dropped = _drop_invalid(v, t)
        if dropped:
            log.append(f"pós-processamento: {dropped} face(s)/vértice(s) inválidos removidos")

    if weld_close and len(t):
        _step(progress, cancel_check, "unindo vértices próximos (%d triângulos)" % len(t))
        try:
            res = merge_by_distance(v, t, float(weld_tol))
            log.extend(_weld_log(res, weld_tol))
            if res.ok:
                v, t = res.verts, res.tris
        except MemoryError:
            raise
        except Exception as exc:  # noqa: BLE001 - nunca derruba a exportação
            log.append(f"pós-processamento: união de vértices próximos ignorada ({exc})")

    if repair:
        _step(progress, cancel_check, "soldando vértices e removendo faces repetidas")
        n_v = len(v)
        v, t = clean_mesh(v, t, tol=1e-6)
        t, dup = _drop_duplicate_triangles(t)
        if n_v != len(v) or dup:
            log.append(f"pós-processamento: malha consertada ({n_v - len(v)} vértices soldados, {dup} faces repetidas)")
        _step(progress, cancel_check, "procurando buracos pequenos")
        open_edges, _bad = edge_report(t)
        if open_edges:
            t2, holes = fill_small_holes(v, t)
            if holes and edge_report(t2)[0] < open_edges:
                t = t2
                log.append(f"pós-processamento: {holes} buraco(s) pequeno(s) fechado(s)")

    if recalc_normals and len(t):
        _step(progress, cancel_check, "ajustando a orientação das normais")
        flipped = 0
        if orientation_conflicts(t):        # 0_28_17: malha já coerente (o normal) não paga pareamento nem grafo
            t, flipped = make_consistent(t)
        v, t = orient_outward(v, t)
        if flipped:
            log.append(f"pós-processamento: {flipped} normal(is) invertida(s) para ficar coerente")

    return v, t, log


# ---------------------------------------------------------------------------
# 0_46_7: correção de malha ISOLADA na área texturizada
# ---------------------------------------------------------------------------

def _tri_defects(v, t):
    """Máscara dos triângulos inválidos: coordenada não finita, vértice repetido ou área ~0."""
    if not len(t):
        return np.zeros(0, dtype=bool)
    finite = np.isfinite(v).all(axis=1)
    bad = ~finite[t].all(axis=1)
    bad |= (t[:, 0] == t[:, 1]) | (t[:, 1] == t[:, 2]) | (t[:, 0] == t[:, 2])
    ok = ~bad
    from engine import par_mesh
    area2 = par_mesh.triangle_area2(v, t[ok])
    bad[np.nonzero(ok)[0][area2 <= 1e-14]] = True
    return bad


def _mark_vertices(n, t):
    mark = np.zeros(n, dtype=bool)
    if len(t):
        mark[np.asarray(t).ravel()] = True
    return mark


def _interface_flip_needed(work_t, rest_t, seam):
    """True se a área de trabalho ficou com a orientação contrária à do resto (arestas da costura no mesmo sentido)."""
    if not len(work_t) or not len(rest_t):
        return False

    def seam_edges(t):
        out = []
        for i, j in ((0, 1), (1, 2), (2, 0)):
            ok = seam[t[:, i]] & seam[t[:, j]]
            if ok.any():
                out.append(np.stack([t[ok, i], t[ok, j]], axis=1))
        return np.concatenate(out) if out else np.zeros((0, 2), dtype=np.int64)

    w, r = seam_edges(work_t), seam_edges(rest_t)
    if not len(w) or not len(r):
        return False
    n = int(max(w.max(), r.max())) + 1
    wk = w[:, 0] * n + w[:, 1]
    rk_same = r[:, 0] * n + r[:, 1]
    rk_opposite = r[:, 1] * n + r[:, 0]
    coherent = int(np.isin(wk, rk_opposite).sum())
    incoherent = int(np.isin(wk, rk_same).sum())
    return incoherent > coherent


def postprocess_mesh_region(verts, tris, work, repair=True, remove_bad=True, recalc_normals=True, weld_close=False,
                            weld_tol=WELD_CLOSE_TOL_MM, progress=None, cancel_check=None):
    """
    Mesma correção de postprocess_mesh, mas SÓ na área de trabalho `work` (máscara de triângulos: a região que vai ser
    texturizada + o anel de contorno). Os triângulos de fora não são lidos além do necessário para a costura e nunca
    são alterados: nada de tabelas de arestas, soldagem por vizinhança ou BFS sobre a malha inteira.
    Devolve (verts, tris, log).
    """
    log = []
    v = np.array(verts, dtype=np.float64, copy=True)
    t = np.asarray(tris, dtype=np.int64)
    work = np.asarray(work, dtype=bool)
    n = len(v)
    alive = np.ones(len(t), dtype=bool)
    widx = np.nonzero(work)[0]
    log.append(f"pós-processamento: correção isolada em {len(widx)} de {len(t)} triângulos (áreas texturizadas)")

    if remove_bad and len(widx):
        _step(progress, cancel_check, "removendo faces inválidas na área texturizada")
        bad = _tri_defects(v, t[widx])
        if bad.any():
            alive[widx[bad]] = False
            log.append(f"pós-processamento: {int(bad.sum())} face(s) inválidas removidas")

    if weld_close and len(widx):
        _step(progress, cancel_check, "unindo vértices próximos na área texturizada (%d triângulos)" % len(widx))
        try:
            t, alive, res = merge_in_region(v, t, alive, work, float(weld_tol))
            log.extend(_weld_log(res, weld_tol))
        except MemoryError:
            raise
        except Exception as exc:  # noqa: BLE001 - nunca derruba a exportação
            log.append(f"pós-processamento: união de vértices próximos ignorada ({exc})")

    widx = widx[alive[widx]]
    rest_idx = np.nonzero(alive & ~work)[0]
    seam = _mark_vertices(n, t[widx]) & _mark_vertices(n, t[rest_idx])        # vértices que tocam a área e o resto

    if repair and len(widx):
        _step(progress, cancel_check, "removendo faces repetidas e fechando buracos na área texturizada")
        from engine import par_mesh
        key = par_mesh.sort_each_row(t[widx])
        first = par_mesh.first_rows(key)           # 0_28_14: várias threads
        if len(first) != len(widx):
            drop = np.setdiff1d(np.arange(len(widx)), first)
            alive[widx[drop]] = False
            widx = widx[alive[widx]]
            log.append(f"pós-processamento: {len(drop)} face(s) repetida(s) removidas na área texturizada")
        extra = np.zeros((0, 3), dtype=np.int64)
        loops = [lp for lp in _boundary_loops(t[widx], max_len=MAX_HOLE_EDGES) if len(lp) <= MAX_HOLE_EDGES and not seam[lp].any()]
        if loops:
            new = []
            for lp in loops:
                rev = lp[::-1]
                new += [[rev[0], rev[i], rev[i + 1]] for i in range(1, len(rev) - 1)]
            extra = np.array(new, dtype=np.int64)
            log.append(f"pós-processamento: {len(loops)} buraco(s) pequeno(s) fechado(s) na área texturizada")
    else:
        extra = np.zeros((0, 3), dtype=np.int64)

    out_t = np.concatenate([t[alive], extra])
    work_out = np.concatenate([work[alive], np.ones(len(extra), dtype=bool)])
    w_idx = np.nonzero(work_out)[0]

    if recalc_normals and len(w_idx):
        _step(progress, cancel_check, "ajustando a orientação das normais na área texturizada")
        wt = out_t[w_idx]
        from engine import par_mesh
        if orientation_conflicts(wt):                            # 0_28_17: uma ordenação; só conserta se houver conflito
            # só gasta tempo se houver arestas incoerentes na área
            fixed, flipped = make_consistent(wt)
            if flipped:
                out_t[w_idx] = fixed
                log.append(f"pós-processamento: {flipped} normal(is) invertida(s) na área texturizada")
        if _interface_flip_needed(out_t[w_idx], out_t[np.nonzero(~work_out)[0]], seam):
            out_t[w_idx] = out_t[w_idx][:, ::-1]
        if len(out_t) and par_mesh.signed_volume(v, out_t) < 0:
            out_t = out_t[:, ::-1].copy()

    used = _mark_vertices(n, out_t)
    new_index = np.cumsum(used) - 1
    return v[used], new_index[out_t], log

