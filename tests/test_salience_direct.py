"""Regressão (0_27_2): o detector de saliências mede DIRETO na malha (diedro das arestas + defeito angular dos vértices)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

import engine.salience_analysis as sa  # noqa: E402
from tests.test_salience import beveled  # noqa: E402


def filleted_wall(seed, radius, segs=6, length=60.0, width=2.0, height=3.0, cuts=40):
    """Parede longa com a aresta do topo arredondada em facetas; faces cortadas em tiras de comprimento irregular."""
    rng = np.random.default_rng(seed)
    ys = np.sort(np.r_[0.0, rng.uniform(0.0, length, cuts), length])
    arc = [(radius - radius * np.cos(a), height - radius + radius * np.sin(a)) for a in np.linspace(0, np.pi / 2, segs + 1)]
    prof = [(0.0, 0.0), (width, 0.0), (width, height), (radius, height)] + list(arc[::-1][1:])
    P = lambda x, y, z: np.array([x, y, z], float)
    tris, n = [], len(prof)
    for i in range(n):
        (xa, za), (xb, zb) = prof[i], prof[(i + 1) % n]
        A = [P(xa, y, za) for y in ys]
        B = [P(xb, y, zb) for y in ys]
        for k in range(len(ys) - 1):
            if rng.random() < 0.5:
                tris += [[A[k], B[k], B[k + 1]], [A[k], B[k + 1], A[k + 1]]]
            else:
                tris += [[A[k], B[k], A[k + 1]], [B[k], B[k + 1], A[k + 1]]]
    cx, cz = np.mean([p[0] for p in prof]), np.mean([p[1] for p in prof])
    for y, rev in ((0.0, False), (length, True)):
        for i in range(n):
            (xa, za), (xb, zb) = prof[i], prof[(i + 1) % n]
            t = [P(cx, y, cz), P(xa, y, za), P(xb, y, zb)]
            tris.append(t if rev else t[::-1])
    return np.array(tris)


def top_ridge_points(report):
    p = report.points
    keep = (p[:, 2] > 2.1) & (p[:, 0] < 0.9) & (p[:, 1] > 3.0) & (p[:, 1] < 57.0)
    return p[keep]


class DirectMeasureTest(unittest.TestCase):
    def test_uniform_sharp_ridge_is_one_continuous_region(self):
        for radius in (0.25, 0.35):
            for seed in (7, 8):
                rep = sa.analyze_salience(filleted_wall(seed, radius), sa.SalienceConfig(include_edges=True))
                top = [r for r in rep.regions if r.center[2] > 2.1 and r.center[0] < 0.9 and 3 < r.center[1] < 57]
                self.assertEqual(len(top), 1)
                y = np.sort(top_ridge_points(rep)[:, 1])
                self.assertLessEqual(float(np.diff(y).max()), 0.26)      # sem buracos: pontos a <= 0,25 mm
                self.assertLess(float(y.min()), 3.5)
                self.assertGreater(float(y.max()), 56.5)

    def test_rounded_ridge_above_minimum_is_clean(self):
        rep = sa.analyze_salience(filleted_wall(7, 0.60), sa.SalienceConfig(include_edges=True))
        self.assertEqual(len(top_ridge_points(rep)), 0)

    def test_verdict_does_not_depend_on_tessellation(self):
        """O mesmo raio dá o mesmo veredito com 4, 6, 12 ou 32 facetas (antes: 0,5 mm com 6 facetas era marcado)."""
        for radius, flagged in ((0.30, True), (0.38, True), (0.45, False), (0.50, False), (0.60, False)):
            for seg in (4, 6, 12, 32):
                rep = sa.analyze_salience(beveled(radius, seg))
                self.assertEqual(not rep.ok, flagged, "raio %s, %s facetas" % (radius, seg))

    def test_very_fine_tessellation_is_not_missed(self):
        """Antes, facetas de menos de 1,5 graus eram tratadas como plano e um bevel de 0,3 mm sumia."""
        self.assertFalse(sa.analyze_salience(beveled(0.30, 64)).ok)

    def test_cone_made_of_many_small_facets_is_a_tip(self):
        n = 24
        ang = np.linspace(0, 2 * np.pi, n, endpoint=False)
        ring = np.stack([np.cos(ang) * 0.4, np.sin(ang) * 0.4, np.zeros(n)], 1)
        apex = np.array([0.0, 0.0, 1.0])
        tris = [[ring[i], ring[(i + 1) % n], apex] for i in range(n)]
        tris += [[ring[(i + 1) % n], ring[i], [0, 0, 0]] for i in range(n)]
        rep = sa.analyze_salience(np.array(tris, float), sa.SalienceConfig(include_edges=False))
        self.assertTrue(any(abs(r.worst_point[2] - 1.0) < 0.1 for r in rep.tips), rep.regions)

    def test_report_points_cover_edges_densely(self):
        from tests.test_salience import BOX
        rep = sa.analyze_salience(BOX, sa.SalienceConfig(include_edges=True))
        p = rep.points
        on_edge = p[(np.abs(p[:, 0]) < 1e-6) & (np.abs(p[:, 2]) < 1e-6)]
        self.assertLessEqual(float(np.diff(np.sort(on_edge[:, 1])).max()), 0.26)


if __name__ == "__main__":
    unittest.main()
