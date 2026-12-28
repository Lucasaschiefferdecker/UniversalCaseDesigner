"""0_47_27: opções globais entram na assinatura do STL; falha de cache aparece no log."""
import logging

from geometry import preview_export as pe
from texture_engine import engine_options, mesh_cache
from texture_engine.case_hook import TEXTURE_KEY


def test_global_texture_options_change_model_signature(monkeypatch):
    monkeypatch.delenv("UCD_TEX_OPTS", raising=False)
    monkeypatch.delenv("UCD_TEX_FIX_NORMALS", raising=False)
    data = {"a": 1, TEXTURE_KEY: {"enabled": True}}
    before = pe.data_key(data)
    engine_options.configure(surface_mapping=False)
    changed = pe.data_key(data)
    engine_options.configure(fix_normals_always=True)
    assert len({before, changed, pe.data_key(data)}) == 3
    assert data == {"a": 1, TEXTURE_KEY: {"enabled": True}}


def test_cache_failures_are_logged(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("UCD_MESH_CACHE", str(tmp_path))
    with caplog.at_level(logging.WARNING, logger="UniversalCaseDesigner"):
        assert mesh_cache.make_key(x=object) is None
        mesh_cache.save("k", {}, {"limit": __import__("numpy").zeros(3)})
    assert "chave não gerada" in caplog.text and "não gravada" in caplog.text
