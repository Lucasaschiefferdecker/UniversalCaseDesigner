"""1.2.0: conjuntos e formas padrão somados à biblioteca do usuário (default_library.py)."""
import json
import os
import shutil
import subprocess
import sys

import pytest

import default_library as dl

SETS = {"3 Cameras.json", "Volume + Power.json"}
SHAPES = {"Câmera.json", "Flash.json", "Microfone.json", "Conector P2.json", "Botão de power.json",
          "Botão de volume.json"}


@pytest.fixture
def bundled(tmp_path, monkeypatch):
    """Cópia dos padrões que o teste pode alterar para imitar uma versão nova do programa."""
    folder = tmp_path / "defaults"
    shutil.copytree(dl.DEFAULTS_DIR, folder)
    monkeypatch.setattr(dl, "DEFAULTS_DIR", str(folder))
    dl._synced.clear()
    return folder


@pytest.fixture
def sets(tmp_path, bundled):
    folder = tmp_path / "data" / "library" / "sets"
    folder.mkdir(parents=True)
    return folder


def files(folder):
    return {n for n in os.listdir(folder) if n.endswith(".json")}


def read(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


def new_version(sets):
    dl._synced.clear()
    dl.ensure_defaults("sets", str(sets))


def test_primeira_abertura_entrega_todos(tmp_path, sets):
    shapes = tmp_path / "data" / "library" / "shapes"
    shapes.mkdir()
    dl.ensure_defaults("sets", str(sets))
    dl.ensure_defaults("shapes", str(shapes))
    assert files(sets) == SETS
    assert files(shapes) == SHAPES


def test_itens_do_usuario_somam_e_nao_mudam(sets):
    write(sets / "Meu.json", {"name": "Meu", "objects": []})
    dl.ensure_defaults("sets", str(sets))
    assert files(sets) == SETS | {"Meu.json"}
    assert read(sets / "Meu.json") == {"name": "Meu", "objects": []}


def test_quem_ja_tem_os_arquivos_nao_duplica(sets, bundled):
    for name in SETS:
        shutil.copy(bundled / "sets" / name, sets / name)
    dl.ensure_defaults("sets", str(sets))
    assert files(sets) == SETS


def test_excluido_nao_volta_na_atualizacao_e_volta_ao_restaurar(sets):
    dl.ensure_defaults("sets", str(sets))
    os.remove(sets / "3 Cameras.json")
    new_version(sets)
    assert files(sets) == {"Volume + Power.json"}
    assert dl.restore_defaults("sets", str(sets)) == 1
    assert files(sets) == SETS
    assert dl.restore_defaults("sets", str(sets)) == 0


def test_item_proprio_com_mesmo_nome_e_preservado(sets):
    mine = {"name": "3 Cameras", "tag": "", "objects": []}
    write(sets / "3 Cameras.json", mine)
    dl.ensure_defaults("sets", str(sets))
    assert read(sets / "3 Cameras.json") == mine
    assert read(sets / "3 Cameras (2).json")["name"] == "3 Cameras (padrão)"


def test_restaurar_mantem_o_renomeado(sets):
    from library_manager import rename_set

    dl.ensure_defaults("sets", str(sets))
    rename_set(str(sets / "3 Cameras.json"), "Minhas lentes", directory=str(sets))
    new_version(sets)
    assert "3 Cameras.json" not in files(sets)
    assert dl.restore_defaults("sets", str(sets)) == 1
    assert files(sets) == SETS | {"Minhas lentes.json"}


def test_padrao_novo_e_melhorado_numa_versao_futura(sets, bundled):
    dl.ensure_defaults("sets", str(sets))
    os.remove(sets / "Volume + Power.json")
    better = read(bundled / "sets" / "3 Cameras.json")
    better["objects"] = better["objects"][:2]
    write(bundled / "sets" / "3 Cameras.json", better)
    write(bundled / "sets" / "Novo.json", {"name": "Novo", "objects": []})
    manifest = read(bundled / "manifest.json")
    manifest["sets"].append({"id": "conjunto-novo", "file": "Novo.json"})
    write(bundled / "manifest.json", manifest)
    new_version(sets)
    assert files(sets) == {"3 Cameras.json", "Novo.json"}     # o excluído segue excluído
    assert len(read(sets / "3 Cameras.json")["objects"]) == 2


def test_melhoria_nao_substitui_o_que_o_usuario_renomeou(sets, bundled):
    from library_manager import rename_set

    dl.ensure_defaults("sets", str(sets))
    path = rename_set(str(sets / "3 Cameras.json"), "3 cameras", directory=str(sets))
    mine = read(path)
    write(bundled / "sets" / "3 Cameras.json", {"name": "3 Cameras", "objects": []})
    new_version(sets)
    assert read(path) == mine


def test_estado_corrompido_nao_duplica(sets):
    dl.ensure_defaults("sets", str(sets))
    (sets.parent / dl.STATE_NAME).write_text("{quebrado", encoding="utf-8")
    new_version(sets)
    assert files(sets) == SETS


def test_apagar_a_pasta_data_volta_ao_estado_de_fabrica(tmp_path, sets):
    dl.ensure_defaults("sets", str(sets))
    os.remove(sets / "3 Cameras.json")
    shutil.rmtree(tmp_path / "data")
    sets.mkdir(parents=True)
    dl.ensure_defaults("sets", str(sets))       # mesma execução: percebe que o estado sumiu
    assert files(sets) == SETS


def test_todo_padrao_do_manifesto_vira_objeto():
    """Em processo separado: a QApplication não pode se misturar com a de outros testes."""
    pytest.importorskip("PySide6")
    script = (
        "from PySide6.QtWidgets import QApplication; app = QApplication([])\n"
        "import default_library as dl\n"
        "from objects.factory import create_object_from_dict\n"
        "for kind, total in (('sets', 2), ('shapes', 6)):\n"
        "    items = dl._bundled(kind)\n"
        "    assert len(items) == total\n"
        "    for _id, _file, data in items:\n"
        "        for obj in data['objects']:\n"
        "            assert create_object_from_dict(dict(obj), keep_id=False) is not None\n"
    )
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    result = subprocess.run([sys.executable, "-c", script], cwd=root, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_compilacao_inclui_os_padroes():
    spec = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "build", "principal.spec")
    with open(spec, encoding="utf-8") as f:
        text = f.read()
    for folder in ('"defaults/library"', '"defaults/library/sets"', '"defaults/library/shapes"'):
        assert folder in text
