"""
Edição NÃO destrutiva da textura (Etapa 2): os parâmetros ficam no projeto e a imagem final é recalculada
a partir da escala de cinza importada. Assim dá para desfazer qualquer edição sem perder a imagem.

Ordem de aplicação (fixa, para o resultado ser previsível):
    recortar -> espelhar -> redimensionar -> brilho/contraste -> inverter cores -> girar -> repetir (tile)

- Recortar: margens em % (esquerda, topo, direita, base) removidas da imagem.
- Girar: qualquer ângulo, sentido horário; os cantos que surgem ficam em cinza NEUTRO (128 = sem relevo).
- Brilho/contraste: -100..100, pivô no cinza médio (o neutro continua neutro quando só o contraste muda).
- Repetir: X x Y cópias lado a lado (limitado para a imagem não passar de MAX_FINAL_PIXELS).
- Zoom: só da visualização (múltiplo do "ajustar à janela"); guardado no projeto, não altera a imagem.
"""

import math

from PIL import Image, ImageOps

NEUTRAL = 128
MAX_FINAL_PIXELS = 40_000_000

DEFAULT_EDITS = {
    "invert": False,
    "flip_h": False,
    "flip_v": False,
    "rotate": 0.0,                 # graus, horário, em (-180, 180]
    "crop": [0.0, 0.0, 0.0, 0.0],  # margens % esquerda, topo, direita, base
    "brightness": 0,               # -100..100
    "contrast": 0,                 # -100..100
    "resize_pct": 100,             # 5..400
    "tile_x": 1,                   # 1..16
    "tile_y": 1,
    "zoom": 1.0,                   # 0.25..8 (só visualização)
}


def _num(value, default, low, high, integer=False):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    number = max(low, min(high, number))
    return int(round(number)) if integer else number


def normalize_angle(angle):
    angle = ((float(angle) + 180.0) % 360.0) - 180.0
    return 180.0 if angle == -180.0 else angle


def sanitize_edits(data):
    """Sempre devolve um dict completo e válido (campo ruim ou ausente -> padrão)."""

    data = data if isinstance(data, dict) else {}
    result = {
        "invert": bool(data.get("invert", False)),
        "flip_h": bool(data.get("flip_h", False)),
        "flip_v": bool(data.get("flip_v", False)),
        "rotate": round(normalize_angle(_num(data.get("rotate"), 0.0, -3600.0, 3600.0)), 2),
        "brightness": _num(data.get("brightness"), 0, -100, 100, True),
        "contrast": _num(data.get("contrast"), 0, -100, 100, True),
        "resize_pct": _num(data.get("resize_pct"), 100, 5, 400, True),
        "tile_x": _num(data.get("tile_x"), 1, 1, 16, True),
        "tile_y": _num(data.get("tile_y"), 1, 1, 16, True),
        "zoom": round(_num(data.get("zoom"), 1.0, 0.25, 8.0), 3),
    }

    crop = data.get("crop")
    margins = [0.0, 0.0, 0.0, 0.0]
    if isinstance(crop, (list, tuple)) and len(crop) == 4:
        margins = [round(_num(value, 0.0, 0.0, 90.0), 2) for value in crop]
    # Sempre sobra imagem: no máximo 95% removidos por eixo.
    for first, second in ((0, 2), (1, 3)):
        total = margins[first] + margins[second]
        if total > 95.0:
            factor = 95.0 / total
            margins[first] = round(margins[first] * factor, 2)
            margins[second] = round(margins[second] * factor, 2)
    result["crop"] = margins

    return result


def is_default(edits):
    clean = sanitize_edits(edits)
    return all(clean[key] == value for key, value in DEFAULT_EDITS.items() if key != "zoom")


def _crop_box(width, height, margins):
    left, top, right, bottom = margins
    x0 = int(round(width * left / 100.0))
    x1 = width - int(round(width * right / 100.0))
    y0 = int(round(height * top / 100.0))
    y1 = height - int(round(height * bottom / 100.0))
    x1 = max(x1, x0 + 1)
    y1 = max(y1, y0 + 1)
    return x0, y0, min(x1, width), min(y1, height)


def _clamp_tiles(width, height, tile_x, tile_y):
    while tile_x * tile_y * width * height > MAX_FINAL_PIXELS and (tile_x > 1 or tile_y > 1):
        if tile_x >= tile_y and tile_x > 1:
            tile_x -= 1
        else:
            tile_y -= 1
    return tile_x, tile_y


