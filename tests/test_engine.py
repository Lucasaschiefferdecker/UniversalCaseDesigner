"""Motor Python (engine/): primitivas exatas, cutters, orquestração e STL."""

import json
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from engine import cutters as ct  # noqa: E402
from engine.case_builder import CaseBuilder  # noqa: E402
from engine.mesh_utils import clean_mesh, edge_report, signed_volume  # noqa: E402
from engine.primitives import (build_lip_profile, fillet_profile, lip_ring,  # noqa: E402
                               rounded_box)
from engine.stl_io import to_stl_bytes  # noqa: E402
from geometry.preview_mesh import parse_stl  # noqa: E402
from tests.voxel_backend import VoxelBackend  # noqa: E402

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "sample_cad.json")


def load_sample():
    with open(FIXTURE, encoding="utf-8") as f:
        return json.load(f)


class PrimitivesTest(unittest.TestCase):
    def test_rounded_box_closed_and_volume(self):
        v, t = rounded_box(40, 80, 6, 5, 16)
        self.assertEqual(edge_report(t), (0, 0))
        analytic = (40 * 80 - (4 - math.pi) * 25) * 6
        self.assertAlmostEqual(signed_volume(v, t), analytic, delta=analytic * 2e-3)

    def test_rounded_box_square_corners(self):
        v, t = rounded_box(10, 20, 4, 0, 4)
        self.assertEqual(edge_report(t), (0, 0))
        self.assertAlmostEqual(signed_volume(v, t), 800.0, places=6)

    def test_edge_rounded_removes_volume_and_stays_closed(self):
        flat = signed_volume(*rounded_box(40, 80, 8, 5, 8))
        for axis in "XYZ":
            v, t = rounded_box(40, 80, 8, 5, 8, axis=axis, profile="edge_rounded",
                               edge_radius=1.0, edge_angle_deg=90)
            self.assertEqual(edge_report(t), (0, 0), axis)
            self.assertGreater(signed_volume(v, t), 0)
        v, t = rounded_box(40, 80, 8, 5, 8, profile="edge_rounded", edge_radius=1.0, edge_angle_deg=90)
        self.assertLess(signed_volume(v, t), flat)

    def test_edge_angle_zero_is_flat(self):
        a = signed_volume(*rounded_box(40, 80, 8, 5, 8))
        b = signed_volume(*rounded_box(40, 80, 8, 5, 8, profile="edge_rounded",
                                       edge_radius=1.0, edge_angle_deg=0))
        self.assertAlmostEqual(a, b, places=6)

    def test_lip_ring_closed(self):
        prof = build_lip_profile(0.5, 4.2, 5.0, 0.3, 0.2, 0.2, 8)
        for p in (prof, fillet_profile(prof, 0.2, 8)):
            v, t = lip_ring(78, 163, 9.5, p, 8)
            self.assertEqual(edge_report(t), (0, 0))
            self.assertGreater(signed_volume(v, t), 0)

    def test_lip_with_recess_closed(self):
        prof = build_lip_profile(1.0, 4.0, 6.0, 0.3, 0.4, 1.0, 8)
        v, t = lip_ring(78, 163, 9.5, fillet_profile(prof, 0.2, 6), 8)
        self.assertEqual(edge_report(t), (0, 0))

    def test_fillet_keeps_outer_side_square(self):
        prof = build_lip_profile(0.5, 4.2, 5.0, 0.3, 0.0, 0.0, 8)
        out = fillet_profile(prof, 0.2, 6)
        self.assertEqual(tuple(out[0]), tuple(prof[0]))
        self.assertEqual(tuple(out[-1]), tuple(prof[-1]))
        self.assertGreater(len(out), len(prof))

    def test_clean_mesh_welds_duplicates(self):
        v, t = rounded_box(10, 10, 10, 0, 1)
        v2 = np.vstack([v, v[:3] + 1e-9])
        t2 = np.vstack([t, [[len(v), len(v) + 1, len(v) + 2]]])
        cv, ct_ = clean_mesh(v2, t2)
        self.assertEqual(len(cv), 8)


