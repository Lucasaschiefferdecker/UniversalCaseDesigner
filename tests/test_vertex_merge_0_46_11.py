"""0_46_11: união de vértices por proximidade (engine/vertex_merge.py) - grupos em estrela, proteções e volta atrás."""

import time

import numpy as np

from engine import postprocess as pp
from engine import vertex_merge as vm
from engine.mesh_utils import edge_report, signed_volume


# ---------------------------------------------------------------------------
# malhas de teste
# ---------------------------------------------------------------------------

def _grid(nx, ny, step, z=0.0, flip=False):
    """Chapa (nx x ny vértices) no plano z, espaçamento `step`; normais para +Z (ou -Z com flip)."""
    xs, ys = np.meshgrid(np.arange(nx) * step, np.arange(ny) * step, indexing="ij")
    v = np.stack([xs.ravel(), ys.ravel(), np.full(nx * ny, z)], axis=1)
    idx = np.arange(nx * ny).reshape(nx, ny)
    a, b, c, d = idx[:-1, :-1].ravel(), idx[1:, :-1].ravel(), idx[1:, 1:].ravel(), idx[:-1, 1:].ravel()
    t = np.concatenate([np.stack([a, b, c], 1), np.stack([a, c, d], 1)])
    return v, (t[:, ::-1] if flip else t)


def _thin_plate(n=8, step=1.0, thick=0.05):
    """Chapa fina FECHADA: face de cima e de baixo em grade (vértices NÃO ligados por aresta no miolo) + paredes."""
    top_v, top_t = _grid(n, n, step, z=thick)
    bot_v, bot_t = _grid(n, n, step, z=0.0, flip=True)
    off = len(top_v)
    v = np.vstack([top_v, bot_v])
    t = [top_t, bot_t + off]
    idx = np.arange(n * n).reshape(n, n)
    loops = [idx[:, 0], idx[-1, :], idx[::-1, -1], idx[0, ::-1]]       # contorno anti-horário visto de cima
    for loop in loops:
        for a, b in zip(loop[:-1], loop[1:]):
            t.append(np.array([[b, a, a + off], [b, a + off, b + off]]))
    return v, np.vstack(t).astype(np.int64)


