"""Verificação de espessura mínima: parâmetro do projeto, agendamento (X), STL/zip e configurações."""

import os
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from engine.stl_io import to_stl_bytes  # noqa: E402
from geometry import thickness_check as tc  # noqa: E402
from geometry.case_parameters import CaseParameters  # noqa: E402
from geometry.preview_mesh import build_preview_mesh  # noqa: E402
from settings_manager import AppSettings  # noqa: E402
from tests.test_thickness_analysis import DOGBONE, prism  # noqa: E402


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def stl_of(tris):
    return to_stl_bytes(tris.reshape(-1, 3), np.arange(len(tris) * 3).reshape(-1, 3))


class CaseParametersMinThicknessTest(unittest.TestCase):
    def test_default_and_roundtrip(self):
        p = CaseParameters()
        self.assertIsNone(p.min_thickness_mm)                        # None = automática ("Raio borda Z" + 5 mm)
        self.assertIsNone(CaseParameters.from_dict(p.to_dict()).min_thickness_mm)
        self.assertEqual(p.resolved_min_thickness_mm(), 0.8)         # sem raio conhecido: padrão antigo
        self.assertEqual(p.resolved_min_thickness_mm(0.5), 5.5)
        self.assertEqual(CaseParameters(min_thickness_mm=1.25).to_dict()["min_thickness_mm"], 1.25)

    def test_old_project_without_field_gets_default(self):
        data = CaseParameters().to_dict()
        del data["min_thickness_mm"]
        loaded = CaseParameters.from_dict(data)
        self.assertIsNone(loaded.min_thickness_mm)
        self.assertEqual(loaded.resolved_min_thickness_mm(), 0.8)

    def test_clamped(self):
        self.assertEqual(CaseParameters(min_thickness_mm=-3).min_thickness_mm, 0.0)
        self.assertEqual(CaseParameters(min_thickness_mm=999).min_thickness_mm, 20.0)

    def test_config_none_when_zero(self):
        self.assertIsNone(tc.thickness_config({"min_thickness_mm": 0}))
        cfg = tc.thickness_config({"min_thickness_mm": 1.1})
        self.assertAlmostEqual(cfg.min_thickness_mm, 1.1)
        self.assertTrue(cfg.guided and cfg.use_cache and cfg.processes)
        self.assertEqual(tc.min_thickness_from(None), 0.8)


