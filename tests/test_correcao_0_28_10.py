"""0_28_10: travamento na correção de malha / conferência de defeitos (CPU em 1 núcleo, barra parada).

Cobre: conferência de faixas vetorizada (igual à antiga e rápida), orientação de normais vetorizada (igual à antiga),
unique_rows, contagem de pares antes de gerar, timeout do processo auxiliar, vigia de travamento e progresso da correção.
"""

import os
import tempfile
import threading
import time

import numpy as np

from engine import postprocess as pp
from engine import stall_watch
from engine import vertex_merge as vm
from engine.mesh_utils import (clean_mesh, edge_report, horizontal_slivers, horizontal_slivers_reference, unique_rows)


def _plate(size, z, step, up):
    xs = np.arange(0, size, step)
    X, Y = np.meshgrid(xs, xs, indexing="ij")
    P = np.stack([X, Y, np.full_like(X, z)], -1).reshape(-1, 3)
    idx = np.arange(len(P)).reshape(len(xs), len(xs))
    a, b, c, d = idx[:-1, :-1].ravel(), idx[1:, :-1].ravel(), idx[1:, 1:].ravel(), idx[:-1, 1:].ravel()
    t = np.concatenate([np.stack([a, b, c], 1), np.stack([a, c, d], 1)])
    return P, (t if up else t[:, ::-1])


def _two_plates(gap, step=0.25, shift=0.0, size=12):
    v1, t1 = _plate(size, 0.0, step, True)                    # face +Z embaixo
    v2, t2 = _plate(size, gap, step, False)                   # face -Z em cima
    v2 = v2 + np.array([shift, shift, 0.0])
    return np.vstack([v1, v2]), np.vstack([t1, t2 + len(v1)])


def _icosphere(sub=3):
    phi = (1 + 5 ** 0.5) / 2
    V = [(-1, phi, 0), (1, phi, 0), (-1, -phi, 0), (1, -phi, 0), (0, -1, phi), (0, 1, phi), (0, -1, -phi), (0, 1, -phi),
         (phi, 0, -1), (phi, 0, 1), (-phi, 0, -1), (-phi, 0, 1)]
    F = [(0, 11, 5), (0, 5, 1), (0, 1, 7), (0, 7, 10), (0, 10, 11), (1, 5, 9), (5, 11, 4), (11, 10, 2), (10, 7, 6),
         (7, 1, 8), (3, 9, 4), (3, 4, 2), (3, 2, 6), (3, 6, 8), (3, 8, 9), (4, 9, 5), (2, 4, 11), (6, 2, 10), (8, 6, 7), (9, 8, 1)]
    V = [np.array(x, float) / np.linalg.norm(x) for x in V]
    for _ in range(sub):
        cache, nf = {}, []

        def mid(i, j):
            k = (min(i, j), max(i, j))
            if k not in cache:
                m = V[i] + V[j]
                V.append(m / np.linalg.norm(m))
                cache[k] = len(V) - 1
            return cache[k]
        for a, b, c in F:
            ab, bc, ca = mid(a, b), mid(b, c), mid(c, a)
            nf += [(a, ab, ca), (b, bc, ab), (c, ca, bc), (ab, bc, ca)]
        F = nf
    return np.array(V), np.array(F, dtype=np.int64)


# ---------------------------------------------------------------------------
# conferência de faixas
# ---------------------------------------------------------------------------

def test_slivers_igual_a_versao_antiga():
    for gap in (0.0, 0.01, 0.03, 0.049, 0.06, 0.5):
        for shift in (0.0, 0.07, 0.9):
            v, t = _two_plates(gap, shift=shift)
            old, new = horizontal_slivers_reference(v, t), horizontal_slivers(v, t)
            assert old[0] == new[0], (gap, shift, old[0], new[0])
            assert old[1][:1] == new[1][:1]
    assert horizontal_slivers(*_two_plates(0.02))[0] > 0              # a fresta é de fato detectada


def test_slivers_sem_faces_horizontais_ou_malha_vazia():
    v, t = _icosphere(1)
    assert horizontal_slivers(v, t)[0] == 0
    assert horizontal_slivers(np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64)) == (0, [])


def test_slivers_malha_densa_nao_e_quadratica():
    """Antes: 1,3 milhão de triângulos = 141 s. Agora a conferência é segundos (limite folgado para PCs lentos)."""
    v, t = _two_plates(1.0, step=0.1, size=40)                        # ~640 mil triângulos, sem fresta
    start = time.perf_counter()
    count, _where = horizontal_slivers(v, t)
    elapsed = time.perf_counter() - start
    assert count == 0
    assert elapsed < 20.0, "conferência de faixas lenta demais: %.1f s" % elapsed


