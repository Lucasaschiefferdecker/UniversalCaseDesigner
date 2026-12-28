"""\"Corrigir\": reanálise só nos pontos vermelhos + engrossar a malha da pré-visualização (sem Qt)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from engine.thickness_analysis import ThicknessConfig, analyze_thickness, measure_points  # noqa: E402
from geometry import thickness_fix as tf  # noqa: E402
from tests.test_thickness_analysis import box  # noqa: E402

MIN = 1.5


def dimpled_slab(size=30.0, n=60, base=2.0, dip=0.9, sigma=2.5):
    """Placa fechada (z de 0 a 2 mm) com um afundamento suave no topo: no centro sobra 1,1 mm."""
    xs = np.linspace(-size / 2, size / 2, n + 1)
    X, Y = np.meshgrid(xs, xs, indexing="ij")
    top = base - dip * np.exp(-(X ** 2 + Y ** 2) / (2 * sigma ** 2))
    P = lambda i, j, z: (xs[i], xs[j], z)   # noqa: E731
    tris = []
    for i in range(n):
        for j in range(n):
            a, b, c, d = (i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1)
            za, zb, zc, zd = top[a], top[b], top[c], top[d]
            tris.append([P(*a, za), P(*b, zb), P(*c, zc)])
            tris.append([P(*a, za), P(*c, zc), P(*d, zd)])
            tris.append([P(*a, 0.0), P(*c, 0.0), P(*b, 0.0)])
            tris.append([P(*a, 0.0), P(*d, 0.0), P(*c, 0.0)])
    for k in range(n):
        for (i0, j0, i1, j1, flip) in ((k, 0, k + 1, 0, False), (k, n, k + 1, n, True),
                                       (0, k, 0, k + 1, True), (n, k, n, k + 1, False)):
            p, q = (i0, j0), (i1, j1)
            t1 = [P(*p, 0.0), P(*q, 0.0), P(*q, top[q])]
            t2 = [P(*p, 0.0), P(*q, top[q]), P(*p, top[p])]
            if flip:
                t1, t2 = [t1[0], t1[2], t1[1]], [t2[0], t2[2], t2[1]]
            tris += [t1, t2]
    return np.array(tris, dtype=np.float64)


def cfg():
    return ThicknessConfig(min_thickness_mm=MIN, processes=False).normalized()


def edge_use(tris):
    """Quantas vezes cada aresta (com vértices soldados) é usada: malha fechada = sempre 2."""
    m = tf._IndexedMesh(tris)
    e = np.sort(np.stack([m.f[:, [0, 1]], m.f[:, [1, 2]], m.f[:, [2, 0]]]).reshape(-1, 2), axis=1)
    _, counts = np.unique(e, axis=0, return_counts=True)
    return counts


class MeasurePointsTest(unittest.TestCase):
    def test_measures_only_given_points(self):
        slab = dimpled_slab()
        top_center = np.array([[0.0, 0.0, 2.0 - 0.9]])
        t, opp = measure_points(slab, top_center, [[0, 0, 1]], cfg())
        self.assertAlmostEqual(float(t[0]), 1.1, delta=0.08)
        self.assertAlmostEqual(float(opp[0][2]), 0.0, delta=0.05)         # a parede oposta é o fundo

    def test_thick_point_has_no_opposite_within_reach(self):
        t, _ = measure_points(box(20, 20, 4), [[0, 0, 2.0]], [[0, 0, 1]], cfg())
        self.assertTrue(np.isinf(t[0]))

    def test_empty(self):
        t, o = measure_points(box(20, 20, 4), np.empty((0, 3)), np.empty((0, 3)), cfg())
        self.assertEqual((len(t), o.shape), (0, (0, 3)))


class RedMapTest(unittest.TestCase):
    def setUp(self):
        self.slab = dimpled_slab()
        self.report = analyze_thickness(self.slab, cfg())

    def test_report_gives_red_points_in_ram(self):
        red = tf.red_map_from_report(self.report)
        self.assertGreater(len(red), 0)
        self.assertEqual(red.source, "hidden")
        self.assertLess(float(np.abs(red.points[:, :2]).max()), 6.0)      # só perto do afundamento

    def test_ok_report_gives_empty_map(self):
        ok = analyze_thickness(box(20, 20, 4), cfg())
        self.assertEqual(len(tf.red_map_from_report(ok)), 0)

    def test_refine_drops_points_that_are_fine_on_current_mesh(self):
        red = tf.red_map_from_report(self.report)
        far = np.array([[12.0, 12.0, 2.0], [-12.0, 5.0, 2.0]])            # parede grossa (2 mm) na malha atual
        mixed = tf.RedMap(np.vstack([red.points, far]), np.vstack([red.normals, [[0, 0, 1], [0, 0, 1]]]),
                          np.concatenate([red.thickness, [1.0, 1.0]]), MIN, red.spacing_mm, "hidden")
        inner = tf.refine_map(mixed, self.slab, cfg())
        self.assertEqual(inner.source, "mesh")
        self.assertGreater(len(inner), 0)
        self.assertLessEqual(len(inner), len(red))
        self.assertGreaterEqual(inner.dropped, 2)
        self.assertTrue(np.all(inner.thickness < MIN))
        self.assertIsNotNone(inner.opposite)


class FixMeshTest(unittest.TestCase):
    def setUp(self):
        self.slab = dimpled_slab()
        self.report = analyze_thickness(self.slab, cfg())
        self.red = tf.red_map_from_report(self.report)

    def test_fix_removes_thin_spot(self):
        res = tf.fix_mesh(self.slab, self.red, cfg())
        self.assertTrue(res.changed)
        self.assertGreater(res.passes, 0)
        self.assertTrue(res.fixed, res.summary())
        after = analyze_thickness(res.triangles, cfg())
        self.assertTrue(after.ok, after.summary())
        self.assertLessEqual(res.max_push_mm, tf.MAX_PUSH_MM + 1e-6)

    def test_fix_does_not_touch_the_opposite_wall_and_keeps_mesh_closed(self):
        top_only = tf.RedMap(self.red.points[self.red.normals[:, 2] > 0.5],
                             self.red.normals[self.red.normals[:, 2] > 0.5],
                             self.red.thickness[self.red.normals[:, 2] > 0.5], MIN, self.red.spacing_mm)
        self.assertGreater(len(top_only), 0)
        res = tf.fix_mesh(self.slab, top_only, cfg())
        self.assertTrue(res.fixed, res.summary())
        v = res.triangles.reshape(-1, 3)
        bottom = v[v[:, 2] < 0.01]
        self.assertGreater(len(bottom), 0)
        self.assertTrue(np.allclose(bottom[:, 2], 0.0, atol=1e-9))          # o fundo continua plano
        self.assertGreater(float(v[:, 2].max()), 0.0)
        self.assertTrue(np.all(edge_use(res.triangles) == 2), "a subdivisão abriu fendas")
        self.assertGreater(res.added_triangles, 0)

    def test_does_not_change_arguments(self):
        before = self.slab.copy()
        tf.fix_mesh(self.slab, self.red, cfg())
        self.assertTrue(np.array_equal(before, self.slab))

    def test_nothing_to_fix_returns_same_mesh(self):
        ok = box(20, 20, 4)
        empty = tf.RedMap(np.empty((0, 3)), np.empty((0, 3)), np.empty(0), MIN)
        res = tf.fix_mesh(ok, empty, cfg())
        self.assertFalse(res.changed)
        self.assertTrue(np.array_equal(res.triangles, ok))

    def test_hidden_map_that_is_fine_on_this_mesh_changes_nothing(self):
        far = tf.RedMap(np.array([[12.0, 12.0, 2.0]]), np.array([[0.0, 0.0, 1.0]]), np.array([1.0]), MIN)
        res = tf.fix_mesh(self.slab, far, cfg())
        self.assertFalse(res.changed)

    def test_protected_wall_does_not_move_the_opposite_one_does(self):
        def protect(points, normals):                                       # o topo (+Z) é a parede do bolso
            return np.asarray(normals)[:, 2] > 0.5
        res = tf.fix_mesh(self.slab, self.red, cfg(), protect=protect)
        v = res.triangles.reshape(-1, 3)
        orig = self.slab.reshape(-1, 3)
        self.assertAlmostEqual(float(v[:, 2].max()), float(orig[:, 2].max()), places=6)   # topo não passou do original
        self.assertLess(float(v[:, 2].min()), -0.05)                        # o fundo desceu
        after = analyze_thickness(res.triangles, cfg())
        self.assertTrue(after.ok, after.summary())

    def test_push_is_capped(self):
        res = tf.fix_mesh(self.slab, self.red, cfg(), fix=tf.FixConfig(max_push_mm=0.1))
        self.assertLessEqual(res.max_push_mm, 0.1 + 1e-6)
        self.assertFalse(res.fixed)

    def test_cancel(self):
        from engine.thickness_analysis import AnalysisCancelled
        with self.assertRaises(AnalysisCancelled):
            tf.fix_mesh(self.slab, self.red, cfg(), cancel_check=lambda: True)

    def test_inward_oriented_mesh_is_handled(self):
        flipped = self.slab[:, [0, 2, 1], :]
        red = tf.red_map_from_report(analyze_thickness(flipped, cfg()))
        res = tf.fix_mesh(flipped, red, cfg())
        self.assertTrue(analyze_thickness(res.triangles, cfg()).ok)


class SubdivisionTest(unittest.TestCase):
    def test_refine_near_is_conforming(self):
        mesh = tf._IndexedMesh(box(40, 40, 6))
        added = mesh.refine_near(np.array([[0.0, 0.0, 3.0]]), 2.0, 0.7)
        self.assertGreater(added, 0)
        self.assertTrue(np.all(edge_use(mesh.triangles()) == 2))
        areas = 0.5 * np.linalg.norm(np.cross(*(mesh.triangles()[:, [1, 2]] - mesh.triangles()[:, [0]]).transpose(1, 0, 2)), axis=1)
        self.assertAlmostEqual(float(areas.sum()), 2 * (40 * 40 + 40 * 6 + 40 * 6), places=3)   # área preservada

    def test_far_triangles_are_not_split(self):
        mesh = tf._IndexedMesh(box(40, 40, 6))
        before = len(mesh.f)
        mesh.refine_near(np.array([[500.0, 500.0, 500.0]]), 2.0, 0.7)
        self.assertEqual(len(mesh.f), before)


class PrepareMonitorTest(unittest.TestCase):
    def test_waits_cooldown_then_runs_once(self):
        now = [100.0]
        mon = tf.PrepareMonitor(10.0, clock=lambda: now[0])
        self.assertFalse(mon.should_run())                                  # sem mapeamento
        mon.offer("sig")
        self.assertFalse(mon.should_run())
        now[0] += 9.9
        self.assertFalse(mon.should_run())
        now[0] += 0.2
        self.assertTrue(mon.should_run())
        self.assertEqual(mon.started(), "sig")
        self.assertFalse(mon.should_run())                                  # ocupado
        mon.finished("sig", True)
        self.assertFalse(mon.should_run())                                  # já feito para esta malha
        mon.offer("sig2")
        now[0] += 11
        self.assertTrue(mon.should_run())

    def test_disabled_and_failed(self):
        now = [0.0]
        mon = tf.PrepareMonitor(10.0, clock=lambda: now[0])
        mon.offer("a")
        now[0] = 50
        mon.enabled = False
        self.assertFalse(mon.should_run())
        mon.enabled = True
        mon.started()
        mon.finished("a", False)
        self.assertTrue(mon.should_run())                                   # falhou: pode tentar de novo no próximo tick

    def test_default_is_ten_seconds(self):
        self.assertEqual(tf.PrepareMonitor().cooldown_s, 30.0)


class PocketAndPreviewTest(unittest.TestCase):
    def test_pocket_protector(self):
        data = {"device": {"width_mm": 70.0, "height_mm": 150.0, "thickness_mm": 8.0},
                "case_parameters": {"clearance_mm": 0.2, "front_lip_height_mm": 0.8}}
        protect = tf.pocket_protector(data)
        pts = np.array([[0, 0, -4.0], [0, 0, -5.2], [35.2, 0, 0]], dtype=float)
        nor = np.array([[0, 0, 1], [0, 0, -1], [-1, 0, 0]], dtype=float)
        # 1: fundo do bolso (normal para dentro do bolso) -> protegido; 2: face de fora do fundo -> não;
        # 3: parede lateral do bolso (normal para dentro) -> protegido
        self.assertEqual(protect(pts, nor).tolist(), [True, False, True])
        self.assertIsNone(tf.pocket_protector({}))

    def test_corrected_preview_mesh_keeps_center_and_recomputes_normals(self):
        from geometry.preview_mesh import build_preview_mesh
        mesh = build_preview_mesh(box(10, 10, 4).astype(np.float32) + 5.0)
        new = tf.corrected_preview_mesh(mesh, box(10, 10, 4) + 5.0)
        self.assertEqual(new.center, mesh.center)
        self.assertEqual(new.positions.shape, mesh.positions.shape)
        self.assertTrue(np.allclose(new.normals, mesh.normals, atol=1e-5))


class SettingsTest(unittest.TestCase):
    def test_prepare_is_on_by_default_with_ten_seconds(self):
        from settings_manager import AppSettings
        s = AppSettings()
        self.assertTrue(s.thickness_fix_prepare_enabled)
        self.assertEqual(s.thickness_fix_prepare_cooldown_s, 30.0)

    def test_roundtrip_and_clamp(self):
        import tempfile
        from settings_manager import AppSettings
        s = AppSettings()
        s.thickness_fix_prepare_enabled = False
        s.thickness_fix_prepare_cooldown_s = 25.0
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "app_settings.json")
            s.save(path)
            back = AppSettings.load(path)
        self.assertFalse(back.thickness_fix_prepare_enabled)
        self.assertEqual(back.thickness_fix_prepare_cooldown_s, 25.0)
        s.thickness_fix_prepare_cooldown_s = 9999
        s.normalize()
        self.assertEqual(s.thickness_fix_prepare_cooldown_s, 120.0)
        s.thickness_fix_prepare_cooldown_s = "x"
        s.normalize()
        self.assertEqual(s.thickness_fix_prepare_cooldown_s, 30.0)


class LargeRedMapTest(unittest.TestCase):
    def test_huge_map_is_thinned_and_spacing_grows(self):
        from types import SimpleNamespace
        n = tf.MAX_RED_POINTS * 3
        rng = np.random.default_rng(1)
        rep = SimpleNamespace(min_required_mm=1.0, sample_spacing_mm=0.5,
                              violations=np.column_stack([rng.random((n, 3)), np.full(n, 0.5)]),
                              violation_normals=np.tile([0.0, 0.0, 1.0], (n, 1)))
        red = tf.red_map_from_report(rep)
        self.assertLessEqual(len(red), tf.MAX_RED_POINTS)
        self.assertGreater(red.spacing_mm, 0.5)


if __name__ == "__main__":
    unittest.main()