class MonitorTest(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.mon = tc.ThicknessMonitor(interval_s=30, clock=self.clock)

    def test_waits_for_a_mesh(self):
        self.assertFalse(self.mon.should_run(0.8))
        self.mon.set_mesh("A")
        self.assertTrue(self.mon.should_run(0.8))

    def test_runs_once_per_model_and_respects_interval(self):
        self.mon.set_mesh("A")
        self.assertEqual(self.mon.started(), "A")
        self.assertFalse(self.mon.should_run(0.8))          # ocupado
        self.mon.finished("A", True)
        self.assertFalse(self.mon.should_run(0.8))          # mesmo modelo: resultado seria igual
        self.mon.set_mesh("B")
        self.assertFalse(self.mon.should_run(0.8))          # mudou, mas ainda dentro do intervalo X
        self.clock.now += 29.9
        self.assertFalse(self.mon.should_run(0.8))
        self.clock.now += 0.2
        self.assertTrue(self.mon.should_run(0.8))

    def test_disabled_or_zero_minimum_never_runs_by_itself(self):
        self.mon.set_mesh("A")
        self.mon.enabled = False
        self.assertFalse(self.mon.should_run(0.8))
        self.mon.enabled = True
        self.assertFalse(self.mon.should_run(0.0))

    def test_request_now_ignores_interval_and_unchanged(self):
        self.mon.set_mesh("A")
        self.mon.started()
        self.mon.finished("A", True)
        self.mon.request_now()
        self.assertTrue(self.mon.should_run(0.8))
        self.mon.started()
        self.assertFalse(self.mon.force)

    def test_failure_does_not_loop(self):
        self.mon.set_mesh("A")
        self.mon.started()
        self.mon.finished("A", False)
        self.clock.now += 100
        self.assertTrue(self.mon.should_run(0.8))           # falhou: pode tentar de novo depois do intervalo
        self.mon.set_interval("lixo")
        self.assertEqual(self.mon.interval_s, 30)

    def test_clear(self):
        self.mon.set_mesh("A")
        self.mon.clear()
        self.assertFalse(self.mon.should_run(0.8))


class FilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tris = prism(DOGBONE, 0.0, 5.0)
        self.cfg = tc.thickness_config({"min_thickness_mm": 0.8})

    def test_stl_file(self):
        path = os.path.join(self.tmp.name, "capa.stl")
        with open(path, "wb") as f:
            f.write(stl_of(self.tris))
        self.assertTrue(tc.is_checkable_export(path))
        rep = tc.analyze_stl_file(path, self.cfg)
        self.assertFalse(rep.ok)
        self.assertAlmostEqual(rep.thinnest_mm, 0.4, delta=0.01)

    def test_zip_package_uses_root_stl_only(self):
        path = os.path.join(self.tmp.name, "capa_pacote.zip")
        thick = prism([(0, 0), (20, 0), (20, 20), (0, 20)], 0.0, 5.0)
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("cortes/furo.stl", stl_of(self.tris))      # corte fino numa subpasta: não conta
            zf.writestr("capa.stl", stl_of(thick))
        rep = tc.analyze_stl_file(path, self.cfg)
        self.assertTrue(rep.ok, rep.to_text())

    def test_zip_without_root_stl_fails_clearly(self):
        path = os.path.join(self.tmp.name, "x.zip")
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("cortes/a.stl", stl_of(self.tris))
        with self.assertRaises(ValueError):
            tc.read_stl_triangles(path)

    def test_not_checkable(self):
        self.assertFalse(tc.is_checkable_export(os.path.join(self.tmp.name, "nao_existe.stl")))
        self.assertFalse(tc.is_checkable_export(""))
        py = os.path.join(self.tmp.name, "capa.py")
        with open(py, "w") as f:
            f.write("x")
        self.assertFalse(tc.is_checkable_export(py))


class PreviewMeshTest(unittest.TestCase):
    def test_positions_plus_center_give_model_coordinates(self):
        tris = (prism(DOGBONE, 0.0, 5.0) + np.array([100.0, -40.0, 7.0])).astype(np.float32)
        mesh = build_preview_mesh(tris)
        rep = tc.analyze_positions(mesh.positions, mesh.center, tc.thickness_config({"min_thickness_mm": 0.8}))
        self.assertFalse(rep.ok)
        x, y, z = rep.regions[0].worst_point
        self.assertTrue(110 <= x <= 114, x)                  # pescoço em x 10..14, deslocado +100
        self.assertTrue(-35.3 <= y <= -34.7, y)              # y 4.8..5.2 deslocado -40
        self.assertTrue(7 <= z <= 12, z)


class MessagesTest(unittest.TestCase):
    def test_messages(self):
        from engine.thickness_analysis import ThicknessConfig, analyze_thickness
        rep = analyze_thickness(prism(DOGBONE, 0.0, 5.0), ThicknessConfig(min_thickness_mm=0.8))
        short = tc.report_short(rep)
        self.assertIn("0,80", short)
        self.assertIn("0,40", short)
        text = tc.report_message(rep)
        self.assertIn("Região 1", text)
        self.assertTrue(any(name in text for name in ("(+Y)", "(-Y)")))
        ok = analyze_thickness(prism([(0, 0), (20, 0), (20, 20), (0, 20)], 0.0, 5.0),
                               ThicknessConfig(min_thickness_mm=0.8))
        self.assertIn("OK", tc.report_short(ok))
        self.assertIn("Nenhum ponto", tc.report_message(ok))
        self.assertEqual(tc.report_short(None), "")

    def test_full_report_for_copy_has_every_region_and_no_ellipsis(self):
        """"Copiar relatório" copia 100%: sem '… e mais N', com todas as regiões reais e de defeito de geometria."""
        from types import SimpleNamespace as NS

        def reg(i, t, sliver):
            return NS(index=i, min_thickness_mm=t, deficit_mm=0.5 - t, face_hint="Frontal (+Z)",
                      worst_point=(float(i), 0.0, 4.4), is_sliver=sliver)
        regions = [reg(i, 0.3, False) for i in range(1, 21)] + [reg(i, 0.01, True) for i in range(21, 41)]
        rep = NS(min_required_mm=0.5, samples=10, seconds=0.1, ok=False, regions=regions, notes=[],
                 rays_per_sample=lambda: 9, thinnest_mm=0.01)
        short = tc.report_message(rep)
        self.assertIn("… e mais", short)                            # a tela continua resumida
        full = tc.report_message(rep, max_regions=None)
        self.assertNotIn("… e mais", full)
        for i in range(1, 41):
            self.assertIn("Região %d —" % i, full)



class SettingsTest(unittest.TestCase):
    def test_defaults_and_normalize(self):
        s = AppSettings()
        self.assertTrue(s.thickness_check_enabled)
        self.assertEqual(s.thickness_check_interval_s, 30.0)
        s.thickness_check_interval_s = 1
        s.thickness_check_enabled = "sim"
        s.normalize()
        self.assertEqual(s.thickness_check_interval_s, 5.0)
        self.assertIs(s.thickness_check_enabled, True)
        s.thickness_check_interval_s = "abc"
        s.normalize()
        self.assertEqual(s.thickness_check_interval_s, 30.0)

    def test_file_roundtrip_and_old_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "app_settings.json")
            s = AppSettings(thickness_check_enabled=False, thickness_check_interval_s=120)
            s.save(path)
            back = AppSettings.load(path)
            self.assertFalse(back.thickness_check_enabled)
            self.assertEqual(back.thickness_check_interval_s, 120.0)
            with open(path, "w", encoding="utf-8") as f:
                f.write('{"language": "pt-BR"}')
            old = AppSettings.load(path)
            self.assertTrue(old.thickness_check_enabled)