class CutterTest(unittest.TestCase):
    def test_all_sample_cutters_closed(self):
        d = load_sample()
        n = 0
        for objs in d["objects"].values():
            for o in objs:
                v, t = ct.cutter_from_object(o, d["case_parameters"], d["device"])
                self.assertEqual(edge_report(t), (0, 0), o["role"])
                self.assertGreater(signed_volume(v, t), 0)
                n += 1
        self.assertGreater(n, 5)

    def test_plain_cylinder_volume_without_chamfer(self):
        v, t = ct.build_cutter_mesh(shape="circle", size=2.0, axis="Z", normal_sign=1.0,
                                    surface=5.0, wall_or_depth=1.5, chamfer=0.0, margin=1.0,
                                    corner_radius=0, segments=16, center_uv=(3.0, -4.0), through=True)
        self.assertEqual(edge_report(t), (0, 0))
        self.assertAlmostEqual(signed_volume(v, t), math.pi * 4.0 * 3.5, delta=0.1)
        lo, hi = v.min(0), v.max(0)
        # parede de 4.25 a 5.75 (superfície em 5.0, entra 1.5 -> 3.5..5.0); margem 1 nos dois lados
        self.assertAlmostEqual(lo[2], 3.5 - 1.0, places=6)
        self.assertAlmostEqual(hi[2], 5.0 + 1.0, places=6)
        self.assertAlmostEqual((lo[0] + hi[0]) / 2, 3.0, places=6)

    def test_recess_margin_only_outside(self):
        v, t = ct.build_cutter_mesh(shape="rect", size=(6.0, 4.0), axis="Y", normal_sign=-1.0,
                                    surface=-80.0, wall_or_depth=1.0, chamfer=0.4, margin=1.0,
                                    corner_radius=1.0, segments=6, center_uv=(2.0, 0.0), through=False)
        self.assertEqual(edge_report(t), (0, 0))
        # fundo exato em -80 + 1.0; boca externa -80 - 1.0 de margem
        self.assertAlmostEqual(v[:, 1].max(), -79.0, places=6)
        self.assertAlmostEqual(v[:, 1].min(), -81.0, places=6)

    def test_chamfer_opens_the_mouth(self):
        v, _ = ct.build_cutter_mesh(shape="circle", size=2.0, axis="Z", normal_sign=1.0,
                                    surface=0.0, wall_or_depth=1.5, chamfer=0.4, margin=1.0,
                                    corner_radius=0, segments=8, center_uv=(0, 0), through=True)
        r_mouth = np.hypot(v[:, 0], v[:, 1])[v[:, 2] > 0.5].max()
        r_mid = np.hypot(v[:, 0], v[:, 1])[np.abs(v[:, 2] + 0.75) < 1e-9].max()
        self.assertAlmostEqual(r_mouth, 2.4, places=6)
        self.assertAlmostEqual(r_mid, 2.0, places=6)

    def test_oval_scale(self):
        v = np.array([[1.0, 1.0, 1.0]])
        out = ct.apply_world_scale(v, (0, 0, 0), (0.5, 1.0, 2.0))
        np.testing.assert_allclose(out, [[0.5, 1.0, 2.0]])

    def test_axis_from_normal(self):
        self.assertEqual(ct.axis_from_normal({"x": 0, "y": -1, "z": 0}), "Y")
        self.assertEqual(ct.axis_from_normal({"x": -1, "y": 0, "z": 0}), "X")
        self.assertEqual(ct.axis_from_normal({"x": 0, "y": 0, "z": -1}), "Z")


class StlTest(unittest.TestCase):
    def test_roundtrip_with_project_parser(self):
        v, t = rounded_box(10, 20, 4, 2, 4)
        tris = parse_stl(to_stl_bytes(v, t))
        self.assertEqual(len(tris), len(t))
        np.testing.assert_allclose(tris.reshape(-1, 3).max(0), v.max(0), atol=1e-5)


class CaseOrchestrationTest(unittest.TestCase):
    """Fluxo completo com o backend por voxels (aproximado, 0,25 mm)."""

    @classmethod
    def setUpClass(cls):
        cls.be = VoxelBackend()
        d = load_sample()
        d["case_parameters"]["edge_segments"] = 4
        cls.builder = CaseBuilder(d, backend=cls.be)
        cls.builder.failed = 0
        cls.shell = cls.builder.build_shell()
        cls.cut = cls.builder.apply_cutters(cls.shell)
        cls.final = cls.builder.intersect_envelope(cls.cut)

    def at(self, h, x, y, z):
        return self.be.at(h, x, y, z)

    def test_shell_cavity_walls_and_lip(self):
        s = self.shell
        self.assertFalse(self.at(s, 0, 0, 0))            # cavidade do aparelho
        self.assertTrue(self.at(s, 39.6, 0, 0))          # parede lateral
        self.assertTrue(self.at(s, 0, 0, -4.6))          # traseira
        self.assertTrue(self.at(s, 38.7, 0, 4.6))        # lábio
        self.assertFalse(self.at(s, 36.0, 0, 4.6))       # abertura da tela
        self.assertFalse(self.at(s, 0, 0, 5.5))          # acima do lábio

    def test_cavity_has_no_rounded_top_edge_inside_the_case(self):
        """Regressão: o arco de cima do bolso não pode ficar dentro da capa (dente de espessura zero)."""
        d = load_sample()
        b = CaseBuilder(d, backend=self.be)
        captured = {}
        original = b._solid

        def spy(mesh, label):
            captured[label] = mesh
            return original(mesh, label)

        b._solid = spy
        b.failed = 0
        b.build_shell()
        verts, _tris = captured["cavidade"]
        verts = np.asarray(verts)
        cp, dev = b.cp, b.device
        p_top = dev["thickness_mm"] / 2.0 + cp["clearance_mm"]
        z_max = float(verts[:, 2].max())
        half_w = (dev["width_mm"] + 2 * cp["clearance_mm"]) / 2.0
        self.assertGreater(z_max, p_top + cp.get("cutter_margin_mm", 1.0))        # sai pelo topo da capa
        for z in sorted({round(float(v), 6) for v in verts[:, 2] if p_top - 0.05 <= v <= p_top + 0.5}):
            level = verts[np.abs(verts[:, 2] - z) < 1e-6]
            self.assertAlmostEqual(float(np.abs(level[:, 0]).max()), half_w, places=4, msg=z)   # contorno cheio

    def test_horizontal_slivers_detects_near_coincident_planes(self):
        from engine.mesh_utils import horizontal_slivers
        verts = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 0.005], [0, 1, 0.005], [1, 0, 0.005]], float)
        tris = np.array([[0, 1, 2], [3, 4, 5]])          # +Z em z=0 e -Z em z=0,005
        self.assertEqual(horizontal_slivers(verts, tris)[0], 1)
        verts[3:, 2] = 0.5
        self.assertEqual(horizontal_slivers(verts, tris)[0], 0)

    def test_cutters_open_holes_through_walls(self):
        before, after = self.shell, self.cut
        for point in [(-25.0, 67.25, -4.6),             # câmera (traseira)
                      (-1.98, -81.95, -0.09),            # USB-C (inferior)
                      (-39.6, 30.0, 0.04),               # botão de volume (esquerda)
                      (-39.6, 10.7, 0.04)]:              # botão power (esquerda)
            self.assertTrue(self.at(before, *point), point)
            self.assertFalse(self.at(after, *point), point)

    def test_cutters_leave_the_rest_intact(self):
        for point in [(39.6, 0, 0), (0, 0, -4.6), (0, 81.95, 0), (-25.0, 0, -4.6)]:
            self.assertTrue(self.at(self.cut, *point), point)

    def test_volume_only_decreases(self):
        v0, v1, v2 = (self.be.volume(h) for h in (self.shell, self.cut, self.final))
        self.assertLess(v1, v0)
        self.assertLessEqual(v2, v1 * (1 + 1e-9))
        self.assertGreater(v2, 0.5 * v1)
        self.assertEqual(self.builder.failed, 0, self.builder.report)

    def test_serial_mode_matches_batch(self):
        d = load_sample()
        d["case_parameters"]["edge_segments"] = 4
        d["case_parameters"]["batch_cutters"] = False
        b = CaseBuilder(d, backend=self.be)
        b.failed = 0
        serial = b.apply_cutters(b.build_shell())
        self.assertAlmostEqual(self.be.volume(serial), self.be.volume(self.cut),
                               delta=self.be.volume(self.cut) * 1e-6)


