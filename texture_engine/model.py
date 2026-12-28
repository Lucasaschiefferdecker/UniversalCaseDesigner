"""
Estado da texturização guardado no projeto (.ucdproj), como dict JSON puro.

Etapa 1 guarda: a imagem original, a imagem em escala de cinza, o estado ativada/desativada e a
identificação da textura usada. Etapas seguintes acrescentam campos (profundidade, qualidade, regiões...)
em "settings", sempre com padrão para o que faltar: arquivos salvos nesta etapa continuam abrindo.

Formato:
    {
      "version": 1,
      "edits": {...},      # Etapa 2 (texture_engine/edits.py); ausente = sem edições
      "settings": {...},   # Etapa 3 (texture_engine/depth.py); ausente = padrão
      "enabled": true,
      "texture_id": "" | "user:<id>" | "system:<chave>" | "file",
      "source_name": "couro.png",
      "width": 1024, "height": 1024,
      "original": {"format": "png", "data": "<base64>"},
      "gray":     {"format": "png", "data": "<base64>"}
    }

0_28_18 - TEXTURA DO SISTEMA SALVA SÓ PELO ID. Se a textura é uma das prontas do aplicativo (texture_id "system:<chave>") e a
imagem é exatamente a do catálogo, o arquivo NÃO leva "original" nem "gray" (cerca de 1,3 MB em Base64 por projeto):
    {..., "texture_id": "system:couro", "system_texture": "couro", "system_digest": "<16 hex>", sem "original"/"gray"}
Ao abrir, a imagem vem do catálogo do aplicativo. Texturas do usuário (biblioteca ou arquivo importado) continuam levando a
imagem dentro do projeto, porque o outro computador não tem a biblioteca dele. Arquivos antigos (com a imagem dentro) abrem
como sempre; e uma textura com id de sistema cuja imagem difere da do catálogo atual (projeto de versão antiga, 256 px) também
é gravada COM a imagem, para o resultado nunca mudar sozinho.
"""

import base64
import binascii
import hashlib
import json
import logging

from texture_engine.depth import sanitize_settings
from texture_engine.edits import apply_edits, sanitize_edits

logger = logging.getLogger(__name__)

TEXTURE_FORMAT_VERSION = 1
SYSTEM_REF_KEY = "system_texture"       # 0_28_18: chave da textura do sistema (o projeto não leva a imagem)
SYSTEM_DIGEST_KEY = "system_digest"

TEXTURE_ID_FILE = "file"
USER_PREFIX = "user:"
SYSTEM_PREFIX = "system:"

MAX_NAME = 120


def _b64(data):
    return base64.b64encode(data).decode("ascii")


def _digest(data):
    return hashlib.sha256(data).hexdigest()[:16]


def _unb64(value):
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError, TypeError):
        return None


