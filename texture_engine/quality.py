"""
Qualidade geométrica da texturização (sem Qt).

0_28_9 - PRECISÃO EM VEZ DE TAMANHO FIXO. A qualidade agora é a capacidade da malha de representar o mapa de alturas
dentro de uma tolerância, com uma densidade de referência de faces por pixel (política completa em
texture_engine/precision.py):

  Econômico 1 · Baixo 2 · Médio 3 · Alto 4 · Ultra 5 faces/pixel  -> alvos de densidade (resolução ORIGINAL da imagem)
  Máximo    -> refina até convergir pela tolerância (sem teto de passes nem de qualidade; só limites de segurança)
  Limitado  -> o usuário define o tamanho mínimo de pixel (mm); o mapa é REDUZIDO por média de área antes da escultura

Os limites de triângulos/RAM/tempo são SEGURANÇA, não predefinições de qualidade. As predefinições e os modos
automáticos antigos continuam sendo lidos (`precision.LEGACY`): as que eram "detalhe mínimo em mm" viram Limitado com o
mesmo detalhe, então um projeto salvo antes continua dando o mesmo resultado.
"""

import numpy as np

from texture_engine import precision as prec
from texture_engine.apply import ENGINE_MIN_DETAIL_MM, MIN_DETAIL_MM, estimate_triangles, plan_edge_length
from texture_engine.precision import LABELS, MODES

DEFAULT_QUALITY = prec.DEFAULT_MODE
DEFAULT_DETAIL_MM = prec.DEFAULT_LIMITED_MM
MIN_TRIANGLES = prec.MIN_SAFETY_TRIANGLES
MAX_TRIANGLES = prec.UNLIMITED_TRIANGLES
DEFAULT_MAX_TRIANGLES = prec.UNLIMITED_TRIANGLES   # 0_28_9: sem limite de triângulos (RAM que faltar vai para o disco)
MAX_DETAIL_MM = prec.LIMITED_MAX_MM
MIN_LIMITED_MM = prec.LIMITED_MIN_MM
SECONDS_PER_MILLION = 30.0         # medido com a malha adaptativa completa (2 núcleos); mais núcleos = menos
ADAPTIVE_FILL = 0.35               # fração típica da malha uniforme que o refino adaptativo realmente usa (medido: 0,2 a 0,5)
SPECTRUM_WINDOW = 1024             # a análise usa janelas de no máximo 1024 x 1024 pixels (rápida, mesmo em imagens enormes)
SPECTRUM_BINS = 256

IMAGE_AWARE_MODES = prec.DENSITY_MODES + (prec.MAXIMUM,)   # modos cuja malha depende da imagem (densidade/erro)


def sanitize_quality(data):
    """
    Devolve {"quality", "detail_mm", "max_triangles"} válido.
      quality: um modo de precision.MODES (ids antigos são convertidos; ausente/inválido = padrão);
      detail_mm: tamanho mínimo de pixel do modo Limitado (ids antigos de predefinição trazem o detalhe de antes);
      max_triangles: sempre ilimitado (campo mantido só por compatibilidade com projetos salvos; valores antigos são ignorados).
    """

    data = data if isinstance(data, dict) else {}
    raw = data.get("quality")
    mode, legacy_detail = prec.normalize_mode(raw if isinstance(raw, str) else None)
    try:
        detail = float(data.get("detail_mm"))
        if not MIN_LIMITED_MM <= detail <= MAX_DETAIL_MM:
            raise ValueError
    except (TypeError, ValueError):
        detail = DEFAULT_DETAIL_MM
    if legacy_detail is not None:
        detail = legacy_detail                     # predefinição antiga: o detalhe fixo de antes
    limit = DEFAULT_MAX_TRIANGLES        # o campo antigo é lido e IGNORADO: não há mais teto de triângulos
    return {"quality": mode, "detail_mm": round(detail, 3), "max_triangles": limit}


def is_auto(settings):
    """True se a malha depende da imagem (modos por densidade e Máximo); Limitado usa um tamanho fixo em mm."""

    return sanitize_quality(settings)["quality"] in IMAGE_AWARE_MODES


def is_limited(settings):
    return sanitize_quality(settings)["quality"] == prec.LIMITED



