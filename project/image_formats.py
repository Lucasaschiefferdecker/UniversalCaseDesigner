"""
Formatos de imagem aceitos como foto de referência (sem Qt, só Pillow).

Além de PNG/JPG/BMP/WEBP, o programa abre AVIF, HEIC/HEIF, JPEG XL, TIFF, GIF, ICO, TGA, PSD e
outros formatos "peculiares". O Qt decodifica o que seu conjunto de plugins permite; todo o
resto cai para o Pillow (ver ui/image_utils.py). Para formatos que o Pillow só lê com um plugin,
os plugins opcionais são registrados aqui, se estiverem instalados:

    AVIF        Pillow >= 11.3 já lê AVIF sozinho; em versões antigas: pip install pillow-avif-plugin
    HEIC/HEIF   pip install pillow-heif        (o pillow-heif também lê AVIF)
    JPEG XL     pip install pillow-jxl-plugin

Tudo aqui é independente de PySide6, então é testável sem interface.
"""

import io
import os

from PIL import Image

# Extensões (minúsculas, com o ponto) que o seletor de arquivos e o arrastar-e-soltar aceitam.
SUPPORTED_EXTENSIONS = (
    ".png", ".apng",
    ".jpg", ".jpeg", ".jpe", ".jfif",
    ".bmp", ".dib",
    ".webp",
    ".avif", ".avifs",
    ".heic", ".heif", ".hif",
    ".jxl",
    ".tif", ".tiff",
    ".gif",
    ".ico",
    ".tga",
    ".ppm", ".pgm", ".pbm", ".pnm",
    ".dds",
    ".qoi",
    ".psd",
    ".pcx",
)

# Dica de instalação por extensão, mostrada quando a imagem não pôde ser decodificada.
_PLUGIN_HINTS = {
    ".avif": "AVIF: atualize o Pillow (pip install -U Pillow, versão 11.3 ou mais nova) "
             "ou instale pip install pillow-avif-plugin",
    ".avifs": "AVIF: atualize o Pillow (pip install -U Pillow, versão 11.3 ou mais nova) "
              "ou instale pip install pillow-avif-plugin",
    ".heic": "HEIC/HEIF: instale pip install pillow-heif",
    ".heif": "HEIC/HEIF: instale pip install pillow-heif",
    ".hif": "HEIC/HEIF: instale pip install pillow-heif",
    ".jxl": "JPEG XL: instale pip install pillow-jxl-plugin",
}

_plugins_registered = False


def register_optional_plugins():
    """Registra (uma única vez) os plugins opcionais do Pillow que estiverem instalados."""

    global _plugins_registered

    if _plugins_registered:
        return

    _plugins_registered = True

    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except Exception:       # não instalado, ou sem suporte nesta plataforma
        pass

    for module_name in ("pillow_avif", "pillow_jxl"):
        try:
            __import__(module_name)
        except Exception:
            pass

    try:
        Image.init()        # carrega todos os plugins nativos (inclui AVIF no Pillow >= 11.3)
    except Exception:
        pass


def is_supported_filename(filename):
    """O nome do arquivo tem uma extensão de imagem aceita?"""

    return str(filename).lower().endswith(SUPPORTED_EXTENSIONS)


def dialog_filter():
    """Filtro do QFileDialog: todas as imagens aceitas + 'todos os arquivos'."""

    patterns = " ".join(f"*{ext}" for ext in SUPPORTED_EXTENSIONS)

    return f"Imagens ({patterns});;Todos os arquivos (*)"


def decode_hint(filename):
    """Texto de ajuda para uma imagem que não abriu (formato que pede plugin), ou ''."""

    extension = os.path.splitext(str(filename))[1].lower()

    return _PLUGIN_HINTS.get(extension, "")


def _scale_16_bit(image):
    """Imagens de 16 bits por canal (ex.: TIFF) -> 8 bits, sem saturar tudo em branco."""

    if image.mode in ("I;16", "I;16L", "I;16B", "I;16N"):
        return image.point(lambda value: value / 256.0).convert("L")

    if image.mode == "I":
        return image.point(lambda value: value / 256.0).convert("L")

    return image


def open_rgba(image_bytes):
    """
    Decodifica bytes de uma imagem de qualquer formato aceito para um PIL.Image RGBA (8 bits).
    Em imagens com vários quadros (GIF animado, TIFF de várias páginas, ICO) usa o primeiro.
    Levanta exceção se o formato não puder ser lido.
    """

    register_optional_plugins()

    with Image.open(io.BytesIO(image_bytes)) as pil_image:

        pil_image.seek(0)
        pil_image.load()

        return _scale_16_bit(pil_image).convert("RGBA")
