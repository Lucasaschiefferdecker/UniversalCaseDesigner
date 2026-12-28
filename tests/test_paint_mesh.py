"""Ordem de desenho do visualizador, matriz da luz e configurações do 3D."""

import os
import re
import sys
import types
import unittest
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

import engine.salience_analysis as sa  # noqa: E402
from geometry.preview_shadow import LIGHT_DIR, light_matrix  # noqa: E402
from settings_manager import AppSettings, DEFAULT_SHADOW_SIZE, SHADOW_SIZES  # noqa: E402
from tests.test_thickness_analysis import prism  # noqa: E402

BOX = prism([(0, 0), (60, 0), (60, 40), (0, 40)], 0, 4)       # 12 triângulos grandes (a malha que falhava)
CENTER = np.array([30.0, 20.0, 2.0])


def mesh_arrays(tris, center):
    positions = tris.reshape(-1, 3) - center
    normals = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    normals = np.repeat(normals / np.linalg.norm(normals, axis=1, keepdims=True), 3, axis=0)
    return positions, normals


def area(positions):
    t = np.asarray(positions, dtype=np.float64).reshape(-1, 3, 3)
    return 0.5 * np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1).sum()


def edge_counts(positions):
    t = np.round(np.asarray(positions, dtype=np.float64).reshape(-1, 3, 3) * 1e3).astype(np.int64)
    counts = Counter()
    for tri in t:
        keys = [tuple(v) for v in tri]
        for i in range(3):
            a, b = keys[i], keys[(i + 1) % 3]
            counts[(min(a, b), max(a, b))] += 1
    return counts


class ShadowMatrixTest(unittest.TestCase):
    def test_model_sphere_fits_the_light_volume_and_depth_orders_along_the_light(self):
        radius = 45.0
        flat, offset = light_matrix(radius, 2048)
        m = np.array(flat).reshape(4, 4)
        rng = np.random.default_rng(0)
        pts = rng.normal(size=(500, 3))
        pts = radius * pts / np.linalg.norm(pts, axis=1, keepdims=True)
        ndc = (m @ np.c_[pts, np.ones(len(pts))].T).T
        ndc = ndc[:, :3] / ndc[:, 3:4]
        self.assertTrue(np.all(np.abs(ndc) <= 1.0 + 1e-9))
        light = np.asarray(LIGHT_DIR) / np.linalg.norm(LIGHT_DIR)
        near_light = (m @ np.r_[light * radius, 1.0])
        far_light = (m @ np.r_[-light * radius, 1.0])
        self.assertLess(near_light[2] / near_light[3], far_light[2] / far_light[3])   # mais perto da luz = menor profundidade
        self.assertAlmostEqual(offset, 1.5 * 2 * radius * 1.05 / 2048, places=6)

    def test_light_is_fixed_in_model_space(self):
        a, _ = light_matrix(30.0, 1024)
        b, _ = light_matrix(30.0, 1024)
        self.assertEqual(a, b)                                   # não depende de nada da câmera


class ViewerSettingsTest(unittest.TestCase):
    def test_defaults(self):
        s = AppSettings()
        self.assertTrue(s.viewer_shadows_enabled)
        self.assertEqual(s.viewer_shadow_size, DEFAULT_SHADOW_SIZE)
        self.assertTrue(s.thickness_check_enabled)               # análise de pontos finos
        self.assertTrue(s.salience_check_enabled)                # análise de overhang / saliências

    def test_normalize(self):
        s = AppSettings()
        s.viewer_shadow_size, s.viewer_shadows_enabled = 777, "x"
        s.normalize()
        self.assertEqual(s.viewer_shadow_size, DEFAULT_SHADOW_SIZE)
        self.assertIs(s.viewer_shadows_enabled, True)
        for size in SHADOW_SIZES:
            s.viewer_shadow_size = size
            self.assertEqual(s.normalize().viewer_shadow_size, size)


class ShaderOrderTest(unittest.TestCase):
    """Lê o código-fonte do visualizador (o Qt pode não estar instalado) e confere a ordem do desenho."""

    @classmethod
    def setUpClass(cls):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui", "preview_3d.py")
        with open(path, encoding="utf-8") as f:
            cls.src = f.read()

    def test_paint_is_drawn_last_and_unlit(self):
        frag = self.src[self.src.index('_FRAGMENT = """'):self.src.index('_SHADOW_VERTEX')]
        # a passada da pintura (uPass > 1.5) devolve a cor viva direto, sem passar por shade() nem uAlpha
        paint_branch = frag[frag.index("if (uPass > 1.5)"):frag.index("vec3 albedo = BASE;")]
        self.assertNotIn("shade(", paint_branch)
        self.assertNotIn("uAlpha", paint_branch)
        self.assertIn("vec4(paint, 1.0)", paint_branch)
        # a base translúcida usa só o resultado da luz+sombra
        # (só um leve clareamento da base, para as partes na sombra não sumirem no fundo; a pintura não passa por aqui)
        self.assertRegex(frag, r"if \(uPass > 0\.5\) \{\s*(//[^\n]*\s*)*base = mix\(base, BASE, 0\.25\);\s*gl_FragColor = vec4\(base, uAlpha\);")

    def test_pass_order_in_draw(self):
        draw = self.src[self.src.index("def _draw(self, f, translucent, shadow):"):self.src.index("# ---------------- mouse")]
        base_pass = draw.index('b"uPass", 1.0')
        paint_pass = draw.index('b"uPass", 2.0')
        self.assertLess(base_pass, paint_pass)

    def test_failures_fall_back_instead_of_killing_the_view(self):
        paint = self.src[self.src.index("    def paintGL(self):"):self.src.index("    def _draw(self, f, translucent, shadow):")]
        self.assertIn("_translucent_broken = True", paint)
        # erros antigos do OpenGL (vários sinalizadores) são esvaziados por completo antes das passadas translúcidas
        self.assertIn("_flush_gl_errors", self.src)
        self.assertIn("_shadow_failed(first)", paint)

    def test_shadow_is_baked_only_when_dirty(self):
        ensure = self.src[self.src.index("    def _ensure_shadow(self, f):"):self.src.index("    def _restore_target")]
        self.assertRegex(ensure, r"if self\._shadow_dirty or self\._light is None:")
        # a câmera nunca invalida a sombra
        mouse = self.src[self.src.index("# ---------------- mouse"):self.src.index("def release_gpu")]
        self.assertNotIn("_shadow_dirty", mouse)


if __name__ == "__main__":
    unittest.main()


if __name__ == "__main__":
    unittest.main()
