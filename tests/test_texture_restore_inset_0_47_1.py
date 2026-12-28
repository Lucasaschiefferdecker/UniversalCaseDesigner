"""0_47_1: com relevo aplicado ANTES dos furos, as recomposições (lábio/fundo) não podem preencher os vales da textura.

Sintoma: faixa "plana" (topo dos relevos cortado, só os vales... ) ao longo da borda do lábio. Causa: restore_lip/restore_floor
fazem UNION com uma peça recortada pelo envelope LISO; o envelope liso está no nível 0 do relevo, então a peça enche
todo vale (relevo negativo) que ela alcança. Correção: a peça é recortada por um envelope recuado pela profundidade do relevo.
"""

import json
import os

import numpy as np

from engine.case_builder import CaseBuilder

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "sample_cad.json")


class _H:
    def __init__(self, verts, label, clipped_by=None):
        self.verts, self.label, self.clipped_by = np.asarray(verts), label, clipped_by

    def is_empty(self):
        return False


class _Be:
    def solid(self, verts, tris, label="sólido"):
        return _H(verts, label)

    def intersect(self, a, b):
        return _H(a.verts, a.label, clipped_by=b)

    def volume(self, h):
        return 1.0


def _builder(relief=None):
    with open(FIXTURE, encoding="utf-8") as f:
        data = json.load(f)
    b = CaseBuilder(data, backend=_Be(), workers=1)
    b._texture_done = relief is not None
    b._texture_relief_mm = 0.0 if relief is None else relief
    return b


def _env_extent(h):
    v = h.clipped_by.verts
    return np.ptp(v[:, 0]), np.ptp(v[:, 1]), np.ptp(v[:, 2])


def test_without_relief_the_clip_is_the_smooth_envelope():
    b = _builder(None)
    out = b._clip_to_envelope(_H([[0, 0, 0]], "peça"), "lábio")
    w, h, z = _env_extent(out)
    from engine.case_builder import _outer_dims
    ow, oh, z_min, z_max = _outer_dims(b.cp, b.device)
    assert abs(w - ow) < 0.01 and abs(h - oh) < 0.01 and abs(z - (z_max - z_min)) < 0.01


def test_with_relief_the_clip_is_inset_by_the_relief_depth():
    b0, b1 = _builder(None), _builder(0.3)
    e0 = _env_extent(b0._clip_to_envelope(_H([[0, 0, 0]], "peça"), "lábio"))
    e1 = _env_extent(b1._clip_to_envelope(_H([[0, 0, 0]], "peça"), "lábio"))
    for a, c in zip(e0, e1):
        assert abs((a - c) - 0.6) < 0.01                    # recuo de 0,3 mm de cada lado
    assert any("recuada" in m for m in b1.report)


def test_inset_larger_than_the_edge_radius_still_builds_a_valid_envelope():
    b = _builder(2.5)                                       # maior que a margem: raio e cantos limitados a >= 0
    out = b._clip_to_envelope(_H([[0, 0, 0]], "peça"), "fundo")
    assert out.clipped_by is not None and np.isfinite(out.clipped_by.verts).all()


def test_relief_depth_is_reported_to_the_restores():
    b = object.__new__(CaseBuilder)
    assert b._texture_inset() == 0.0                    # nada aplicado: nada a proteger
    b._texture_relief_mm = 0.5
    assert b._texture_inset() == 0.5
