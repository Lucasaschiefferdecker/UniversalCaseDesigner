"""Azul sobre a SUPERFÍCIE (0_47_8): só nas faces certas da quina, sem vazar por parede fina nem por degrau."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402
from scipy.spatial import cKDTree  # noqa: E402

import engine.salience_analysis as sa  # noqa: E402
from geometry import paint_field as pf  # noqa: E402
from tests.test_thickness_analysis import box, prism  # noqa: E402

CONTOUR = pf.BLUE_CONTOUR * sa.SalienceConfig().paint_radius_mm


def shell(size, wall):
    outer = box(*size)
    inner = box(size[0] - 2 * wall, size[1] - 2 * wall, size[2] - 2 * wall)[:, [0, 2, 1], :]
    return np.concatenate([outer, inner])


def surface_points(tris, near, radius=1.0, step=0.12):
    """Amostras da superfície perto da quina + a normal externa de cada uma (independente do código testado)."""
    tri = np.asarray(tris, dtype=float)
    if np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])).sum() < 0:
        tri = tri[:, [0, 2, 1], :]
    raw = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    nor = raw / np.linalg.norm(raw, axis=1, keepdims=True)
    tree = cKDTree(near)
    pts, nrm = [], []
    for t, n in zip(tri, nor):
        k = max(1, int(np.ceil(max(np.linalg.norm(t[1] - t[0]), np.linalg.norm(t[2] - t[0])) / step)))
        i, j = np.meshgrid(np.arange(k), np.arange(k), indexing="ij")
        m = (i + j) < k
        u, v = ((i[m] + 0.5) / k)[:, None], ((j[m] + 0.5) / k)[:, None]
        p = t[0] + (t[1] - t[0]) * u + (t[2] - t[0]) * v
        p = p[tree.query(p)[0] <= radius]
        pts.append(p)
        nrm.append(np.tile(n, (len(p), 1)))
    return np.concatenate(pts), np.concatenate(nrm)


def blue(field, pts):
    return field.sample(pts)[:, pf.CH_BLUE] >= 0.5


class ReportCarriesOrientationTest(unittest.TestCase):
    def test_points_have_normal_and_turn(self):
        rep = sa.analyze_salience(box(30, 20, 6))
        self.assertEqual(rep.point_normals.shape, rep.points.shape)
        self.assertEqual(len(rep.point_turn), len(rep.points))
        np.testing.assert_allclose(np.linalg.norm(rep.point_normals, axis=1), 1.0, atol=1e-6)
        self.assertTrue(np.all(rep.point_turn > np.radians(40)))
        samples = pf.salience_samples(rep)
        self.assertEqual(len(samples), 4)
        self.assertIsNotNone(samples[2])


class SurfaceBlueTest(unittest.TestCase):
    def build(self, tris, rep, **kw):
        return pf.build_paint_field(None, pf.salience_samples(rep), surface=tris, **kw)

    def test_contour_follows_the_crest_on_both_faces_of_a_sharp_edge(self):
        tris = box(30, 20, 6)
        rep = sa.analyze_salience(tris, sa.SalienceConfig(include_edges=True))
        field = self.build(tris, rep)
        pts, nrm = surface_points(tris, rep.points)
        d, idx = cKDTree(rep.points).query(pts)
        painted = blue(field, pts)
        alignment = np.einsum("ij,ij->i", nrm, rep.point_normals[idx])
        correct = alignment > 0.0
        # A faixa acompanha a orientação local: faces mais inclinadas em relação à bissetriz
        # recebem uma largura menor (d_limite = contorno x cos(ângulo)).
        local_contour = CONTOUR * np.clip(alignment, 0.0, 1.0)
        self.assertEqual(int((painted & correct & (d > local_contour + 0.05)).sum()), 0)
        self.assertEqual(int((~painted & correct & (d < local_contour - 0.05)).sum()), 0)
        self.assertGreater(int(painted.sum()), 100)

    def test_wall_thinner_than_the_reach_does_not_paint_the_other_side(self):
        tris = shell((30, 20, 6), 0.2)
        rep = sa.analyze_salience(tris, sa.SalienceConfig(include_edges=True))
        pts, nrm = surface_points(tris, rep.points)
        d, idx = cKDTree(rep.points).query(pts)
        wrong = np.einsum("ij,ij->i", nrm, rep.point_normals[idx]) <= 0.0
        surface = self.build(tris, rep)
        leak_surface = int((blue(surface, pts) & wrong & (d < CONTOUR)).sum())
        self.assertLess(leak_surface, 20)

    def test_parallel_lower_step_is_not_painted(self):
        # degrau de 0,3 mm: o topo de baixo tem a MESMA normal da quina, mas fica fora do plano dela
        poly = [(0, 0), (20, 0), (20, 6), (10, 6), (10, 5.7), (0, 5.7)]
        tris = prism([(x, z) for x, z in poly], 0, 10)       # extrusão em y; o perfil (x, z) vai no plano xy
        # o prisma extruda em z: gira para o perfil ficar em (x, z) e a extrusão em y
        tris = tris[:, :, [0, 2, 1]]
        tris = tris[:, [0, 2, 1], :]                           # a troca de eixos inverte a orientação: desfaz
        rep = sa.analyze_salience(tris, sa.SalienceConfig(include_edges=True))
        self.assertFalse(rep.ok)
        field = self.build(tris, rep)
        pts, nrm = surface_points(tris, rep.points, radius=0.6)
        low_top = ((np.abs(pts[:, 2] - 5.7) < 1e-6) & (pts[:, 0] > 9.0) & (pts[:, 0] < 9.99)
                   & (pts[:, 1] > 1.0) & (pts[:, 1] < 9.0))                                  # topo de baixo, junto do degrau
        self.assertGreater(int(low_top.sum()), 50)
        new_hit = blue(field, pts) & low_top
        # o que sobra é só a transição de 1 voxel colada na parede do degrau (resolução do campo), nunca mais que isso
        self.assertEqual(int((new_hit & (pts[:, 0] < 9.99 - 1.0 * field.voxel)).sum()), 0)

    def test_large_voxel_keeps_the_contour(self):
        """Modelo grande = voxel grande (limite de voxels baixo): o contorno continua no lugar certo."""
        tris = box(30, 20, 6)
        rep = sa.analyze_salience(tris, sa.SalienceConfig(include_edges=True))
        field = self.build(tris, rep, max_voxels=60_000)
        self.assertGreater(field.voxel, 0.45)
        pts, _nrm = surface_points(tris, rep.points)
        d, idx = cKDTree(rep.points).query(pts)
        alignment = np.einsum("ij,ij->i", _nrm, rep.point_normals[idx])
        local_contour = CONTOUR * np.clip(alignment, 0.0, 1.0)
        painted = blue(field, pts)
        correct = alignment > 0.0
        self.assertEqual(int((painted & correct & (d > local_contour + 0.35)).sum()), 0)
        self.assertEqual(int((~painted & correct & (d < local_contour - 0.35)).sum()), 0)

    def test_without_surface_or_normals_is_rejected(self):
        tris = box(30, 20, 6)
        rep = sa.analyze_salience(tris, sa.SalienceConfig(include_edges=True))
        with self.assertRaisesRegex(ValueError, "malha da superfície"):
            pf.build_paint_field(None, pf.salience_samples(rep), surface=None)
        with self.assertRaisesRegex(ValueError, "normais e ângulos"):
            pf.build_paint_field(None, (rep.points, rep.config.paint_radius_mm), surface=tris)

    def test_surface_failure_is_reported_without_volumetric_fallback(self):
        tris = box(30, 20, 6)
        rep = sa.analyze_salience(tris, sa.SalienceConfig(include_edges=True))
        old = pf.BLUE_MAX_SAMPLES
        pf.BLUE_MAX_SAMPLES = 10
        try:
            with self.assertRaisesRegex(ValueError, "não foi possível rasterizar"):
                self.build(tris, rep)
        finally:
            pf.BLUE_MAX_SAMPLES = old

    def test_gated_distance_never_accepts_opposite_or_backfacing_normals(self):
        # Mesmo numa quina com virada extrema, a face do verso não pode ser pintada.
        points = np.array([[0.0, 0.0, 0.0]])
        point_normals = np.array([[0.0, 0.0, 1.0]])
        turns = np.array([np.radians(179.0)])
        samples = np.array([[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]])
        sample_normals = np.array([[0.0, 0.0, 1.0],
                                   [0.0, 0.0, -1.0],
                                   [1.0, 0.0, 0.0]])
        d = pf._gated_distance(samples, sample_normals, points, point_normals, turns,
                               1.0, lambda: None)
        self.assertAlmostEqual(float(d[0]), 0.0)
        self.assertTrue(np.isinf(d[1]))
        self.assertTrue(np.isinf(d[2]))

    def test_paint_width_is_scaled_by_local_face_angle(self):
        # Mesma distância física à crista, mas faces com inclinações diferentes em relação
        # à normal-bissetriz devem receber faixas de larguras diferentes.
        points = np.array([[0.0, 0.0, 0.0]])
        point_normals = np.array([[0.0, 0.0, 1.0]])
        turns = np.array([np.radians(90.0)])
        distance = 0.3
        angles = np.radians([0.0, 30.0, 45.0])
        samples = np.column_stack([np.full(3, distance), np.zeros(3), np.zeros(3)])
        sample_normals = np.column_stack([np.sin(angles), np.zeros(3), np.cos(angles)])
        effective = pf._gated_distance(samples, sample_normals, points, point_normals, turns,
                                       1.0, lambda: None)
        self.assertAlmostEqual(float(effective[0]), distance, places=6)
        self.assertGreater(float(effective[1]), float(effective[0]))
        self.assertGreater(float(effective[2]), float(effective[1]))
        self.assertAlmostEqual(float(effective[2]), distance / np.cos(angles[2]), places=6)

    def test_cancel_is_respected(self):
        tris = box(30, 20, 6)
        rep = sa.analyze_salience(tris, sa.SalienceConfig(include_edges=True))
        with self.assertRaises(pf.PaintCancelled):
            self.build(tris, rep, cancel_check=lambda: True)

    def test_mesh_far_from_the_report_paints_nothing(self):
        tris = box(30, 20, 6)
        rep = sa.analyze_salience(tris, sa.SalienceConfig(include_edges=True))
        field = pf.build_paint_field(None, pf.salience_samples(rep), surface=tris + 500.0 * 0 + [0, 0, 200.0])
        self.assertFalse(field.has_paint)


if __name__ == "__main__":
    unittest.main()
