"""
Correções do visualizador 3D: pintura SEM scipy, translucidez uniforme e modo de iluminação só nas Configurações.
O OpenGL em si não roda aqui (sem GPU/PySide6): as partes de desenho são conferidas por estrutura do código.
"""

import ast
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from geometry.preview_shadow import translucent_layer_alpha  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def source(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


class TranslucencyMathTest(unittest.TestCase):
    def test_two_layers_give_the_requested_total_opacity(self):
        for total in (0.05, 0.3, 0.5, 0.8, 0.95):
            alpha = translucent_layer_alpha(total)
            self.assertAlmostEqual(1.0 - (1.0 - alpha) ** 2, total, places=9)
            self.assertLess(alpha, total)

    def test_limits_are_safe(self):
        self.assertEqual(translucent_layer_alpha(0.0), 0.0)
        self.assertLess(translucent_layer_alpha(5.0), 1.0)
        self.assertGreaterEqual(translucent_layer_alpha(-1.0), 0.0)


class ViewerStructureTest(unittest.TestCase):
    """Estrutura do código do visualizador (não dá para abrir o OpenGL aqui)."""

    def setUp(self):
        self.text = source("ui", "preview_3d.py")
        ast.parse(self.text)

    def test_no_lighting_switch_in_the_viewer(self):
        for leftover in ("shadow_btn", "_on_shadow_toggled", "_sync_shadow_button", "_shadow_default"):
            self.assertNotIn(leftover, self.text)
        self.assertNotIn("☀", self.text)

    def test_lighting_mode_comes_only_from_settings(self):
        self.assertIn("def set_render_settings", self.text)
        editor = source("ui", "editor_page.py")
        self.assertIn("set_render_settings(settings.viewer_shadows_enabled", editor)

    def translucent_block(self):
        start = self.text.index("if translucent:")
        return self.text[start:self.text.index("u(program, b\"uPass\", 0.0)", start)]

    def test_translucent_uses_the_layer_alpha(self):
        self.assertIn("translucent_layer_alpha", self.translucent_block())

    def test_translucent_all_layers_mode_draws_every_wall(self):
        block = self.translucent_block()
        new = block[block.index("try:"):block.index("finally:")]
        self.assertNotIn("_all_layers", self.text)                         # sempre todas as camadas: sem modo alternativo
        self.assertNotIn("Modo antigo", self.text)
        self.assertIn("glDisable(GL_DEPTH_TEST)", new)                     # nenhuma parede some atrás de outra
        self.assertIn("glDepthMask(False)", new)
        self.assertIn("for cull in (1.0, 2.0)", new)                       # primeiro as de trás, depois as da frente
        self.assertEqual(new.count("glDrawArrays(GL_TRIANGLES, 0, self._count)"), 1)
        self.assertNotIn("glClear", new)
        # o teste de profundidade volta antes da pintura (que usa a própria profundidade)
        self.assertLess(block.index("glEnable(GL_DEPTH_TEST)"), block.index("3) pintura por cima"))

    def test_translucent_path_avoids_gl_calls_missing_in_some_pyside6_builds(self):
        """glBlendFuncSeparate / glCullFace não existem em todo build do PySide6 (levantavam AttributeError e o modo
        translúcido caía em silêncio para o desenho normal). O descarte de faces é feito no shader (uCull)."""
        self.assertNotIn("glBlendFuncSeparate(", self.text)
        self.assertNotIn("glCullFace(", self.text)
        self.assertNotIn("glEnable(GL_CULL_FACE)", self.text)
        self.assertIn("uniform float uCull", self.text)
        self.assertIn("glColorMask(True, True, True, False)", self.translucent_block())   # alfa do destino fica em 1

    def test_translucent_failure_is_reported_visibly(self):
        self.assertIn('error_dialog.report_error(first, "no modo translúcido', self.text)

    def test_all_layers_has_no_switch_anywhere(self):
        for parts in (("ui", "editor_page.py"), ("ui", "global_settings_dialog.py"), ("settings_manager.py",)):
            text = source(*parts)
            self.assertNotIn("all_layers", text)
            self.assertNotIn("translucent_layers_check", text)
        self.assertIn("def set_translucency(self, enabled, opacity=None, keep_marks=None)", self.text)

    def test_old_unused_heat_colors_are_not_computed_anymore(self):
        self.assertNotIn("vertex_heat_colors", self.text)
        self.assertNotIn("_heat_cache", self.text)

    def test_settings_text_no_longer_mentions_the_removed_button(self):
        self.assertNotIn("☀", source("ui", "global_settings_dialog.py"))


class NoQuickPaintTest(unittest.TestCase):
    """Não existe pintura rápida: ela só tinha cor nos vértices da malha (nos furos, os 4 cantos), parecia pintar tudo
    e depois era trocada pela refinada, que mostra o que foi medido de verdade."""

    def test_only_the_refined_paint_is_built_and_shown(self):
        src = source("ui", "preview_3d.py")
        self.assertNotIn("partial", src.split("class _PaintWorker", 1)[1].split("class _FixWorker", 1)[0])
        self.assertNotIn("refine=False", src)
        self.assertNotIn("_on_paint_partial", src)


if __name__ == "__main__":
    unittest.main()