def _resized_size(width, height, pct):
    scale = pct / 100.0
    new_w, new_h = max(1, round(width * scale)), max(1, round(height * scale))
    if new_w * new_h > MAX_FINAL_PIXELS:
        shrink = math.sqrt(MAX_FINAL_PIXELS / float(new_w * new_h))
        new_w, new_h = max(1, int(new_w * shrink)), max(1, int(new_h * shrink))
    return new_w, new_h


def edited_size(edits, width, height):
    """Tamanho final (px) sem processar a imagem. Exato, exceto em giros que não são múltiplos de 90 (±1 px)."""

    e = sanitize_edits(edits)
    x0, y0, x1, y1 = _crop_box(width, height, e["crop"])
    w, h = x1 - x0, y1 - y0
    w, h = _resized_size(w, h, e["resize_pct"])

    angle = e["rotate"]
    if angle in (90.0, -90.0):
        w, h = h, w
    elif angle not in (0.0, 180.0):
        rad = math.radians(angle)
        w, h = (
            int(math.ceil(abs(w * math.cos(rad)) + abs(h * math.sin(rad)))),
            int(math.ceil(abs(w * math.sin(rad)) + abs(h * math.cos(rad)))),
        )

    tx, ty = _clamp_tiles(w, h, e["tile_x"], e["tile_y"])
    return w * tx, h * ty


def _tone_lut(brightness, contrast):
    factor = 1.0 + contrast / 25.0 if contrast >= 0 else 1.0 + contrast / 100.0
    shift = brightness * 2.55
    lut = []
    for value in range(256):
        out = (value - NEUTRAL) * factor + NEUTRAL + shift
        lut.append(int(max(0, min(255, round(out)))))
    return lut


def apply_edits(gray, edits):
    """PIL 'L' + edições -> PIL 'L' final. Não altera a imagem recebida."""

    e = sanitize_edits(edits)
    image = gray if gray.mode == "L" else gray.convert("L")

    box = _crop_box(image.width, image.height, e["crop"])
    if box != (0, 0, image.width, image.height):
        image = image.crop(box)

    if e["flip_h"]:
        image = ImageOps.mirror(image)
    if e["flip_v"]:
        image = ImageOps.flip(image)

    if e["resize_pct"] != 100:
        size = _resized_size(image.width, image.height, e["resize_pct"])
        if size != image.size:
            image = image.resize(size, Image.LANCZOS if size[0] < image.width else Image.BICUBIC)

    if e["brightness"] or e["contrast"]:
        image = image.point(_tone_lut(e["brightness"], e["contrast"]))

    if e["invert"]:
        image = ImageOps.invert(image)

    angle = e["rotate"]
    if angle == 90.0:
        image = image.transpose(Image.ROTATE_270)          # horário
    elif angle == -90.0:
        image = image.transpose(Image.ROTATE_90)
    elif angle == 180.0:
        image = image.transpose(Image.ROTATE_180)
    elif angle != 0.0:
        image = image.rotate(-angle, resample=Image.BICUBIC, expand=True, fillcolor=NEUTRAL)

    tx, ty = _clamp_tiles(image.width, image.height, e["tile_x"], e["tile_y"])
    if tx > 1 or ty > 1:
        tiled = Image.new("L", (image.width * tx, image.height * ty))
        for ix in range(tx):
            for iy in range(ty):
                tiled.paste(image, (ix * image.width, iy * image.height))
        image = tiled

    return image if image is not gray else image.copy()


def render_preview(gray, edits, max_side=1280):
    """
    Versão leve das edições para a visualização: reduz a imagem ANTES de aplicar, de modo que o resultado
    caiba em `max_side`. Ignora "redimensionar" (só muda a resolução, não o aspecto). Rápido mesmo com 8K.
    """

    e = sanitize_edits(edits)
    e["resize_pct"] = 100
    final_w, final_h = edited_size(e, gray.width, gray.height)
    scale = min(1.0, max_side / float(max(final_w, final_h, 1)))

    source = gray
    if scale < 1.0:
        source = gray.resize(
            (max(1, int(gray.width * scale)), max(1, int(gray.height * scale))), Image.LANCZOS
        )

    return apply_edits(source, e)
