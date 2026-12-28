"""
Utilidades para converter bytes crus de imagem (PNG, JPEG, BMP,
WEBP, AVIF, HEIC, TIFF...) em QPixmap.

Existe porque a imagem de referência de cada face passou a ser
guardada como bytes brutos dentro do próprio projeto (ver
Project.images em project/project.py), em vez de um caminho no
disco: tanto ao trocar de face quanto ao recuperar um Auto Save, o
que se tem em mãos são bytes, nunca um arquivo.

Usa o Pillow (já é dependência do projeto, ver requirements.txt)
como reforço além do QPixmap: o suporte a WEBP dos plugins de
imagem do Qt pode não estar disponível em toda instalação do
PySide6, mas o Pillow decodifica WEBP de forma confiável em
qualquer plataforma.
"""

from PySide6.QtGui import QImage, QPixmap

from project.image_formats import open_rgba


def pixmap_from_bytes(image_bytes):
    """
    Converte bytes crus de uma imagem (de qualquer formato
    suportado: PNG, JPEG, BMP, WEBP...) em um QPixmap.

    Primeiro tenta o carregador nativo do Qt (mais rápido, e
    suficiente para PNG/JPEG/BMP em qualquer instalação). Se
    falhar — por exemplo, WEBP sem o plugin de imagem do Qt
    disponível —, cai para o Pillow, que decodifica a imagem e a
    entrega ao Qt já como QImage (RGBA), sem precisar escrever
    nada em disco.

    Retorna um QPixmap nulo (isNull() == True) se nenhuma das duas
    abordagens conseguir decodificar os bytes.
    """

    if not image_bytes:

        return QPixmap()

    pixmap = QPixmap()

    if pixmap.loadFromData(image_bytes):

        return pixmap

    # ----------------------------------------------
    # Reforço via Pillow (cobre WEBP, AVIF, HEIC, JPEG XL, TIFF
    # de 16 bits e outros formatos que o Qt local não decodifique
    # nativamente; ver project/image_formats.py)
    # ----------------------------------------------

    try:

        pil_image = open_rgba(image_bytes)

        qimage = QImage(
            pil_image.tobytes("raw", "RGBA"),
            pil_image.width,
            pil_image.height,
            QImage.Format_RGBA8888
        )

        # .copy() desvincula o QImage do buffer de bytes do
        # Pillow (que sai de escopo ao fim da função), evitando
        # um QPixmap apontando para memória liberada.
        return QPixmap.fromImage(
            qimage.copy()
        )

    except Exception:

        return QPixmap()