class LipRestoreTest(unittest.TestCase):
    """
    Espelho do FloorRestoreTest para a TELA: a boca (e a margem) de um furo lateral alto morde o LÁBIO por dentro
    do bolso. O lábio é recomposto DEPOIS dos furos laterais e ANTES dos furos da tela (FRONT).
    """

    LIP_POINT = (-1.98, -80.95, 4.6)       # dentro do lábio (parede do bolso em y=-81.2; lábio de z 4.2 a 5.0)
    WALL_HOLE_POINT = (-1.98, -81.7, 4.6)  # no meio da parede, dentro do furo (não pode ser tapado)
    FAR_LIP_POINT = (30.0, -80.95, 4.6)    # lábio longe do furo

    @classmethod
    def setUpClass(cls):
        cls.be = VoxelBackend()

    def build(self, restore=True):
        d = load_sample()
        cp = d["case_parameters"]
        cp["edge_segments"] = 4
        cp["restore_lip_after_side_cutters"] = restore
        for obj in d["objects"]["Inferior"]:
            if obj["role"] == "conector_usb_c":
                obj["position_z_mm"] = 3.2                  # furo alto: alcança o lábio
        b = CaseBuilder(d, backend=self.be)
        b.failed = 0
        shell = b.build_shell()
        return b, shell, b.apply_cutters(shell)

    def test_side_hole_bites_the_lip_without_the_restore(self):
        _, shell, cut = self.build(restore=False)
        self.assertTrue(self.be.at(shell, *self.LIP_POINT))
        self.assertFalse(self.be.at(cut, *self.LIP_POINT))           # o defeito que a proteção corrige

    def test_lip_is_restored_and_wall_hole_stays_open(self):
        b, _, cut = self.build(restore=True)
        self.assertTrue(self.be.at(cut, *self.LIP_POINT), b.report)
        self.assertFalse(self.be.at(cut, *self.WALL_HOLE_POINT))     # o furo lateral continua furando a parede
        self.assertTrue(self.be.at(cut, *self.FAR_LIP_POINT))
        self.assertTrue(any("Lábio recomposto" in line for line in b.report), b.report)
        self.assertEqual(b.failed, 0, b.report)

    def test_restore_never_removes_material_and_keeps_screen_opening_empty(self):
        _, _, off = self.build(restore=False)
        _, _, on = self.build(restore=True)
        self.assertGreaterEqual(self.be.volume(on), self.be.volume(off))
        self.assertFalse(self.be.at(on, 0, 0, 4.6))                  # abertura da tela segue vazia

    def test_restore_does_not_refill_inner_fillet_below_lip_and_close_holes(self):
        """
        0.27.3: o protetor devolvia também o arredondamento interno do topo, cujo arco desce abaixo do início do lábio
        (raio 3,3 mm = 3,3 mm abaixo) e tapava por dentro a boca de furos laterais altos. Agora é só o lábio.
        """
        def build(restore):
            d = load_sample()
            cp = d["case_parameters"]
            d["device"]["thickness_mm"] = 8.8
            cp.update(edge_segments=6, front_lip_thickness_mm=3.6, inner_smoothing_radius_mm=3.3,
                      inner_smoothing_angle_deg=90.0, clearance_mm=0.0, cutout_bevel_mm=1.2,
                      restore_lip_after_side_cutters=restore)
            b = CaseBuilder(d, backend=self.be)
            b.failed = 0
            return b, b.apply_cutters(b.build_shell())
        b, on = build(True)
        _, off = build(False)
        z_start = b.lip_zone().z_start
        wall_y = -b.device["height_mm"] / 2.0
        for z in np.arange(-3.0, z_start - 0.3, 0.25):                  # tudo abaixo do lábio: igual a sem restauração
            self.assertEqual(self.be.at(on, -1.98, wall_y + 0.3, float(z)),
                             self.be.at(off, -1.98, wall_y + 0.3, float(z)), f"z={z}")
        bottom = b.lip_zone().z_start - 1e-6
        self.assertTrue(b._lip_mesh(wall_overlap=0.0)[0][:, 2].min() >= bottom)

    def test_fillet_tip_is_flush_with_lip_plane_no_micro_step(self):
        """0.27.3: a ponta do arredondamento interno (cortada em d_max) ficava 0,002-0,009 mm abaixo do plano do lábio."""
        import engine.case_builder as cb
        for seg in (6, 12, 32):
            d = load_sample()
            d["device"].update(width_mm=77.2, height_mm=161.7, thickness_mm=8.8, corner_radius_mm=10.1)
            d["case_parameters"].update(clearance_mm=0.0, front_lip_thickness_mm=3.6, inner_smoothing_radius_mm=3.3,
                                        inner_smoothing_angle_deg=90.0, edge_segments=seg)
            seen = []
            orig = cb.lip_ring
            cb.lip_ring = lambda w, h, r, p, s, center=(0, 0, 0): (seen.append(p), orig(w, h, r, p, s, center))[1]
            try:
                b = CaseBuilder(d, backend=self.be)
                b._top_fillet_mesh()
            finally:
                cb.lip_ring = orig
            z_start = b.lip_zone().z_start
            tip = seen[0][-3]                                       # ultimo ponto do arco (antes do topo, dentro do lábio)
            self.assertAlmostEqual(tip[1], z_start, places=9, msg=f"seg={seg}")

    def test_lip_zone_tells_where_the_lip_starts_and_ends(self):
        b = CaseBuilder(load_sample(), backend=self.be)
        zone = b.lip_zone()
        self.assertAlmostEqual(zone.z_start, b.device["thickness_mm"] / 2.0 + b.cp["clearance_mm"])
        self.assertAlmostEqual(zone.height, b.cp["front_lip_height_mm"])
        self.assertTrue(zone.contains_z(4.6) and not zone.contains_z(3.0) and not zone.contains_z(5.5))
        verts, _ = b._lip_mesh()
        self.assertAlmostEqual(float(verts[:, 2].min()), zone.z_start, places=6)
        self.assertAlmostEqual(float(verts[:, 2].max()), zone.z_end, places=6)
        self.assertIn("começa em Z=", zone.describe())

    def test_protector_has_no_wall_overlap(self):
        b = CaseBuilder(load_sample(), backend=self.be)
        full, _ = b._lip_mesh()
        inner, _ = b._lip_mesh(wall_overlap=0.0)
        self.assertGreater(float(np.abs(full[:, 0]).max()), float(np.abs(inner[:, 0]).max()) + 0.2)

    def test_front_holes_are_applied_after_the_restore(self):
        d = load_sample()
        d["objects"].setdefault("Frontal", []).append(
            {"face": "Frontal", "role": "camera_frontal", "role_operation": ct.OP_FURO,
             "normal": {"x": 0.0, "y": 0.0, "z": 1.0}})
        b = CaseBuilder(d, backend=self.be)
        groups = b._group_cutter_objects()
        self.assertEqual([o["role"] for o in groups["FRONT"]], ["camera_frontal"])
        self.assertTrue(all(o["role"] != "camera_frontal" for o in groups["DIFFERENCE"]))
        d["case_parameters"]["restore_lip_after_side_cutters"] = False
        groups = CaseBuilder(d, backend=self.be)._group_cutter_objects()
        self.assertFalse(groups["FRONT"])                            # desligado: tudo junto, como antes
        self.assertTrue(any(o["role"] == "camera_frontal" for o in groups["DIFFERENCE"]))


