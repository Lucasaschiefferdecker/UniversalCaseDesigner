"""Dados malformados (arquivo corrompido, importação, rede) viram ValueError / valores seguros, nunca erro estranho."""
import copy
import sys
import types
import unittest

from geometry.case_parameters import CaseParameters


class CaseParameterRangeTests(unittest.TestCase):
    def test_wall_back_clearance_clamped_like_the_ui(self):
        p = CaseParameters.from_dict({"wall_thickness_mm": -1, "back_thickness_mm": 1e300, "clearance_mm": 99})
        self.assertEqual((p.wall_thickness_mm, p.back_thickness_mm, p.clearance_mm), (0.1, 20.0, 5.0))
        q = CaseParameters.from_dict({"wall_thickness_mm": 2.0, "back_thickness_mm": 1.2, "clearance_mm": 0.3})
        self.assertEqual((q.wall_thickness_mm, q.back_thickness_mm, q.clearance_mm), (2.0, 1.2, 0.3))
        d = CaseParameters().to_dict()
        self.assertEqual(CaseParameters.from_dict(d).to_dict(), d)          # padrões não mudam


class ProjectLoadTests(unittest.TestCase):
    """Project depende do PySide6 (objetos gráficos): só roda onde ele existe."""

    @classmethod
    def setUpClass(cls):
        try:
            from project.project import Project
        except ImportError:
            raise unittest.SkipTest("PySide6 indisponível")
        cls.Project = Project

    def test_malformed_values_raise_value_error_only(self):
        base = self.Project().to_dict()
        cases = [("device", {"altura_mm": None}), ("current_face", []), ("image_transforms", None),
                 ("case_parameters", {"wall_thickness_mm": None}), ("case_parameters", {"outer_bevel_mm": "abc"})]
        for key, patch in cases:
            d = copy.deepcopy(base)
            if isinstance(patch, dict) and isinstance(d.get(key), dict):
                d[key].update(patch)
            else:
                d[key] = patch
            with self.subTest(key=key):
                try:
                    self.Project().load_from_dict(d)
                except ValueError:
                    pass


class LibrarySetTests(unittest.TestCase):
    def test_load_set_rejects_non_objects(self):
        import json
        import os
        import tempfile
        try:
            from library_manager import load_set
        except ImportError:
            self.skipTest("PySide6 indisponível")
        with tempfile.TemporaryDirectory() as d:
            for name, payload in (("lista", "[1, 2]"), ("texto", '"x"'), ("objs", '{"objects": 5}'), ("vazio", "")):
                path = os.path.join(d, name + ".json")
                with open(path, "w", encoding="utf-8") as f:
                    f.write(payload)
                with self.subTest(name), self.assertRaises(ValueError):
                    load_set(path)
            ok = os.path.join(d, "ok.json")
            with open(ok, "w", encoding="utf-8") as f:
                json.dump({"name": "a", "objects": []}, f)
            self.assertEqual(load_set(ok)["name"], "a")
