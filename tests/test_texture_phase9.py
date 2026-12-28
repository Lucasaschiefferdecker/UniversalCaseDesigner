"""Texturização, Etapa 9: biblioteca de texturas do sistema (sem Qt)."""

import io
import os

import numpy as np
import pytest
from PIL import Image

from texture_engine import TextureState
from texture_engine.image_io import gray_image_from_png
from texture_engine.model import SYSTEM_PREFIX
from texture_engine.system_textures import (
    key_from_id, list_system_textures, load_system_texture, system_gray_png, system_keys,
)


def arr(key):
    return np.asarray(gray_image_from_png(system_gray_png(key)), dtype=np.float64)


def test_ten_textures_with_ids_and_names():
    items = list_system_textures()
    assert len(items) == len(system_keys()) == 40 and len({i["id"] for i in items}) == 40 and len({i["name"] for i in items}) == 40
    assert all(i["id"].startswith(SYSTEM_PREFIX) and i["width"] >= 1024 and i["height"] >= 887 for i in items)
    assert [i["key"] for i in items] == system_keys()


@pytest.mark.parametrize("key", system_keys())
def test_texture_is_centered_and_has_relief(key):
    a = arr(key)
    assert a.shape == (gray_image_from_png(system_gray_png(key)).height, gray_image_from_png(system_gray_png(key)).width)
    assert abs(a.mean() - 128) < 6                 # neutro no meio
    assert a.max() - a.min() > 120                 # tem relevo de verdade
    assert (a != 128).mean() > 0.5                 # não é quase tudo neutro


@pytest.mark.parametrize("key", system_keys())
def test_texture_tiles_seamlessly(key):
    """A emenda (última coluna/linha ao lado da primeira) não pode ser pior que o pior par vizinho interno."""
    a = arr(key)
    cols = np.abs(np.diff(a, axis=1)).mean(axis=0)       # diferença média de cada par de colunas vizinhas
    rows = np.abs(np.diff(a, axis=0)).mean(axis=1)
    wrap_x = np.abs(a[:, 0] - a[:, -1]).mean()
    wrap_y = np.abs(a[0, :] - a[-1, :]).mean()
    assert wrap_x <= cols.max() * 1.15 + 2
    assert wrap_y <= rows.max() * 1.15 + 2


def test_deterministic_and_distinct():
    first = {k: system_gray_png(k) for k in system_keys()}
    from texture_engine import system_textures as st
    st._png.cache_clear()
    assert {k: system_gray_png(k) for k in system_keys()} == first
    assert len(set(first.values())) == len(system_keys())


def test_load_into_state_and_keys():
    image = load_system_texture("couro")
    state = TextureState.from_import(image, SYSTEM_PREFIX + "couro")
    assert state.texture_id == "system:couro" and state.source_name == "Couro"
    assert key_from_id("system:madeira") == "madeira"
    assert key_from_id("system:nao_existe") is None and key_from_id("user:x") is None and key_from_id(None) is None
    with pytest.raises(KeyError):
        load_system_texture("x")


def test_system_texture_makes_a_valid_relief():
    from engine.mesh_utils import edge_report
    from texture_engine.depth import depth_map
    from texture_engine.relief import build_test_surface, is_closed_manifold
    gray = gray_image_from_png(system_gray_png("fibra_carbono")).resize((64, 64))
    r = build_test_surface(gray, 0.3, 20, 1.5)
    assert is_closed_manifold(r["tris"])
    assert r["relief_max_mm"] > 0.1 and r["relief_min_mm"] < -0.1


# ---------------------------------------------------------------------------
# 0_28_6: alta resolução (1024 px) + biblioteca do usuário substituída
# ---------------------------------------------------------------------------

def test_high_resolution_sizes():
    from texture_engine.system_textures import SIZE
    assert SIZE >= 1024
    for item in list_system_textures():
        gray = gray_image_from_png(system_gray_png(item["key"]))
        assert (gray.width, gray.height) == (item["width"], item["height"])
        assert gray.width >= 1024 and gray.height >= 887 and gray.mode == "L"


def test_shipped_assets_exist_and_match_code():
    """Os PNG prontos em assets/system existem, têm o tamanho certo e são idênticos ao que o código gera."""
    import os
    from texture_engine import system_textures as st
    for key in st.system_keys():
        assert os.path.isfile(st.asset_path(key)), key
        assert st._read_asset(key) is not None, key
    for key in ("estrias", "grade", "losangos", "pontos", "colmeia", "ondas"):     # os rápidos de calcular
        assert st._read_asset(key) == st.render_png(key), key


def test_fallback_renders_when_asset_missing():
    from texture_engine import system_textures as st
    original = st.ASSET_DIR
    try:
        st.ASSET_DIR = os.path.join(original, "nao_existe")
        st._png.cache_clear()
        data = st.system_gray_png("estrias")
        assert gray_image_from_png(data).size == (st.SIZE, st.SIZE)
    finally:
        st.ASSET_DIR = original
        st._png.cache_clear()


def test_replace_user_library(tmp_path):
    import os, sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from tools.generate_system_textures import replace_user_library
    from texture_engine import library as lib
    old = lib.save_user_texture("Antiga", system_gray_png("estrias"), base_dir=str(tmp_path))
    removed, written = replace_user_library(str(tmp_path))
    assert removed == 2 and written == len(system_keys())
    items = lib.list_user_textures(str(tmp_path))
    assert len(items) == len(system_keys()) and all(i["id"] != old for i in items)
    assert all(i["width"] >= 1024 and i["height"] >= 887 for i in items)
    assert [i["name"] for i in items] == [i["name"] for i in list_system_textures()]   # mesma ordem do catálogo
    for item in items:
        assert lib.load_user_texture(item["id"], str(tmp_path)).width >= 1024
    replace_user_library(str(tmp_path))                                              # idempotente (ids fixos)
    assert {i["id"] for i in lib.list_user_textures(str(tmp_path))} == {i["id"] for i in items}
