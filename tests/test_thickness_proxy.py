"""Análise de espessura rápida: modelo oculto com arestas em 6 segmentos + pintura no modelo real (sem Qt)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from engine.thickness_analysis import AnalysisCancelled, ThicknessConfig, analyze_thickness  # noqa: E402
from geometry import thickness_check as tc  # noqa: E402
from geometry import thickness_proxy as tpx  # noqa: E402
from settings_manager import AppSettings  # noqa: E402
from tests.test_thickness_analysis import box, hollow_rounded_shell  # noqa: E402


def data_with(segments):
    return {"format": "ucd_cad_export_v2", "case_parameters": {"edge_segments": segments, "wall_thickness_mm": 1.5}}


def builder_from(tris, calls=None):
    """Substitui o motor 3D: devolve (vértices, triângulos) de uma malha pronta."""
    def build(data):
        if calls is not None:
            calls.append(data["case_parameters"]["edge_segments"])
        return tris.reshape(-1, 3), np.arange(len(tris) * 3).reshape(-1, 3)
    return build


class ProxyDataTest(unittest.TestCase):
    def test_only_applies_above_six_segments(self):
        self.assertFalse(tpx.proxy_applies(data_with(6)))
        self.assertFalse(tpx.proxy_applies(data_with(1)))
        self.assertTrue(tpx.proxy_applies(data_with(7)))
        self.assertTrue(tpx.proxy_applies(data_with(32)))
        self.assertFalse(tpx.proxy_applies(None))
        self.assertFalse(tpx.proxy_applies({}))

    def test_proxy_data_fixes_six_and_keeps_original(self):
        d = data_with(32)
        small = tpx.proxy_data(d)
        self.assertEqual(small["case_parameters"]["edge_segments"], 6)
        self.assertEqual(d["case_parameters"]["edge_segments"], 32)          # o projeto não é tocado
        self.assertEqual(small["case_parameters"]["wall_thickness_mm"], 1.5)

    def test_builder_gets_the_small_model(self):
        calls = []
        tris = box(10, 10, 2)
        out = tpx.build_proxy_triangles(data_with(24), builder=builder_from(tris, calls))
        self.assertEqual(calls, [6])
        self.assertEqual(out.shape, tris.shape)

    def test_empty_proxy_is_an_error(self):
        with self.assertRaises(ValueError):
            tpx.build_proxy_triangles(data_with(24), builder=lambda d: (np.empty((0, 3)), np.empty((0, 3), int)))


class ClosestPointTest(unittest.TestCase):
    def test_matches_dense_sampling(self):
        rng = np.random.default_rng(3)
        a, b, c = (rng.normal(size=(40, 3)) * 2 for _ in range(3))
        p = rng.normal(size=(40, 3)) * 3
        got = tpx._closest_on_triangles(p, a, b, c)
        u, v = np.meshgrid(np.linspace(0, 1, 90), np.linspace(0, 1, 90))
        ok = (u + v) <= 1.0
        u, v = u[ok], v[ok]
        for i in range(len(p)):
            cloud = a[i] + np.outer(u, b[i] - a[i]) + np.outer(v, c[i] - a[i])
            best = np.linalg.norm(cloud - p[i], axis=1).min()
            dist = np.linalg.norm(got[i] - p[i])
            self.assertLessEqual(dist, best + 1e-9)
            self.assertGreaterEqual(dist, best - 0.1)
            # o ponto devolvido está no plano do triângulo e dentro dele
            n = np.cross(b[i] - a[i], c[i] - a[i])
            self.assertAlmostEqual(float(np.dot(got[i] - a[i], n) / np.linalg.norm(n)), 0.0, places=6)


class SnapTest(unittest.TestCase):
    def test_points_go_to_the_real_surface_with_real_normal(self):
        coarse = hollow_rounded_shell(40, 80, 10, 4.0, 0.6, segments=6)
        fine = hollow_rounded_shell(40, 80, 10, 4.0, 0.6, segments=24)
        # pontos da malha grossa (na superfície externa, normal para fora)
        v0, v1, v2 = coarse[:, 0], coarse[:, 1], coarse[:, 2]
        cen = (v0 + v1 + v2) / 3.0
        nrm = np.cross(v1 - v0, v2 - v0)
        nrm /= np.linalg.norm(nrm, axis=1)[:, None]
        outer = np.arange(len(coarse)) < len(coarse) // 2
        pts, nor, moved = tpx.snap_to_surface(cen[outer], nrm[outer], fine)
        self.assertGreater(moved.mean(), 0.99)
        # agora os pontos estão EM cima de triângulos reais: nova projeção não os move
        again, _, _ = tpx.snap_to_surface(pts, nor, fine)
        self.assertLess(np.linalg.norm(again - pts, axis=1).max(), 1e-6)
        np.testing.assert_allclose(np.linalg.norm(nor, axis=1), 1.0, atol=1e-9)
        self.assertGreater(np.einsum("ij,ij->i", nor, nrm[outer]).min(), 0.7)

    def test_never_picks_the_opposite_wall(self):
        slab = box(30, 30, 0.5)                       # parede de 0,5 mm: face de cima em z=+0,25, de baixo em z=-0,25
        p = np.array([[1.0, 2.0, -0.05]])             # mais perto da face de baixo (0,2) que da de cima (0,3)
        pts, nor, moved = tpx.snap_to_surface(p, [[0, 0, 1]], slab)
        self.assertTrue(moved[0])
        self.assertAlmostEqual(pts[0, 2], 0.25, places=6)        # normal para cima -> face de cima, mesmo mais longe
        self.assertGreater(nor[0, 2], 0.99)
        pts, nor, moved = tpx.snap_to_surface(p, [[0, 0, -1]], slab)    # normal para baixo -> face de baixo
        self.assertAlmostEqual(pts[0, 2], -0.25, places=6)
        self.assertLess(nor[0, 2], -0.99)

    def test_far_point_stays(self):
        slab = box(30, 30, 2)
        p = np.array([[0.0, 0.0, 5.0]])
        pts, nor, moved = tpx.snap_to_surface(p, [[0, 0, 1]], slab)
        self.assertFalse(moved[0])
        np.testing.assert_allclose(pts, p)

    def test_empty_inputs(self):
        pts, nor, moved = tpx.snap_to_surface(np.empty((0, 3)), np.empty((0, 3)), box(2, 2, 2))
        self.assertEqual(len(pts), 0)
        pts, nor, moved = tpx.snap_to_surface([[0, 0, 0]], [[0, 0, 1]], np.empty((0, 3, 3)))
        self.assertFalse(moved.any())

    def test_cancel(self):
        with self.assertRaises(AnalysisCancelled):
            tpx.snap_to_surface([[0, 0, 1.0]], [[0, 0, 1]], box(2, 2, 2), cancel_check=lambda: True)


class AnalyzeWithProxyTest(unittest.TestCase):
    def setUp(self):
        # parede de 0,6 mm < mínimo de 0,8 mm: a capa inteira acusa espessura
        self.real = hollow_rounded_shell(40, 80, 10, 4.0, 0.6, segments=24)
        self.small = hollow_rounded_shell(40, 80, 10, 4.0, 0.6, segments=6)
        self.center = np.array([1.5, -2.0, 0.5])
        self.positions = (self.real - self.center).reshape(-1, 3)      # como a pré-visualização (centralizada)
        self.cfg = ThicknessConfig(min_thickness_mm=0.8, sample_spacing_mm=1.5)

    def test_result_is_painted_on_the_real_model(self):
        calls = []
        rep = tpx.analyze_with_proxy(self.positions, self.center, data_with(24), self.cfg,
                                     builder=builder_from(self.small, calls))
        self.assertEqual(calls, [6])
        self.assertFalse(rep.ok)
        self.assertAlmostEqual(rep.thinnest_mm, 0.6, delta=0.05)
        self.assertEqual(rep.triangles, len(self.real))
        self.assertEqual(len(rep.violations), len(rep.violation_normals))
        self.assertTrue(any("modelo oculto" in n for n in rep.notes))
        self.assertTrue(any("pintado no modelo real" in n for n in rep.notes))
        # todo ponto pintado está em cima de um triângulo do modelo REAL
        pts = rep.violations[:, :3]
        again, _, _ = tpx.snap_to_surface(pts, rep.violation_normals, self.real)
        self.assertLess(np.linalg.norm(again - pts, axis=1).max(), 1e-6)

    def test_region_worst_point_is_on_the_real_model(self):
        rep = tpx.analyze_with_proxy(self.positions, self.center, data_with(24), self.cfg,
                                     builder=builder_from(self.small))
        self.assertTrue(rep.regions)
        first = np.array([r.worst_point for r in rep.regions])
        # o pior ponto de cada região é um dos pontos pintados (mesma coordenada)
        for wp in first:
            self.assertTrue(np.any(np.all(np.isclose(rep.violations[:, :3], wp), axis=1)))

    def test_fewer_triangles_and_points_than_direct(self):
        direct = analyze_thickness(self.real, self.cfg)
        fast = tpx.analyze_with_proxy(self.positions, self.center, data_with(24), self.cfg,
                                      builder=builder_from(self.small))
        self.assertLess(fast.samples, direct.samples)
        self.assertEqual(direct.ok, fast.ok)
        self.assertAlmostEqual(direct.thinnest_mm, fast.thinnest_mm, delta=0.05)

    def test_good_model_is_ok_and_not_painted(self):
        good = hollow_rounded_shell(40, 80, 10, 4.0, 1.5, segments=24)
        small = hollow_rounded_shell(40, 80, 10, 4.0, 1.5, segments=6)
        pos = (good - self.center).reshape(-1, 3)
        rep = tpx.analyze_with_proxy(pos, self.center, data_with(24), self.cfg, builder=builder_from(small))
        self.assertTrue(rep.ok, rep.to_text())
        self.assertEqual(len(rep.violations), 0)

    def test_six_segments_measures_the_real_mesh_directly(self):
        calls = []
        rep = tpx.analyze_with_proxy(self.positions, self.center, data_with(6), self.cfg,
                                     builder=builder_from(self.small, calls))
        self.assertEqual(calls, [])                     # nem gerou o modelo oculto
        self.assertFalse(any("modelo oculto" in n for n in rep.notes))
        self.assertFalse(rep.ok)

    def test_falls_back_to_real_mesh_when_proxy_fails(self):
        def broken(_data):
            raise RuntimeError("manifold3d ausente")
        rep = tpx.analyze_with_proxy(self.positions, self.center, data_with(24), self.cfg, builder=broken)
        self.assertFalse(rep.ok)
        self.assertTrue(any("indisponível" in n and "manifold3d" in n for n in rep.notes))

    def test_cancel(self):
        with self.assertRaises(AnalysisCancelled):
            tpx.analyze_with_proxy(self.positions, self.center, data_with(24), self.cfg,
                                   cancel_check=lambda: True, builder=builder_from(self.small))

    def test_progress_is_monotonic_and_ends_at_one(self):
        seen = []
        tpx.analyze_with_proxy(self.positions, self.center, data_with(24), self.cfg,
                               progress=seen.append, builder=builder_from(self.small))
        self.assertEqual(seen[-1], 1.0)
        self.assertEqual(seen, sorted(seen))


class SnapSpeedupTest(unittest.TestCase):
    """Descarte por vizinhança, grade montada por expansão e triângulos grandes em bloco: o resultado não muda."""

    @staticmethod
    def brute(points, normals, tris, max_distance=tpx.SNAP_MAX_DISTANCE_MM, min_dot=tpx.SNAP_MIN_NORMAL_DOT):
        a, b, c = tris[:, 0], tris[:, 1], tris[:, 2]
        nrm = np.cross(b - a, c - a)
        nrm /= np.linalg.norm(nrm, axis=1)[:, None]
        unit = normals / np.linalg.norm(normals, axis=1)[:, None]
        out = points.copy()
        best = np.full(len(points), max_distance)
        for i in range(len(points)):
            ok = nrm @ unit[i] >= min_dot
            if not ok.any():
                continue
            t = np.flatnonzero(ok)
            cp = tpx._closest_on_triangles(np.tile(points[i], (len(t), 1)), a[t], b[t], c[t])
            d = np.linalg.norm(cp - points[i], axis=1)
            j = int(np.argmin(d))
            if d[j] <= best[i]:
                best[i] = d[j]
                out[i] = cp[j]
        return out

    def _points(self, coarse, n, seed):
        rng = np.random.default_rng(seed)
        v0, v1, v2 = coarse[:, 0], coarse[:, 1], coarse[:, 2]
        nrm = np.cross(v1 - v0, v2 - v0)
        nrm /= np.linalg.norm(nrm, axis=1)[:, None]
        idx = rng.integers(0, len(coarse), n)
        r = rng.random((n, 2))
        flip = r.sum(1) > 1
        r[flip] = 1 - r[flip]
        return v0[idx] + r[:, :1] * (v1[idx] - v0[idx]) + r[:, 1:] * (v2[idx] - v0[idx]), nrm[idx]

    def test_matches_brute_force_with_long_thin_triangles(self):
        fine = hollow_rounded_shell(30, 60, 8, 3.0, 0.5, segments=40)       # tiras longas dos arcos + faces grandes
        p, n = self._points(hollow_rounded_shell(30, 60, 8, 3.0, 0.5, segments=6), 300, 5)
        pts, _, moved = tpx.snap_to_surface(p, n, fine)
        self.assertTrue(moved.all())
        want = self.brute(p, n, fine)
        self.assertLess(np.linalg.norm(pts - want, axis=1).max(), 1e-9)

    def test_triangles_far_from_every_point_are_dropped_without_changing_the_result(self):
        slab = box(300, 200, 1.0)
        rng = np.random.default_rng(2)
        p = np.c_[rng.uniform(100, 140, 400), rng.uniform(60, 90, 400), rng.uniform(0.1, 0.9, 400)]
        n = np.tile([[0.0, 0.0, 1.0]], (len(p), 1))
        surface = tpx._SnapSurface(slab, p)
        self.assertIsNotNone(surface.grid)
        self.assertLessEqual(len(surface.grid.a), len(slab))
        a, _, ma = tpx.snap_to_surface(p, n, slab)
        b, _, mb = tpx.snap_to_surface(p, n, slab, surface=surface)
        np.testing.assert_array_equal(ma, mb)
        np.testing.assert_allclose(a, b)
        self.assertTrue(ma.all())
        np.testing.assert_allclose(a[:, 2], 0.5)

    def test_nothing_near_means_nothing_moves(self):
        slab = box(10, 10, 1.0)
        p = np.array([[100.0, 100.0, 100.0]])
        pts, _, moved = tpx.snap_to_surface(p, [[0, 0, 1]], slab)
        self.assertFalse(moved.any())
        np.testing.assert_allclose(pts, p)
        self.assertIsNone(tpx._SnapSurface(slab, p).grid)

    def test_cull_keeps_every_triangle_that_can_reach_a_point(self):
        fine = hollow_rounded_shell(30, 60, 8, 3.0, 0.5, segments=24)
        p, _ = self._points(hollow_rounded_shell(30, 60, 8, 3.0, 0.5, segments=6), 200, 9)
        kept = tpx._cull_triangles(fine, p, 0.4)
        a, b, c = fine[:, 0], fine[:, 1], fine[:, 2]
        reach = np.zeros(len(fine), dtype=bool)
        for q in p:                                          # todo triângulo a <= 0,4 mm de algum ponto precisa ficar
            cp = tpx._closest_on_triangles(np.tile(q, (len(fine), 1)), a, b, c)
            reach |= np.linalg.norm(cp - q, axis=1) <= 0.4
        self.assertGreater(reach.sum(), 0)
        key = lambda t: {tuple(np.round(x.ravel(), 9)) for x in t}
        self.assertTrue(key(fine[reach]) <= key(kept))

    def test_grid_build_handles_triangles_spanning_many_cells(self):
        strip = np.array([[[0, 0, 0], [60, 0.05, 0], [60, 0, 0.05]]], dtype=float)     # 60 mm x 0,05 mm
        grid = tpx._TriGrid(strip, 2.0)
        pid, tid = grid.candidate_pairs(np.array([[30.0, 0.0, 0.0], [30.0, 5.0, 5.0]]), 0.4)
        self.assertEqual(sorted(set(pid.tolist())), [0])        # o ponto em cima da tira a acha; o longe não
        self.assertEqual(set(tid.tolist()), {0})

    def test_cost_estimate_grows_with_segments_and_thinning_follows_it(self):
        pts, _ = self._points(hollow_rounded_shell(40, 80, 10, 4.0, 0.6, segments=6), 2000, 1)
        low = tpx._SnapSurface(hollow_rounded_shell(40, 80, 10, 4.0, 0.6, segments=8), pts).pairs_per_point(pts)
        high = tpx._SnapSurface(hollow_rounded_shell(40, 80, 10, 4.0, 0.6, segments=96), pts).pairs_per_point(pts)
        self.assertGreater(high, 3 * low)
        self.assertEqual(tpx._SnapSurface(np.empty((0, 3, 3)), pts).pairs_per_point(pts), 0.0)

    def test_dense_real_model_paints_fewer_points_but_still_on_the_real_surface(self):
        center = np.array([0.0, 0.0, 0.0])
        real = hollow_rounded_shell(60, 120, 12, 5.0, 0.6, segments=160)
        small = hollow_rounded_shell(60, 120, 12, 5.0, 0.6, segments=6)
        cfg = ThicknessConfig(min_thickness_mm=0.8, sample_spacing_mm=0.6)
        old_budget, tpx.SNAP_PAIR_BUDGET = tpx.SNAP_PAIR_BUDGET, 300_000
        try:
            rep = tpx.analyze_with_proxy(real.reshape(-1, 3), center, data_with(160), cfg, builder=builder_from(small))
        finally:
            tpx.SNAP_PAIR_BUDGET = old_budget
        self.assertFalse(rep.ok)
        self.assertGreater(len(rep.violations), tpx.MIN_SNAP_POINTS // 2)
        self.assertLess(len(rep.violations), tpx.MAX_SNAP_POINTS)
        self.assertTrue(rep.regions)
        pts = rep.violations[:, :3]
        again, _, _ = tpx.snap_to_surface(pts, rep.violation_normals, real)
        self.assertLess(np.linalg.norm(again - pts, axis=1).max(), 1e-6)


class SettingTest(unittest.TestCase):
    def test_hidden_model_is_not_a_setting_anymore(self):
        a = AppSettings()
        self.assertFalse(hasattr(a, "thickness_fast_enabled"))      # sempre ligado, fixo em 6 segmentos


class ProxyCacheTest(unittest.TestCase):
    def test_hidden_model_is_built_once_for_the_same_data(self):
        from geometry import thickness_proxy as tp
        calls = []

        def fake_engine(small):
            calls.append(1)
            return tp_vertices, tp_triangles

        verts = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]], dtype=float)
        tp_vertices, tp_triangles = verts, np.array([[0, 2, 1], [0, 1, 3], [1, 2, 3], [0, 3, 2]])
        tp.clear_proxy_cache()
        original = tp._engine_builder
        tp._engine_builder = fake_engine
        try:
            data = {"case_parameters": {"edge_segments": 32, "wall_thickness_mm": 1.5}}
            a = tp.build_proxy_triangles(data)
            b = tp.build_proxy_triangles(copy_of(data))
            changed = tp.build_proxy_triangles({"case_parameters": {"edge_segments": 32, "wall_thickness_mm": 2.0}})
        finally:
            tp._engine_builder = original
            tp.clear_proxy_cache()
        self.assertEqual(len(calls), 2)                   # igual = 1 vez; dado diferente = de novo
        np.testing.assert_array_equal(a, b)
        self.assertEqual(changed.shape, a.shape)


def copy_of(data):
    import copy
    return copy.deepcopy(data)
