from app_paths import data_dir
from default_library import ensure_defaults, restore_defaults

from library_manager import (
    save_set as _save_set,
    list_sets as _list_sets,
    rename_set as _rename_set,
    delete_set as _delete_set,
    load_set as load_shape,
)

from objects.roles import get_role_info


"""
Formas rápidas (aba "Formas rápidas") salvas em disco, do mesmo
jeito que os conjuntos salvos (ver library_manager.py) — cada forma
vira um arquivo .json dentro de "data/library/shapes", inserível,
renomeável e excluível diretamente pela interface.

Uma forma rápida é, no fundo, um "conjunto" de um único objeto: por
isso este módulo reaproveita save_set/list_sets/rename_set/delete_set
de library_manager.py, só que apontando para uma pasta diferente,
em vez de duplicar a lógica de arquivo.

A pasta recebe as formas padrão que vêm com o programa (ver
default_library.py), somadas ao que o usuário salvar pela interface
(canvas -> "Salvar como forma rápida...").
"""


# Formato MIME próprio usado para arrastar uma forma rápida direto
# da lista (ui/shapes_panel.py) e soltar no canvas (ui/graphics_view.py)
# exatamente na posição do mouse — um atalho para o mesmo resultado
# do duplo clique / "Inserir no canvas" do menu de contexto, sem
# precisar abrir menu nenhum. Fica aqui (módulo sem nada de Qt/UI)
# em vez de dentro de um dos dois arquivos de interface, pra nenhum
# dos dois precisar importar o outro só por causa dessa constante.
SHAPE_DRAG_MIME_TYPE = "application/x-ucd-shape-path"


def library_shapes_dir():
    """
    Pasta onde as formas rápidas ficam gravadas:
    "data/library/shapes", ao lado dos próprios arquivos do
    programa (ver app_paths.py) — mesma ideia usada pelos conjuntos
    salvos, em "data/library/sets".
    """

    path = data_dir("library", "shapes")
    ensure_defaults("shapes", path)
    return path


def save_shape(name, objects):
    """
    Salva uma forma rápida nova a partir de um objeto selecionado
    no canvas. Diferente de um conjunto, uma forma rápida sempre
    representa um único elemento — quem chama é responsável por
    garantir que `objects` tenha exatamente um item.
    """

    return _save_set(name, objects, directory=library_shapes_dir())


def list_shapes():
    return _list_sets(directory=library_shapes_dir())


def rename_shape(path, new_name):
    return _rename_set(path, new_name, directory=library_shapes_dir())


def delete_shape(path):
    return _delete_set(path)


def restore_default_shapes():
    """Repõe as formas padrão que faltam (ver default_library.py). Devolve quantas voltaram."""
    return restore_defaults("shapes", library_shapes_dir())


def shape_display_label(data):
    """
    Monta o texto exibido para uma forma rápida: o ícone do papel
    funcional (câmera, botão etc. — ver objects/roles.py) seguido
    do nome. Usado tanto na aba "Formas rápidas" (ui/shapes_panel.py)
    quanto no menu de contexto "Inserir forma ou conjunto..." do
    canvas (ui/graphics_view_clipboard.py), pra não formatar esse
    rótulo em dois lugares com risco de os dois saírem diferentes.

    `data` é um item de list_shapes() — um dict com "name" e
    "objects" (a lista de objetos salvos na forma).
    """

    objects = data.get("objects") or []
    role = objects[0].get("papel") if objects else None
    icon = get_role_info(role).get("icon", "")

    return f"{icon} {data['name']}".strip()
