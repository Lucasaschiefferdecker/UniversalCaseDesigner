"""Validação estrutural antes de reconstruir objetos Qt."""
import base64
import re
import io
import math
import uuid
from geometry.constraints import validate_device_dimensions, clamp_corner_radius, clamp_image_scale
from project.migrations import CURRENT_FORMAT_VERSION
from objects.anchors import is_known_anchor
from sharing.ids import is_content_hash, is_uuid

# ----------------------------------------------------------
# Limites de importação (itens 1 e 8 da análise de segurança).
# Todo projeto pode vir da rede: nada aqui é confiável.
# ----------------------------------------------------------
MAX_TEXT_FIELD = 120            # name, brand, model, unit
MAX_DESCRIPTION = 2000
MAX_OBJECTS_PER_FACE = 500
MAX_OBJECTS_TOTAL = 2000
MAX_COORD = 10000.0            # |x|, |y| (unidades do projeto)
MAX_SIZE = 10000.0             # largura, altura, raio, raio_canto
MAX_DEPTH_MM = 1000.0          # profundidade_mm, tolerancia_mm
MAX_IMAGE_SIDE = 8192          # px por lado
MAX_IMAGE_PIXELS = 40_000_000  # px totais por imagem
MAX_IMAGE_BYTES = 8 * 1024 * 1024
KNOWN_UNITS = ("pixel", "mm", "cm", "in")

KNOWN_FACES = ("Traseira", "Inferior", "Superior", "Esquerda", "Direita")
KNOWN_TYPES = {"rectangle", "circle"}


def _number(value, path, allow_zero=True, limit=None):
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(float(value)):
        raise ValueError(f"Campo numérico inválido: {path}.")
    if not allow_zero and float(value) <= 0:
        raise ValueError(f"{path} deve ser maior que zero.")
    if limit is not None and abs(float(value)) > limit:
        raise ValueError(f"{path} fora da faixa permitida (máx. {limit:g}).")


def _text(value, path, max_len=MAX_TEXT_FIELD):
    """Texto opcional: tipo str, tamanho limitado e sem caracteres de controle."""
    if value is None:
        return
    if not isinstance(value, str) or len(value) > max_len:
        raise ValueError(f"Texto inválido ou longo demais: {path}.")
    if any(ord(c) < 32 and c not in "\n\t" for c in value):
        raise ValueError(f"Caracteres de controle não permitidos: {path}.")


def _check_image(raw_b64, face):
    """Confere tamanho e dimensões lendo só o cabeçalho (sem decodificar pixels)."""
    if len(raw_b64) > (MAX_IMAGE_BYTES * 4) // 3 + 8:
        raise ValueError(f"Imagem grande demais na face {face}.")
    try:
        blob = base64.b64decode(raw_b64, validate=True)
    except Exception as exc:
        raise ValueError(f"Imagem Base64 inválida na face {face}.") from exc
    if len(blob) > MAX_IMAGE_BYTES:
        raise ValueError(f"Imagem grande demais na face {face}.")
    try:
        from PIL import Image
        with Image.open(io.BytesIO(blob)) as im:  # lazy: lê só o cabeçalho
            width, height = im.size
    except ImportError:
        return
    except Exception as exc:
        raise ValueError(f"Imagem ilegível na face {face}.") from exc
    if width < 1 or height < 1 or width > MAX_IMAGE_SIDE or height > MAX_IMAGE_SIDE \
            or width * height > MAX_IMAGE_PIXELS:
        raise ValueError(f"Dimensões de imagem fora do limite na face {face}.")


def validate_texture_block(texture):
    """
    Bloco opcional "texture" do projeto (texture_engine/model.py). A escala de cinza precisa ser uma
    imagem legível dentro dos limites; o original só é conferido em tamanho/Base64 (pode ser um formato
    que este computador não decodifica).
    """
    if texture is None:
        return
    if not isinstance(texture, dict):
        raise ValueError("Textura do projeto inválida.")
    for key in ("edits", "settings"):
        if texture.get(key) is not None and not isinstance(texture.get(key), dict):
            raise ValueError(f"texture.{key} inválido.")
    _text(texture.get("source_name"), "texture.source_name")
    _text(texture.get("texture_id"), "texture.texture_id")
    ref = texture.get("system_texture")
    if ref is not None:
        # 0_28_18: textura do sistema salva só pelo id (a imagem vem do catálogo do programa ao abrir)
        if not isinstance(ref, str) or not re.fullmatch(r"[A-Za-z0-9_\-]{1,64}", ref):
            raise ValueError("Identificação da textura do sistema inválida.")
        if texture.get("gray") is None:
            return
    gray = texture.get("gray")
    if not isinstance(gray, dict) or not isinstance(gray.get("data"), str):
        raise ValueError("Imagem em escala de cinza da textura inválida.")
    _check_image(gray["data"], "da textura")
    original = texture.get("original")
    if original is not None:
        raw = original.get("data") if isinstance(original, dict) else None
        if not isinstance(raw, str) or len(raw) > (MAX_IMAGE_BYTES * 4) // 3 + 8:
            raise ValueError("Imagem original da textura inválida ou grande demais.")
        try:
            base64.b64decode(raw, validate=True)
        except Exception as exc:
            raise ValueError("Imagem original da textura em Base64 inválido.") from exc