if __name__ == "__main__":
    unittest.main()


class ExportNeverChecksThicknessTest(unittest.TestCase):
    """A verificação de parede fina existe só na pré-visualização: a exportação nunca mede nada."""

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def _source(self, *parts):
        with open(os.path.join(self.ROOT, *parts), encoding="utf-8") as f:
            return f.read()

    def test_export_dialog_does_not_touch_thickness(self):
        src = self._source("ui", "export_3d_dialog.py")
        for word in ("thickness_check", "analyze_stl_file", "ThicknessReportDialog", "_check_thickness"):
            self.assertNotIn(word, src)

    def test_export_result_has_no_thickness_fields(self):
        import dataclasses
        from geometry.background_export import ExportResult
        names = {f.name for f in dataclasses.fields(ExportResult)}
        self.assertEqual(names, {"format", "path", "log"})

    def test_background_export_does_not_import_the_analysis(self):
        src = self._source("geometry", "background_export.py")
        self.assertNotIn("thickness", src.lower().replace("wall_thickness", "").replace("back_thickness", ""))

    def test_old_precision_setting_in_a_saved_file_is_ignored(self):
        import json
        import tempfile
        from settings_manager import AppSettings
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "app_settings.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"thickness_precision": "exata", "thickness_check_enabled": False}, f)
            loaded = AppSettings.load(path)
            self.assertFalse(loaded.thickness_check_enabled)
            self.assertFalse(hasattr(loaded, "thickness_precision"))
