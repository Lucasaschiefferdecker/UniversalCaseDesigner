"""Item 7 (0_43_0): suportes exportados já posicionados para imprimir (sem Qt, só numpy)."""

import numpy as np

from engine.cutters import orient_for_print
from engine.mesh_utils import signed_volume


def _box(center, size):
    c, s = np.asarray(center, float), np.asarray(size, float) / 2
    verts = np.array([[c[0] + sx * s[0], c[1] + sy * s[1], c[2] + sz * s[2]]
                      for sx in (-1, 1) for sy in (-1, 1) for sz in (-1, 1)])
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    tris = []
    for a, b, c_, d in quads:
        tris += [(a, b, c_), (a, c_, d)]
    return verts, np.array(tris)


def _wedge(axis_index, sign):
    """Cunha: estreita no lado de dentro (0) e larga na boca (a +sign no eixo), fora do centro."""
    base = np.array([[x, y, z] for x in (-1, 1) for y in (-1, 1) for z in (0, 1)], float)
    # z local = comprimento; boca larga em z=1
    base[base[:, 2] == 0, :2] *= 0.5
    out = np.zeros_like(base)
    others = [i for i in range(3) if i != axis_index]
    out[:, others[0]] = base[:, 0]
    out[:, others[1]] = base[:, 1]
    out[:, axis_index] = sign * base[:, 2]
    return out + np.array([30.0, -12.0, 7.0])


def test_all_six_orientations_put_mouth_up_and_base_on_bed():
    for axis, name in enumerate("XYZ"):
        for sign in (1.0, -1.0):
            v = _wedge(axis, sign)
            o = orient_for_print(v, name, sign)
            assert abs(o[:, 2].min()) < 1e-9
            assert abs(0.5 * (o[:, 0].min() + o[:, 0].max())) < 1e-9
            assert abs(0.5 * (o[:, 1].min() + o[:, 1].max())) < 1e-9
            top = o[o[:, 2] > o[:, 2].max() - 1e-9]
            bottom = o[o[:, 2] < 1e-9]
            span = lambda p: (p[:, 0].max() - p[:, 0].min())
            assert span(top) > span(bottom) * 1.5, (name, sign)     # boca larga para cima


def test_rotation_is_proper_and_keeps_volume_sign():
    verts, tris = _box((10, 20, 30), (4, 6, 8))
    ref = signed_volume(verts, tris)
    for name in "XYZ":
        for sign in (1.0, -1.0):
            o = orient_for_print(verts, name, sign)
            assert abs(signed_volume(o, tris) - ref) < 1e-6


def test_empty_mesh_is_returned():
    assert len(orient_for_print(np.zeros((0, 3)), "X", 1.0)) == 0


def test_lip_profile_issue_detects_bad_profiles():
    from engine.primitives import build_lip_profile, profile_issue
    assert profile_issue(build_lip_profile(1.0, 0.0, 1.5, 0.3, 0.2, 0.5, 6)) is None
    assert profile_issue([(0, 0), (1, 1), (1, 0), (0, 1)])            # gravata: se cruza
    assert profile_issue([(0, 0), (1, 0)])                            # poucos pontos