class ClearanceProtectionTest(unittest.TestCase):
    """
    A folga de encaixe (clearance) entra no contorno do bolso (largura/altura + 2*folga, raio de canto + folga) e na
    altura do topo do bolso (espessura/2 + folga); no fundo NÃO há folga em Z (a base do aparelho encosta na tampa).
    Os protetores do fundo (restore_floor) e do lábio (restore_lip) têm de seguir exatamente isso, com qualquer folga.
    """

    CLEARANCES = (0.0, 0.2, 0.5, 1.0)

    @classmethod
    def setUpClass(cls):
        cls.be = VoxelBackend()

    def builder(self, clr, **cp_extra):
        d = load_sample()
        cp = d["case_parameters"]
        cp["edge_segments"] = 4
        cp["clearance_mm"] = clr
        cp.update(cp_extra)
        return d, CaseBuilder(d, backend=self.be)

    def test_protectors_follow_the_pocket_contour_and_heights_for_any_clearance(self):
        for clr in self.CLEARANCES:
            with self.subTest(clearance=clr):
                _, b = self.builder(clr)
                dev = b.device
                half_w = dev["width_mm"] / 2.0 + clr
                half_h = dev["height_mm"] / 2.0 + clr
                floor, _ = b._floor_prism()
                self.assertAlmostEqual(float(np.abs(floor[:, 0]).max()), half_w, places=6)
                self.assertAlmostEqual(float(np.abs(floor[:, 1]).max()), half_h, places=6)
                self.assertAlmostEqual(float(floor[:, 2].max()), -dev["thickness_mm"] / 2.0, places=6)  # sem folga em Z no fundo
                lip, _ = b._lip_mesh(wall_overlap=0.0)
                self.assertAlmostEqual(float(np.abs(lip[:, 0]).max()), half_w, places=6)
                self.assertAlmostEqual(float(np.abs(lip[:, 1]).max()), half_h, places=6)
                zone = b.lip_zone()
                self.assertAlmostEqual(zone.z_start, dev["thickness_mm"] / 2.0 + clr, places=9)          # topo do bolso
                self.assertAlmostEqual(float(lip[:, 2].min()), zone.z_start, places=6)
                self.assertAlmostEqual(float(lip[:, 2].max()), zone.z_end, places=6)
                self.assertAlmostEqual(zone.pocket_w, 2 * half_w, places=9)

    def test_floor_and_lip_are_restored_and_wall_holes_stay_open_for_any_clearance(self):
        for clr in self.CLEARANCES:
            for kind in ("floor", "lip"):
                with self.subTest(clearance=clr, kind=kind):
                    d, b = self.builder(clr, cutout_bevel_mm=2.0)
                    lip_z = b.lip_zone().z_start + 0.2                       # meio do lábio (a folga sobe o lábio junto)
                    for obj in d["objects"]["Inferior"]:
                        if obj["role"] == "conector_usb_c":
                            obj["position_z_mm"] = -3.2 if kind == "floor" else lip_z
                    b.failed = 0
                    cut = b.apply_cutters(b.build_shell())
                    dev = b.device
                    wall_y = -(dev["height_mm"] / 2.0 + clr)                  # parede do bolso (borda inferior)
                    if kind == "floor":
                        point = (-1.98, wall_y + 0.5, -dev["thickness_mm"] / 2.0 - 0.3)
                        hole = (-1.98, wall_y - 0.7, -3.0)
                    else:
                        point = (-1.98, wall_y + 0.25, lip_z)
                        hole = (-1.98, wall_y - 0.7, lip_z)
                    self.assertTrue(self.be.at(cut, *point), b.report)       # protegido
                    self.assertFalse(self.be.at(cut, *hole), b.report)       # furo na parede segue aberto
                    self.assertEqual(b.failed, 0, b.report)

    def test_thickness_fixer_pocket_protector_uses_the_project_clearance_default(self):
        from geometry import thickness_fix as tf
        from geometry.case_parameters import DEFAULT_CLEARANCE_MM
        device = {"width_mm": 70.0, "height_mm": 150.0, "thickness_mm": 8.0}
        missing = tf.pocket_protector({"device": device, "case_parameters": {}})
        explicit = tf.pocket_protector({"device": device, "case_parameters": {"clearance_mm": DEFAULT_CLEARANCE_MM}})
        rng = np.random.default_rng(1)
        pts = rng.uniform([-40, -80, -5], [40, 80, 6], size=(400, 3))
        nor = rng.normal(size=(400, 3))
        np.testing.assert_array_equal(missing(pts, nor), explicit(pts, nor))


