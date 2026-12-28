"""
Biblioteca de texturas do usuário ("Minhas texturas"), independente de qualquer projeto.

Fica em data/textures/user: para cada textura, <id>.png (escala de cinza) e <id>.json (nome, tamanho).
Apagar a pasta data devolve o programa ao estado de fábrica, como o resto (ver app_paths.py).
Ao USAR uma textura da biblioteca, a imagem é copiada para dentro do projeto: mover ou excluir a textura
da biblioteca depois não afeta projetos já salvos.

As texturas do sistema (couro, fibra de carbono...) estão em texture_engine/system_textures.py (Etapa 9).
"""

import io
import json
import logging
import os
import re
import time
import uuid

from PIL import Image

from texture_engine.image_io import TextureImage, TextureImportError, gray_image_from_png
from texture_engine.model import USER_PREFIX

logger = logging.getLogger("UniversalCaseDesigner")

MAX_NAME = 60
MAX_USER_TEXTURES = 500
_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def library_dir(base_dir=None):
    """Pasta da biblioteca do usuário (criada se não existir)."""

    if base_dir is None:
        from app_paths import data_dir
        return data_dir("textures", "user")

    os.makedirs(base_dir, exist_ok=True)
    return base_dir


def clean_name(name):
    name = " ".join(str(name or "").replace("\r", " ").replace("\n", " ").split())
    name = "".join(ch for ch in name if ord(ch) >= 32)
    return name[:MAX_NAME].strip()


def _paths(texture_id, base_dir):
    folder = library_dir(base_dir)
    return os.path.join(folder, texture_id + ".png"), os.path.join(folder, texture_id + ".json")


def list_user_textures(base_dir=None):
    """[{id, name, width, height, created}], mais recentes primeiro. Ignora arquivos quebrados."""

    folder = library_dir(base_dir)
    items = []

    try:
        names = os.listdir(folder)
    except OSError:
        return items

    for file_name in names:
        stem, extension = os.path.splitext(file_name)
        if extension != ".json" or not _ID_RE.match(stem):
            continue
        png_path, json_path = _paths(stem, base_dir)
        if not os.path.isfile(png_path):
            continue
        try:
            with open(json_path, "r", encoding="utf-8") as handle:
                meta = json.load(handle)
            items.append({
                "id": stem,
                "name": clean_name(meta.get("name")) or "Sem nome",
                "width": int(meta.get("width", 0)),
                "height": int(meta.get("height", 0)),
                "created": float(meta.get("created", 0.0)),
            })
        except (OSError, ValueError, TypeError):
            logger.warning("Textura da biblioteca ignorada (metadados inválidos): %s", file_name)

    items.sort(key=lambda item: item["created"], reverse=True)
    return items


def save_user_texture(name, gray_bytes, base_dir=None):
    """Grava uma textura na biblioteca. Devolve o id. Levanta TextureImportError se não puder."""

    name = clean_name(name)
    if not name:
        raise TextureImportError("Dê um nome à textura.")

    try:
        gray = gray_image_from_png(gray_bytes)
    except Exception as exc:
        raise TextureImportError("A imagem da textura é inválida.") from exc

    if len(list_user_textures(base_dir)) >= MAX_USER_TEXTURES:
        raise TextureImportError("A biblioteca chegou ao limite de texturas. Apague alguma antes de salvar.")

    texture_id = uuid.uuid4().hex
    png_path, json_path = _paths(texture_id, base_dir)

    try:
        with open(png_path, "wb") as handle:
            handle.write(gray_bytes)
        with open(json_path, "w", encoding="utf-8") as handle:
            json.dump({"name": name, "width": gray.width, "height": gray.height, "created": time.time()}, handle)
    except OSError as exc:
        for path in (png_path, json_path):
            try:
                os.remove(path)
            except OSError:
                pass
        raise TextureImportError("Não foi possível gravar na biblioteca de texturas.") from exc

    return texture_id


def load_user_texture(texture_id, base_dir=None):
    """Carrega uma textura da biblioteca como TextureImage (o original é a própria escala de cinza)."""

    if not _ID_RE.match(str(texture_id)):
        raise TextureImportError("Textura não encontrada na biblioteca.")

    png_path, json_path = _paths(texture_id, base_dir)

    try:
        with open(png_path, "rb") as handle:
            gray_bytes = handle.read()
        gray = gray_image_from_png(gray_bytes)
    except (OSError, Exception) as exc:
        raise TextureImportError("Textura não encontrada na biblioteca.") from exc

    name = ""
    try:
        with open(json_path, "r", encoding="utf-8") as handle:
            name = clean_name(json.load(handle).get("name"))
    except (OSError, ValueError, TypeError, AttributeError):
        pass

    return TextureImage(
        original_bytes=gray_bytes, original_format="png", gray_bytes=gray_bytes,
        width=gray.width, height=gray.height, source_name=name,
    )


def rename_user_texture(texture_id, new_name, base_dir=None):
    new_name = clean_name(new_name)
    if not new_name or not _ID_RE.match(str(texture_id)):
        return False
    _png, json_path = _paths(texture_id, base_dir)
    try:
        with open(json_path, "r", encoding="utf-8") as handle:
            meta = json.load(handle)
        meta["name"] = new_name
        with open(json_path, "w", encoding="utf-8") as handle:
            json.dump(meta, handle)
    except (OSError, ValueError, TypeError):
        return False
    return True


def delete_user_texture(texture_id, base_dir=None):
    if not _ID_RE.match(str(texture_id)):
        return False
    removed = False
    for path in _paths(texture_id, base_dir):
        try:
            os.remove(path)
            removed = True
        except OSError:
            pass
    return removed


def thumbnail_png(gray_bytes, size=72):
    """Miniatura quadrada (PNG, cinza) de uma textura; mantém a proporção, fundo cinza neutro."""

    gray = gray_image_from_png(gray_bytes)
    gray.thumbnail((size, size), Image.LANCZOS)
    canvas = Image.new("L", (size, size), 128)
    canvas.paste(gray, ((size - gray.width) // 2, (size - gray.height) // 2))
    buffer = io.BytesIO()
    canvas.save(buffer, "PNG")
    return buffer.getvalue()


def texture_id_for(library_id):
    return USER_PREFIX + library_id


def library_id_from(texture_id):
    if isinstance(texture_id, str) and texture_id.startswith(USER_PREFIX):
        value = texture_id[len(USER_PREFIX):]
        return value if _ID_RE.match(value) else None
    return None
