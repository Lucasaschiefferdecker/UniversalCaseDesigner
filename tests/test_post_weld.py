"""Item 3 (união de vértices a menos de 0,01 mm) e item 4 (remoção da opção de debug)."""

import numpy as np

from engine import postprocess as pp
from engine.mesh_utils import edge_report
from geometry.case_parameters import CaseParameters


def _cube(size=10.0):
    v = np.array([[x, y, z] for x in (0.0, size) for y in (0.0, size) for z in (0.0, size)])
    # 12 triângulos, orientação não importa para estes testes
    t = np.array([
        [0, 1, 3], [0, 3, 2], [4, 6, 7], [4, 7, 5],
        [0, 4, 5], [0, 5, 1], [2, 3, 7], [2, 7, 6],
        [0, 2, 6], [0, 6, 4], [1, 5, 7], [1, 7, 3],
    ])
    return v, t


def _split_cube(offset):
    """Cubo em que um vértice foi duplicado e deslocado `offset` mm (costura aberta)."""
    v, t = _cube()
    v = np.vstack([v, v[7] + np.array([offset, 0.0, 0.0])])
    t = t.copy()
    t[[2, 6, 10]] = t[[2, 6, 10]]            # (apenas documenta que mexemos em faces vizinhas)
    # metade das faces que usam o vértice 7 passa a usar a cópia (índice 8)
    for i in (3, 7):
        t[i][t[i] == 7] = 8
    return v, t


def test_weld_merges_vertices_closer_than_tolerance():
    v, t = _split_cube(0.004)
    assert edge_report(t)[0] > 0                          # costura aberta antes
    v2, t2, merged, _removed = pp.weld_close_vertices(v, t)
    assert merged == 1 and len(v2) == 8
    assert edge_report(t2) == (0, 0)                      # fechada e manifold depois


def test_weld_keeps_vertices_farther_than_tolerance():
    v, t = _split_cube(0.05)
    v2, t2, merged, removed = pp.weld_close_vertices(v, t)
    assert merged == 0 and removed == 0 and len(v2) == 9


def test_weld_removes_collapsed_faces_and_duplicates():
    v = np.array([[0, 0, 0], [0.003, 0, 0], [0, 5, 0], [5, 0, 0]], dtype=float)
    t = np.array([[0, 1, 2], [0, 2, 3]])                  # 1º triângulo colapsa (0 e 1 se fundem)
    v2, t2, merged, removed = pp.weld_close_vertices(v, t)
    assert merged == 1 and removed == 1 and len(t2) == 1


def test_weld_handles_empty_and_zero_tolerance():
    v, t = _cube()
    assert pp.weld_close_vertices(v, t, tol=0.0)[2] == 0
    v2, t2, merged, removed = pp.weld_close_vertices(np.zeros((0, 3)), np.zeros((0, 3), dtype=int))
    assert merged == 0 and removed == 0


def test_postprocess_runs_weld_only_when_enabled():
    v, t = _split_cube(0.004)
    off = pp.postprocess_mesh(v, t, repair=False, remove_bad=False, recalc_normals=False, weld_close=False)
    assert len(off[0]) == 9
    on = pp.postprocess_mesh(v, t, repair=False, remove_bad=False, recalc_normals=False, weld_close=True)
    assert len(on[0]) == 8 and any("unidos" in line for line in on[2])


def test_param_defaults_roundtrip_and_old_projects():
    p = CaseParameters()
    assert p.post_weld_close_vertices is True
    assert not hasattr(p, "include_debug_objects")
    assert "include_debug_objects" not in p.to_dict()
    again = CaseParameters.from_dict(p.to_dict())
    assert again.post_weld_close_vertices is True
    off = CaseParameters.from_dict({**p.to_dict(), "post_weld_close_vertices": False})
    assert off.post_weld_close_vertices is False
    # projeto antigo: sem a chave nova e com a chave removida
    old = p.to_dict()
    old.pop("post_weld_close_vertices")
    old["include_debug_objects"] = True
    loaded = CaseParameters.from_dict(old)
    assert loaded.post_weld_close_vertices is True


def test_weld_tolerance_is_editable_and_default_is_above_old_value():
    """0_45_0: a tolerância da união de vértices é um parâmetro (padrão 0,03 mm, faixa 0,001 a 0,5 mm)."""
    from geometry.case_parameters import CaseParameters
    p = CaseParameters()
    assert p.post_weld_tolerance_mm == 0.03 and p.post_weld_tolerance_mm > 0.01
    assert p.post_weld_tolerance_mm < 0.08                      # abaixo do menor detalhe imprimível
    again = CaseParameters.from_dict(CaseParameters(post_weld_tolerance_mm=0.05).to_dict())
    assert again.post_weld_tolerance_mm == 0.05
    assert CaseParameters(post_weld_tolerance_mm=99).post_weld_tolerance_mm == 0.5     # limitado
    assert CaseParameters(post_weld_tolerance_mm="x").post_weld_tolerance_mm == 0.03   # inválido -> padrão
    old = p.to_dict()
    old.pop("post_weld_tolerance_mm")
    assert CaseParameters.from_dict(old).post_weld_tolerance_mm == 0.03                # projeto antigo


def test_postprocess_uses_given_tolerance():
    v, t = _split_cube(0.04)           # costura de 0,04 mm
    _v1, _t1, log_small = pp.postprocess_mesh(v, t, repair=False, remove_bad=False, recalc_normals=False,
                                              weld_close=True, weld_tol=0.01)
    _v2, _t2, log_big = pp.postprocess_mesh(v, t, repair=False, remove_bad=False, recalc_normals=False,
                                            weld_close=True, weld_tol=0.05)
    assert not any("unidos" in line for line in log_small)       # 0,04 > 0,01: nada é unido
    assert any("unidos" in line for line in log_big)             # 0,04 < 0,05: unido