class FloorRestoreTest(unittest.TestCase):
    """
    A boca suavizada (e a margem) de um furo lateral baixo morde o fundo por dentro do bolso. O fundo é
    recomposto DEPOIS dos furos laterais e ANTES dos furos da tampa.
    """

    FLOOR_POINT = (-1.98, -80.7, -4.3)      # dentro do bolso (parede em y=-81.2), no fundo (z de -5.2 a -4.0)
    HOLE_POINT = (-1.98, -81.95, -3.0)      # no meio da parede, dentro do furo do USB-C
    CAMERA_POINT = (-25.0, 67.25, -4.6)     # furo/rebaixo da tampa
    WALL_POINT = (30.0, -81.95, -3.0)       # parede sem furo

    @classmethod
    def setUpClass(cls):
        cls.be = VoxelBackend()

    def build(self, restore=True, low_usb=True):
        d = load_sample()
        cp = d["case_parameters"]
        cp["edge_segments"] = 4
        cp["cutout_bevel_mm"] = 2.0
        cp["restore_floor_after_side_cutters"] = restore
        if low_usb:
            for obj in d["objects"]["Inferior"]:
                if obj["role"] == "conector_usb_c":
                    obj["position_z_mm"] = -3.2
        b = CaseBuilder(d, backend=self.be)
        b.failed = 0
        shell = b.build_shell()
        return b, shell, b.apply_cutters(shell)

    def test_side_hole_bites_the_floor_without_the_restore(self):
        _, shell, cut = self.build(restore=False)
        self.assertTrue(self.be.at(shell, *self.FLOOR_POINT))
        self.assertFalse(self.be.at(cut, *self.FLOOR_POINT))        # o defeito que a recomposição corrige

    def test_floor_is_restored_and_holes_still_open(self):
        b, shell, cut = self.build(restore=True)
        self.assertTrue(self.be.at(cut, *self.FLOOR_POINT), b.report)
        self.assertFalse(self.be.at(cut, *self.HOLE_POINT))         # o furo lateral continua furando a parede
        self.assertFalse(self.be.at(cut, *self.CAMERA_POINT))       # furo da tampa feito depois
        self.assertTrue(self.be.at(cut, *self.WALL_POINT))
        self.assertTrue(any("Fundo recomposto" in line for line in b.report), b.report)
        self.assertEqual(b.failed, 0, b.report)

    def test_restore_never_removes_material_and_keeps_cavity_empty(self):
        _, _, off = self.build(restore=False)
        _, _, on = self.build(restore=True)
        self.assertGreaterEqual(self.be.volume(on), self.be.volume(off))
        self.assertFalse(self.be.at(on, 0, 0, 0))                    # cavidade do aparelho segue vazia
        self.assertFalse(self.be.at(on, 0, 0, -3.9))                 # logo acima do fundo (z=-4): vazio
        self.assertTrue(self.be.at(on, 0, 0, -4.1))                  # fundo plano

    def test_back_holes_are_applied_after_the_restore(self):
        d = load_sample()
        b = CaseBuilder(d, backend=self.be)
        groups = b._group_cutter_objects()
        self.assertTrue(groups["BACK"])
        self.assertTrue(all(o["face"] == "Traseira" for o in groups["BACK"]))
        self.assertTrue(all(o["face"] != "Traseira" for o in groups["DIFFERENCE"]))
        d["case_parameters"]["restore_floor_after_side_cutters"] = False
        groups = CaseBuilder(d, backend=self.be)._group_cutter_objects()
        self.assertFalse(groups["BACK"])                             # desligado: tudo junto, como antes
        self.assertTrue(any(o["face"] == "Traseira" for o in groups["DIFFERENCE"]))

    def test_floor_object_is_plain_extrude_of_half_the_back_thickness(self):
        """Base do aparelho SEM raio de borda Z, metade da espessura da tampa, colada na face interna."""
        b = CaseBuilder(load_sample(), backend=self.be)
        verts, _ = b._floor_prism()
        p_zmin = -b.device["thickness_mm"] / 2.0
        back = b.cp["back_thickness_mm"]
        self.assertAlmostEqual(float(verts[:, 2].max()), p_zmin, places=6)             # topo = face interna
        self.assertAlmostEqual(float(verts[:, 2].min()), p_zmin - back / 2.0, places=6)
        top = verts[verts[:, 2] > p_zmin - 1e-9][:, :2]
        bottom = verts[verts[:, 2] < p_zmin - back / 2.0 + 1e-9][:, :2]
        self.assertEqual(len(top) + len(bottom), len(verts))                           # só 2 anéis: sem arco em Z
        self.assertEqual(sorted(map(tuple, top.round(9))), sorted(map(tuple, bottom.round(9))))

    def test_floor_object_ignores_the_z_edge_radius(self):
        base = CaseBuilder(load_sample(), backend=self.be)._floor_prism()[0]
        d = load_sample()
        d["case_parameters"].update(inner_bevel_mm=2.5, outer_smoothing_radius_mm=2.5)
        other = CaseBuilder(d, backend=self.be)._floor_prism()[0]
        self.assertEqual(base.shape, other.shape)
        self.assertTrue((abs(base - other) < 1e-9).all())

    def test_restore_does_not_touch_the_upper_half_of_the_lid_outside_the_object(self):
        """O objeto só cobre a metade interna da tampa: fora do contorno do bolso nada é devolvido."""
        _, _, cut = self.build(restore=True)
        self.assertTrue(self.be.at(cut, *self.FLOOR_POINT))                            # dentro do objeto
        self.assertFalse(self.be.at(cut, *self.HOLE_POINT))                            # parede segue furada

    def test_intact_floor_changes_nothing(self):
        b, shell, cut = self.build(restore=True, low_usb=False)
        self.assertTrue(any("Fundo íntegro" in line for line in b.report), b.report)
        _, _, off = self.build(restore=False, low_usb=False)
        self.assertAlmostEqual(self.be.volume(cut), self.be.volume(off), delta=self.be.volume(off) * 1e-9)

    def test_serial_mode_also_restores(self):
        d = load_sample()
        cp = d["case_parameters"]
        cp.update(edge_segments=4, cutout_bevel_mm=2.0, batch_cutters=False)
        for obj in d["objects"]["Inferior"]:
            if obj["role"] == "conector_usb_c":
                obj["position_z_mm"] = -3.2
        b = CaseBuilder(d, backend=self.be)
        b.failed = 0
        cut = b.apply_cutters(b.build_shell())
        self.assertTrue(self.be.at(cut, *self.FLOOR_POINT), b.report)
        self.assertFalse(self.be.at(cut, *self.CAMERA_POINT))


