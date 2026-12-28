"""Ponto de retorno da malha antes da suavização (texture_engine/mesh_cache.py)."""

import numpy as np

from texture_engine import box_param as bp
from texture_engine import direct_engine

SETTINGS = {"tile_mm": 8.0, "quality": "limited", "detail_mm": 0.2}


def _render(level, depth):
    dims = bp.make_dims(36.0, 24.0, 5.0, 3.0, 1.0)
    return direct_engine.render_box(dims, depth, dict(SETTINGS, smoothing=level), workers=1)


def _depth():
    x = np.linspace(0.0, 2.0 * np.pi, 64, endpoint=False)
    return -0.2 * (1.0 + np.outer(np.sin(x), np.sin(x)))


def test_trocar_suavizacao_reaproveita_e_da_o_mesmo_resultado(tmp_path, monkeypatch):
    depth = _depth()
    monkeypatch.setenv("UCD_MESH_CACHE", "0")
    reference = _render("high", depth)
    monkeypatch.setenv("UCD_MESH_CACHE", str(tmp_path))
    assert not _render("low", depth)["info"]["cache_malha"]
    reused = _render("high", depth)
    assert reused["info"]["cache_malha"]
    assert np.array_equal(reused["verts"], reference["verts"])
    assert np.array_equal(reused["tris"], reference["tris"])


def test_mudar_o_relevo_recalcula(tmp_path, monkeypatch):
    monkeypatch.setenv("UCD_MESH_CACHE", str(tmp_path))
    _render("low", _depth())
    assert not _render("low", _depth() * 0.5)["info"]["cache_malha"]


def test_malha_ja_suavizada_e_reaproveitada(tmp_path, monkeypatch):
    monkeypatch.setenv("UCD_MESH_CACHE", str(tmp_path))
    first = _render("high", _depth())
    again = _render("high", _depth())
    assert again["info"]["suavizacao_malha"] == first["info"]["suavizacao_malha"]
    assert np.array_equal(again["verts"], first["verts"])
    assert np.array_equal(again["tris"], first["tris"])


def _factory(floor):
    def build(_map, _tile, _step):
        def height(points, normals):
            h = np.full(len(points), -0.1)
            height.limit["reach"] = 0.1
            return np.maximum(h, -floor)
        height.limit = build.limit
        return height
    build.cache_data = {"teste": 1}
    build.limit = {"floor": floor, "reach": 0.0}
    return build


def test_limite_que_nao_corta_nao_invalida(tmp_path, monkeypatch):
    monkeypatch.setenv("UCD_MESH_CACHE", str(tmp_path))
    dims = bp.make_dims(36.0, 24.0, 5.0, 3.0, 1.0)

    def run(floor):
        return direct_engine.render_box(dims, _depth(), dict(SETTINGS, smoothing="off"), workers=1,
                                        height_factory=_factory(floor))["info"]["cache_malha"]

    assert not run(0.5)
    assert run(0.3)          # nenhum dos dois limites corta 0,1 mm
    assert not run(0.05)     # este cortaria: recalcula