def test_slivers_amostra_estima_quando_passa_do_limite():
    v, t = _two_plates(0.02, step=0.2, size=20)
    exact = horizontal_slivers(v, t)[0]
    est = horizontal_slivers(v, t, max_candidates=500)[0]
    assert abs(est - exact) <= 0.05 * exact


def test_slivers_cancel_check_interrompe():
    v, t = _two_plates(0.02)
    assert horizontal_slivers(v, t, cancel_check=lambda: True) == (0, [])


# ---------------------------------------------------------------------------
# orientação das normais
# ---------------------------------------------------------------------------

def test_make_consistent_igual_a_versao_antiga():
    rng = np.random.default_rng(5)
    v, t = _icosphere(4)
    cases = [t, t[:-40], np.vstack([t, _icosphere(2)[1] + len(v)])]
    for tri in cases:
        flip = rng.random(len(tri)) < 0.3
        broken = tri.copy()
        broken[flip] = broken[flip][:, ::-1]
        a, na = pp.make_consistent_reference(broken)
        b, nb = pp.make_consistent(broken)
        assert na == nb and np.array_equal(a, b)
    v, t = _icosphere(3)
    flip = rng.random(len(t)) < 0.5
    broken = t.copy()
    broken[flip] = broken[flip][:, ::-1]
    fixed, _n = pp.make_consistent(broken)
    assert edge_report(fixed) == (0, 0)


def test_make_consistent_casos_pequenos():
    assert pp.make_consistent(np.zeros((0, 3), dtype=np.int64))[1] == 0
    one = np.array([[0, 1, 2]])
    assert pp.make_consistent(one)[1] == 0
    two_bad = np.array([[0, 1, 2], [1, 2, 3]])                        # aresta 1-2 no MESMO sentido nas duas faces
    out, n = pp.make_consistent(two_bad)
    assert n == 1 and np.array_equal(out[0], [0, 1, 2]) and np.array_equal(out[1], [3, 2, 1])


def test_make_consistent_ignora_aresta_com_3_faces():
    tri = np.array([[0, 1, 2], [0, 1, 3], [0, 1, 4]])
    out, n = pp.make_consistent(tri)
    assert n == 0 and np.array_equal(out, tri)


# ---------------------------------------------------------------------------
# utilitários
# ---------------------------------------------------------------------------

def test_unique_rows_igual_ao_numpy():
    rng = np.random.default_rng(1)
    for hi in (40, 10 ** 7, 10 ** 13):                                # os dois últimos passam pelo caminho de base mista e pelo lexsort
        a = rng.integers(-hi, hi, size=(20000, 3))
        a = np.vstack([a, a[:700]])
        _u, f0, i0 = np.unique(a, axis=0, return_index=True, return_inverse=True)
        f1, i1 = unique_rows(a)
        assert np.array_equal(f0, f1) and np.array_equal(np.asarray(i0).ravel(), i1)


def test_clean_mesh_continua_igual():
    v, t = _icosphere(2)
    v2 = np.vstack([v, v])                                            # vértices duplicados
    t2 = np.vstack([t, t + len(v)])
    nv, nt = clean_mesh(v2, t2)
    assert len(nv) == len(v) and edge_report(nt)[0] == 0


def test_boundary_loops_limita_o_tamanho():
    v, t = _plate(30, 0.0, 1.0, True)                                 # contorno grande (aberto)
    assert pp._boundary_loops(t) != []
    assert pp._boundary_loops(t, max_len=12) == []                    # laço longo é ignorado sem seguir até o fim
    hole = np.array([[0, 1, 2], [0, 2, 3], [0, 3, 4], [0, 4, 5], [0, 5, 6], [0, 6, 7]])
    t_open, closed = pp.fill_small_holes(None, hole[:, :], max_edges=12)
    assert closed == 1


# ---------------------------------------------------------------------------
# união de vértices: contagem de pares antes de gerar
# ---------------------------------------------------------------------------

def test_merge_cancela_por_pares_sem_gerar_a_lista():
    v, t = _plate(40, 0.0, 0.05, True)                                # 800x800 vértices a 0,05 mm
    rep, stats = vm.plan_merge(v, t, tol=0.5, max_pairs=1000)         # ~ milhões de pares com 0,5 mm
    assert rep is None and "pares" in stats["reason"]
    rep, stats = vm.plan_merge(v, t, tol=0.03)                        # nenhum par (grade a 0,05 mm)
    assert rep is not None and (rep == np.arange(len(v))).all()


