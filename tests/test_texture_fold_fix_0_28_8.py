"""0_28_8: a remalhagem nao pode dobrar triangulos; malhas genericas nao podem ter zipper/quinas dobradas."""
import numpy as np

from engine.mesh_utils import clean_mesh

from test_texture_phase5 import OUTER, shell
from texture_engine import apply as ap
from texture_engine import test_model as tm


def _specs():
    return ap._region_specs(OUTER, None, {"back_outer", "walls_outer", "lip_outer"}, 0.8)


def test_triplanar_is_continuous_across_axis_switch():
    depth = np.add.outer(np.sin(np.arange(64) / 5.0), np.cos(np.arange(64) / 7.0)) * 0.1
    # dois pontos quase iguais com normais de cada lado da troca de eixo (45 graus)
    p = np.array([[3.0, 4.0, 5.0], [3.0, 4.0, 5.0]])
    n1 = np.array([0.7071, 0.0, 0.7072]); n2 = np.array([0.7072, 0.0, 0.7071])
    n = np.stack([n1 / np.linalg.norm(n1), n2 / np.linalg.norm(n2)])
    d = ap.displacement_triplanar(p, n, depth, 10.0)
    assert abs(d[0] - d[1]) < 1e-3


def _cube(n=12):
    """Cubo de quinas vivas com as faces subdivididas (a placa de teste de hoje só tem bordas arredondadas)."""
    u = np.linspace(-1.0, 1.0, n + 1)
    i = np.arange((n + 1) ** 2).reshape(n + 1, n + 1)
    a, b, c, d = i[:-1, :-1].ravel(), i[:-1, 1:].ravel(), i[1:, 1:].ravel(), i[1:, :-1].ravel()
    face = np.concatenate([np.stack([a, b, c], 1), np.stack([a, c, d], 1)])
    x, y = (g.ravel() for g in np.meshgrid(u, u))
    verts, tris = [], []
    for axis in range(3):
        for side in (-1.0, 1.0):
            p = np.empty((len(x), 3))
            p[:, axis], p[:, (axis + 1) % 3], p[:, (axis + 2) % 3] = side, x, y
            tris.append((face if side > 0 else face[:, ::-1]) + len(verts) * len(x))
            verts.append(p)
    return clean_mesh(np.concatenate(verts), np.concatenate(tris), tol=1e-6)


def test_crease_fade_zero_on_cube_edges_and_one_on_flat():
    v, t = _cube()
    n = tm.MeshEnvelope(v, t).normals(v)
    fade = tm.crease_fade(v, t, n)
    assert fade.min() < 0.2 and fade.max() > 0.99
