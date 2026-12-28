"""0_46_0: corrigir saliências (azuis), modelo de teste 3D da texturização, paralelismo do relevo. Sem Qt."""

import numpy as np
from PIL import Image

from engine.salience_analysis import SalienceConfig, analyze_salience
from geometry.salience_fix import fix_salience
from texture_engine import apply as ap
from texture_engine import test_model as tm
from texture_engine.case_hook import TEST_ONLY_KEYS, attach_texture
from texture_engine.depth import sanitize_settings


def _box(w, h, d, n=12):
    tris = []

    def quad(p0, u, v):
        for i in range(n):
            for j in range(n):
                a = p0 + u * i / n + v * j / n
                b = p0 + u * (i + 1) / n + v * j / n
                c = p0 + u * (i + 1) / n + v * (j + 1) / n
                e = p0 + u * i / n + v * (j + 1) / n
                tris.append([a, b, c])
                tris.append([a, c, e])
    X, Y, Z = np.array([w, 0, 0.]), np.array([0, h, 0.]), np.array([0, 0, d])
    o = -np.array([w, h, d]) / 2
    quad(o, Y, X); quad(o + Z, X, Y); quad(o, X, Z); quad(o + Y, Z, X); quad(o, Z, Y); quad(o + X, Y, Z)
    return np.array(tris)


def _volume(t):
    return abs(np.einsum("ij,ij->i", t[:, 0], np.cross(t[:, 1], t[:, 2])).sum() / 6.0)


# ---- item 3: corrigir pontos azuis -------------------------------------------------------------

def test_salience_fix_rounds_sharp_edges_without_adding_material():
    tris = _box(20, 20, 3)
    cfg = SalienceConfig(ignore_holes=False)
    report = analyze_salience(tris, cfg)
    assert len(report.regions) > 0
    result = fix_salience(tris, report, cfg)
    assert result.changed and result.passes >= 1
    assert result.remaining < result.initial                         # o azul diminuiu
    assert _volume(result.triangles) < _volume(tris)                 # só tira material
    assert _volume(result.triangles) > 0.97 * _volume(tris)          # e pouco
    assert result.max_move_mm <= 0.8 + 1e-6
    assert result.summary()


def test_salience_fix_does_nothing_without_blue_points():
    tris = _box(20, 20, 3)
    cfg = SalienceConfig(ignore_holes=False)
    report = analyze_salience(tris, cfg)
    report.regions, report.points = [], np.empty((0, 3))
    result = fix_salience(tris, report, cfg)
    assert not result.changed


def test_salience_fix_respects_protected_wall():
    tris = _box(20, 20, 3)
    cfg = SalienceConfig(ignore_holes=False)
    report = analyze_salience(tris, cfg)
    result = fix_salience(tris, report, cfg, protect=lambda points, normals: np.ones(len(points), dtype=bool))
    assert not result.changed                                         # tudo protegido: nada anda


# ---- item 9: modelo de teste 3D ---------------------------------------------------------------

def _gray(seed=1, size=48):
    return Image.fromarray((np.random.RandomState(seed).rand(size, size) * 255).astype("uint8"), "L")


def test_slab_is_a_closed_outward_solid():
    from engine.mesh_utils import edge_report, signed_volume
    verts, tris, _note = tm.build_slab()
    assert signed_volume(verts, tris) > 1000.0
    assert abs(float(verts[:, 2].min())) < 1e-6                       # base em z = 0
    open_edges, bad = edge_report(tris)
    assert bad == 0


def test_render_slab_applies_relief_and_reports_progress():
    st = sanitize_settings({"quality": "low", "tile_mm": 20, "depth_mm": 0.4})
    steps = []
    plain_v, plain_t, _ = tm.build_slab()
    result = tm.render_test_model("slab", _gray(), st, progress=lambda p, t: steps.append((p, t)))
    assert result["kind"] == "slab" and len(result["tris"]) > len(plain_t)
    assert 0.0 < result["info"]["max_displacement_mm"] <= 0.4 + 1e-6
    assert [p for p, _ in steps] == sorted(p for p, _ in steps) and steps[-1][0] >= 90
    assert np.isfinite(result["verts"]).all()


def test_render_plate_and_neutral_image():
    st = sanitize_settings({"quality": "low"})
    assert tm.render_test_model("plate", _gray(), st)["kind"] == "plate"
    flat = Image.new("L", (32, 32), 128)                              # cinza neutro: nada é deslocado
    r = tm.render_test_model("slab", flat, st)
    assert r["info"]["max_displacement_mm"] == 0.0


def test_render_can_be_cancelled():
    st = sanitize_settings({"quality": "low"})
    try:
        tm.render_test_model("slab", _gray(), st, cancel_check=lambda: True)
    except tm.Cancelled:
        return
    raise AssertionError("deveria ter cancelado")


def test_custom_stl_was_removed_from_the_test():
    st = sanitize_settings({"quality": "low", "test_model": "custom", "test_model_path": "x.stl"})
    assert st["test_model"] == "plate"                    # projeto salvo com "custom" abre como a placa plana
    try:
        tm.render_test_model("custom", _gray(), st, path="x.stl")
    except tm.TestModelError:
        pass
    else:
        raise AssertionError("o modelo personalizado foi removido do teste")
    assert "custom" not in tm.MODEL_LABELS and not hasattr(tm, "load_stl_model")


def test_test_model_settings_are_saved_but_do_not_change_the_case_model():
    st = sanitize_settings({"test_model": "mini", "test_model_path": "C:/x.stl"})
    assert st["test_model"] == "mini" and st["test_model_path"] == "C:/x.stl"      # a chave antiga é guardada e ignorada
    assert sanitize_settings({"test_model": "xyz"})["test_model"] == "plate"      # inválido -> padrão
    assert sanitize_settings(None)["test_model_path"] == ""

    class Tex:
        enabled = True

        def __init__(self, settings):
            self.settings = settings

        def to_dict(self):
            return {"enabled": True, "settings": dict(self.settings)}

    a = attach_texture({}, Tex(sanitize_settings({"test_model": "slab"})))
    b = attach_texture({}, Tex(sanitize_settings({"test_model": "mini", "test_model_path": "y", "test_width_mm": 50})))
    assert a == b                                                     # mudar só o teste não muda os dados do motor
    assert not set(TEST_ONLY_KEYS) & set(a["texture"]["settings"])


# ---- item 17: paralelismo ---------------------------------------------------------------------


def test_relief_is_identical_with_and_without_threads():
    from texture_engine import box_param, direct_engine
    dims = box_param.make_dims(36.0, 24.0, 5.0, 5.0, 1.0)
    depth = (np.asarray(_gray(3, 64), dtype=np.float32) / 255.0 - 0.5) * 0.6
    st = {"tile_mm": 20.0, "quality": "dens_1", "smoothing": "off"}
    a = direct_engine.render_box(dims, depth, st, workers=1)
    b = direct_engine.render_box(dims, depth, st, workers=4)
    assert np.array_equal(a["verts"], b["verts"]) and np.array_equal(a["tris"], b["tris"])
