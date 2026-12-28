"""0_30_4: degrau de micrômetros (sobra de união de sólidos) não é saliência."""
import unittest

import numpy as np

from engine.primitives import loft_rings
from engine.salience_analysis import analyze_salience


def _prism(profile):
    """Prisma 20 x 20 mm cujo contorno encolhe conforme `profile` = [(recuo, z)]."""
    rings = []
    for inset, z in profile:
        h = 10.0 - inset
        side = np.linspace(-h, h, 41)[:-1]
        xy = [(x, -h) for x in side] + [(h, y) for y in side] + [(-x, h) for x in side] + [(-h, -y) for y in side]
        rings.append([(x, y, z) for x, y in xy])
    verts, tris = loft_rings([np.array(r) for r in rings])
    return verts[tris]


class MicroStepTest(unittest.TestCase):
    def _points_at_middle(self, step):
        report = analyze_salience(_prism([(0.0, 0.0), (0.0, 5.0), (step, 5.0), (step, 10.0)]))
        return int((np.abs(report.points[:, 2] - 5.0) < 0.5).sum() - (
            (np.abs(report.points[:, 2] - 5.0) < 0.5)
            & (np.abs(report.points[:, 0]) > 9.0) & (np.abs(report.points[:, 1]) > 9.0)).sum())

    def test_micro_step_is_ignored(self):
        self.assertEqual(self._points_at_middle(0.002), 0)

    def test_printable_step_is_still_marked(self):
        self.assertGreater(self._points_at_middle(0.5), 0)


if __name__ == "__main__":
    unittest.main()
