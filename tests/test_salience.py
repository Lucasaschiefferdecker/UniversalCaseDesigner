"""Detector de saliências para TPU (engine/salience_analysis.py, geometry/salience_*.py) e as configurações."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

import engine.salience_analysis as sa  # noqa: E402
import engine.thickness_features as tfe  # noqa: E402
from engine.primitives import rounded_box  # noqa: E402
from geometry import salience_check as sc  # noqa: E402
from settings_manager import AppSettings  # noqa: E402
from tests.test_thickness_analysis import prism  # noqa: E402

BOX = prism([(0, 0), (20, 0), (20, 10), (0, 10)], 0, 4)
FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "sample_cad.json")


def beveled(radius, segments=6):
    verts, tris = rounded_box(30, 20, 6, 3.0, segments, profile="edge_rounded", edge_radius=radius,
                              edge_angle_deg=90.0)
    return verts[tris]


def pyramid_on_plate(base, height):
    plate = prism([(0, 0), (20, 0), (20, 20), (0, 20)], 0, 2)
    b, z, cx, cy = base / 2.0, 2.0, 10.0, 10.0
    a, bb, c, d, t = (cx - b, cy - b, z), (cx + b, cy - b, z), (cx + b, cy + b, z), (cx - b, cy + b, z), (cx, cy, z + height)
    return np.concatenate([plate, np.array([(a, bb, t), (bb, c, t), (c, d, t), (d, a, t)], dtype=float)])


class DetectionTest(unittest.TestCase):
    def test_sharp_box_corners_are_tips(self):
        rep = sa.analyze_salience(BOX, sa.SalienceConfig(include_edges=False))
        self.assertEqual(len(rep.tips), 8, rep.regions)
        self.assertTrue(all(r.sharpest_deg > 80 for r in rep.regions))
        self.assertGreater(len(rep.points), 0)

    def test_long_edge_only_with_include_edges(self):
        with_edges = sa.analyze_salience(BOX, sa.SalienceConfig(include_edges=True))
        tips_only = sa.analyze_salience(BOX, sa.SalienceConfig(include_edges=False))
        self.assertTrue(len(with_edges.edges) >= 1)
        self.assertEqual(len(tips_only.edges), 0)
        self.assertGreaterEqual(tips_only.ignored_edges, 1)

    def test_rounded_edges_at_or_above_minimum_radius_are_clean(self):
        for radius in (0.6, 1.0, 1.5):
            for segments in (6, 32):
                rep = sa.analyze_salience(beveled(radius, segments))
                self.assertTrue(rep.ok, "bevel %s seg %s: %s" % (radius, segments, rep.regions[:2]))

    def test_sharper_bevel_than_minimum_is_flagged(self):
        self.assertFalse(sa.analyze_salience(beveled(0.2)).ok)

    def test_larger_minimum_radius_flags_the_gentle_bevel(self):
        self.assertTrue(sa.analyze_salience(beveled(1.0)).ok)
        self.assertFalse(sa.analyze_salience(beveled(1.0), sa.SalienceConfig(min_radius_mm=1.5)).ok)

    def test_spike_apex_found(self):
        rep = sa.analyze_salience(pyramid_on_plate(1.6, 3.0), sa.SalienceConfig(include_edges=False))
        apex = [r for r in rep.tips if abs(r.center[0] - 10) < 1.5 and abs(r.center[1] - 10) < 1.5 and r.center[2] > 2.0]
        self.assertTrue(apex, [r.center for r in rep.tips])

    def test_tiny_features_are_ignored(self):
        small = prism([(0, 0), (8, 0), (8, 5), (0, 5)], 0, 3)
        rep = sa.analyze_salience(small, sa.SalienceConfig(min_feature_mm=20.0))
        self.assertTrue(rep.ok)
        self.assertGreater(rep.ignored_small, 0)

    def test_hole_area_ignored_by_default_and_optional(self):
        box = [(np.array([-1.0, -1.0, -1.0]), np.array([3.0, 3.0, 5.0]))]
        base = sa.analyze_salience(BOX, sa.SalienceConfig(include_edges=False), hole_boxes=box)
        self.assertTrue(sa.SalienceConfig().ignore_holes)
        self.assertEqual(base.hole_count, 1)
        self.assertGreater(base.ignored_holes, 0)
        self.assertEqual(len(base.tips), 6)                      # 2 cantos (em cima e embaixo) ficaram dentro do furo
        off = sa.analyze_salience(BOX, sa.SalienceConfig(include_edges=False, ignore_holes=False), hole_boxes=box)
        self.assertEqual(len(off.tips), 8)
        self.assertEqual(off.hole_count, 0)

    def test_does_not_modify_input_and_can_be_cancelled(self):
        before = BOX.copy()
        sa.analyze_salience(BOX)
        np.testing.assert_array_equal(BOX, before)
        with self.assertRaises(sa.AnalysisCancelled):
            sa.analyze_salience(BOX, cancel_check=lambda: True)

    def test_config_is_clamped(self):
        c = sa.SalienceConfig(min_radius_mm=-5, min_feature_mm=1e9, hole_margin_mm=float("nan")).normalized()
        self.assertGreater(c.min_radius_mm, 0)
        self.assertLessEqual(c.min_feature_mm, 20.0)
        self.assertEqual(c.hole_margin_mm, 1.0)


class HoleBoxesTest(unittest.TestCase):
    def test_boxes_from_project_data(self):
        with open(FIXTURE, encoding="utf-8") as f:
            data = json.load(f)
        boxes = sa.hole_boxes_from_data(data, 1.0)
        through = [o for objs in data["objects"].values() for o in objs
                   if o.get("role_operation") == "furo_passante" or o.get("role") in ("camera", "flash")]
        self.assertEqual(len(boxes), len(through))
        for lo, hi in boxes:
            self.assertTrue(np.all(hi > lo))
        self.assertEqual(sa.hole_boxes_from_data(None), [])
        self.assertEqual(sa.hole_boxes_from_data({"objects": {}}), [])


class CheckAndPaintTest(unittest.TestCase):
    def setUp(self):
        self.center = np.array([10.0, 5.0, 2.0])
        self.positions = BOX.reshape(-1, 3) - self.center

    def test_analyze_positions_and_messages(self):
        rep = sc.analyze_positions(self.positions, self.center, sc.salience_config(), None)
        self.assertFalse(rep.ok)
        self.assertIn("ponta", sc.report_short(rep))
        self.assertIn("Saliências para TPU", sc.report_message(rep))
        self.assertTrue(any("furos" in n for n in rep.notes))    # sem dados do projeto: avisa


class SettingsTest(unittest.TestCase):
    def test_defaults_and_roundtrip(self):
        s = AppSettings()
        self.assertTrue(s.salience_check_enabled)
        self.assertTrue(s.salience_ignore_holes)             # padrão LIGADO
        self.assertTrue(s.salience_include_edges)
        self.assertEqual(s.salience_min_angle_deg, 70.0)       # padrão
        s.salience_min_angle_deg = 5
        s.normalize()
        self.assertEqual(s.salience_min_angle_deg, 20.0)
        s.salience_min_angle_deg = 75
        s.salience_min_radius_mm, s.salience_ignore_holes = 99, "x"
        s.normalize()
        self.assertEqual(s.salience_min_radius_mm, 3.0)
        self.assertIs(s.salience_ignore_holes, True)
        path = os.path.join(tempfile.mkdtemp(), "a.json")
        s.save(path)
        self.assertEqual(AppSettings.load(path).salience_min_radius_mm, 3.0)
        self.assertEqual(AppSettings.load(path).salience_min_angle_deg, 75.0)

    def test_old_file_without_keys_gets_defaults(self):
        path = os.path.join(tempfile.mkdtemp(), "a.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"language": "pt-BR"}, f)
        self.assertTrue(AppSettings.load(path).salience_ignore_holes)


if __name__ == "__main__":
    unittest.main()
