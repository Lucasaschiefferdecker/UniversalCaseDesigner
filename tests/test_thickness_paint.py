"""Pintura dos pontos finos, novas configurações e mínimo global (sem Qt)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from engine.thickness_analysis import ThicknessConfig, analyze_thickness  # noqa: E402
from geometry import thickness_check as tc  # noqa: E402
from geometry import thickness_paint as tp  # noqa: E402
from settings_manager import AppSettings  # noqa: E402
from tests.test_thickness_analysis import box, hollow_rounded_shell  # noqa: E402


class ColorTest(unittest.TestCase):
    def test_parse_and_normalize(self):
        self.assertEqual(tp.normalize_color("#FF0000"), "#ff0000")
        self.assertEqual(tp.normalize_color("00ff00"), "#00ff00")
        self.assertEqual(tp.normalize_color("azul"), "#ff0000")
        self.assertEqual(tp.normalize_color(None), "#ff0000")
        self.assertEqual(tp.parse_color("#0000ff"), (0.0, 0.0, 1.0))


class MinOverrideTest(unittest.TestCase):
    def test_override_replaces_project_value(self):
        self.assertAlmostEqual(tc.min_thickness_from({"min_thickness_mm": 0.8}), 0.8)
        self.assertAlmostEqual(tc.min_thickness_from({"min_thickness_mm": 0.8}, 1.2), 1.2)
        self.assertAlmostEqual(tc.min_thickness_from({"min_thickness_mm": 0.8}, 0.0), 0.8)
        self.assertAlmostEqual(tc.min_thickness_from({"min_thickness_mm": 0.0}, 1.0), 1.0)
        cfg = tc.thickness_config({"min_thickness_mm": 0.8}, override_mm=1.5)
        self.assertAlmostEqual(cfg.min_thickness_mm, 1.5)
        self.assertIsNone(tc.thickness_config({"min_thickness_mm": 0.0}))


class SettingsTest(unittest.TestCase):
    def test_defaults_and_validation(self):
        s = AppSettings()
        self.assertTrue(s.thickness_highlight_enabled)
        self.assertEqual(s.thickness_highlight_color, "#ff0000")
        self.assertEqual(s.thickness_min_mm, 0.0)
        s.thickness_highlight_color = "lixo"
        s.thickness_min_mm = 999
        s.thickness_highlight_enabled = "x"
        s.normalize()
        self.assertEqual(s.thickness_highlight_color, "#ff0000")
        self.assertEqual(s.thickness_min_mm, 50.0)
        self.assertIs(s.thickness_highlight_enabled, True)

    def test_roundtrip(self):
        import tempfile
        s = AppSettings(thickness_highlight_color="#00AA11", thickness_min_mm=1.1, thickness_highlight_enabled=False)
        path = os.path.join(tempfile.mkdtemp(), "app_settings.json")
        s.save(path)
        r = AppSettings.load(path)
        self.assertEqual(r.thickness_highlight_color, "#00aa11")
        self.assertAlmostEqual(r.thickness_min_mm, 1.1)
        self.assertFalse(r.thickness_highlight_enabled)


class AdaptiveTest(unittest.TestCase):
    """A varredura adaptativa acha o mesmo que a exata."""

    def test_same_findings(self):
        shell = hollow_rounded_shell(60, 120, 9, 5, 1.2, 10)
        thin = hollow_rounded_shell(4, 4, 3, 0.8, 0.5, 6) + np.array([5.0, 10.0, 0.0])
        tris = np.concatenate([shell, thin])
        a = analyze_thickness(tris, ThicknessConfig(min_thickness_mm=0.8, guided=True))
        b = analyze_thickness(tris, ThicknessConfig(min_thickness_mm=0.8, guided=False))
        self.assertFalse(a.ok)
        self.assertEqual(len(a.regions), len(b.regions))
        self.assertAlmostEqual(a.thinnest_mm, b.thinnest_mm, delta=0.02)
        self.assertLess(a.samples, b.samples)

    def test_clean_mesh_stays_ok(self):
        shell = hollow_rounded_shell(60, 120, 9, 5, 1.2, 10)
        a = analyze_thickness(shell, ThicknessConfig(min_thickness_mm=0.8, guided=True))
        self.assertTrue(a.ok)


if __name__ == "__main__":
    unittest.main()


class ParallelTest(unittest.TestCase):
    def test_threads_give_same_result_and_cancel(self):
        from engine.thickness_analysis import AnalysisCancelled
        shell = hollow_rounded_shell(60, 120, 9, 5, 1.2, 10)
        thin = hollow_rounded_shell(4, 4, 3, 0.8, 0.5, 6) + np.array([5.0, 10.0, 0.0])
        tris = np.concatenate([shell, thin])
        one = analyze_thickness(tris, ThicknessConfig(min_thickness_mm=0.8, guided=False, workers=1))
        four = analyze_thickness(tris, ThicknessConfig(min_thickness_mm=0.8, guided=False, workers=4))
        self.assertEqual(one.violating_samples, four.violating_samples)
        self.assertAlmostEqual(one.thinnest_mm, four.thinnest_mm, places=9)
        self.assertEqual(len(one.regions), len(four.regions))
        with self.assertRaises(AnalysisCancelled):
            analyze_thickness(tris, ThicknessConfig(min_thickness_mm=0.8, guided=False, workers=4),
                              cancel_check=lambda: True)