class _SpyBackend(VoxelBackend):
    """Registra a ordem das operações: sólido do envelope, interseções e subtrações."""

    def __init__(self):
        super().__init__()
        self.events = []
        self._env = set()

    def solid(self, verts, tris, label="sólido"):
        h = super().solid(verts, tris, label)
        if label == "envelope":
            self._env.add(id(h))
        return h

    def difference(self, a, b):
        self.events.append("difference")
        return super().difference(a, b)

    def intersect(self, a, b):
        self.events.append("envelope" if id(b) in self._env else "intersect")
        return super().intersect(a, b)


class HolesLastTest(unittest.TestCase):
    """Furos por último: lábio, sólidos e raio da borda Z (envelope) ficam prontos antes dos furos."""

    def run_case(self, **cp_extra):
        d = load_sample()
        d["case_parameters"].update(edge_segments=4, **cp_extra)
        for obj in d["objects"]["Inferior"]:                        # USB-C baixo: o furo cai na altura do ponto testado
            if obj["role"] == "conector_usb_c":
                obj["position_z_mm"] = -3.2
        be = _SpyBackend()
        b = CaseBuilder(d, backend=be, workers=1)
        shell = b._build_handle(1)
        return be, b, shell

    def test_envelope_comes_before_the_hole_cuts(self):
        be, b, _ = self.run_case()
        self.assertIn("envelope", be.events)
        after_env = be.events[be.events.index("envelope") + 1:]
        self.assertIn("difference", after_env, be.events)          # furos DEPOIS do raio da borda Z
        self.assertEqual(b.failed, 0, b.report)

    def test_holes_are_open_and_cavity_is_empty(self):
        be, _, shell = self.run_case()
        self.assertFalse(be.at(shell, -1.98, -81.95, -3.0))         # furo do USB-C
        self.assertFalse(be.at(shell, -25.0, 67.25, -4.6))          # furo/rebaixo da tampa
        self.assertTrue(be.at(shell, 30.0, -81.95, -3.0))           # parede sem furo
        self.assertFalse(be.at(shell, 0, 0, 0))                     # cavidade vazia

    def test_include_cutters_off_still_applies_the_envelope(self):
        be, _, shell = self.run_case(include_cutters=False)
        self.assertIn("envelope", be.events)

    def test_holes_last_option_no_longer_exists(self):
        from geometry.case_parameters import CaseParameters
        self.assertFalse(hasattr(CaseParameters(), "holes_last"))
        self.assertNotIn("holes_last", CaseParameters().to_dict())
        # projeto salvo com a chave antiga continua abrindo (a chave é simplesmente ignorada)
        old = CaseParameters.from_dict({"wall_thickness_mm": 1.8, "holes_last": False})
        self.assertNotIn("holes_last", old.to_dict())


