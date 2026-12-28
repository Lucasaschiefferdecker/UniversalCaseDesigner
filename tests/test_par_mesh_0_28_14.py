"""0_28_14: primitivas de malha em varios nucleos (engine/par_mesh.py) devolvem o MESMO resultado que o caminho de um nucleo."""
import numpy as np
import pytest

from engine import par_mesh, parallel
from engine import postprocess as pp
from engine import mesh_utils as mu


@pytest.fixture(autouse=True)
def _small_threshold(monkeypatch):
    monkeypatch.setattr(par_mesh, "PAR_MIN_ELEMENTS", 400)
    monkeypatch.setattr(par_mesh, "SAMPLE_SIZE", 256)
    yield
    parallel.set_default_workers(0)


def _grid(n):
    x, y = np.meshgrid(np.arange(n + 1), np.arange(n + 1))
    v = np.column_stack([x.ravel(), y.ravel(), np.sin(x.ravel() * .1)]).astype(float)
    i = np.arange(n * n)
    a = (i // n) * (n + 1) + i % n
    b, d = a + 1, a + n + 1
    return v, np.concatenate([np.stack([a, b, d + 1], 1), np.stack([a, d + 1, d], 1)])


@pytest.mark.parametrize("workers", [1, 2, 4])
def test_par_unique_equals_numpy(workers):
    k = np.random.RandomState(1).randint(0, 5000, 20_000)
    ref = np.unique(k, return_index=True, return_inverse=True, return_counts=True)
    got = par_mesh.par_unique(k, True, True, True, workers=workers)
    assert all(np.array_equal(a, b) for a, b in zip(ref, got))


def test_par_unique_all_equal_and_tiny():
    for k in (np.full(5000, 7), np.array([3]), np.zeros(0, dtype=np.int64)):
        ref = np.unique(k, return_index=True, return_inverse=True)
        got = par_mesh.par_unique(k, True, True, workers=4)
        assert all(np.array_equal(a, b) for a, b in zip(ref, got))


@pytest.mark.parametrize("workers", [1, 3])
def test_make_consistent_same_result_any_worker_count(workers):
    v, t = _grid(40)
    rng = np.random.RandomState(0)
    flip = rng.rand(len(t)) < 0.3
    bad = t.copy()
    bad[flip] = bad[flip][:, ::-1]
    parallel.set_default_workers(1)
    ref, n_ref = pp.make_consistent(bad)
    parallel.set_default_workers(workers)
    out, n_out = pp.make_consistent(bad)
    assert np.array_equal(ref, out) and n_ref == n_out
    assert mu.edge_report(out) == (mu.edge_report(t)[0], 0)


def test_make_consistent_matches_old_reference_algorithm():
    v, t = _grid(12)
    flip = np.random.RandomState(5).rand(len(t)) < 0.4
    bad = t.copy()
    bad[flip] = bad[flip][:, ::-1]
    parallel.set_default_workers(4)
    new, n_new = pp.make_consistent(bad)
    ref, n_ref = pp.make_consistent_reference(bad)
    assert np.array_equal(new, ref) and n_new == n_ref


def test_first_rows_has_repeated_and_volume():
    v, t = _grid(30)
    dup = np.concatenate([t, t[:50][:, ::-1]])
    key = np.sort(dup, axis=1)
    parallel.set_default_workers(3)
    first = par_mesh.first_rows(key)
    assert len(first) == len(t) and (np.diff(first) > 0).all()
    ref = mu.unique_rows(key)[0]
    ref.sort()
    assert np.array_equal(first, ref)
    assert par_mesh.has_repeated(key[:, 0] * 10_000 + key[:, 1]) is True
    assert par_mesh.has_repeated(np.arange(5000)) is False
    cube_v = np.array([[x, y, z] for x in (0, 1) for y in (0, 1) for z in (0, 1)], float)
    assert par_mesh.signed_volume(v, t) == pytest.approx(par_mesh.signed_volume(v, t, workers=1))
    assert abs(par_mesh.signed_volume(cube_v, np.array([[0, 1, 3]]))) < 1.0


def test_edge_report_and_unique_rows_same_with_parallel():
    v, t = _grid(30)
    parallel.set_default_workers(1)
    r1 = mu.edge_report(t)
    k1 = mu.unique_rows(np.round(v * 10).astype(np.int64))
    parallel.set_default_workers(3)
    assert mu.edge_report(t) == r1
    k3 = mu.unique_rows(np.round(v * 10).astype(np.int64))
    # unique_rows so usa o caminho paralelo acima de 400k; aqui so confere que a saida nao mudou
    assert np.array_equal(k1[0], k3[0]) and np.array_equal(k1[1], k3[1])


def test_envelope_query_same_in_blocks_and_serial(monkeypatch):
    from texture_engine import envelope as env
    v, t = _grid(60)
    v = v.copy()
    v[:, 2] += 0.0
    e = env.MeshEnvelope(v, t)
    pts = np.random.RandomState(3).rand(40_000, 3) * np.array([60, 60, 1.0])
    parallel.set_default_workers(1)
    ref = e._query(pts)
    parallel.set_default_workers(3)
    monkeypatch.setattr(env, "PAR_QUERY_MIN_POINTS", 2_000)
    got = e._query(pts)
    assert all(np.array_equal(a, b) for a, b in zip(ref, got))
    assert np.array_equal(e(pts), e(pts[::1]))


def test_in_worker_detection():
    import threading
    assert parallel.in_worker() is False
    seen = []
    t = threading.Thread(target=lambda: seen.append(parallel.in_worker()), name="ucd-par_0")
    t.start(); t.join()
    assert seen == [True]
    out = parallel.parallel_blocks(lambda s: parallel.in_worker(), [1, 2, 3], workers=3)
    assert out == [True, True, True]


def test_argsort_stable_equals_numpy():
    k = np.random.RandomState(4).randint(0, 300, 30_000)
    assert np.array_equal(par_mesh.argsort_stable(k, workers=4), np.argsort(k, kind="stable"))