def _split_vertex(v, t, vid, offset):
    """Duplica o vértice `vid` deslocado `offset` mm em X e passa metade das faces dele para a cópia (costura aberta)."""
    users = np.nonzero((t == vid).any(axis=1))[0]
    v2 = np.vstack([v, v[vid] + np.array([offset, 0.0, 0.0])])
    t2 = t.copy()
    for f in users[: max(1, len(users) // 2)]:
        t2[f][t2[f] == vid] = len(v)
    return v2, t2


def _closed_box_grid(n=6, size=10.0):
    """Caixa fechada com faces em grade (para ter muitos vértices e costuras)."""
    step = size / (n - 1)
    faces_v, faces_t, off = [], [], 0
    for axis in range(3):
        for side in (0.0, size):
            g, t = _grid(n, n, step)
            a, b = [k for k in range(3) if k != axis]
            v = np.zeros_like(g)
            v[:, a], v[:, b], v[:, axis] = g[:, 0], g[:, 1], side
            c = np.cross(v[t[:, 1]] - v[t[:, 0]], v[t[:, 2]] - v[t[:, 0]]).mean(axis=0)
            outward = np.zeros(3)
            outward[axis] = 1.0 if side else -1.0
            if np.dot(c, outward) < 0:
                t = t[:, ::-1]
            faces_v.append(v)
            faces_t.append(t + off)
            off += len(v)
    v = np.vstack(faces_v)
    t = np.vstack(faces_t)
    # solda exata dos vértices repetidos (para ter uma caixa manifold de partida)
    key = np.round(v, 6)
    _u, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    inv = np.asarray(inv).reshape(-1)
    return v[first], inv[t]


# ---------------------------------------------------------------------------
# o problema original: encadeamento
# ---------------------------------------------------------------------------

def test_chain_of_close_vertices_is_not_collapsed():
    """Fila de vértices a 0,02 mm um do outro, tolerância 0,05: o algoritmo antigo unia a fila toda num ponto."""
    n = 400
    v = np.zeros((n, 3))
    v[:, 0] = np.arange(n) * 0.02
    t = np.array([[i, i + 1, (i + 2) % n] for i in range(n - 2)])
    tol = 0.05
    rep, stats = vm.plan_merge(v, t, tol, detail_ratio=None, protect_opposing=False)
    assert rep is not None
    dist = np.linalg.norm(v - v[rep], axis=1)
    assert dist.max() <= tol + 1e-12                       # todo membro a no máximo tol do representante
    groups = np.unique(rep[rep != np.arange(n)])
    assert len(groups) > 1                                 # a fila NÃO virou um grupo só
    sizes = np.bincount(rep)[np.unique(rep)]
    assert sizes.max() <= 6                                # 0,05 / 0,02 -> no máximo 5 vizinhos + o representante


def test_group_diameter_is_bounded_by_twice_the_tolerance():
    rng = np.random.default_rng(1)
    v = rng.uniform(0.0, 2.0, size=(3000, 3))
    t = rng.integers(0, len(v), size=(6000, 3))
    tol = 0.12
    rep, _ = vm.plan_merge(v, t, tol, detail_ratio=None, protect_opposing=False)
    for r in np.unique(rep[rep != np.arange(len(v))])[:200]:
        members = np.nonzero(rep == r)[0]
        spread = np.linalg.norm(v[members][:, None] - v[members][None], axis=2).max()
        assert spread <= 2 * tol + 1e-12


# ---------------------------------------------------------------------------
# posição original, determinismo, distância real 3D
# ---------------------------------------------------------------------------

def test_representative_keeps_original_position_not_the_average():
    v, t = _closed_box_grid()
    v2, t2 = _split_vertex(v, t, 20, 0.03)
    res = vm.merge_by_distance(v2, t2, 0.05)
    assert res.ok and res.merged == 1
    original = {tuple(row) for row in v2}
    assert all(tuple(row) in original for row in res.verts)      # nenhum vértice novo (nada de média)


def test_result_is_deterministic():
    v, t = _closed_box_grid()
    v2, t2 = _split_vertex(v, t, 20, 0.03)
    a = vm.merge_by_distance(v2, t2, 0.05)
    b = vm.merge_by_distance(v2, t2, 0.05)
    assert np.array_equal(a.verts, b.verts) and np.array_equal(a.tris, b.tris)


def test_uses_real_euclidean_distance_not_per_axis_or_cell():
    """Dois vértices a 0,04 em cada eixo (distância real 0,069) NÃO se unem com tol 0,05, mesmo na mesma 'célula'."""
    v, t = _closed_box_grid()
    v2 = np.vstack([v, v[20] + 0.04])
    t2 = t.copy()
    for f in np.nonzero((t == 20).any(axis=1))[0][:2]:
        t2[f][t2[f] == 20] = len(v)
    res = vm.merge_by_distance(v2, t2, 0.05, validate=False)
    assert res.merged == 0
    assert vm.merge_by_distance(v2, t2, 0.07, validate=False).merged == 1


# ---------------------------------------------------------------------------
# tolerâncias acima de 0,04 mm funcionam e a malha continua válida
# ---------------------------------------------------------------------------

def test_tolerance_above_old_limit_closes_seam_and_keeps_mesh_valid():
    v, t = _closed_box_grid()
    assert edge_report(t) == (0, 0)
    for seam in (0.045, 0.08, 0.15):
        v2, t2 = _split_vertex(v, t, 20, seam)
        assert edge_report(t2)[0] > 0
        res = vm.merge_by_distance(v2, t2, seam + 0.01)
        assert res.ok, res.reason
        assert edge_report(res.tris) == (0, 0)
        assert len(res.verts) == len(v)
        assert signed_volume(res.verts, res.tris) == np.float64(signed_volume(v, t)) or \
            abs(signed_volume(res.verts, res.tris) - signed_volume(v, t)) < 1e-6 * abs(signed_volume(v, t))


# ---------------------------------------------------------------------------
# proteções
# ---------------------------------------------------------------------------

def test_fine_relief_is_preserved_even_with_large_tolerance():
    """Relevo de 0,04 mm entre vértices + tolerância 0,10 mm: o algoritmo antigo destruía a região; o novo preserva."""
    v, t = _grid(60, 60, 0.04)
    res = vm.merge_by_distance(v, t, 0.10)
    assert res.ok and res.merged == 0 and len(res.tris) == len(t)
    assert res.blocked_detail > 0
    # com a proteção desligada o relevo seria colapsado (prova de que ela é a responsável)
    off = vm.merge_by_distance(v, t, 0.10, detail_ratio=None, validate=False)
    assert off.merged > 0


def test_opposite_thin_walls_are_not_merged():
    """Chapa de 0,05 mm com tolerância 0,10: o miolo da face de cima e o da de baixo (só próximos no espaço, sem
    aresta entre eles) não podem colar. (A borda, onde as duas faces são ligadas por arestas de 0,05 mm, até
    colapsaria; isso é cancelado pela validação por perder faces demais.)"""
    n = 8
    v, t = _thin_plate(n=n, thick=0.05)
    assert edge_report(t) == (0, 0)
    interior = np.array([i * n + j for i in range(1, n - 1) for j in range(1, n - 1)])
    interior = np.concatenate([interior, interior + n * n])
    rep, stats = vm.plan_merge(v, t, 0.10)
    assert stats["blocked_opposing"] > 0
    assert np.array_equal(rep[interior], interior)
    off, _ = vm.plan_merge(v, t, 0.10, protect_opposing=False)
    assert (off[interior] != interior).any()                # sem a proteção as duas paredes colariam
    res = vm.merge_by_distance(v, t, 0.10)
    assert not res.ok and np.array_equal(res.tris, t)       # e o resultado final inválido é cancelado


def test_edge_adjacent_vertices_with_opposing_normals_can_still_collapse():
    v = np.array([[0, 0, 0], [0.003, 0, 0], [0, 5, 0], [5, 0, 0]], dtype=float)
    t = np.array([[0, 1, 2], [0, 2, 3]])
    res = vm.merge_by_distance(v, t, 0.03)
    assert res.merged == 1 and res.removed_faces == 1


def test_merge_that_would_fold_a_face_is_undone():
    """P (índice 1) uniria a R (índice 0), mas R está do outro lado da base QS: a face (P,Q,S) viraria do avesso."""
    v = np.array([
        [-0.03, 0.0, 0.0],      # 0 = R
        [0.01, 0.0, 0.0],       # 1 = P
        [0.0, -5.0, 0.0],       # 2 = Q
        [0.0, 5.0, 0.0],        # 3 = S
        [-0.03, 20.0, 0.0],     # 4
        [-0.03, 25.0, 0.0],     # 5
        [-6.0, 22.0, 0.0],      # 6
    ])
    t = np.array([[1, 3, 2], [0, 5, 4], [0, 4, 6]])
    res = vm.merge_by_distance(v, t, 0.05, detail_ratio=None, protect_opposing=False)
    assert res.ok and res.folds_undone >= 1 and res.merged == 0 and len(res.tris) == 3


# ---------------------------------------------------------------------------
# validação e volta atrás
# ---------------------------------------------------------------------------

def test_invalid_result_restores_the_original_mesh():
    v, t = _closed_box_grid()
    res = vm.merge_by_distance(v, t, 100.0, detail_ratio=None, protect_opposing=False)
    assert not res.ok and res.reason
    assert np.array_equal(res.verts, v) and np.array_equal(res.tris, t)          # malha anterior, intacta
    assert res.merged == 0


def test_too_many_pairs_cancels_instead_of_hanging():
    v, t = _closed_box_grid()
    res = vm.merge_by_distance(v, t, 3.0, max_pairs=3)
    assert not res.ok and "pares" in res.reason and np.array_equal(res.tris, t)


def test_legacy_wrapper_returns_original_when_cancelled():
    v, t = _closed_box_grid()
    v2, t2, merged, removed = pp.weld_close_vertices(v, t, tol=100.0)
    assert merged == 0 and removed == 0 and np.array_equal(t2, t)


def test_postprocess_reports_the_cancellation():
    v, t = _closed_box_grid()
    nv, nt, log = pp.postprocess_mesh(v, t, repair=False, remove_bad=False, recalc_normals=False,
                                      weld_close=True, weld_tol=0.5)
    assert len(nt) == len(t)                                                     # nada foi destruído
    v3, t3 = _closed_box_grid(n=4, size=0.3)                                    # malha minúscula: tol maior que ela
    nv, nt, log = pp.postprocess_mesh(v3, t3, repair=False, remove_bad=False, recalc_normals=False,
                                      weld_close=True, weld_tol=0.5)
    assert len(nt) > 0 and edge_report(nt)[1] == 0


# ---------------------------------------------------------------------------
# área isolada (work_mask)
# ---------------------------------------------------------------------------

def test_region_weld_only_touches_the_work_area_and_keeps_positions():
    v, t = _closed_box_grid()
    v2, t2 = _split_vertex(v, t, 20, 0.06)                                       # costura DENTRO da área
    v2, t2 = _split_vertex(v2, t2, 60, 0.06)                                     # costura FORA da área
    work = np.zeros(len(t2), dtype=bool)
    work[(t2 == 20).any(axis=1) | (t2 == len(v)).any(axis=1)] = True
    work = np.isin(np.arange(len(t2)), np.nonzero(work)[0])
    nv, nt, log = pp.postprocess_mesh(v2, t2, repair=False, remove_bad=False, recalc_normals=False,
                                      weld_close=True, weld_tol=0.08, work_mask=work)
    assert any("unidos" in line for line in log)
    assert len(nv) == len(v2) - 1                                                # só a costura de dentro foi fechada
    original = {tuple(row) for row in v2}
    assert all(tuple(row) in original for row in nv)


def test_region_weld_cancels_when_area_would_vanish():
    v, t = _closed_box_grid(n=4, size=0.3)
    work = np.ones(len(t), dtype=bool)
    _nv, nt, log = pp.postprocess_mesh(v, t, repair=False, remove_bad=False, recalc_normals=False,
                                       weld_close=True, weld_tol=0.5, work_mask=work)
    assert len(nt) > 0


# ---------------------------------------------------------------------------
# eficiência
# ---------------------------------------------------------------------------

def test_large_mesh_is_fast():
    v, t = _grid(500, 500, 0.5)                                                  # ~500 mil triângulos
    for vid in range(250 * 500 + 10, 250 * 500 + 410, 20):                       # 20 costuras espalhadas
        v, t = _split_vertex(v, t, vid, 0.02)
    start = time.time()
    res = vm.merge_by_distance(v, t, 0.06)
    elapsed = time.time() - start
    assert res.ok, res.reason
    assert res.merged == 20
    assert elapsed < 15.0
