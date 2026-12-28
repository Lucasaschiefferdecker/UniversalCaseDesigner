"""0_28_18: textura do sistema é salva só pelo id (sem a imagem); textura do usuário continua levando a imagem."""

import copy
import json

import pytest

from project.validation import validate_project_data
from texture_engine import TextureState, import_texture_bytes
from texture_engine import system_textures as systex
from texture_engine.model import SYSTEM_PREFIX
from test_texture_phase1 import encode, make_state, project_dict

KEY = "pontos"        # um dos rápidos de calcular


def system_state(**kw):
    return TextureState.from_import(systex.load_system_texture(KEY), SYSTEM_PREFIX + KEY, **kw)


def test_system_texture_is_saved_by_id_only_and_is_tiny():
    state = system_state()
    block = state.to_dict()
    assert "gray" not in block and "original" not in block
    assert block["system_texture"] == KEY and block["texture_id"] == SYSTEM_PREFIX + KEY
    assert len(json.dumps(block)) < 2000                       # antes: > 1 MB em Base64
    assert len(json.dumps(state.to_dict(compact=False))) > 100_000


def test_round_trip_restores_the_exact_same_texture_with_edits_and_settings():
    state = system_state()
    state.settings = dict(state.settings, depth_mm=0.45)
    state.edits = dict(state.edits, invert=True)
    back = TextureState.from_dict(json.loads(json.dumps(state.to_dict())))
    assert back is not None and back.same_as(state)
    assert back.system_key() == KEY and back.gray_bytes == systex.system_gray_png(KEY)


def test_user_and_file_textures_still_carry_their_image():
    for texture_id in ("file", "user:0123456789abcdef0123456789abcdef", ""):
        state = make_state()
        state.texture_id = texture_id
        block = state.to_dict()
        assert "gray" in block and "original" in block and "system_texture" not in block
        assert TextureState.from_dict(block).same_as(state)


def test_system_id_with_a_different_image_is_not_replaced_by_the_catalog():
    """Projeto de versão antiga (imagem do catálogo era outra) ou imagem trocada: grava a imagem, o resultado não muda."""
    state = make_state()
    state.texture_id = SYSTEM_PREFIX + KEY
    block = state.to_dict()
    assert "system_texture" not in block and "gray" in block
    assert TextureState.from_dict(block).gray_bytes == state.gray_bytes


def test_old_files_with_the_image_inside_still_open_unchanged():
    legacy = system_state().to_dict(compact=False)             # formato de antes (com a imagem)
    back = TextureState.from_dict(legacy)
    assert back.same_as(system_state())
    validate_project_data(project_dict(legacy))


def test_validation_accepts_the_compact_block_and_rejects_bad_ids():
    block = system_state().to_dict()
    validate_project_data(project_dict(block))
    for bad in ("../x", "", "a" * 80, 5):
        broken = copy.deepcopy(block)
        broken["system_texture"] = bad
        with pytest.raises(ValueError):
            validate_project_data(project_dict(broken))


def test_unknown_system_key_does_not_crash_opening():
    block = system_state().to_dict()
    block["system_texture"] = "textura_do_futuro"
    assert TextureState.from_dict(block) is None               # o projeto abre; só a textura é ignorada (com aviso no log)


def test_project_file_gets_much_smaller_and_round_trips():
    pytest.importorskip("PySide6")
    from project.project import Project

    project = Project()
    project.set_texture(system_state())
    data = project.to_dict()
    assert len(json.dumps(data)) < 60_000
    validate_project_data(copy.deepcopy(data))
    other = Project()
    other.load_from_dict(data)
    assert other.texture.same_as(project.texture)
