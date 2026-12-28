"""Análise de espessura mínima (engine/thickness_analysis.py) com malhas de espessura conhecida."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from engine.primitives import rounded_box  # noqa: E402
from engine.thickness_analysis import (AnalysisCancelled, ThicknessConfig,  # noqa: E402
                                       analyze_thickness, cone_directions, prepare_triangles)


# ------------------------------------------------------------------ malhas de teste

def _ear_clip(poly):
    """Triangula um polígono simples (anti-horário) por corte de orelhas."""
    idx = list(range(len(poly)))
    out = []

    def cross(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    def inside(p, a, b, c):
        return cross(a, b, p) >= -1e-12 and cross(b, c, p) >= -1e-12 and cross(c, a, p) >= -1e-12

    guard = 0
    while len(idx) > 3 and guard < 10_000:
        guard += 1
        for k in range(len(idx)):
            i0, i1, i2 = idx[k - 1], idx[k], idx[(k + 1) % len(idx)]
            a, b, c = poly[i0], poly[i1], poly[i2]
            if cross(a, b, c) <= 1e-12:
                continue
            if any(inside(poly[j], a, b, c) for j in idx if j not in (i0, i1, i2)):
                continue
            out.append((i0, i1, i2))
            idx.pop(k)
            break
        else:
            raise RuntimeError("polígono não triangulável")
    out.append(tuple(idx))
    return out


def prism(poly, z0, z1):
    """Prisma fechado (normais para fora) a partir de um polígono 2D anti-horário -> (T, 3, 3)."""
    poly = [tuple(p) for p in poly]
    tris = []
    for a, b, c in _ear_clip(poly):
        pa, pb, pc = poly[a], poly[b], poly[c]
        tris.append([(*pa, z1), (*pb, z1), (*pc, z1)])        # tampa de cima
        tris.append([(*pa, z0), (*pc, z0), (*pb, z0)])        # tampa de baixo (invertida)
    n = len(poly)
    for i in range(n):
        p, q = poly[i], poly[(i + 1) % n]
        tris.append([(*p, z0), (*q, z0), (*q, z1)])
        tris.append([(*p, z0), (*q, z1), (*p, z1)])
    return np.array(tris, dtype=np.float64)


def box(sx, sy, sz):
    h = [(-sx / 2, -sy / 2), (sx / 2, -sy / 2), (sx / 2, sy / 2), (-sx / 2, sy / 2)]
    return prism(h, -sz / 2, sz / 2)


def mesh_to_tris(vertices, triangles):
    return np.asarray(vertices, dtype=np.float64)[np.asarray(triangles, dtype=np.int64)]


def hollow_rounded_shell(width, height, depth, radius, wall, segments=8):
    """Casca fechada: caixa arredondada externa + caixa interna com as faces invertidas (vazio)."""
    ov, ot = rounded_box(width, height, depth, radius, segments)
    iv, it = rounded_box(width - 2 * wall, height - 2 * wall, depth - 2 * wall,
                         max(radius - wall, 0.2), segments)
    outer = mesh_to_tris(ov, ot)
    inner = mesh_to_tris(iv, it)[:, [0, 2, 1], :]
    return np.concatenate([outer, inner])


DOGBONE = [(0, 0), (10, 0), (10, 4.8), (14, 4.8), (14, 0), (24, 0),
           (24, 10), (14, 10), (14, 5.2), (10, 5.2), (10, 10), (0, 10)]   # pescoço de 0,4 mm


# ------------------------------------------------------------------ testes

class DirectionsTest(unittest.TestCase):
    def test_cone_directions_unit_and_inside_cone(self):
        d = cone_directions(21, 45.0)
        self.assertEqual(d.shape, (21, 3))
        np.testing.assert_allclose(np.linalg.norm(d, axis=1), 1.0, atol=1e-9)
        self.assertTrue(np.all(d[:, 2] >= np.cos(np.radians(45.0)) - 1e-9))
        np.testing.assert_allclose(d[0], (0, 0, 1))

    def test_single_direction(self):
        d = cone_directions(1, 45.0)
        np.testing.assert_allclose(d, [[0, 0, 1]])


class SlabTest(unittest.TestCase):
    def setUp(self):
        self.tris = box(30, 30, 2.0)

    def test_thick_enough_is_ok(self):
        rep = analyze_thickness(self.tris, ThicknessConfig(min_thickness_mm=1.0))
        self.assertTrue(rep.ok, rep.to_text())
        self.assertEqual(rep.regions, [])
        self.assertEqual(rep.violating_samples, 0)

    def test_too_thin_everywhere_reports_real_thickness(self):
        rep = analyze_thickness(self.tris, ThicknessConfig(min_thickness_mm=2.5))
        self.assertFalse(rep.ok)
        self.assertAlmostEqual(rep.thinnest_mm, 2.0, delta=0.01)
        self.assertGreaterEqual(len(rep.regions), 1)
        self.assertAlmostEqual(rep.regions[0].min_thickness_mm, 2.0, delta=0.01)

    def test_exactly_at_minimum_is_ok(self):
        rep = analyze_thickness(self.tris, ThicknessConfig(min_thickness_mm=2.0))
        self.assertTrue(rep.ok, rep.to_text())

    def test_sharp_convex_edges_are_not_flagged(self):
        # Cubo grosso: arestas vivas NÃO são parede fina.
        rep = analyze_thickness(box(20, 20, 20), ThicknessConfig(min_thickness_mm=5.0))
        self.assertTrue(rep.ok, rep.to_text())

    def test_flipped_mesh_gives_same_answer(self):
        flipped = self.tris[:, [0, 2, 1], :]
        a = analyze_thickness(self.tris, ThicknessConfig(min_thickness_mm=2.5))
        b = analyze_thickness(flipped, ThicknessConfig(min_thickness_mm=2.5))
        self.assertEqual(a.ok, b.ok)
        self.assertAlmostEqual(a.thinnest_mm, b.thinnest_mm, places=6)

    def test_input_is_not_modified(self):
        before = self.tris.copy()
        analyze_thickness(self.tris, ThicknessConfig(min_thickness_mm=2.5))
        np.testing.assert_array_equal(self.tris, before)


class NeckTest(unittest.TestCase):
    def test_thin_neck_is_found_and_only_there(self):
        tris = prism(DOGBONE, 0.0, 5.0)
        rep = analyze_thickness(tris, ThicknessConfig(min_thickness_mm=0.8))
        self.assertFalse(rep.ok)
        self.assertEqual(len(rep.regions), 1, rep.to_text())
        region = rep.regions[0]
        self.assertAlmostEqual(region.min_thickness_mm, 0.4, delta=0.01)
        self.assertAlmostEqual(region.deficit_mm, 0.4, delta=0.01)
        # Tudo que violou está no pescoço (10 <= x <= 14, y entre 4.8 e 5.2).
        v = rep.violations
        self.assertTrue(np.all((v[:, 0] >= 9.9) & (v[:, 0] <= 14.1)))
        self.assertTrue(np.all((v[:, 1] >= 4.79) & (v[:, 1] <= 5.21)))
        self.assertAlmostEqual(region.worst_point[1] + 0.0, region.worst_point[1])
        self.assertAlmostEqual(abs(region.opposite_point[1] - region.worst_point[1]), 0.4, delta=0.02)

    def test_neck_ok_when_minimum_is_smaller(self):
        rep = analyze_thickness(prism(DOGBONE, 0.0, 5.0), ThicknessConfig(min_thickness_mm=0.3))
        self.assertTrue(rep.ok, rep.to_text())

    def test_two_necks_are_two_regions(self):
        # Duas peças com pescoço, distantes entre si.
        a = prism(DOGBONE, 0.0, 5.0)
        b = a + np.array([0.0, 60.0, 0.0])
        rep = analyze_thickness(np.concatenate([a, b]), ThicknessConfig(min_thickness_mm=0.8))
        self.assertEqual(len(rep.regions), 2)


class ShellTest(unittest.TestCase):
    def test_uniform_wall_has_no_false_positive_at_rounded_corners(self):
        shell = hollow_rounded_shell(40, 80, 10, 8.0, 1.5)
        rep = analyze_thickness(shell, ThicknessConfig(min_thickness_mm=1.4))
        self.assertTrue(rep.ok, rep.to_text())

    def test_shell_thinner_than_requested_reports_wall(self):
        shell = hollow_rounded_shell(40, 80, 10, 8.0, 1.5)
        rep = analyze_thickness(shell, ThicknessConfig(min_thickness_mm=1.8))
        self.assertFalse(rep.ok)
        self.assertAlmostEqual(rep.thinnest_mm, 1.5, delta=0.05)
        self.assertGreater(rep.violating_samples, 0)


class ControlTest(unittest.TestCase):
    def test_cancel(self):
        with self.assertRaises(AnalysisCancelled):
            analyze_thickness(box(30, 30, 2), ThicknessConfig(min_thickness_mm=2.5),
                              cancel_check=lambda: True)

    def test_progress_reaches_one(self):
        seen = []
        analyze_thickness(box(30, 30, 2), ThicknessConfig(min_thickness_mm=1.0), progress=seen.append)
        self.assertTrue(seen)
        self.assertAlmostEqual(seen[-1], 1.0)

    def test_sample_cap_is_respected(self):
        rep = analyze_thickness(box(60, 60, 4), ThicknessConfig(min_thickness_mm=1.0, sample_spacing_mm=0.05,
                                                               max_samples=2000))
        self.assertLessEqual(rep.samples, 2000)
        self.assertTrue(any("Amostragem" in n for n in rep.notes))

    def test_invalid_mesh(self):
        with self.assertRaises(ValueError):
            prepare_triangles(np.zeros((0, 3, 3)))
        with self.assertRaises(ValueError):
            prepare_triangles(np.zeros((4, 3, 3)))          # tudo degenerado

    def test_config_is_sanitized(self):
        cfg = ThicknessConfig(min_thickness_mm=float("nan"), rays_per_sample=-5, cone_deg=500,
                              flat_spacing_mm=-3, zone_coarse=99, workers=999).normalized()
        self.assertGreater(cfg.min_thickness_mm, 0)
        self.assertGreaterEqual(cfg.rays_per_sample, 1)
        self.assertLessEqual(cfg.cone_deg, 80.0)
        self.assertGreater(cfg.flat_spacing_mm, 0)
        self.assertLessEqual(cfg.zone_coarse, 6.0)
        self.assertLessEqual(cfg.workers, 32)
        self.assertIs(cfg.normalized().guided, True)          # idempotente


if __name__ == "__main__":
    unittest.main()


class ProcessesTest(unittest.TestCase):
    """Divisão do modelo entre processos."""

    @classmethod
    def setUpClass(cls):
        main = hollow_rounded_shell(78, 160, 9, 10, 1.5, segments=10)
        thin = hollow_rounded_shell(30, 30, 9, 3, 0.5, segments=8) + np.array([0.0, 0.0, 30.0])
        cls.mesh = np.concatenate([main, thin])

    def test_processes_give_exactly_the_serial_result(self):
        serial = analyze_thickness(self.mesh, ThicknessConfig(min_thickness_mm=0.8, workers=1))
        multi = analyze_thickness(self.mesh, ThicknessConfig(min_thickness_mm=0.8, workers=2, processes=True,
                                                             process_min_points=100))
        self.assertTrue(any("processos" in n for n in multi.notes), multi.notes)
        np.testing.assert_array_equal(serial.violations, multi.violations)
        self.assertEqual(serial.violating_samples, multi.violating_samples)

    def test_processes_can_be_switched_off(self):
        r = analyze_thickness(self.mesh, ThicknessConfig(min_thickness_mm=0.8, workers=2, processes=False,
                                                         process_min_points=100))
        self.assertFalse(any("processos" in n for n in r.notes))

    def test_broken_worker_falls_back_to_threads_with_the_same_result(self):
        from engine import thickness_analysis as ta
        serial = analyze_thickness(self.mesh, ThicknessConfig(min_thickness_mm=0.8, workers=1))
        old_exe, old_flag = ta.sys.executable, ta._proc_disabled[0]
        ta._shutdown_pool()
        ta._proc_disabled[0] = False
        ta.sys.executable = sys.executable + "-nao-existe"
        try:
            r = analyze_thickness(self.mesh, ThicknessConfig(min_thickness_mm=0.8, workers=2, processes=True,
                                                             process_min_points=100))
        finally:
            ta.sys.executable = old_exe
            ta._proc_disabled[0] = old_flag
            ta._shutdown_pool()
        self.assertTrue(any("usou threads" in n for n in r.notes), r.notes)
        np.testing.assert_array_equal(serial.violations, r.violations)

    def test_cancel_works_with_processes(self):
        with self.assertRaises(AnalysisCancelled):
            analyze_thickness(self.mesh, ThicknessConfig(min_thickness_mm=0.8, workers=2, processes=True,
                                                         process_min_points=100), cancel_check=lambda: True)
        # o pool continua usável depois do cancelamento
        r = analyze_thickness(self.mesh, ThicknessConfig(min_thickness_mm=0.8, workers=2, processes=True,
                                                         process_min_points=100))
        self.assertFalse(r.ok)


def _viol_set(report):
    return {tuple(np.round(r[:3], 4)) for r in report.violations}


def wedge(length=100.0, depth=40.0, thin=0.5, thick=1.0):
    """Cunha: a espessura vai de `thin` a `thick` ao longo de X (dois planos quase paralelos, nada de feição no meio)."""
    return prism([(0, 0), (length, 0), (length, thick), (0, thin)], 0.0, depth)


class GuidedSamplingTest(unittest.TestCase):
    """Amostragem guiada por feições: mede bem menos pontos e acha EXATAMENTE o que a varredura completa acha."""

    @classmethod
    def setUpClass(cls):
        from engine.thickness_analysis import clear_segment_cache
        clear_segment_cache()
        main = hollow_rounded_shell(78, 160, 9, 10, 1.5, segments=16)
        thin = hollow_rounded_shell(30, 30, 9, 3, 0.5, segments=8) + np.array([0.0, 0.0, 30.0])
        cls.thick_case = main
        cls.mixed = np.concatenate([main, thin])

    def _both(self, mesh, minimum=0.8, **kw):
        base = dict(min_thickness_mm=minimum, workers=1, processes=False, use_cache=False)
        base.update(kw)
        guided = analyze_thickness(mesh, ThicknessConfig(**base))
        full = analyze_thickness(mesh, ThicknessConfig(guided=False, **base))
        return guided, full

    def test_same_violations_as_the_full_sweep(self):
        for name, mesh, minimum in (("capa+parte fina", self.mixed, 0.8), ("dogbone", prism(DOGBONE, 0.0, 5.0), 0.8),
                                    ("laje fina", box(40, 40, 2.0), 2.5), ("capa ok", self.thick_case, 0.8)):
            g, f = self._both(mesh, minimum)
            self.assertEqual(g.ok, f.ok, name)
            self.assertEqual(_viol_set(g), _viol_set(f), name)
            self.assertAlmostEqual(g.thinnest_mm if np.isfinite(g.thinnest_mm) else 0.0,
                                   f.thinnest_mm if np.isfinite(f.thinnest_mm) else 0.0, places=6, msg=name)
            self.assertEqual(len(g.regions), len(f.regions), name)

    def test_measures_far_fewer_points_on_a_good_case(self):
        g, f = self._both(self.thick_case)
        self.assertTrue(g.ok and f.ok)
        self.assertEqual(g.full_samples, f.samples)
        self.assertLess(g.samples, 0.25 * f.samples)
        self.assertGreater(g.zone_samples, 0)
        self.assertGreater(g.flat_samples, 0)
        self.assertTrue(any("Verificação guiada" in n for n in g.notes))

    def test_big_flat_plate_is_checked_only_a_few_times(self):
        plate = box(200, 200, 3.0)
        g, f = self._both(plate, 2.0)
        self.assertTrue(g.ok)
        self.assertLess(g.samples, 0.1 * f.samples)
        self.assertLess(g.flat_samples, 2 * 20 * 20 + 10)       # uma por célula de 10 mm nas duas faces grandes

    def test_wedge_thin_region_far_from_any_edge_is_found_by_the_cascade(self):
        mesh = wedge()
        g, f = self._both(mesh, 0.8)
        self.assertFalse(f.ok)
        self.assertEqual(_viol_set(g), _viol_set(f))
        self.assertGreater(g.refined_samples, 0)                # só a cascata chega no meio da cunha
        self.assertAlmostEqual(g.thinnest_mm, f.thinnest_mm, places=6)

    def test_refine_round_cap_still_gives_the_complete_answer(self):
        mesh = wedge()
        g, f = self._both(mesh, 0.8, max_refine_rounds=1)
        self.assertEqual(_viol_set(g), _viol_set(f))
        self.assertTrue(any("rodadas" in n for n in g.notes), g.notes)

    def test_guided_false_measures_everything(self):
        _g, f = self._both(box(30, 30, 2.0), 1.0)
        self.assertEqual(f.samples, f.full_samples)

    def test_feature_edges_of_a_box_are_its_twelve_edges(self):
        from engine.thickness_features import feature_edges, weld_vertices
        v0, e1, e2, n_unit, _raw, _areas = prepare_triangles(box(10, 20, 30))
        ids, verts = weld_vertices(v0, e1, e2)
        self.assertEqual(len(verts), 8)
        a, b, tri_feature = feature_edges(ids, verts, n_unit, np.cos(np.radians(0.5)))
        self.assertEqual(len(a), 12)                            # as diagonais das faces são coplanares: não contam
        self.assertTrue(tri_feature.all())


class SegmentCacheTest(unittest.TestCase):
    def setUp(self):
        from engine.thickness_analysis import clear_segment_cache
        clear_segment_cache()
        main = hollow_rounded_shell(78, 160, 9, 10, 1.5, segments=10)
        thin = hollow_rounded_shell(30, 30, 9, 3, 0.5, segments=8) + np.array([0.0, 0.0, 30.0])
        self.mesh = np.concatenate([main, thin])

    def test_second_run_reuses_the_segments_and_gives_the_same_answer(self):
        cfg = ThicknessConfig(min_thickness_mm=0.8, workers=1, processes=False)
        first = analyze_thickness(self.mesh, cfg)
        second = analyze_thickness(self.mesh, cfg)
        self.assertEqual(first.cache_hits, 0)
        self.assertGreater(second.cache_segments, 0)
        self.assertEqual(second.cache_hits, second.cache_segments)
        np.testing.assert_array_equal(first.violations, second.violations)
        self.assertEqual(first.thinnest_mm, second.thinnest_mm)

    def test_a_change_only_remeasures_the_changed_part(self):
        cfg = ThicknessConfig(min_thickness_mm=0.8, workers=1, processes=False)
        analyze_thickness(self.mesh, cfg)
        moved = self.mesh.copy()
        far = moved[:, :, 2].mean(axis=1) > 20.0                 # só a parte fina (lá em cima em Z) muda de lugar
        moved[far] += np.array([0.0, 0.0, 1.0])
        again = analyze_thickness(moved, cfg)
        self.assertGreater(again.cache_hits, 0)                  # a capa principal não mudou: reaproveitada
        self.assertLess(again.cache_hits, again.cache_segments)  # a parte que mudou foi medida de novo
        fresh = analyze_thickness(moved, ThicknessConfig(min_thickness_mm=0.8, workers=1, processes=False,
                                                         use_cache=False))
        np.testing.assert_array_equal(np.sort(again.violations, axis=0), np.sort(fresh.violations, axis=0))

    def test_cache_can_be_switched_off(self):
        cfg = ThicknessConfig(min_thickness_mm=0.8, workers=1, processes=False, use_cache=False)
        analyze_thickness(self.mesh, cfg)
        again = analyze_thickness(self.mesh, cfg)
        self.assertEqual(again.cache_hits, 0)

    def test_cache_is_bounded(self):
        from engine.thickness_analysis import _SegmentCache
        cache = _SegmentCache(2000)
        for i in range(50):
            cache.put(bytes([i]), np.zeros(10), np.zeros((10, 3)))
        self.assertLessEqual(cache.used_bytes, 2000)
        self.assertIsNone(cache.get(bytes([0])))                 # os mais antigos saíram
        self.assertIsNotNone(cache.get(bytes([49])))


class MemoryBudgetTest(unittest.TestCase):
    def test_budget_is_at_least_the_floor_and_shrinks_with_more_workers(self):
        from engine import thickness_analysis as ta
        from engine.parallel import total_ram_bytes
        self.assertGreater(total_ram_bytes(), 0)
        one, many = ta.memory_budget(1), ta.memory_budget(32)
        self.assertGreaterEqual(many[0], ta._MAX_MATRIX)
        self.assertGreaterEqual(many[1], ta._MAX_PAIRS)
        self.assertGreaterEqual(one[0], many[0])
        self.assertLessEqual(one[0], ta._MATRIX_CAP)

    def test_all_cores_by_default(self):
        from engine.parallel import cpu_count
        from engine.thickness_analysis import resolve_thickness_workers
        self.assertEqual(resolve_thickness_workers(ThicknessConfig().normalized()), min(32, max(1, cpu_count() - (0 if cpu_count() <= 2 else 1 if cpu_count() <= 4 else 2))))
        self.assertEqual(resolve_thickness_workers(ThicknessConfig(workers=3).normalized()), 3)


def _wall_with_chamfered_hole(t=1.2, hw=5.0, hh=3.0, b=0.8, segs=6, half=20.0):
    """Parede de espessura `t` com um furo retangular de boca chanfrada (45 graus): a suavização do furo."""
    prof = [(0.0, 0.0), (t - b, 0.0)] + [(t - b + b * k / segs, b * k / segs) for k in range(1, segs + 1)]
    rings = [[(-(hw + o), -(hh + o), z), ((hw + o), -(hh + o), z), ((hw + o), (hh + o), z), (-(hw + o), (hh + o), z)]
             for z, o in prof]
    outer_top = [(-half, -half, t), (half, -half, t), (half, half, t), (-half, half, t)]
    outer_bot = [(-half, -half, 0), (half, -half, 0), (half, half, 0), (-half, half, 0)]
    tris = []

    def quad(a, b_, c, d):
        tris.extend([(a, b_, c), (a, c, d)])

    for i in range(4):
        j = (i + 1) % 4
        quad(outer_top[i], outer_top[j], rings[-1][j], rings[-1][i])
        quad(outer_bot[j], outer_bot[i], rings[0][i], rings[0][j])
        quad(outer_bot[i], outer_bot[j], outer_top[j], outer_top[i])
        for r in range(len(rings) - 1):
            quad(rings[r][j], rings[r][i], rings[r + 1][i], rings[r + 1][j])
    return np.array(tris, dtype=float)


class HoleMouthBevelTest(unittest.TestCase):
    def test_whole_bevel_is_flagged_not_only_some_points(self):
        # A boca chanfrada do furo é uma face inclinada (45 graus). A espessura até o fundo (z) é a mesma ao longo
        # de todo o trecho: TODOS os pontos finos precisam sair vermelhos, não só alguns (o leque fixo de raios
        # só acertava a perpendicular da parede oposta por acaso).
        minimum = 1.0
        for guided in (True, False):
            cfg = ThicknessConfig(min_thickness_mm=minimum, processes=False, workers=1, guided=guided)
            report = analyze_thickness(_wall_with_chamfered_hole(), cfg)
            pts, th, nr = report.sampled_points, report.sampled_thickness, report.sampled_normals
            bevel = (np.abs(pts[:, 0]) <= 5.81) & (np.abs(pts[:, 1]) <= 3.81) & (nr[:, 2] > 0.6) \
                & (nr[:, 2] < 0.99) & (pts[:, 2] < minimum - 0.05)
            self.assertGreater(int(bevel.sum()), 10)
            self.assertTrue(bool(np.all(th[bevel] < minimum - 0.02)),
                            "pontos finos da boca do furo ficaram sem marca (guiado=%s)" % guided)