def resolve_quality(settings, image=None, tile_mm=None, area_mm2=None, base_triangles=0, plan=None):
    """
    (aresta-alvo/detalhe em mm, limite de segurança de triângulos) efetivos.
      Limitado: (tamanho mínimo pedido, limite de segurança).
      Densidade/Máximo: com `image` (mapa de alturas em mm) e `tile_mm`, a aresta-alvo do modo para aquela imagem;
      sem eles, o detalhe padrão. Se `plan` for um dict, recebe o plano de precisão (precision.make_plan).
    O limite de segurança NÃO tem relação com a qualidade: só impede travar o computador.
    """

    q = sanitize_quality(settings)
    limit = int(q["max_triangles"])
    if q["quality"] == prec.LIMITED:
        if plan is not None and image is not None and tile_mm:
            reduced, _info = prec.downscale_for_limit(image, tile_mm, q["detail_mm"])
            plan.update(prec.make_plan(q["quality"], reduced, tile_mm, limit, q["detail_mm"]))
        return q["detail_mm"], limit
    if image is not None and tile_mm:
        result = prec.make_plan(q["quality"], image, tile_mm, limit)
        if plan is not None:
            plan.update(result)
        return result["target_edge_mm"], limit
    return DEFAULT_DETAIL_MM, limit


# ---------------------------------------------------------------------------
# Análise do detalhe real da imagem (espectro)
# ---------------------------------------------------------------------------

