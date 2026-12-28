"""Caixa de erro (error_dialog.py): mensagens, dicas, repetição, threads e erro de importação. Sem Qt: _display é trocado."""

import os
import subprocess
import sys
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import error_dialog as ed  # noqa: E402


def _raise(exc):
    try:
        raise exc
    except BaseException as e:  # noqa: BLE001
        return type(e), e, e.__traceback__


class Base(unittest.TestCase):
    def setUp(self):
        self.shown = []
        self._orig = ed._display
        ed._display = lambda message, details: self.shown.append((message, details))
        ed._state.update(showing=False, dialogs=True)
        ed._state["last"].clear()
        ed._state["suppressed"] = 0

    def tearDown(self):
        ed._display = self._orig


class DescribeTest(Base):
    def test_missing_module_has_pip_hint(self):
        t, e, tb = _raise(ModuleNotFoundError("No module named 'scipy'", name="scipy"))
        message, details = ed.describe(t, e, tb)
        self.assertIn("ModuleNotFoundError", message)
        self.assertIn("pip install scipy", message)
        self.assertIn("Traceback", details)

    def test_pyside_maps_to_pip_name_and_submodule_uses_root(self):
        t, e, tb = _raise(ModuleNotFoundError("x", name="PySide6.QtWidgets"))
        self.assertIn("pip install PySide6", ed.describe(t, e, tb)[0])

    def test_other_import_error_has_generic_hint(self):
        t, e, tb = _raise(ImportError("DLL load failed"))
        self.assertIn("requirements.txt", ed.describe(t, e, tb)[0])

    def test_plain_error_has_no_hint_and_context_is_used(self):
        t, e, tb = _raise(ValueError("boom"))
        message, _ = ed.describe(t, e, tb, "em uma tarefa")
        self.assertIn("ValueError: boom", message)
        self.assertIn("em uma tarefa", message)
        self.assertNotIn("pip", message)


class HandleTest(Base):
    def test_shows_once_and_silences_repeats(self):
        for _ in range(5):
            ed._handle(*_raise(RuntimeError("igual")))      # mesma linha de origem: mesma assinatura
        self.assertEqual(len(self.shown), 1)

    def test_different_errors_each_show(self):
        ed._handle(*_raise(RuntimeError("a")))
        ed._handle(*_raise(KeyError("b")))
        self.assertEqual(len(self.shown), 2)

    def test_no_second_box_while_one_is_open(self):
        ed._state["showing"] = True
        ed._handle(*_raise(RuntimeError("x")))
        self.assertEqual(self.shown, [])
        self.assertEqual(ed._state["suppressed"], 1)

    def test_headless_mode_never_shows(self):
        ed._state["dialogs"] = False
        ed._handle(*_raise(RuntimeError("x")))
        self.assertEqual(self.shown, [])

    def test_failure_inside_display_never_propagates(self):
        def bad(message, details):
            raise RuntimeError("a própria caixa falhou")
        ed._display = bad
        ed._handle(*_raise(RuntimeError("x")))              # não pode levantar
        self.assertFalse(ed._state["showing"])               # e não pode travar as próximas caixas

    def test_report_error_manual(self):
        try:
            raise OSError("disco cheio")
        except OSError as exc:
            ed.report_error(exc, "ao salvar")
        self.assertEqual(len(self.shown), 1)
        self.assertIn("ao salvar", self.shown[0][0])


class HooksTest(Base):
    def test_thread_hook(self):
        old = threading.excepthook
        threading.excepthook = ed._thread_hook
        try:
            t = threading.Thread(target=lambda: 1 / 0, name="worker-x")
            t.start()
            t.join()
        finally:
            threading.excepthook = old
        self.assertEqual(len(self.shown), 1)
        self.assertIn("ZeroDivisionError", self.shown[0][0])
        self.assertIn("worker-x", self.shown[0][0])

    def test_keyboard_interrupt_is_left_to_python(self):
        ed._excepthook(*_raise(KeyboardInterrupt()))
        self.assertEqual(self.shown, [])


class ImportFailureEndToEndTest(unittest.TestCase):
    """Um import que falha no topo do programa tem de virar caixa (aqui capturada em vez de aberta)."""

    def run_script(self, code):
        return subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)

    def test_import_error_at_startup_opens_the_box(self):
        code = ("import error_dialog as ed\n"
                "ed._display = lambda m, d: print('CAIXA>>' + m.replace('\\n', ' | '))\n"
                "ed.install()\n"
                "import biblioteca_que_nao_existe_xyz\n")
        r = self.run_script(code)
        self.assertEqual(r.returncode, 1)
        self.assertIn("CAIXA>>", r.stdout)
        self.assertIn("pip install biblioteca_que_nao_existe_xyz", r.stdout)

    def test_scipy_import_failure_is_reported(self):
        code = ("import sys\n"
                "sys.modules['scipy'] = None\n"          # simula scipy ausente
                "import error_dialog as ed\n"
                "ed._display = lambda m, d: print('CAIXA>>' + m.replace('\\n', ' | '))\n"
                "ed.install()\n"
                "import engine.salience_analysis\n")
        r = self.run_script(code)
        self.assertEqual(r.returncode, 1)
        self.assertIn("CAIXA>>", r.stdout)
        self.assertIn("pip install scipy", r.stdout)

    def test_main_installs_the_hook_before_anything_else(self):
        with open(os.path.join(ROOT, "main.py"), encoding="utf-8") as f:
            text = f.read()
        self.assertLess(text.index("error_dialog.install()"), text.index("from sharing.winsetup"))
        self.assertLess(text.index("error_dialog.install()"), text.index("from PySide6"))
        self.assertIn("error_dialog.attach_qt()", text)


if __name__ == "__main__":
    unittest.main()
