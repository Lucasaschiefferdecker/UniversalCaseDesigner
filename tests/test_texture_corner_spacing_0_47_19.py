"""0_47_19: sem coluna de vértices apertada a 45 graus das quinas (box_param.warp_proxy)."""
import numpy as np

from texture_engine import box_param as bp


def _dims():
    dims = bp.make_dims(80.2, 164.7, 11.1, 11.6, 3.0)
    dims["warp"] = True
    return dims


def test_espacamento_uniforme_no_arco_do_canto():
    dims = _dims()
    y = np.linspace(dims["b"] - dims["R"], dims["b"], 301)
    q = np.stack([np.full_like(y, dims["a"]), y, np.full_like(y, dims["T"] / 2)], axis=1)
    p, _n = bp.surface_point(q, dims)
    step = np.linalg.norm(np.diff(p, axis=0), axis=1)
    assert step.max() / step.min() < 1.01


def test_emenda_entre_faces_continua_em_45_graus():
    dims = _dims()
    q = np.array([[dims["a"], dims["b"], dims["T"] / 2]])
    p, n = bp.surface_point(q, dims)
    assert np.allclose(n[0], [np.sqrt(0.5), np.sqrt(0.5), 0.0])
