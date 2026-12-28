"""0_28_17: correção de normais opcional (padrão desligada) e verificação por ordenação (sem np.unique de hash)."""

import numpy as np
import pytest

from engine import par_mesh
from engine.mesh_utils import has_duplicates, sorted_unique
from engine.postprocess import make_consistent, orientation_conflicts, postprocess_mesh, postprocess_mesh_region
from settings_manager import AppSettings
from texture_engine import engine_options as eo


def _cube():
    v = np.array([[x, y, z] for z in (0, 1) for y in (0, 1) for x in (0, 1)], dtype=np.float64)
    t = np.array([[0, 2, 1], [1, 2, 3], [4, 5, 6], [5, 7, 6], [0, 1, 4], [1, 5, 4],
                  [2, 6, 3], [3, 6, 7], [0, 4, 2], [2, 4, 6], [1, 3, 5], [3, 7, 5]], dtype=np.int64)
    return v, t


@pytest.fixture(autouse=True)
def _clean():
    eo.configure()
    yield
    eo.configure()


def test_sorted_unique_matches_numpy():
    rng = np.random.default_rng(1)
    for n in (0, 1, 2, 50, 100_000):
        a = rng.integers(0, 1 << 40, n)
        assert np.array_equal(sorted_unique(a), np.unique(a))
    m = rng.integers(0, 30, (40, 3))
    assert np.array_equal(sorted_unique(m), np.unique(m))
    assert has_duplicates(np.array([3, 1, 3])) and not has_duplicates(np.array([3, 1, 2])) and not has_duplicates([])


def test_has_repeated_same_answer():
    rng = np.random.default_rng(2)
    a = rng.permutation(1_000_000).astype(np.int64)
    assert par_mesh.has_repeated(a) is False
    a[5] = a[900_000]
    assert par_mesh.has_repeated(a) is True


def test_conflict_detection_and_early_exit():
    v, t = _cube()
    # a orientação do cubo de teste pode estar de qualquer lado; o que importa é a coerência
    fixed, _ = make_consistent(t)
    assert not orientation_conflicts(fixed)
    again, flipped = make_consistent(fixed)
    assert flipped == 0 and np.array_equal(again, fixed)
    broken = fixed.copy()
    broken[3] = broken[3][::-1]
    assert orientation_conflicts(broken)
    healed, flipped = make_consistent(broken)
    assert flipped >= 1 and not orientation_conflicts(healed)


def test_full_mesh_path_skips_when_coherent_and_fixes_when_not():
    v, t = _cube()
    t, _ = make_consistent(t)
    _v, t_ok, log = postprocess_mesh(v, t, recalc_normals=True)
    assert not any("invertida" in line for line in log)
    bad = t.copy()
    bad[2] = bad[2][::-1]
    _v, t_fix, log = postprocess_mesh(v, bad, recalc_normals=True)
    assert any("invertida" in line for line in log) and not orientation_conflicts(t_fix)
    _v, t_off, log = postprocess_mesh(v, bad, recalc_normals=False, repair=False, remove_bad=False)
    assert orientation_conflicts(t_off)                      # desligado = não mexe


def test_region_path_respects_flag():
    v, t = _cube()
    t, _ = make_consistent(t)
    bad = t.copy()
    bad[0] = bad[0][::-1]
    work = np.ones(len(bad), dtype=bool)
    _v, off, _ = postprocess_mesh_region(v, bad, work, repair=False, remove_bad=False, recalc_normals=False)
    assert orientation_conflicts(off)
    _v, on, _ = postprocess_mesh_region(v, bad, work, repair=False, remove_bad=False, recalc_normals=True)
    assert not orientation_conflicts(on)


def test_global_option_default_off_and_environment():
    assert AppSettings().texture_fix_normals_always is False
    assert eo.fix_normals_always() is False                  # sem configure: desligado
    app = AppSettings()
    eo.configure(app)
    assert eo.fix_normals_always() is False
    app.texture_fix_normals_always = True
    eo.configure(app)
    assert eo.fix_normals_always() is True                   # o subprocesso herda pelo ambiente
    eo.configure()
    assert eo.fix_normals_always() is False
    assert "fix_normals" not in " ".join(eo.KEYS)            # não entra nas opções "todas ligadas" da malha


def test_settings_roundtrip(tmp_path):
    from settings_manager import load_app_settings
    app = AppSettings()
    app.texture_fix_normals_always = True
    path = str(tmp_path / "s.json")
    app.save(path)
    assert load_app_settings(path).texture_fix_normals_always is True


def test_builder_follows_the_global_option():      # o teste (motor direto) não corrige malha: ela já nasce soldada
    from engine.case_builder import CaseBuilder
    v, t = _cube()
    t, _ = make_consistent(t)
    bad = t.copy()
    bad[1] = bad[1][::-1]
    b = object.__new__(CaseBuilder)
    b.data = {"texture": {"enabled": True, "settings": {"isolate_areas": False}}}
    b.cp = {"post_repair_mesh": False, "post_remove_bad_vertices": False, "post_recalc_normals": True,
            "post_weld_close_vertices": False, "post_weld_tolerance_mm": 0.03}
    b.report = []
    b.progress = None
    b.log = b.report.append
    _v, out = b._correct_mesh_for_texture(v, bad)
    assert orientation_conflicts(out)                        # global desligado vence a caixa antiga do projeto
    eo.configure(fix_normals_always=True)
    _v, out = b._correct_mesh_for_texture(v, bad)
    assert not orientation_conflicts(out)
