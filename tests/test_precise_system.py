"""Sistema de verificação PRECISO (nuvem uniforme de pontos): independe das faces da malha; config, nuvem e botão."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from engine.thickness_analysis import ThicknessConfig, analyze_thickness, prepare_triangles  # noqa: E402
from engine.thickness_features import sample_cloud  # noqa: E402
from geometry import thickness_check as tc  # noqa: E402
from geometry import thickness_cloud as tcloud  # noqa: E402
from settings_manager import AppSettings  # noqa: E402
from tests.test_thickness_analysis import DOGBONE, prism  # noqa: E402


def _subdivide(tris):
    a, b, c = tris[:, 0], tris[:, 1], tris[:, 2]
    ab, bc, ca = (a + b) / 2, (b + c) / 2, (c + a) / 2
    return np.concatenate([np.stack(x, 1) for x in ((a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca))])


def _mesh(levels):
    tris = np.asarray(prism(DOGBONE, 0.0, 5.0), dtype=np.float64)
    for _ in range(levels):
        tris = _subdivide(tris)
    return tris


def _cfg(**kw):
    return ThicknessConfig(min_thickness_mm=0.8, processes=False, cloud=True, cloud_spacing_mm=0.4, **kw)


class CloudSamplingTest(unittest.TestCase):
    def test_point_count_does_not_depend_on_triangle_count(self):
        counts = []
        for levels in (0, 1, 2, 3):
            tris = _mesh(levels)
            v0, e1, e2, n, _nraw, areas = prepare_triangles(tris)
            pts, nrm, used = sample_cloud(v0, e1, e2, n, areas, 0.4, 2_000_000)
            counts.append(len(pts))
            self.assertAlmostEqual(used, 0.4, places=6)
        self.assertLessEqual(max(counts) - min(counts), 0.02 * max(counts), counts)     # 44 -> 2816 triângulos

    def test_density_is_roughly_one_point_per_spacing_squared(self):
        tris = _mesh(1)
        v0, e1, e2, n, _nraw, areas = prepare_triangles(tris)
        pts, _nrm, used = sample_cloud(v0, e1, e2, n, areas, 0.5, 2_000_000)
        expected = areas.sum() / (used * used)
        self.assertTrue(0.5 * expected < len(pts) < 1.6 * expected, (len(pts), expected))

    def test_both_faces_of_a_thin_wall_get_points(self):
        # o pescoço tem 0,4 mm: as duas faces caem na mesma célula e precisam de um ponto cada (orientação diferente)
        tris = _mesh(0)
        v0, e1, e2, n, _nraw, areas = prepare_triangles(tris)
        pts, nrm, _ = sample_cloud(v0, e1, e2, n, areas, 1.0, 2_000_000)
        neck = (np.abs(pts[:, 0] - 12.0) < 1.5) & (np.abs(pts[:, 2] - 2.5) < 2.0)
        self.assertTrue(((nrm[:, 1] > 0.9) & neck).any() and ((nrm[:, 1] < -0.9) & neck).any())

    def test_budget_grows_spacing_instead_of_exploding(self):
        tris = _mesh(0)
        v0, e1, e2, n, _nraw, areas = prepare_triangles(tris)
        pts, _nrm, used = sample_cloud(v0, e1, e2, n, areas, 0.05, 3_000)
        self.assertLessEqual(len(pts), 3_000)
        self.assertGreater(used, 0.05)


class CloudAnalysisTest(unittest.TestCase):
    def test_same_result_for_coarse_and_dense_meshes(self):
        reports = [analyze_thickness(_mesh(levels), _cfg()) for levels in (0, 2)]
        self.assertEqual([r.ok for r in reports], [False, False])
        self.assertAlmostEqual(reports[0].thinnest_mm, reports[1].thinnest_mm, delta=0.03)
        self.assertEqual(len(reports[0].regions), len(reports[1].regions))
        self.assertLessEqual(abs(reports[0].samples - reports[1].samples), 0.02 * reports[0].samples)
        self.assertTrue(any("PRECISO" in note for note in reports[0].notes))

    def test_measures_every_sample_no_pool_no_refine(self):
        rep = analyze_thickness(_mesh(0), _cfg())
        self.assertEqual(rep.refined_samples, 0)
        self.assertEqual(rep.flat_samples, 0)
        self.assertEqual(len(rep.sampled_points), rep.samples)
        self.assertEqual(rep.thinnest_mm, rep.sampled_thickness.min())

    def test_native_is_unchanged(self):
        rep = analyze_thickness(_mesh(0), ThicknessConfig(min_thickness_mm=0.8, processes=False))
        self.assertFalse(any("PRECISO" in note for note in rep.notes))

    def test_ok_part_reports_ok(self):
        tris = np.asarray(prism([(0, 0), (20, 0), (20, 20), (0, 20)], 0.0, 5.0), dtype=np.float64)
        self.assertTrue(analyze_thickness(tris, _cfg()).ok)


class CloudDataTest(unittest.TestCase):
    def test_build_cloud_colors_and_centering(self):
        rep = analyze_thickness(_mesh(0), _cfg())
        center = np.array([12.0, 5.0, 2.5])
        data = tcloud.build_cloud(rep, center)
        self.assertEqual(data.shape, (len(rep.sampled_points), 6))
        self.assertEqual(data.dtype, np.float32)
        def has(color):
            return bool(np.all(np.isclose(data[:, 3:], np.asarray(color, dtype=np.float32)), axis=1).any())
        self.assertTrue(has(tcloud.CLOUD_RED))
        self.assertTrue(has(tcloud.CLOUD_OK))
        self.assertTrue(np.allclose(data[:, :3].mean(axis=0), rep.sampled_points.mean(axis=0) - center, atol=0.05))
        self.assertTrue((data[-1, 3:] == np.asarray(tcloud.CLOUD_RED, dtype=np.float32)).all())   # vermelhos por último

    def test_build_cloud_none_without_samples(self):
        self.assertIsNone(tcloud.build_cloud(None))


class ConfigAndSettingsTest(unittest.TestCase):
    def test_thickness_config_system(self):
        self.assertFalse(tc.thickness_config({}, 0.8).cloud)
        cfg = tc.thickness_config({}, 0.8, system="precise", cloud_spacing_mm=0.35)
        self.assertTrue(cfg.cloud)
        self.assertAlmostEqual(cfg.cloud_spacing_mm, 0.35)
        self.assertAlmostEqual(tc.thickness_config({}, 0.8, system="precise", cloud_spacing_mm=99).cloud_spacing_mm, 3.0)

    def test_settings_defaults_and_validation(self):
        s = AppSettings()
        self.assertEqual(s.thickness_system, "native")
        self.assertAlmostEqual(s.thickness_precise_spacing_mm, 0.5)
        s.thickness_system = "lixo"
        s.thickness_precise_spacing_mm = 0.0
        s.normalize()
        self.assertEqual(s.thickness_system, "native")
        self.assertAlmostEqual(s.thickness_precise_spacing_mm, 0.1)

    def test_settings_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "settings.json")
            s = AppSettings()
            s.thickness_system = "precise"
            s.thickness_precise_spacing_mm = 0.3
            s.save(path)
            back = AppSettings.load(path)
            self.assertEqual(back.thickness_system, "precise")
            self.assertAlmostEqual(back.thickness_precise_spacing_mm, 0.3)
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["thickness_system"], "precise")

    def test_old_settings_file_gets_native(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "settings.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"thickness_check_enabled": True}, fh)
            self.assertEqual(AppSettings.load(path).thickness_system, "native")


if __name__ == "__main__":
    unittest.main()
