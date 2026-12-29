import json
import logging
import os
import re
import shutil

logger = logging.getLogger("UniversalCaseDesigner")

from PySide6.QtCore import QStandardPaths

from app_paths import data_dir
from default_library import ensure_defaults, restore_defaults


_MIGRATED_MARKER = ".migrated"

# Formato MIME próprio usado para arrastar um conjunto salvo direto
# da lista (ui/library_panel.py) e soltar no canvas
# (ui/graphics_view.py) exatamente na posição do mouse — o mesmo
# mecanismo usado pelas formas rápidas (ver SHAPE_DRAG_MIME_TYPE em
# shapes_manager.py). Fica aqui, num módulo sem nada de Qt/UI, pra
# nenhum dos dois arquivos de interface precisar importar o outro
# só por causa dessa constante.
LIBRARY_DRAG_MIME_TYPE = "application/x-ucd-library-path"


def library_sets_dir():
    """
    Pasta onde os conjuntos salvos (aba "Conjuntos salvos") ficam
    gravados: "data/library/sets", ao lado dos próprios arquivos
    do programa (ver app_paths.py). Assim, quem copiar a pasta do
    programa para outro lugar (ou outro computador) leva os
    conjuntos salvos junto.

    Tudo fica centrado nessa pasta: depois da migração única (ver
    _migrate_old_sets), ela é a única fonte de verdade — nada é
    lido de fora dela.
    """

    path = data_dir("library", "sets")
    _migrate_old_sets(path)
    ensure_defaults("sets", path)      # depois da migração: itens antigos iguais a um padrão não duplicam
    return path


def _migrate_old_sets(new_dir):
    """
    Versões anteriores salvavam os conjuntos na pasta de dados do
    usuário/SO (QStandardPaths.AppDataLocation), não ao lado do
    programa. Para quem já tinha conjuntos salvos ali, copia esses
    arquivos .json para a nova pasta uma única vez, sem apagar o
    original.

    A migração roda apenas uma vez de verdade, controlada pelo
    marcador ".migrated" (do mesmo jeito que shapes_manager.py
    controla o povoamento inicial das formas rápidas) — não pelo
    conteúdo atual da pasta. Antes, a checagem era "a pasta está
    vazia?", o que fazia os conjuntos antigos voltarem sozinhos
    toda vez que o usuário apagava todos os conjuntos migrados
    (a pasta ficava vazia de novo e a migração rodava outra vez).
    """

    marker = os.path.join(new_dir, _MIGRATED_MARKER)

    if os.path.exists(marker):
        return

    old_base = QStandardPaths.writableLocation(
        QStandardPaths.AppDataLocation
    )

    old_dir = (
        os.path.join(old_base, "library", "sets")
        if old_base else None
    )

    if old_dir and os.path.isdir(old_dir):

        for filename in os.listdir(old_dir):

            if not filename.lower().endswith(".json"):
                continue

            destino = os.path.join(new_dir, filename)

            if os.path.exists(destino):
                continue

            # MOVE (não copia): depois de apagar a pasta "data" o
            # programa volta ao estado de fábrica, sem puxar de
            # volta conjuntos antigos de fora dela.
            try:
                shutil.move(
                    os.path.join(old_dir, filename),
                    destino
                )
            except OSError:
                continue

    try:
        open(marker, "w", encoding="utf-8").close()
    except OSError as exc:
        logger.debug("Não foi possível criar marcador de migração da biblioteca: %s", exc)


def _safe_filename(name):
    name = re.sub(r'[<>:"/\\|?*]', "_", str(name)).strip()
    return name or "conjunto"


def _unique_filename(name, directory=None):
    """
    Monta um caminho ".../<nome>.json" dentro de `directory` (por
    padrão, library_sets_dir()) que ainda não exista, acrescentando
    " (2)", " (3)" etc. ao nome quando já existir um item salvo com
    esse nome. Usado tanto para salvar um item novo quanto para
    renomear um já existente sem sobrescrever outro por engano.

    O parâmetro `directory` permite reaproveitar toda essa lógica
    para outras coleções de itens salvos em disco (ex.: formas
    rápidas, ver shapes_manager.py), sem duplicar código.
    """

    if directory is None:
        directory = library_sets_dir()

    base = _safe_filename(name)

    filename = os.path.join(directory, base + ".json")

    counter = 2

    while os.path.exists(filename):

        filename = os.path.join(
            directory,
            f"{base} ({counter}).json"
        )
        counter += 1

    return filename