def test_merge_resultado_nao_muda_com_a_contagem():
    v, t = _plate(10, 0.0, 0.5, True)
    v = np.vstack([v, v[:5] + 0.001])                                 # 5 vértices quase repetidos
    t = np.vstack([t, [[len(v) - 5, len(v) - 4, len(v) - 3]]])
    res = vm.merge_by_distance(v, t, 0.03, detail_ratio=0.0, protect_opposing=False, validate=False)
    assert res.merged >= 3


# ---------------------------------------------------------------------------
# progresso da correção
# ---------------------------------------------------------------------------

def test_postprocess_avisa_cada_passo_e_pode_cancelar():
    v, t = _icosphere(3)
    steps = []
    pp.postprocess_mesh(v, t, repair=True, remove_bad=True, recalc_normals=True, weld_close=True, progress=steps.append)
    assert len(steps) >= 4 and any("normais" in s for s in steps) and any("unindo" in s for s in steps)
    try:
        pp.postprocess_mesh(v, t, cancel_check=lambda: True)
    except pp.PostprocessCancelled:
        pass
    else:
        raise AssertionError("o cancelamento deveria interromper entre passos")


def test_postprocess_regiao_avisa_passos():
    v, t = _icosphere(3)
    work = np.zeros(len(t), dtype=bool)
    work[: len(t) // 2] = True
    steps = []
    out_v, out_t, _log = pp.postprocess_mesh(v, t, weld_close=True, work_mask=work, progress=steps.append)
    assert len(out_t) > 0 and len(steps) >= 3


# ---------------------------------------------------------------------------
# vigia de travamento e timeout do processo auxiliar
# ---------------------------------------------------------------------------

def test_vigia_grava_a_pilha_quando_a_etapa_nao_muda():
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "travamento.log")
        watch = stall_watch.start(lambda: (66, "Corrigindo a malha"), after_s=0.3, repeat_s=0.3, path=path, poll_s=0.1)
        time.sleep(1.2)
        watch.stop()
        assert watch.dumps >= 1 and os.path.exists(path)
        text = open(path, encoding="utf-8").read()
        assert "Corrigindo a malha" in text and "thread" in text


def test_vigia_nao_grava_enquanto_a_etapa_muda():
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "travamento.log")
        counter = [0]

        def mark():
            counter[0] += 1
            return (counter[0], "andando")
        watch = stall_watch.start(mark, after_s=0.3, repeat_s=0.3, path=path, poll_s=0.05)
        time.sleep(0.8)
        watch.stop()
        assert watch.dumps == 0 and not os.path.exists(path)


def test_vigia_limita_o_tamanho_do_arquivo():
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "travamento.log")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("x" * (stall_watch.MAX_LOG_BYTES + 10))
        watch = stall_watch.StallWatch(lambda: 1, path=path)
        watch._write((1, "x"), 10.0)
        assert os.path.getsize(path) < stall_watch.MAX_LOG_BYTES


# ---------------------------------------------------------------------------
# integração: o vigia acompanha a geração e é encerrado no fim (build() completo precisa do manifold3d: não roda aqui)
# ---------------------------------------------------------------------------

def test_build_esta_decorado_com_o_vigia_e_mantem_o_codigo_fonte():
    import inspect
    from engine.case_builder import CaseBuilder
    assert hasattr(CaseBuilder.build, "__wrapped__") and CaseBuilder.build.__name__ == "build"
    assert 'stage="depois"' in inspect.getsource(CaseBuilder.build)


def test_decorador_do_vigia_acompanha_a_marca_e_encerra_a_thread():
    from engine.case_builder import _with_stall_watch

    class Fake:
        def __init__(self):
            self._progress_mark = None

        @_with_stall_watch
        def build(self, extra=1):
            assert self._progress_mark == (0, "iniciando")
            assert [t for t in threading.enumerate() if t.name == "ucd-stall-watch" and t.is_alive()]
            self._progress_mark = (95, "Conferindo defeitos na malha")
            return ("ok", extra)

    fake = Fake()
    assert fake.build(extra=7) == ("ok", 7) and fake._progress_mark[0] == 95
    time.sleep(0.2)
    assert not [t for t in threading.enumerate() if t.name == "ucd-stall-watch" and t.is_alive()]


def test_decorador_encerra_o_vigia_mesmo_com_erro():
    from engine.case_builder import _with_stall_watch

    class Boom:
        @_with_stall_watch
        def build(self):
            raise ValueError("falhou")

    try:
        Boom().build()
    except ValueError:
        pass
    else:
        raise AssertionError("o erro deve subir")
    time.sleep(0.2)
    assert not [t for t in threading.enumerate() if t.name == "ucd-stall-watch" and t.is_alive()]