@unittest.skipUnless(__import__("importlib").util.find_spec("manifold3d"), "manifold3d não instalado")
class ManifoldIntegrationTest(unittest.TestCase):
    def test_full_case_is_watertight_and_has_holes(self):
        from engine import build_case
        res = build_case(load_sample())
        self.assertEqual(res.failed_cutters, 0, res.report)
        self.assertTrue(res.is_watertight())
        self.assertGreater(res.volume_mm3(), 5000)
        parse_stl(res.to_stl_bytes())


class _FakeHandle:
    def __init__(self, vol):
        self.vol = vol

    def is_empty(self):
        return self.vol <= 0


class _SleepyBackend:
    """Backend de mentira: cada operação "pesada" dorme (dormir libera o GIL, como um Boolean em C++)."""
    name = "sleepy-test"

    def __init__(self, delay=0.02, fail_union_in_threads=False):
        self.delay = delay
        self.fail_union_in_threads = fail_union_in_threads

    def _work(self):
        import time
        time.sleep(self.delay)

    def solid(self, verts, tris, label="sólido"):
        self._work()
        return _FakeHandle(abs(float(np.ptp(np.asarray(verts)[:, 0]))) + 1.0)

    def union(self, handles):
        handles = list(handles)
        if self.fail_union_in_threads and len(handles) > 2:
            raise RuntimeError("falha simulada")
        self._work()
        return _FakeHandle(sum(h.vol for h in handles))

    def difference(self, a, b):
        self._work()
        return _FakeHandle(a.vol * 0.99)

    def intersect(self, a, b):
        self._work()
        return _FakeHandle(a.vol)

    def volume(self, handle):
        return handle.vol