SHARE_LINK_FIELDS = ("project_id", "version_id", "hash", "author_id", "title")


def validate_share_link(link):
    """
    Vínculo opcional entre um projeto aberto no editor e a publicação (pacote
    `ucd_share`) de onde ele veio ou que ele publicou por último (Fase 5):

        {"project_id": UUID, "version_id": UUID, "hash": SHA-256 hex,
         "author_id": UUID, "title": str (<= 120)}

    `None` = projeto sem vínculo. Levanta ValueError se estiver malformado.
    """
    if link is None:
        return None
    if not isinstance(link, dict):
        raise ValueError("Vínculo de compartilhamento inválido.")
    for key in ("project_id", "version_id", "author_id"):
        if not is_uuid(link.get(key)):
            raise ValueError(f"Vínculo de compartilhamento: campo {key} inválido.")
    if not is_content_hash(link.get("hash")):
        raise ValueError("Vínculo de compartilhamento: hash inválido.")
    title = link.get("title", "")
    if not isinstance(title, str) or len(title) > 120:
        raise ValueError("Vínculo de compartilhamento: título inválido.")
    return {key: link[key] if key != "title" else title for key in SHARE_LINK_FIELDS}


def validate_project_data(data):
    if not isinstance(data, dict):
        raise ValueError("O arquivo do projeto não contém um objeto JSON válido.")
    if data.get("format_version") != CURRENT_FORMAT_VERSION:
        raise ValueError(
            f"Formato do projeto incompatível (esperado versão {CURRENT_FORMAT_VERSION})."
        )
    # Textos que chegam a scripts, rótulos e arquivos: tipo e tamanho fixos.
    for key in ("name", "brand", "model"):
        _text(data.get(key), key)
    _text(data.get("description"), "description", MAX_DESCRIPTION)
    unit = data.get("unit")
    if unit is not None and (not isinstance(unit, str) or unit not in KNOWN_UNITS):
        raise ValueError("Unidade do projeto inválida.")
    faces = data.get("faces", {})
    if not isinstance(faces, dict):
        raise ValueError("Estrutura de faces inválida.")
    seen_ids = set()
    total_objects = 0
    for face in KNOWN_FACES:
        objects = faces.get(face, [])
        if not isinstance(objects, list):
            raise ValueError(f"Lista de objetos inválida na face {face}.")
        total_objects += len(objects)
        if len(objects) > MAX_OBJECTS_PER_FACE or total_objects > MAX_OBJECTS_TOTAL:
            raise ValueError("Objetos demais no projeto.")
        for index, obj in enumerate(objects):
            p = f"faces.{face}[{index}]"
            if not isinstance(obj, dict):
                raise ValueError(f"Objeto inválido em {p}.")
            if obj.get("tipo") not in KNOWN_TYPES:
                raise ValueError(f"Tipo de objeto inválido em {p}.")
            oid = obj.get("id")
            try:
                uuid.UUID(str(oid))
            except (ValueError, TypeError, AttributeError):
                raise ValueError(f"UUID inválido em {p}.")
            if oid in seen_ids:
                raise ValueError(f"UUID duplicado no projeto: {oid}.")
            seen_ids.add(oid)
            _number(obj.get("x", 0.0), p + ".x", limit=MAX_COORD)
            _number(obj.get("y", 0.0), p + ".y", limit=MAX_COORD)
            if obj["tipo"] == "rectangle":
                _number(obj.get("largura", 0.0), p + ".largura", False, MAX_SIZE)
                _number(obj.get("altura", 0.0), p + ".altura", False, MAX_SIZE)
                _number(obj.get("raio_canto", 0.0), p + ".raio_canto", limit=MAX_SIZE)
            else:
                _number(obj.get("raio", 0.0), p + ".raio", False, MAX_SIZE)
            # "papel" (object_role): qualquer string é aceita aqui,
            # mesmo que não exista mais em objects/roles.py — nesse
            # caso objects/factory.py já cai para DEFAULT_ROLE ao
            # reconstruir o objeto, sem quebrar o carregamento. Só
            # rejeitamos um tipo claramente errado (não-string).
            papel = obj.get("papel")
            if papel is not None and (not isinstance(papel, str) or len(papel) > 64):
                raise ValueError(f"Papel inválido em {p}.")
            # "anchor": ausência é aceitável (objects/factory.py cai
            # para DEFAULT_ANCHOR), mas um valor presente e
            # desconhecido é rejeitado, do mesmo jeito que já se
            # rejeita um "tipo" de objeto desconhecido.
            anchor = obj.get("anchor")
            if anchor is not None and (
                not isinstance(anchor, str) or not is_known_anchor(anchor)
            ):
                raise ValueError(f"Âncora desconhecida em {p}: {anchor!r}.")
            # "profundidade_mm": numérico quando presente, ou None
            # (None é válido — significa "não se aplica", ex.: furo
            # passante). Se vier como string/lista, hoje só quebra
            # mais tarde ao usar o valor; validar aqui evita isso.
            profundidade = obj.get("profundidade_mm")
            if profundidade is not None:
                _number(profundidade, p + ".profundidade_mm", limit=MAX_DEPTH_MM)
            # "tolerancia_mm": numérico quando presente.
            tolerancia = obj.get("tolerancia_mm")
            if tolerancia is not None:
                _number(tolerancia, p + ".tolerancia_mm", limit=MAX_DEPTH_MM)
            # "suavizacao_furo_mm": numérico >= 0 quando presente (None = global).
            suavizacao = obj.get("suavizacao_furo_mm")
            if suavizacao is not None:
                _number(suavizacao, p + ".suavizacao_furo_mm", limit=MAX_DEPTH_MM)
                if float(suavizacao) < 0:
                    raise ValueError(f"{p}.suavizacao_furo_mm não pode ser negativo.")
    device = data.get("device", {})
    if not isinstance(device, dict):
        raise ValueError("Dimensões do aparelho inválidas.")
    dims = [device.get(k, 0.0) for k in ("altura_mm", "largura_mm", "espessura_mm")]
    if any(float(v or 0) != 0 for v in dims):
        for k, v in zip(("altura_mm", "largura_mm", "espessura_mm"), dims):
            _number(v, f"device.{k}", limit=MAX_SIZE)
        validate_device_dimensions(*dims)
        clamp_corner_radius(device.get("raio_canto_mm", 0.0), dims[1], dims[0])
    # Borda interna em Z (opcional: ausente em projetos antigos). Só
    # valida tipo/faixa; o clamp fino acontece em Project.load_from_dict.
    for key, limit in (("angulo_borda_z_deg", 90.0), ("raio_borda_z_mm", MAX_SIZE)):
        if key in device and device[key] is not None:
            _number(device[key], f"device.{key}", limit=limit)
            if float(device[key]) < 0:
                raise ValueError(f"device.{key} não pode ser negativo.")
    transforms = data.get("image_transforms", {})
    if transforms is not None and not isinstance(transforms, dict):
        raise ValueError("Transformações de imagem inválidas.")
    for face, transform in (transforms or {}).items():
        if face not in KNOWN_FACES or not isinstance(transform, dict):
            raise ValueError("Transformação de imagem inválida.")
        _number(transform.get("x", 0.0), f"image_transforms.{face}.x", limit=MAX_COORD)
        _number(transform.get("y", 0.0), f"image_transforms.{face}.y", limit=MAX_COORD)
        clamp_image_scale(transform.get("scale", 1.0))
    images = data.get("images", {})
    if images is not None and not isinstance(images, dict):
        raise ValueError("Estrutura de imagens inválida.")
    for face, image in (images or {}).items():
        if face not in KNOWN_FACES or image is None:
            continue
        if isinstance(image, dict):
            raw = image.get("data")
            if not isinstance(raw, str):
                raise ValueError(f"Imagem inválida na face {face}.")
            _check_image(raw, face)
        elif isinstance(image, str):
            _check_image(image, face)
        else:
            raise ValueError(f"Imagem inválida na face {face}.")
    # Opcional (Fase 5): ausência = projeto sem vínculo; arquivos antigos seguem válidos.
    validate_share_link(data.get("share"))
    # Opcional (texturização): ausência = projeto sem textura.
    validate_texture_block(data.get("texture"))
    return data
