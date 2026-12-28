"""
0_28_31 - otimizações do MeshEnvelope (placa de teste e STL personalizado) SEM mudar o resultado.

Prova que a consulta com candidatos distintos (dedup antes da conta exata), as normais/curvatura só dos candidatos `same`
e a consulta fundida normais+curvatura devolvem exatamente o que a implementação de referência (K candidatos inteiros,
arrays (n, K, ...)) devolve, inclusive numa caixa de QUINAS VIVAS com triângulos grandes (muitos empates de distância).
"""

import numpy as np

from engine.primitives import rounded_box
from texture_engine import envelope as ev
from texture_engine import test_model as tm


def _reference_query(env, p):
    """Implementação antiga (sem dedup): todos os K candidatos são calculados; repetidos recebem inf depois."""
    n, k = len(p), env._k
    _d, idx = env._tree.query(p, k=k, workers=1)
    idx = idx.reshape(n, k)
    cand = env._owner[idx]
    rep = np.repeat(p, k, axis=0)
    tri = env.tris[cand.reshape(-1)]
    q, bary = ev.closest_on_triangles(rep, env.verts[tri[:, 0]], env.verts[tri[:, 1]], env.verts[tri[:, 2]])
    diff = rep - q
    dist = np.linalg.norm(diff, axis=1).reshape(n, k)
    side = (diff * env.face_n[cand.reshape(-1)]).sum(axis=1).reshape(n, k)
    for j in range(1, k):
        dup = (cand[:, j:j + 1] == cand[:, :j]).any(axis=1)
        dist[dup, j] = np.inf
    return dist, side, cand, bary.reshape(n, k, 3), q.reshape(n, k, 3)


def _reference_normals(env, p):
    dist, _s, cand, bary, _q = _reference_query(env, p)
    dmin = dist.min(axis=1, keepdims=True)
    same = dist <= dmin + ev.SAME_FEATURE_TOL_MM
    interp = (env.corner_n[cand] * bary[:, :, :, None]).sum(axis=2)
    acc = (interp * same[:, :, None]).sum(axis=1)
    ln = np.linalg.norm(acc, axis=1)
    best = dist.argmin(axis=1)
    fallback = interp[np.arange(len(p)), best]
    return np.where((ln > 1e-9)[:, None], acc / np.where(ln > 1e-9, ln, 1.0)[:, None], fallback)


def _reference_curvature(env, p):
    dist, _s, cand, _b, _q = _reference_query(env, p)
    dmin = dist.min(axis=1, keepdims=True)
    same = dist <= dmin + ev.SAME_FEATURE_TOL_MM
    best = dist.argmin(axis=1)
    rows = np.arange(len(p))
    kap = env._triangle_kappa()[cand[rows, best]]
    fn = env.face_n[cand]
    ref = fn[rows, best]
    dots = (fn * ref[:, None, :]).sum(axis=2)
    crease_cos = float(np.cos(np.radians(env.crease_deg)))
    on_crease = (same & (dots < crease_cos)).any(axis=1)
    return np.where(on_crease, ev.CREASE_KAPPA, kap)


def _sharp_box():
    v, t = rounded_box(30.0, 20.0, 8.0, 0.0, 4, center=(0, 0, 4.0))          # quinas vivas, triângulos grandes
    return v, t


def _points(env, n, seed):
    rs = np.random.RandomState(seed)
    pts = env._tree.data[rs.randint(0, len(env._tree.data), n)]
    return pts + rs.randn(n, 3) * np.where(rs.rand(n, 1) < 0.25, 1.5, 0.05)  # 25 % longe, 75 % perto (inclui quinas)


def _check(env, p):
    ref = _reference_query(env, p)
    new = env._query_block(p, 1)
    for a, b in zip(ref, new):
        assert np.array_equal(a, b, equal_nan=True)
    assert np.array_equal(env.normals(p), _reference_normals(env, p))
    assert np.array_equal(env.curvature(p), _reference_curvature(env, p))
    nrm, kap = env.normals_and_curvature(p)
    assert np.array_equal(nrm, env.normals(p)) and np.array_equal(kap, env.curvature(p))


def test_sharp_box_queries_identical_to_reference():
    v, t = _sharp_box()
    env = ev.MeshEnvelope(v, t)
    p = _points(env, 6000, 2)
    _check(env, p)
    assert (env.curvature(p) == ev.CREASE_KAPPA).any()                    # o ramo "quina viva" foi mesmo exercitado
