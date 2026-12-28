"""Versão atual do formato .ucdproj e migrações de conteúdo sem mudança de versão."""

import base64
import copy
import io
import logging

CURRENT_FORMAT_VERSION = 2

# Marca gravada em todo projeto salvo a partir da correção "base fixa":
# a origem (0, 0) de cada face é o ponto (0, 0) da CENA, e não mais o centro
# da imagem de referência. Projetos sem esta marca são migrados ao carregar
# (ver migrate_base_origin_to_scene_zero) — sem alterar o formato do arquivo,
# então arquivos antigos continuam abrindo e os novos continuam válidos.
BASE_ORIGIN_FIXED_KEY = "base_origin_fixed"

logger = logging.getLogger("UniversalCaseDesigner")


def _legacy_image_size_px(saved_image):
    """(largura, altura) em px da imagem embutida de uma face, ou None."""

    if not isinstance(saved_image, dict) or not saved_image.get("data"):
        return None

    try:
        from PIL import Image

        raw = saved_image["data"]
        if isinstance(raw, str):
            raw = base64.b64decode(raw)
        with Image.open(io.BytesIO(raw)) as pil_image:
            return float(pil_image.width), float(pil_image.height)
    except Exception:
        return None


def migrate_base_origin_to_scene_zero(data):
    """
    Projetos antigos tinham a base do aparelho (origem u=0, v=0 de cada
    face) ancorada no CENTRO DA IMAGEM de referência, enquanto os objetos
    ficavam em coordenadas absolutas de cena. Mover/escalar a imagem
    arrastava a base (e as medidas exportadas) sem mover os objetos.

    Agora a origem é sempre (0, 0) da cena. Para o projeto antigo ficar
    IDÊNTICO ao que o usuário via, cada face com imagem é deslocada pelo
    seu centro antigo (ox, oy): objetos e imagem andam (-ox, -oy) juntos,
    preservando a posição relativa entre base, objetos e imagem.

    Devolve um novo dict; o original não é alterado. Projetos já marcados
    com BASE_ORIGIN_FIXED_KEY são devolvidos como estão.
    """

    if not isinstance(data, dict) or data.get(BASE_ORIGIN_FIXED_KEY):
        return data

    data = copy.deepcopy(data)

    transforms = data.get("image_transforms")
    images = data.get("images")
    faces = data.get("faces")

    if isinstance(transforms, dict) and isinstance(images, dict):

        for face, transform in transforms.items():

            if not isinstance(transform, dict):
                continue

            size = _legacy_image_size_px(images.get(face))

            if size is None:
                continue

            scale = float(transform.get("scale", 1.0))
            ox = float(transform.get("x", 0.0)) + size[0] * scale / 2.0
            oy = float(transform.get("y", 0.0)) + size[1] * scale / 2.0

            transform["x"] = float(transform.get("x", 0.0)) - ox
            transform["y"] = float(transform.get("y", 0.0)) - oy

            if isinstance(faces, dict):
                for obj in faces.get(face, []) or []:
                    if isinstance(obj, dict):
                        obj["x"] = float(obj.get("x", 0.0)) - ox
                        obj["y"] = float(obj.get("y", 0.0)) - oy

            logger.info(
                "Face %s migrada para a base fixa em (0, 0): deslocamento (%.3f, %.3f).",
                face, -ox, -oy,
            )

    data[BASE_ORIGIN_FIXED_KEY] = True

    return data