class ParallelEngineTest(unittest.TestCase):
    def test_resolve_workers_and_default(self):
        from engine import parallel
        old = parallel.get_default_workers()
        try:
            parallel.set_default_workers(3)
            self.assertEqual(parallel.resolve_workers(None), 3)
            self.assertEqual(parallel.resolve_workers(1), 1)
            self.assertEqual(parallel.resolve_workers(999), parallel.MAX_WORKERS)
            parallel.set_default_workers("lixo")
            self.assertEqual(parallel.get_default_workers(), 0)
            auto = parallel.resolve_workers(0)
            self.assertTrue(1 <= auto <= parallel.AUTO_WORKERS_CAP)
            self.assertEqual(parallel.resolve_workers(None), auto)
        finally:
            parallel.set_default_workers(old)

    def test_runner_sequential_and_threaded_keep_results_and_errors(self):
        from engine.parallel import TaskRunner

        def boom():
            raise ValueError("x")

        for workers in (1, 4):
            with TaskRunner(workers) as runner:
                jobs = [runner.submit(lambda i=i: i * i) for i in range(6)]
                bad = runner.submit(boom)
                self.assertEqual([j.result() for j in jobs], [0, 1, 4, 9, 16, 25])
                with self.assertRaises(ValueError):
                    bad.result()

    def test_split_chunks_keeps_order_and_balance(self):
        from engine.parallel import split_chunks
        self.assertEqual(split_chunks([], 4), [])
        self.assertEqual(split_chunks([1], 4), [[1]])
        self.assertEqual(split_chunks(list(range(5)), 1), [list(range(5))])
        parts = split_chunks(list(range(7)), 4)
        self.assertEqual([x for p in parts for x in p], list(range(7)))
        self.assertTrue(all(len(p) >= 2 for p in parts))
        self.assertLessEqual(max(map(len, parts)) - min(map(len, parts)), 1)

    def test_parallel_matches_sequential_with_voxel_backend(self):
        d = load_sample()
        d["case_parameters"]["edge_segments"] = 4
        be = VoxelBackend()
        results = {}
        for workers in (1, 4):
            b = CaseBuilder(json.loads(json.dumps(d)), backend=be, workers=workers)
            handle = b._build_handle(workers)
            results[workers] = (be.volume(handle), b.failed, list(b.report), handle)
        v1, f1, r1, h1 = results[1]
        v4, f4, r4, h4 = results[4]
        self.assertAlmostEqual(v1, v4, delta=v1 * 1e-9)
        self.assertEqual((f1, f4), (0, 0), (r1, r4))
        for point in [(-25.0, 67.25, -4.6), (-1.98, -81.95, -0.09), (-39.6, 30.0, 0.04)]:   # furos
            self.assertFalse(be.at(h4, *point), point)
        for point in [(39.6, 0, 0), (0, 0, -4.6)]:                                           # material
            self.assertTrue(be.at(h4, *point), point)

    def test_failed_cutter_is_counted_and_logged_the_same_in_parallel(self):
        d = load_sample()
        d["case_parameters"]["edge_segments"] = 4
        victim = d["objects"]["Traseira"][0]
        del victim["normal"]                                  # KeyError ao gerar esse cutter
        outcomes = []
        for workers in (1, 4):
            b = CaseBuilder(json.loads(json.dumps(d)), backend=_SleepyBackend(delay=0.0), workers=workers)
            b._build_handle(workers)
            outcomes.append((b.failed, [line for line in b.report if "ignorado" in line]))
        self.assertEqual(outcomes[0][0], 1)
        self.assertEqual(outcomes[0], outcomes[1])

    def test_threads_overlap_work_when_the_backend_releases_the_gil(self):
        import time
        d = load_sample()
        d["case_parameters"]["edge_segments"] = 4
        timings = {}
        for workers in (1, 4):
            b = CaseBuilder(json.loads(json.dumps(d)), backend=_SleepyBackend(delay=0.03), workers=workers)
            t0 = time.perf_counter()
            b._build_handle(workers)
            timings[workers] = time.perf_counter() - t0
        self.assertLess(timings[4], timings[1] * 0.8, timings)

    def test_batch_union_failure_falls_back_to_one_by_one_in_parallel(self):
        d = load_sample()
        d["case_parameters"]["edge_segments"] = 4
        b = CaseBuilder(d, backend=_SleepyBackend(delay=0.0, fail_union_in_threads=True), workers=4)
        handle = b._build_handle(4)
        self.assertFalse(handle.is_empty())
        self.assertTrue(any("refazendo um a um" in line for line in b.report), b.report)

    def test_build_retries_without_threads_when_the_parallel_run_crashes(self):
        calls = []

        class Flaky(CaseBuilder):
            def _build_handle(self, workers):
                calls.append(workers)
                if workers > 1:
                    self.log("lixo do modo paralelo")
                    raise RuntimeError("quebrou nas threads")
                return "SOLIDO"

        class FakeExport(_SleepyBackend):
            def export(self, handle):
                v, t = rounded_box(10, 10, 10, 0, 1)
                return v, t

        d = load_sample()
        b = Flaky(d, backend=FakeExport(), workers=4)
        result = b.build()
        self.assertEqual(calls[-1], 1)
        self.assertGreater(len(calls), 1)
        self.assertEqual(result.workers, 1)
        self.assertFalse(any("lixo" in line for line in result.report))
        self.assertTrue(any("sem paralelismo" in line for line in result.report))
        # com 1 thread, o erro NÃO é engolido
        class Broken(CaseBuilder):
            def _build_handle(self, workers):
                raise RuntimeError("erro de verdade")
        with self.assertRaises(RuntimeError):
            Broken(d, backend=FakeExport(), workers=1).build()


if __name__ == "__main__":
    unittest.main()


class PreviewJobTest(unittest.TestCase):
    def test_python_job_without_manifold_gives_actionable_error(self):
        import importlib.util
        if importlib.util.find_spec("manifold3d"):
            self.skipTest("manifold3d instalado")
        from geometry import background_export as bgx
        from geometry import preview_export as pe
        job = pe.PreviewJob("sig", load_sample())
        with self.assertRaises(bgx.ExportError) as ctx:
            pe.run_preview_job(job)
        self.assertIn("pip install manifold3d", str(ctx.exception))