class TextureState:
    """Textura do projeto. Sem imagem = sem texturização (o projeto guarda None)."""

    def __init__(self, original_bytes, original_format, gray_bytes, width, height,
                 enabled=True, texture_id=TEXTURE_ID_FILE, source_name="", edits=None, settings=None):
        self.original_bytes = bytes(original_bytes)
        self.original_format = original_format or "png"
        self.gray_bytes = bytes(gray_bytes)
        self.width = int(width)
        self.height = int(height)
        self.enabled = bool(enabled)
        self.texture_id = texture_id if isinstance(texture_id, str) else TEXTURE_ID_FILE
        self.source_name = (source_name or "")[:MAX_NAME]
        self.edits = sanitize_edits(edits)
        self.settings = sanitize_settings(settings)
        self._final_cache = None     # (chave das edições, PIL 'L')

    @classmethod
    def from_import(cls, texture_image, texture_id=TEXTURE_ID_FILE, enabled=True):
        return cls(
            texture_image.original_bytes, texture_image.original_format,
            texture_image.gray_bytes, texture_image.width, texture_image.height,
            enabled=enabled, texture_id=texture_id, source_name=texture_image.source_name,
        )

    def copy(self):
        return TextureState(
            self.original_bytes, self.original_format, self.gray_bytes, self.width, self.height,
            self.enabled, self.texture_id, self.source_name, dict(self.edits, crop=list(self.edits["crop"])),
            dict(self.settings),
        )

    def same_as(self, other):
        """Comparação barata (sem Base64) para saber se algo mudou."""

        return (
            other is not None
            and self.original_bytes == other.original_bytes
            and self.original_format == other.original_format
            and self.gray_bytes == other.gray_bytes
            and (self.width, self.height) == (other.width, other.height)
            and self.enabled == other.enabled
            and self.texture_id == other.texture_id
            and self.source_name == other.source_name
            and self.edits == other.edits
            and self.settings == other.settings
        )

    def gray_image(self):
        """Escala de cinza importada (PIL 'L'), sem edições."""

        from texture_engine.image_io import gray_image_from_png
        return gray_image_from_png(self.gray_bytes)

    def final_image(self):
        """Imagem final (PIL 'L') = escala de cinza + edições. Recalculada só quando as edições mudam."""

        key = json.dumps(self.edits, sort_keys=True)
        if self._final_cache is None or self._final_cache[0] != key:
            self._final_cache = (key, apply_edits(self.gray_image(), self.edits))
        return self._final_cache[1].copy()

    def system_key(self):
        """
        Chave da textura do sistema se a imagem deste estado é EXATAMENTE a do catálogo atual (então o projeto pode guardar só
        o id); senão None (textura do usuário, importada de arquivo, ou de uma versão antiga do catálogo).
        """

        try:
            from texture_engine import system_textures as systex
            key = systex.key_from_id(self.texture_id)
            if key is None or self.original_bytes != self.gray_bytes:
                return None
            return key if self.gray_bytes == systex.system_gray_png(key) else None
        except Exception:  # noqa: BLE001 - na dúvida, grava a imagem (nunca perde a textura)
            logger.exception("Não foi possível conferir a textura do sistema; a imagem será gravada no projeto.")
            return None

    def to_dict(self, compact=True):
        """
        Dict JSON do projeto. `compact` (padrão): textura do sistema sai só com o id (sem imagem); `compact=False` sempre leva
        as imagens (ex.: quando quem lê não tem o catálogo).
        """

        data = {
            "version": TEXTURE_FORMAT_VERSION,
            "enabled": self.enabled,
            "texture_id": self.texture_id,
            "source_name": self.source_name,
            "width": self.width,
            "height": self.height,
            "edits": dict(self.edits, crop=list(self.edits["crop"])),
            "settings": dict(self.settings),
        }
        key = self.system_key() if compact else None
        if key is not None:
            data[SYSTEM_REF_KEY] = key
            data[SYSTEM_DIGEST_KEY] = _digest(self.gray_bytes)
        else:
            data["original"] = {"format": self.original_format, "data": _b64(self.original_bytes)}
            data["gray"] = {"format": "png", "data": _b64(self.gray_bytes)}
        return data

    @classmethod
    def from_dict(cls, data):
        """Reconstrói a partir do dict salvo. Devolve None se não houver uma textura utilizável."""

        if not isinstance(data, dict):
            return None

        gray = data.get("gray")
        gray_bytes = _unb64(gray.get("data")) if isinstance(gray, dict) else None
        if not gray_bytes:
            return cls._from_system_ref(data)

        original = data.get("original")
        original_bytes = _unb64(original.get("data")) if isinstance(original, dict) else None
        original_format = original.get("format") if isinstance(original, dict) else None
        if not original_bytes:
            # Sem o original, a própria escala de cinza serve de original.
            original_bytes, original_format = gray_bytes, "png"

        try:
            width, height = int(data.get("width", 0)), int(data.get("height", 0))
        except (TypeError, ValueError):
            width = height = 0
        if width < 1 or height < 1:
            try:
                from texture_engine.image_io import gray_image_from_png
                width, height = gray_image_from_png(gray_bytes).size
            except Exception:
                return None

        name = data.get("source_name")

        return cls(
            original_bytes, original_format if isinstance(original_format, str) else "png",
            gray_bytes, width, height,
            enabled=bool(data.get("enabled", True)),
            texture_id=data.get("texture_id", TEXTURE_ID_FILE),
            source_name=name if isinstance(name, str) else "",
            edits=data.get("edits"),
            settings=data.get("settings"),
        )

    @classmethod
    def _from_system_ref(cls, data):
        """0_28_18: projeto que guardou só o id da textura do sistema; a imagem vem do catálogo do aplicativo."""

        key = data.get(SYSTEM_REF_KEY)
        if not isinstance(key, str):
            return None
        try:
            from texture_engine import system_textures as systex
            image = systex.load_system_texture(key)
        except KeyError:
            logger.warning("Textura do sistema '%s' não existe nesta versão do programa; a textura do projeto foi ignorada.", key)
            return None
        except Exception:  # noqa: BLE001 - imagem do catálogo ilegível: sem textura (o projeto abre mesmo assim)
            logger.exception("Falha ao carregar a textura do sistema '%s'.", key)
            return None
        saved = data.get(SYSTEM_DIGEST_KEY)
        if isinstance(saved, str) and saved != _digest(image.gray_bytes):
            logger.warning("A textura do sistema '%s' mudou desde que o projeto foi salvo; usando a atual.", key)
        name = data.get("source_name")
        return cls(
            image.original_bytes, image.original_format, image.gray_bytes, image.width, image.height,
            enabled=bool(data.get("enabled", True)),
            texture_id=SYSTEM_PREFIX + key,
            source_name=name if isinstance(name, str) and name else image.source_name,
            edits=data.get("edits"),
            settings=data.get("settings"),
        )
