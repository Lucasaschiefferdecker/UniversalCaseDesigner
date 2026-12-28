"""0_45_0: texturizar ANTES dos recortes (sem Qt, sem manifold3d: backend de mentira)."""

import numpy as np
import pytest

from engine.case_builder import CaseBuilder
from engine.primitives import rounded_box
from texture_engine.depth import sanitize_settings


class FakeSolid:
    def __init__(self, verts, tris):
        self.verts, self.tris = verts, tris

    def is_empty(self):
        return len(self.tris) == 0


class FakeBackend:
    fail_solid = False

    def export(self, handle):
        return handle.verts, handle.tris

    def solid(self, verts, tris, label="sólido"):
        if self.fail_solid:
            raise ValueError(f"{label}: malha inválida")
        return FakeSolid(np.asarray(verts), np.asarray(tris))

    def volume(self, handle):
        return 1.0


def _builder(enabled=True, error=None):
    b = object.__new__(CaseBuilder)
    b.data = {"texture": {"enabled": enabled, "settings": {}}}
    b.cp = {"include_cutters": True}
    b.be = FakeBackend()
    b.report = []
    b.progress = None
    b._texture_done = False
    calls = []

    def fake_direct(shell):
        calls.append(1)
        if error:
            raise error
        return FakeSolid(shell.verts + 0.1, shell.tris)

    b._texture_before_cuts_direct = fake_direct
    b._apply_texture = lambda v, t: (calls.append(1), (v + 0.1, t))[1]
    return b, calls


def _shell():
    v, t = rounded_box(20, 10, 5, 2, 4)
    from engine.mesh_utils import clean_mesh
    v, t = clean_mesh(v, t, tol=1e-6)
    return FakeSolid(v, t)


def test_setting_default_and_sanitize():
    assert sanitize_settings(None)["before_cuts"] is False
    assert sanitize_settings({"before_cuts": True})["before_cuts"] is True


def test_texture_enabled_uses_direct_engine():
    b, calls = _builder()
    shell = _shell()
    assert b._texture_before_cuts(shell) is not shell and calls == [1]


def test_texture_disabled_leaves_shell():
    b, calls = _builder(enabled=False)
    shell = _shell()
    assert b._texture_before_cuts(shell) is shell and calls == []


def test_direct_engine_error_is_not_swallowed():
    b, _ = _builder(error=ValueError("falha"))
    with pytest.raises(ValueError):
        b._texture_before_cuts(_shell())


def test_no_texture_block():
    b, calls = _builder()
    b.data = {}
    shell = _shell()
    assert b._texture_before_cuts(shell) is shell and calls == []


# ---- Correção antes/depois; reconstrução continua somente dentro da etapa pré-textura -----------------------------

def _count_corrections(builder):
    import engine.case_builder as cb
    calls = []
    original = cb.postprocess_mesh

    def spy(verts, tris, **kwargs):
        calls.append(kwargs)
        return original(verts, tris, **kwargs)

    cb.postprocess_mesh = spy
    return calls, lambda: setattr(cb, "postprocess_mesh", original)


def test_correction_runs_before_texture_and_post_cut_stage_is_available():
    b, calls = _builder()
    order = []
    inner = b._apply_texture
    b._apply_texture = lambda v, t: (order.append("textura"), inner(v, t))[1]
    spy_calls, restore = _count_corrections(b)
    try:
        shell = _shell()
        v, t = b.be.export(shell)
        v, t = b._correct_mesh_for_texture(v, t, stage="antes")
        order.append("correcao_antes")
        v, t = b._apply_texture(v, t)
        order.append("correcao_depois")
        b._correct_mesh_for_texture(v, t, stage="depois")
    finally:
        restore()
    assert len(spy_calls) == 2 and calls == [1]
    assert order.index("correcao_antes") < order.index("textura") < order.index("correcao_depois")
    assert any("antes da texturização" in line for line in b.report)
    assert any("depois da texturização" in line for line in b.report)


def test_no_texture_means_no_correction():
    b, calls = _builder()
    b.data = {}                                   # sem textura: nada de correção de malha
    spy_calls, restore = _count_corrections(b)
    try:
        v, t = _shell().verts, _shell().tris
        out = b._correct_mesh_for_texture(v, t)
    finally:
        restore()
    assert spy_calls == [] and out[0] is v and out[1] is t


def test_build_runs_post_texture_correction_but_does_not_reconstruct_again():
    import inspect
    import engine.case_builder as cb
    source = inspect.getsource(cb.CaseBuilder.build)
    assert 'stage="depois"' in source
    # A reconstrução regular/quad permanece dentro de apply_texture, não é repetida no pós-processamento.
    assert "regularize_region" not in source and "quadmesh" not in source