def _windows(array, size=SPECTRUM_WINDOW):
    """Até 5 janelas (centro e cantos) de no máximo size x size; a imagem inteira se ela cabe numa só."""

    h, w = array.shape
    if h <= size and w <= size:
        return [array]
    ys = sorted({0, max(0, (h - size) // 2), max(0, h - size)}) if h > size else [0]
    xs = sorted({0, max(0, (w - size) // 2), max(0, w - size)}) if w > size else [0]
    spots = [(ys[len(ys) // 2], xs[len(xs) // 2])]
    spots += [(y, x) for y in (ys[0], ys[-1]) for x in (xs[0], xs[-1])]
    seen, out = set(), []
    for y, x in spots:
        if (y, x) not in seen:
            seen.add((y, x))
            out.append(array[y:y + size, x:x + size])
    return out


def detail_cutoff(image, coverage):
    """
    Frequência espacial de corte (ciclos por pixel, 0 a 0,5) abaixo da qual está a fração `coverage` da energia da
    imagem (sem a média). Imagem nítida ou com ruído: perto de 0,5 (detalhe de 1 pixel). Imagem ampliada ou borrada:
    bem menor (o detalhe real tem vários pixels). Imagem lisa/constante: 0.
    """

    a = np.asarray(image, dtype=np.float64)
    if a.ndim != 2 or min(a.shape) < 8:
        return 0.5
    power = np.zeros(SPECTRUM_BINS + 1)
    for part in _windows(a):
        part = part - part.mean()
        h, w = part.shape
        spec = np.abs(np.fft.fft2(part * np.hanning(h)[:, None] * np.hanning(w)[None, :])) ** 2
        radius = np.hypot(np.fft.fftfreq(w)[None, :], np.fft.fftfreq(h)[:, None])
        index = np.minimum((radius / 0.5 * SPECTRUM_BINS).astype(np.int64), SPECTRUM_BINS)
        power += np.bincount(index.ravel(), weights=spec.ravel(), minlength=SPECTRUM_BINS + 1)
    total = float(power.sum())
    if total <= 1e-12:
        return 0.0
    cumulative = np.cumsum(power) / total
    k = int(np.searchsorted(cumulative, float(coverage)))
    return min(0.5, (k + 1) / float(SPECTRUM_BINS) * 0.5)


def outer_area_mm2(outer, regions=None):
    """
    Área aproximada das regiões escolhidas (ordem de grandeza para a estimativa). regions=None = todas as externas.
    """

    w, h = float(outer["width"]), float(outer["height"])
    t = float(outer["z_max"]) - float(outer["z_min"])
    perimeter = 2.0 * (w + h)
    per_region = {
        "back_outer": w * h, "walls_outer": perimeter * t, "lip_outer": perimeter * 1.0,
        "edge_back_outer": perimeter * 1.5, "edge_lip_outer": perimeter * 1.5, "edge_floor_inner": perimeter * 1.5,
        "floor_inner": w * h, "walls_inner": perimeter * t * 0.9, "lip_inner": perimeter * 1.0,
        "corners_outer": 0.0, "lip_under": perimeter * 0.8, "lip_bevel": perimeter * 0.6, "lip_recess": perimeter * 0.8,
    }
    if regions is None:
        regions = ("back_outer", "walls_outer", "lip_outer")
    return max(1.0, sum(per_region.get(name, 0.0) for name in regions))


def estimate_job(outer, tile_mm, image_width_px, settings, image=None, base_triangles=0):
    """
    Estimativa ANTES de processar: aresta-alvo, triângulos, tempo (s) e se o limite de segurança vai alterar a malha.
    `image` (mapa de alturas em mm) deixa a estimativa usar a tolerância e o ruído reais; sem ela vale só a densidade.
    O número de triângulos é um TETO (malha uniforme na aresta-alvo); a malha adaptativa costuma usar bem menos
    (ADAPTIVE_FILL) porque regiões planas não são subdivididas. Chaves: edge_mm, wanted_mm, triangles, seconds, limited,
    image_reduced, limit, mode, faces_per_pixel, upper_bound, auto (plano de precisão ou None).
    """

    q = sanitize_quality(settings)
    mode, limit = q["quality"], int(q["max_triangles"])
    area = outer_area_mm2(outer, (settings or {}).get("regions"))
    pixel = float(tile_mm) / max(1, int(image_width_px))
    plan = None
    image_reduced = False
    if mode == prec.LIMITED:
        pixel_used = max(pixel, q["detail_mm"])
        image_reduced = pixel < q["detail_mm"] * 0.999
        wanted = max(prec.edge_for_density(pixel_used, prec.LIMITED_FACES_PER_PIXEL), ENGINE_MIN_DETAIL_MM)
        fpp = prec.LIMITED_FACES_PER_PIXEL
        if image is not None:
            reduced, _info = prec.downscale_for_limit(image, tile_mm, q["detail_mm"])
            plan = prec.make_plan(mode, reduced, tile_mm, limit, q["detail_mm"])
    else:
        floor = max(pixel * prec.FLOOR_PIXEL_FRACTION, ENGINE_MIN_DETAIL_MM)
        fpp = None if mode == prec.MAXIMUM else prec.FACES_PER_PIXEL[mode]
        wanted = floor if mode == prec.MAXIMUM else max(prec.edge_for_density(pixel, fpp), floor)
        if image is not None:
            plan = prec.make_plan(mode, image, tile_mm, limit)
            wanted = plan["target_edge_mm"]
    upper = estimate_triangles(area, wanted, regular=True)
    budget = max(1, limit - int(base_triangles))
    edge = plan_edge_length(area, wanted, budget, regular=True, floor=ENGINE_MIN_DETAIL_MM)
    triangles = int(min(upper * ADAPTIVE_FILL, budget))
    return {
        "mode": mode, "faces_per_pixel": fpp, "edge_mm": edge, "wanted_mm": wanted, "triangles": triangles,
        "upper_bound": int(min(upper, budget)), "seconds": triangles / 1e6 * SECONDS_PER_MILLION,
        "limited": edge > wanted * 1.001, "image_reduced": bool(image_reduced), "limit": limit, "auto": plan,
    }


# ---------------------------------------------------------------------------
# Aviso de espessura mínima (0_43_0, sem Qt)
# ---------------------------------------------------------------------------

def thickness_warning(depth_mm, depression_fraction, wall_mm, min_thickness_mm):
    """
    Texto de aviso (ou None) sobre as depressões da textura versus a espessura mínima de impressão.

    O motor limita as depressões a `parede - espessura mínima` (texture_engine/case_hook.py). Se a textura pede
    depressão maior que esse limite, ela será cortada na exportação; se o limite é 0, não haverá depressão alguma.
    `depression_fraction` (0 a 1) = parte da imagem que vira depressão.
    """

    try:
        depth = float(depth_mm)
        wall = float(wall_mm)
        minimum = float(min_thickness_mm)
        fraction = float(depression_fraction)
    except (TypeError, ValueError):
        return None
    if depth <= 0.0 or fraction <= 0.0 or wall <= 0.0:
        return None
    allowed = max(0.0, wall - minimum)
    if allowed >= depth - 1e-9:
        return None
    if allowed <= 1e-9:
        return (
            "Aviso: a espessura mínima de impressão (%.2f mm) é igual ou maior que a parede (%.2f mm); as depressões "
            "da textura não serão feitas (só o relevo para fora)." % (minimum, wall)
        )
    return (
        "Aviso: a textura pede depressão de até %.2f mm, mas a parede (%.2f mm) menos a espessura mínima (%.2f mm) "
        "deixa só %.2f mm; as depressões serão limitadas a esse valor." % (depth, wall, minimum, allowed)
    )
