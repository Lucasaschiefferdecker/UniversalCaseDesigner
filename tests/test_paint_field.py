"""Pintura por campo volumétrico (geometry/paint_field.py): mapa contínuo, contornos, sem vazamento e shader."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from geometry import paint_field as pf  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CX, CY, R, MINIMUM = 20.0, 15.0, 4.0, 0.8


def ring_samples(spacing=0.4, seed=3, z=0.0, nz=1.0):
    """Anéis concêntricos em volta de um furo; espessura = 0,55 + 0,5 x distância da borda (conhecida)."""
    rng = np.random.default_rng(seed)
    pts, vals, d = [], [], 0.0
    while d < 2.5:
        rr = R + d
        n = max(8, int(2 * np.pi * rr / spacing))
        for a in np.linspace(0, 2 * np.pi, n, endpoint=False) + rng.uniform(0, 6.28):
            dd = max(d + rng.uniform(-0.25, 0.25) * spacing, 0.0)
            pts.append((CX + (R + dd) * np.cos(a), CY + (R + dd) * np.sin(a), z))
            vals.append(0.55 + 0.5 * dd)
        d += spacing
    pts = np.array(pts)
    return pf.ThicknessSamples(pts, np.array(vals), np.tile([0, 0, nz], (len(pts), 1)),
                               MINIMUM - 0.02, 1.15 * MINIMUM)


def contour(field, channel, angle):
    ds = np.arange(0.02, 1.5, 0.002)
    p = np.stack([CX + (R + ds) * np.cos(angle), CY + (R + ds) * np.sin(angle), np.zeros_like(ds)], 1)
    w = field.sample(p)[:, channel]
    return ds[np.argmax(w < 0.5)] if (w < 0.5).any() else np.nan


class ContourTest(unittest.TestCase):
    def test_red_and_yellow_contours_are_where_the_thickness_crosses_the_limit(self):
        field = pf.build_paint_field(ring_samples(0.4))
        red = np.array([contour(field, pf.CH_RED, a) for a in np.linspace(0, 6.28, 24, endpoint=False)])
        yel = np.array([contour(field, pf.CH_YELLOW, a) for a in np.linspace(0, 6.28, 24, endpoint=False)])
        self.assertAlmostEqual(float(np.nanmean(red)), 0.46, delta=0.08)      # 0,55 + 0,5 d = 0,78
        self.assertAlmostEqual(float(np.nanmean(yel)), 0.74, delta=0.10)      # 0,55 + 0,5 d = 0,92
        self.assertLess(float(np.nanstd(red)), 0.10)                          # círculo, não mosaico de células

    def test_independent_of_triangle_count_and_density(self):
        coarse = pf.build_paint_field(ring_samples(0.6))
        dense = pf.build_paint_field(ring_samples(0.3))
        a = np.nanmean([contour(coarse, pf.CH_RED, t) for t in np.linspace(0, 6.28, 16, endpoint=False)])
        b = np.nanmean([contour(dense, pf.CH_RED, t) for t in np.linspace(0, 6.28, 16, endpoint=False)])
        self.assertAlmostEqual(float(a), float(b), delta=0.08)

    def test_ok_everywhere_means_no_paint(self):
        s = ring_samples()
        s = pf.ThicknessSamples(s.points, np.full(len(s.points), 2.0), s.normals, s.red_below, s.yellow_below)
        self.assertIsNone(pf.build_paint_field(s))


class WallLeakTest(unittest.TestCase):
    def test_thin_wall_paints_both_faces_but_not_the_middle_of_a_thick_wall(self):
        rng = np.random.default_rng(0)
        xs, ys = np.meshgrid(np.arange(0, 20, 0.5), np.arange(0, 20, 0.5))
        n = xs.size
        base = np.stack([xs.ravel() + rng.uniform(-.1, .1, n), ys.ravel() + rng.uniform(-.1, .1, n)], 1)
        bottom = np.column_stack([base, np.zeros(n)])
        top = np.column_stack([base, np.full(n, 1.5)])
        pts = np.vstack([bottom, top])
        nrm = np.vstack([np.tile([0, 0, -1.0], (n, 1)), np.tile([0, 0, 1.0], (n, 1))])
        field = pf.build_paint_field(pf.ThicknessSamples(pts, np.full(len(pts), 0.5), nrm, 0.78, 0.92))
        w = field.sample(np.array([[10, 10, 0.0], [10, 10, 1.5], [10, 10, 0.75]]))
        self.assertGreater(w[0, pf.CH_RED], 0.8)
        self.assertGreater(w[1, pf.CH_RED], 0.8)
        self.assertLess(w[2, pf.CH_RED], 0.1)                                 # a parede de 1,5 mm não "vaza"


class BlueTest(unittest.TestCase):
    def test_blue_without_surface_is_rejected(self):
        pts = np.column_stack([np.linspace(0, 10, 200), np.zeros(200), np.zeros(200)])
        with self.assertRaisesRegex(ValueError, "método volumétrico removido"):
            pf.build_paint_field(None, (pts, 1.0))

    def test_cancel(self):
        pts = np.random.default_rng(0).uniform(0, 30, (500, 3))
        with self.assertRaises(pf.PaintCancelled):
            pf.build_paint_field(None, (pts, 1.0), cancel_check=lambda: True)


class AtlasTest(unittest.TestCase):
    def test_atlas_fits_limits(self):
        field = pf.build_paint_field(ring_samples(0.4), max_atlas=512, max_voxels=200_000)
        w, h = field.atlas_size
        self.assertLessEqual(max(w, h), 512)
        self.assertLessEqual(int(np.prod(field.dims)), 200_000)
        cols, rows = field.grid
        self.assertGreaterEqual(cols * rows, field.dims[2])


class ShaderSyncTest(unittest.TestCase):
    """O shader lê o campo por pixel; a malha não carrega mais cores."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ROOT, "ui", "preview_3d.py"), encoding="utf-8") as f:
            cls.src = f.read()

    def test_fragment_samples_field_by_position(self):
        self.assertIn("vec3 fieldWeights(vec3 p)", self.src)
        self.assertIn("paintAt(vPos)", self.src)
        self.assertNotIn("aPaint", self.src)
        self.assertNotIn("vPaint", self.src)
        self.assertIn("STRIDE = 24", self.src)

    def test_no_old_paint_modules(self):
        for name in ("paint_mesh", "salience_paint"):
            self.assertFalse(os.path.exists(os.path.join(ROOT, "geometry", name + ".py")))
        self.assertNotIn("pmesh", self.src)


if __name__ == "__main__":
    unittest.main()
