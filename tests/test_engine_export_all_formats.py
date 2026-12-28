"""Pós-processamento, STL dos cortes e roteamento do motor Python (0.24.3)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from engine import build_cutter_meshes, generate_cutter_stls  # noqa: E402
from engine.mesh_utils import edge_report, signed_volume  # noqa: E402
from engine.postprocess import make_consistent, postprocess_mesh  # noqa: E402
from engine.primitives import rounded_box  # noqa: E402
from geometry import background_export as bgx  # noqa: E402
from geometry.case_parameters import CaseParameters  # noqa: E402
from tests.test_engine import load_sample  # noqa: E402
from geometry.preview_mesh import parse_stl  # noqa: E402


class PostprocessTest(unittest.TestCase):
    def setUp(self):
        self.v, self.t = rounded_box(20, 30, 6, 3, 6)

    def test_valid_mesh_untouched(self):
        v, t, log = postprocess_mesh(self.v, self.t)
        self.assertEqual(edge_report(t), (0, 0))
        self.assertAlmostEqual(signed_volume(v, t), signed_volume(self.v, self.t), places=6)

    def test_flipped_faces_and_inside_out_are_fixed(self):
        t = self.t.copy()
        t[::7] = t[::7][:, ::-1]
        self.assertNotEqual(edge_report(t)[1], 0)
        v, t2, _ = postprocess_mesh(self.v, t)
        self.assertEqual(edge_report(t2), (0, 0))
        self.assertGreater(signed_volume(v, t2), 0)
        inside_out = self.t[:, ::-1]
        v3, t3, _ = postprocess_mesh(self.v, inside_out)
        self.assertGreater(signed_volume(v3, t3), 0)

    def test_recalc_off_keeps_orientation(self):
        inside_out = self.t[:, ::-1]
        v, t, _ = postprocess_mesh(self.v, inside_out, recalc_normals=False)
        self.assertLess(signed_volume(v, t), 0)

    def test_repair_welds_and_fills_small_hole(self):
        t = self.t[1:]                                   # tira 1 triângulo = buraco de 3 arestas
        self.assertEqual(edge_report(t)[0], 3)
        v, t2, log = postprocess_mesh(self.v, t)
        self.assertEqual(edge_report(t2), (0, 0))
        self.assertTrue(any("buraco" in l for l in log))

    def test_repair_off_does_not_fill(self):
        t = self.t[1:]
        _, t2, _ = postprocess_mesh(self.v, t, repair=False, remove_bad=False, recalc_normals=False)
        self.assertEqual(edge_report(t2)[0], 3)

    def test_remove_bad_drops_nan_and_degenerate(self):
        v = np.vstack([self.v, [[np.nan, 0, 0]]])
        t = np.vstack([self.t, [[len(v) - 1, 0, 1], [0, 0, 1]]])
        v2, t2, _ = postprocess_mesh(v, t, repair=False, recalc_normals=False)
        self.assertTrue(np.isfinite(v2).all())
        self.assertEqual(len(t2), len(self.t))

    def test_make_consistent_returns_flip_count(self):
        t = self.t.copy()
        t[3] = t[3][::-1]
        _, flipped = make_consistent(t)
        self.assertEqual(flipped, 1)


class CutterStlTest(unittest.TestCase):
    def test_cutter_meshes_do_not_need_manifold(self):
        data = load_sample()
        meshes = build_cutter_meshes(data)
        self.assertGreater(len(meshes), 0)
        for v, t in meshes.values():
            self.assertEqual(edge_report(t), (0, 0))
            self.assertGreater(signed_volume(v, t), 0)

    def test_generate_cutter_stls_names_and_content(self):
        data = load_sample()
        uuids = [o["uuid"] for objs in data["objects"].values() for o in objs
                 if o.get("role_operation") in ("furo_passante", "rebaixo", "solido", "gravura")]
        files = {u: f"corte_{i}.stl" for i, u in enumerate(uuids)}
        out = generate_cutter_stls(data, files)
        self.assertEqual(set(out), set(files.values()))
        blob = next(iter(out.values()))
        self.assertEqual(int.from_bytes(blob[80:84], 'little') * 50 + 84, len(blob))
        self.assertGreater(len(parse_stl(blob)), 0)

    def test_only_requested_uuids(self):
        data = load_sample()
        first = next(o["uuid"] for objs in data["objects"].values() for o in objs
                     if o.get("role_operation") in ("furo_passante", "rebaixo"))
        self.assertEqual(list(build_cutter_meshes(data, [first])), [first])

    def test_cutout_bevel_changes_cutter(self):
        data = load_sample()
        uid = next(o["uuid"] for objs in data["objects"].values() for o in objs
                   if o.get("role_operation") == "furo_passante")
        a = build_cutter_meshes(data, [uid], overrides={"cutout_bevel_mm": 0.0})[uid]
        b = build_cutter_meshes(data, [uid], overrides={"cutout_bevel_mm": 1.5})[uid]
        self.assertGreater(signed_volume(*b), signed_volume(*a))


class RoutingTest(unittest.TestCase):
    def test_only_python_formats_exist(self):
        self.assertEqual(bgx.FORMATS, ("stl", "json"))
        for gone in ("needs_blender", "find_blender", "BlenderNotFound", "FORMAT_BLEND", "FORMAT_PY"):
            self.assertFalse(hasattr(bgx, gone), gone)


class CaseParametersTest(unittest.TestCase):
    def test_cutout_bevel_default_and_migration(self):
        self.assertEqual(CaseParameters().cutout_bevel_mm, 1.2)
        self.assertEqual(CaseParameters.from_dict({"outer_bevel_mm": 0.9}).cutout_bevel_mm, 0.9)
        d = CaseParameters.from_dict({"outer_bevel_mm": 0.9, "cutout_bevel_mm": 0.2}).to_dict()
        self.assertEqual(d["cutout_bevel_mm"], 0.2)
        self.assertEqual(CaseParameters.from_dict(d).cutout_bevel_mm, 0.2)

    def test_outer_bevel_and_cutout_bevel_are_independent(self):
        p = CaseParameters(outer_bevel_mm=1.2, cutout_bevel_mm=0.3)
        r = CaseParameters.from_dict(p.to_dict())
        self.assertEqual((r.outer_bevel_mm, r.cutout_bevel_mm), (1.2, 0.3))

    def test_outer_bevel_only_changes_outside_not_holes(self):
        from geometry.cad_model import build_cad_export_v2  # noqa: F401
        data = load_sample()
        uid = next(o["uuid"] for objs in data["objects"].values() for o in objs
                   if o.get("role_operation") == "furo_passante")
        a = build_cutter_meshes(data, [uid], overrides={"outer_bevel_mm": 0.0, "cutout_bevel_mm": 0.5})[uid]
        b = build_cutter_meshes(data, [uid], overrides={"outer_bevel_mm": 2.0, "cutout_bevel_mm": 0.5})[uid]
        self.assertAlmostEqual(signed_volume(*a), signed_volume(*b), places=6)

    def test_old_project_outer_bevel_follows_device_edge_radius(self):
        try:
            from project.project import Project
        except ModuleNotFoundError as exc:      # PySide6 ausente (ambiente sem interface)
            self.skipTest(str(exc))
        base = Project()
        base.set_device_dimensions(160.0, 75.0, 8.0, 9.0) if hasattr(base, "set_device_dimensions") else None
        data = base.to_dict()
        data["device"]["raio_borda_z_mm"] = 1.5
        data["case_parameters"] = {"outer_bevel_mm": 0.9}     # sem marcador = projeto antigo
        proj = Project()
        proj.load_from_dict(data)
        cp = proj.get_case_parameters()
        self.assertEqual(cp["outer_bevel_mm"], 1.5)           # exterior continua como era
        self.assertEqual(cp["cutout_bevel_mm"], 0.9)          # furos mantêm o valor antigo
        # Salvo de novo (agora com marcador), reabrir não reescreve mais.
        cp["outer_bevel_mm"] = 0.7
        proj.set_case_parameters(cp)
        again = Project()
        again.load_from_dict(proj.to_dict())
        self.assertEqual(again.get_case_parameters()["outer_bevel_mm"], 0.7)
