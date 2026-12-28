"""
Importação de imagens de textura (Etapa 1).

Aceita os mesmos formatos da imagem de referência (project/image_formats.py: PNG, JPG, BMP, WEBP, TIFF,
AVIF, HEIC...) e converte SEMPRE para escala de cinza de 8 bits, sem o usuário precisar preparar a imagem:

    preto  = menor profundidade (depressão)
    cinza médio (128) = neutro, sem deslocamento
    branco = maior relevo

Regras da conversão:
- orientação EXIF é aplicada (foto de celular não entra deitada);
- imagens de 16 bits são reduzidas a 8 bits sem saturar;
- transparência vira cinza NEUTRO (128): pixel transparente não gera relevo nem depressão;
- cor vira luminância (pesos ITU-R 601, os mesmos do Pillow).

O que vai para o projeto:
- `original`: a imagem como foi importada (bytes) quando é um formato que o Pillow lê sozinho e cabe no
  limite; senão uma cópia sem perdas em PNG (assim o projeto abre em qualquer computador);
- `gray`: PNG em escala de cinza (a base de todas as etapas seguintes).
"""

import io
import os
from dataclasses import dataclass, field

from PIL import Image, ImageOps

from project.image_formats import _scale_16_bit, register_optional_plugins

NEUTRAL_GRAY = 128

# Mesmos limites da imagem de referência (project/validation.py), para o projeto sempre reabrir.
MAX_SIDE_PX = 8192
MAX_PIXELS = 40_000_000
MAX_STORED_BYTES = 8 * 1024 * 1024
MAX_FILE_BYTES = 128 * 1024 * 1024      # nem tenta ler arquivos maiores que isto

# Formatos que o Pillow lê SEM plugin: o original é guardado como veio. Os demais viram PNG.
_NATIVE_FORMATS = {
    "PNG": "png", "JPEG": "jpg", "BMP": "bmp", "WEBP": "webp", "TIFF": "tiff", "GIF": "gif",
}


class TextureImportError(Exception):
    """A imagem não pôde ser importada (mensagem pronta para mostrar ao usuário)."""


@dataclass
class TextureImage:
    original_bytes: bytes
    original_format: str
    gray_bytes: bytes
    width: int
    height: int
    source_name: str = ""
    warnings: list = field(default_factory=list)


def _png_bytes(image):
    buffer = io.BytesIO()
    image.save(buffer, "PNG", optimize=True)
    return buffer.getvalue()


def to_grayscale(rgba_image, neutral=NEUTRAL_GRAY):
    """PIL RGBA -> PIL 'L'. Transparência vira o cinza neutro."""

    rgba = rgba_image.convert("RGBA")
    luminance = rgba.convert("L")
    alpha = rgba.getchannel("A")

    if alpha.getextrema() == (255, 255):
        return luminance

    return Image.composite(luminance, Image.new("L", rgba.size, neutral), alpha)


def gray_image_from_png(gray_bytes):
    """Bytes PNG da escala de cinza -> PIL 'L' (cópia independente do buffer)."""

    with Image.open(io.BytesIO(gray_bytes)) as image:
        image.load()
        return image.convert("L")


def _decode(image_bytes):
    register_optional_plugins()

    try:
        probe = Image.open(io.BytesIO(image_bytes))
    except Exception as exc:
        raise TextureImportError(
            "Não foi possível abrir a imagem. O arquivo está corrompido ou o formato não é suportado."
        ) from exc

    with probe as image:
        detected = (image.format or "").upper()
        width, height = image.size

        if width < 1 or height < 1:
            raise TextureImportError("A imagem está vazia.")

        if width > MAX_SIDE_PX or height > MAX_SIDE_PX or width * height > MAX_PIXELS:
            raise TextureImportError(
                f"A imagem é grande demais ({width} x {height} px). "
                f"O máximo é {MAX_SIDE_PX} px por lado e {MAX_PIXELS // 1_000_000} milhões de pixels. "
                "Reduza a imagem e tente de novo."
            )

        try:
            image.seek(0)
            image.load()
            image = ImageOps.exif_transpose(image)
            rgba = _scale_16_bit(image).convert("RGBA")
        except TextureImportError:
            raise
        except Exception as exc:
            raise TextureImportError(
                "Não foi possível decodificar a imagem. O arquivo pode estar corrompido."
            ) from exc

    return rgba, detected


def _store_original(image_bytes, detected_format, rgba, warnings):
    """Escolhe o que guardar como 'original' no projeto (ver docstring do módulo)."""

    native = _NATIVE_FORMATS.get(detected_format)

    if native and len(image_bytes) <= MAX_STORED_BYTES:
        return image_bytes, native

    has_alpha = rgba.getchannel("A").getextrema() != (255, 255)
    work = rgba if has_alpha else rgba.convert("RGB")
    data = _png_bytes(work)

    if len(data) <= MAX_STORED_BYTES:
        if not native:
            warnings.append("O original foi guardado como PNG (sem perdas) para abrir em qualquer computador.")
        return data, "png"

    # Ainda grande demais: reduz o ORIGINAL guardado (a conversão em cinza já foi feita no tamanho cheio).
    scale = 0.85
    while len(data) > MAX_STORED_BYTES and scale > 0.1:
        size = (max(1, int(work.width * scale)), max(1, int(work.height * scale)))
        data = _png_bytes(work.resize(size, Image.LANCZOS))
        scale *= 0.85

    warnings.append("O original era muito grande e foi reduzido para caber no projeto.")
    return data, "png"


def import_texture_bytes(image_bytes, filename=""):
    """
    Importa uma imagem (bytes de qualquer formato aceito) como textura.
    Levanta TextureImportError com mensagem pronta para o usuário.
    """

    if not image_bytes:
        raise TextureImportError("O arquivo está vazio.")

    rgba, detected = _decode(image_bytes)
    gray = to_grayscale(rgba)

    warnings = []
    original_bytes, original_format = _store_original(image_bytes, detected, rgba, warnings)

    return TextureImage(
        original_bytes=original_bytes,
        original_format=original_format,
        gray_bytes=_png_bytes(gray),
        width=gray.width,
        height=gray.height,
        source_name=os.path.basename(str(filename or "")),
        warnings=warnings,
    )


def import_texture_file(path):
    """Importa uma textura a partir de um arquivo do disco."""

    try:
        size = os.path.getsize(path)
    except OSError as exc:
        raise TextureImportError("Não foi possível ler o arquivo.") from exc

    if size > MAX_FILE_BYTES:
        raise TextureImportError("O arquivo é grande demais para ser importado.")

    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError as exc:
        raise TextureImportError("Não foi possível ler o arquivo.") from exc

    return import_texture_bytes(data, path)
