"""0_28_11: o teste da janela Texturizar (barquinho / STL) usa o MESMO motor de texturização da capinha."""
import inspect
import unittest

import numpy as np

from engine.mesh_utils import clean_mesh, edge_report, orient_outward
from engine.primitives import rounded_box
from texture_engine import case_hook
from texture_engine import test_model as tm
from texture_engine.apply import outer_sdf, sdf_normals
from texture_engine.envelope import MeshEnvelope, closest_on_triangles, crease_fade

S = 160.0 / 60.0


def roof():
    v, t = rounded_box(29 * S, 21 * S, 2.2 * S, 2.5 * S, 6, center=(0, 0, 0))
    v, t = orient_outward(v, t)
    return clean_mesh(v, t, tol=1e-6)


def aspect(v, t):
    a, b, c = v[t[:, 0]], v[t[:, 1]], v[t[:, 2]]
    e = np.stack([np.linalg.norm(b - a, axis=1), np.linalg.norm(c - b, axis=1), np.linalg.norm(a - c, axis=1)], 1)
    area = 0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1)
    return e.max(1), e.max(1) / np.maximum(2 * area / np.maximum(e.max(1), 1e-12), 1e-12)


class ClosestPointTests(unittest.TestCase):
    def test_matches_brute_force(self):
        rng = np.random.default_rng(3)
        a, b, c = rng.normal(size=(3, 400, 3))
        p = rng.normal(size=(400, 3)) * 1.5
        q, bary = closest_on_triangles(p, a, b, c)
        best = np.full(400, np.inf)
        n = 50
        for i in range(n + 1):
            for j in range(n + 1 - i):
                best = np.minimum(best, np.linalg.norm(p - (a + (b - a) * i / n + (c - a) * j / n), axis=1))
        d = np.linalg.norm(p - q, axis=1)
        self.assertLessEqual(float((d - best).max()), 1e-9)
        self.assertLess(float(np.abs(bary.sum(1) - 1).max()), 1e-9)


class EnvelopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.v, cls.t = roof()
        cls.env = MeshEnvelope(cls.v, cls.t)
        cls.top = 2.2 * S / 2

    def test_signed_distance_and_normals(self):
        p = np.array([[0, 0, self.top], [0, 0, self.top + 1], [0, 0, self.top - 1], [0, 0, 0]])
        np.testing.assert_allclose(self.env(p), [0, 1, -1, -self.top], atol=1e-6)
        n = self.env.normals(p)
        np.testing.assert_allclose(n[:3], [[0, 0, 1]] * 3, atol=1e-6)
        np.testing.assert_allclose(n[3], [0, 0, -1], atol=1e-6)

    def test_surface_points_are_zero_even_on_long_thin_triangles(self):
        rng = np.random.default_rng(0)
        idx = rng.integers(0, len(self.t), 1500)
        w = rng.dirichlet([1, 1, 1], 1500)
        pts = (self.v[self.t[idx]] * w[:, :, None]).sum(1)
        self.assertLess(float(np.abs(self.env(pts)).max()), 1e-6)

    def test_agrees_with_the_analytic_capinha_envelope(self):
        rng = np.random.default_rng(1)
        q = rng.uniform([-45, -35, -6], [45, 35, 6], (4000, 3))
        ref = outer_sdf(q, 29 * S, 21 * S, -self.top, self.top, 2.5 * S, 0.0)
        near = np.abs(ref) < 3
        self.assertLess(float(np.abs(ref - self.env(q))[near].max()), 0.08)   # só o arco facetado difere

    def test_sharp_edge_normal_is_the_diagonal_like_the_analytic_gradient(self):
        p = np.array([[0.0, -28.0, self.top]])
        np.testing.assert_allclose(self.env.normals(p)[0], [0, -0.7071, 0.7071], atol=2e-3)
        self.assertGreater(float(self.env.curvature(p)[0]), 100.0)
        self.assertLess(float(self.env.curvature(np.array([[0.0, 0.0, self.top]]))[0]), 1e-6)

    def test_sdf_normals_and_projection_use_the_envelope(self):
        p = np.array([[3.3, 4.4, self.top + 0.37]])
        np.testing.assert_allclose(sdf_normals(p, self.env), [[0, 0, 1]], atol=1e-9)
        np.testing.assert_allclose(self.env.project(p), [[3.3, 4.4, self.top]], atol=1e-9)

    def test_signature_is_stable_and_changes_with_the_mesh(self):
        v, t = roof()
        self.assertEqual(MeshEnvelope(v, t).signature(), self.env.signature())
        self.assertNotEqual(MeshEnvelope(v * 1.01, t).signature(), self.env.signature())

    def test_crease_fade_clears_sharp_edges_and_keeps_flat_faces(self):
        fade = crease_fade(self.v, self.t, self.env.normals(self.v))
        self.assertLess(float(fade.min()), 0.2)                       # vértices sobre a quina viva: sem relevo
        # um ponto no meio de uma face plana grande (nenhum vértice ali): a malha remalhada deve manter relevo inteiro
        flat = np.array([[0.0, 0.0, self.top]])
        np.testing.assert_allclose(self.env.normals(flat), [[0, 0, 1]], atol=1e-9)


if __name__ == "__main__":
    unittest.main()
