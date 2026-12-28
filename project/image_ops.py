"""
Operações sobre os bytes de uma imagem de referência (sem Qt, só Pillow).

Espelhar a imagem troca os PIXELS e devolve novos bytes: assim o projeto salvo, o Auto Save e
qualquer outro leitor da imagem enxergam o mesmo resultado, sem precisar de um "sinalizador de
espelho" em cada lugar. JPEG volta como JPEG (qualidade 95, sem subamostragem de cor); qualquer
outro formato volta como PNG (sem perdas).
"""

import io

from PIL import Image, ImageOps

from project.image_formats import open_rgba

_JPEG_NAMES = ("jpg", "jpeg", "jpe", "jfif")


def mirror_image_bytes(image_bytes, image_format=None, horizontal=True, vertical=False):
    """
    Espelha a imagem. `horizontal`: troca esquerda/direita; `vertical`: troca cima/baixo.

    Retorna (novos_bytes, formato) com o formato em minúsculas ("jpg" ou "png"). Se nenhum eixo
    for pedido, devolve a imagem recodificada sem alteração de pixels.
    """

    image = open_rgba(image_bytes)

    if horizontal:
        image = ImageOps.mirror(image)

    if vertical:
        image = ImageOps.flip(image)

    buffer = io.BytesIO()
    name = (image_format or "").lower().lstrip(".")

    if name in _JPEG_NAMES:
        image.convert("RGB").save(buffer, "JPEG", quality=95, subsampling=0, optimize=True)
        return buffer.getvalue(), "jpg"

    image.save(buffer, "PNG")

    return buffer.getvalue(), "png"
