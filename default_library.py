"""
Conjuntos e formas rápidas padrão (sem Qt).

Os originais vêm com o programa, em "defaults/library", e são trocados a cada atualização. A biblioteca do usuário
continua em "data/library", que a atualização nunca toca: os padrões são COPIADOS para lá, onde se somam aos itens
dele e podem ser renomeados e excluídos como qualquer outro.

"data/library/defaults_state.json" anota o que já foi entregue:
- um padrão é entregue sozinho uma única vez (se o usuário excluir, não volta);
- um padrão novo numa versão futura é entregue na primeira abertura dela;
- um padrão melhorado numa versão futura só substitui a cópia que continua como foi entregue;
- "Restaurar padrões" repõe o que falta, sem apagar nem alterar nada do usuário.

PARA ADICIONAR UM PADRÃO: ponha o .json em "defaults/library/sets" ou "shapes" e registre-o no manifest.json com um
"id" novo. Nunca mude o "id" de um padrão já publicado.
"""

import hashlib
import json
import logging
import os

logger = logging.getLogger("UniversalCaseDesigner")

# Ao lado deste módulo: a pasta do código-fonte ou, no programa compilado, "_internal" (ver build/principal.spec).
DEFAULTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "defaults", "library")
MANIFEST_NAME = "manifest.json"
STATE_NAME = "defaults_state.json"
NAME_SUFFIX = " (padrão)"

_synced = set()          # pastas já conferidas nesta execução


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _signature(data):
    """Identifica o conteúdo (nome, tag e objetos), sem depender da formatação do arquivo."""
    content = [data.get("name", ""), data.get("tag", ""), data.get("objects", [])]
    text = json.dumps(content, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _bundled(kind):
    """[(id, nome do arquivo, conteúdo)] dos padrões de `kind` ("sets" ou "shapes") desta versão."""
    manifest = _read_json(os.path.join(DEFAULTS_DIR, MANIFEST_NAME)) or {}
    items = []
    for entry in manifest.get(kind, []):
        data = _read_json(os.path.join(DEFAULTS_DIR, kind, entry["file"]))
        if data is None:
            logger.warning("Padrão ausente ou inválido: %s/%s", kind, entry["file"])
            continue
        items.append((entry["id"], entry["file"], data))
    return items


def _user_items(directory):
    """{caminho: conteúdo} da biblioteca do usuário."""
    items = {}
    for name in sorted(os.listdir(directory)):
        if name.lower().endswith(".json"):
            path = os.path.join(directory, name)
            data = _read_json(path)
            if data is not None:
                items[path] = data
    return items


def _state_path(directory):
    return os.path.join(os.path.dirname(directory), STATE_NAME)


def _load_state(directory):
    state = _read_json(_state_path(directory)) or {}
    items = state.get("items")
    return items if isinstance(items, dict) else {}


def _find(user, signatures, preferred):
    """Caminho de um item do usuário com uma dessas assinaturas (o `preferred` primeiro), ou None."""
    for path in sorted(user, key=lambda p: p != preferred):
        if _signature(user[path]) in signatures:
            return path
    return None


def _free_path(directory, filename):
    base, ext = os.path.splitext(filename)
    path = os.path.join(directory, filename)
    counter = 2
    while os.path.exists(path):
        path = os.path.join(directory, f"{base} ({counter}){ext}")
        counter += 1
    return path


def _with_free_name(data, user, ignore=None):
    """Se o usuário já tem OUTRO item com o mesmo nome, o padrão entra marcado para dar para diferenciar."""
    taken = {str(item.get("name", "")).casefold() for path, item in user.items() if path != ignore}
    if str(data.get("name", "")).casefold() in taken:
        return dict(data, name=f"{data.get('name', '')}{NAME_SUFFIX}")
    return data


def _record(path, source, written):
    return {"file": os.path.basename(path), "source": source, "written": written}


def _apply(kind, directory, restore):
    state = _load_state(directory)
    before = json.dumps(state, sort_keys=True)
    user = _user_items(directory)
    added = 0

    for item_id, filename, data in _bundled(kind):
        source = _signature(data)
        entry = state.get(item_id)
        if not isinstance(entry, dict):
            entry = None
        known = {source} | ({entry.get("written")} if entry else set())
        recorded = os.path.join(directory, str(entry.get("file"))) if entry else None
        path = _find(user, known, recorded)

        if path is None:
            if entry is not None and not restore:
                continue                                 # o usuário excluiu (ou renomeou): respeitar
            content = _with_free_name(data, user)
            path = _free_path(directory, filename)
            _write_json(path, content)
            user[path] = content
            added += 1
        elif entry is not None and entry.get("source") != source:
            content = _with_free_name(data, user, ignore=path)     # padrão melhorado; a cópia está intacta
            _write_json(path, content)
            user[path] = content

        state[item_id] = _record(path, source, _signature(user[path]))

    if json.dumps(state, sort_keys=True) != before:
        _write_json(_state_path(directory), {"version": 1, "items": state})
    return added


def ensure_defaults(kind, directory):
    """Entrega o que ainda não foi entregue. Uma falha de disco nunca impede o programa de abrir a biblioteca."""
    key = (kind, os.path.abspath(directory))
    if key in _synced and os.path.exists(_state_path(directory)):
        return
    try:
        _apply(kind, directory, restore=False)
    except OSError:
        logger.warning("Não foi possível entregar os padrões em %s", directory, exc_info=True)
        return
    _synced.add(key)


def restore_defaults(kind, directory):
    """Repõe os padrões que faltam. Devolve quantos voltaram. Levanta OSError se não der para gravar."""
    return _apply(kind, directory, restore=True)