def save_set(name, objects, tag="", directory=None):
    """
    `directory` é opcional (por padrão, library_sets_dir()) para
    permitir que shapes_manager.py reaproveite esta mesma função
    ao salvar uma forma rápida em sua própria pasta.
    """

    objects = list(objects)
    if not objects:
        return None

    if directory is None:
        directory = library_sets_dir()

    # Centro geométrico do conjunto. As posições salvas passam a ser
    # relativas a esse ponto, permitindo inserir o conjunto em qualquer lugar.
    min_x = min(obj.sceneBoundingRect().left() for obj in objects)
    max_x = max(obj.sceneBoundingRect().right() for obj in objects)
    min_y = min(obj.sceneBoundingRect().top() for obj in objects)
    max_y = max(obj.sceneBoundingRect().bottom() for obj in objects)

    cx = (min_x + max_x) / 2
    cy = (min_y + max_y) / 2

    data_objects = []
    for obj in objects:
        data = obj.get_properties()
        data["x"] = obj.x - cx
        data["y"] = obj.y - cy
        data_objects.append(data)

    data = {
        "version": 1,
        "name": name,
        "tag": tag,
        "objects": data_objects,
    }

    filename = _unique_filename(name, directory)

    with open(filename, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    return filename


def list_sets(directory=None):
    result = []
    if directory is None:
        directory = library_sets_dir()

    for filename in sorted(os.listdir(directory), key=str.lower):
        if not filename.lower().endswith(".json"):
            continue

        path = os.path.join(directory, filename)

        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)

            if not isinstance(data, dict):
                continue

            result.append({
                "path": path,
                "name": data.get("name", os.path.splitext(filename)[0]),
                "tag": data.get("tag", ""),
                "objects": data.get("objects", []),
            })
        except (OSError, ValueError, TypeError):
            continue

    return result


def load_set(path):
    """Lê um conjunto salvo. Levanta OSError/ValueError se o arquivo não for um conjunto válido."""
    with open(path, "r", encoding="utf-8") as f:
        try:
            data = json.load(f)
        except RecursionError as exc:                  # JSON absurdamente aninhado
            raise ValueError("Arquivo de conjunto inválido.") from exc
    if not isinstance(data, dict):
        raise ValueError("Arquivo de conjunto inválido (não é um objeto JSON).")
    if not isinstance(data.get("objects", []), list):
        raise ValueError("Arquivo de conjunto inválido (lista de objetos).")
    return data


def rename_set(path, new_name, new_tag=None, directory=None):
    """
    Renomeia um conjunto salvo: atualiza o campo "name" (e,
    opcionalmente, "tag") dentro do arquivo e também o nome do
    próprio arquivo .json, para continuar refletindo o nome do
    conjunto.

    `new_tag` é opcional: quando None, a tag existente é mantida
    como estava. `directory` é opcional (por padrão,
    library_sets_dir()) para permitir que shapes_manager.py
    reaproveite esta mesma função para renomear uma forma rápida.

    Retorna o novo caminho do arquivo. Levanta OSError/ValueError
    em caso de falha; quem chama decide como avisar o usuário.
    """

    if directory is None:
        directory = library_sets_dir()

    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    if not isinstance(data, dict):
        raise ValueError("Arquivo de conjunto inválido.")

    data["name"] = new_name

    if new_tag is not None:
        data["tag"] = new_tag

    new_path = _unique_filename(new_name, directory)

    # Se o novo nome "de arquivo" cair no mesmo arquivo de antes
    # (ex.: só mudou capitalização), grava por cima dele mesmo em
    # vez de criar um arquivo extra.
    same_file = os.path.normcase(
        os.path.abspath(new_path)
    ) == os.path.normcase(
        os.path.abspath(path)
    )

    if same_file:
        new_path = path

    with open(new_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    if not same_file:
        os.remove(path)

    return new_path


def delete_set(path):
    """
    Apaga do disco um conjunto salvo. Levanta OSError em caso de
    falha; quem chama decide como avisar o usuário.
    """

    os.remove(path)


def restore_default_sets():
    """Repõe os conjuntos padrão que faltam (ver default_library.py). Devolve quantos voltaram."""
    return restore_defaults("sets", library_sets_dir())


def set_display_label(data):
    """
    Monta o texto exibido para um conjunto salvo: o nome, seguido
    da tag/categoria entre colchetes quando houver uma. Usado tanto
    na aba "Conjuntos salvos" (ui/library_panel.py) quanto no menu
    de contexto "Inserir forma ou conjunto..." do canvas
    (ui/graphics_view_clipboard.py), pra não formatar esse rótulo
    em dois lugares com risco de os dois saírem diferentes.

    `data` é um item de list_sets() — um dict com "name" e,
    opcionalmente, "tag".
    """

    label = data["name"]

    if data.get("tag"):
        label += f"  [{data['tag']}]"

    return label
