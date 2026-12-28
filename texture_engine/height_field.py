"""
Mapa de altura do motor direto (sem Qt, numpy + scipy.ndimage).

    prepare_map(depth, tile_mm, settings)  -> (mapa float64 pronto, plano, info)
    HeightField(depth, tile_mm, step_px)   -> altura h(p, n) nos vértices (a MESMA função triplanar de hoje)

PREPARO (documento ATUALIZACAO_TESTE_MOTOR_PARAMETRICO, seções 6 e 8), nesta ordem:
  1. NaN/inf viram 0 (precision.validate_height); modo Limitado reduz o mapa (precision.downscale_for_limit);
  2. reamostra para largura potência de 2 (a instanciação de ladrilhos exige período múltiplo do ladrilho) mantendo o pixel
     QUADRADO e o tamanho físico da imagem (a altura vira round(H * W'/W): o aspecto da textura não muda);
  3. plano de precisão (precision.make_plan) calculado com o mapa CRU. A suavização Baixa/Média/Alta não passa por aqui:
     ela age depois, sobre os vértices da malha (texture_engine/mesh_melt.py).
"""

import math

import numpy as np

from texture_engine import precision as prec
from texture_engine.quality import sanitize_quality

MIN_SIDE_PX = 8                 # menor largura do mapa depois da reamostragem


# ---------------------------------------------------------------------------
# Reamostragem para potência de 2
# ---------------------------------------------------------------------------

# 0_29_4: a grade da malha nunca é mais fina que ENGINE_FLOOR_MM (0,02 mm), então um pixel de até metade disso (Nyquist) já tem
# toda a informação que a malha consegue usar. Ampliar uma foto 3000 px (pixel 0,01 mm) para 4096 px só somava 87 % de pixels
# para suavizar, mapear e ler, sem mudar a malha: medido, a preparação do mapa levava 40 s dos 43 s do teste.
FINE_PIXEL_MM = prec.ENGINE_FLOOR_MM / 2.0


def nearest_pow2(n, fine_source=False):
    """
    Potência de 2 mais próxima de n NA ESCALA LOGARÍTMICA (1000 -> 1024, 1500 -> 2048), no mínimo MIN_SIDE_PX.
    `fine_source` (o pixel da fonte já é FINO, ver FINE_PIXEL_MM): nunca sobe, escolhe a potência de 2 de baixo (3000 -> 2048).
    """
    n = max(1, int(n))
    if fine_source:
        return int(max(MIN_SIDE_PX, 2 ** int(math.floor(math.log2(n)))))
    return int(max(MIN_SIDE_PX, 2 ** int(round(math.log2(n)))))


def is_pow2(n):
    n = int(n)
    return n >= 1 and (n & (n - 1)) == 0


def resample_to_pow2(depth, tile_mm=None):
    """
    (mapa reamostrado, mudou?). Largura -> potência de 2; altura -> round(H * W'/W) (pixel quadrado, mesmo tamanho físico).
    Com `tile_mm` e pixel de origem já fino (<= FINE_PIXEL_MM) a largura nunca sobe: vai para a potência de 2 de baixo.
    Reduz por média de área (sem overshoot) e amplia por spline cúbica com repetição, limitada ao mínimo/máximo da fonte.
    """
    a = np.asarray(depth, dtype=np.float64)
    h, w = a.shape
    fine = tile_mm is not None and float(tile_mm) / max(1, w) <= FINE_PIXEL_MM
    new_w = nearest_pow2(w, fine) if not is_pow2(w) or w < MIN_SIDE_PX else w
    new_h = h if new_w == w else max(1, int(round(h * new_w / float(w))))
    if is_pow2(h) and new_w == w:
        return a, False
    if (new_h, new_w) == (h, w):
        return a, False
    lo, hi = float(a.min()), float(a.max())
    out = prec.area_resample(a, min(h, new_h), min(w, new_w))
    if out.shape != (new_h, new_w):
        from scipy import ndimage
        factors = (new_h / float(out.shape[0]), new_w / float(out.shape[1]))
        out = ndimage.zoom(out, factors, order=3, mode="grid-wrap", grid_mode=True)
        if out.shape != (new_h, new_w):                                   # arredondamento do zoom: ajusta a borda
            fixed = np.empty((new_h, new_w), dtype=np.float64)
            hh, ww = min(new_h, out.shape[0]), min(new_w, out.shape[1])
            fixed[:hh, :ww] = out[:hh, :ww]
            if hh < new_h:
                fixed[hh:, :ww] = out[hh - 1:hh, :ww]
            if ww < new_w:
                fixed[:, ww:] = fixed[:, ww - 1:ww]
            out = fixed
    return np.clip(out, lo, hi), True


# ---------------------------------------------------------------------------
# Preparo completo
# ---------------------------------------------------------------------------

def prepare_map(depth, tile_mm, settings):
    """
    Mapa de altura final do motor + plano de precisão. `depth` = (H, W) em mm (linha 0 = topo da imagem).
    Devolve (mapa float64, plano, info). info: resampled (bool), shape, pixel_mm, mode, log (lista de str).
    """
    log = []
    a, bad = prec.validate_height(depth)
    if bad:
        log.append("%d pixel(s) inválido(s) viraram 0" % bad)
    a = np.asarray(a, dtype=np.float64)
    quality = sanitize_quality(settings)
    mode, _legacy = prec.normalize_mode(quality["quality"])
    tile_mm = float(tile_mm)
    limited_mm = None
    if mode == prec.LIMITED:
        limited_mm = float(quality["detail_mm"])
        a, limit_info = prec.downscale_for_limit(a, tile_mm, limited_mm)
        if limit_info.get("reduced"):
            log.append("modo Limitado: mapa reduzido de %dx%d para %dx%d px" % (
                limit_info["pixels_before"][0], limit_info["pixels_before"][1],
                limit_info["pixels_after"][0], limit_info["pixels_after"][1]))
    before = a.shape
    a, resampled = resample_to_pow2(a, tile_mm)
    if resampled:
        log.append("mapa reamostrado de %dx%d para %dx%d px (a instanciação de ladrilhos exige largura potência de 2)" % (
            before[1], before[0], a.shape[1], a.shape[0]))
    pixel_mm = tile_mm / a.shape[1]
    plan = prec.make_plan(mode, a, tile_mm, limited_mm=limited_mm)
    info = {"resampled": bool(resampled), "shape": tuple(int(v) for v in a.shape), "pixel_mm": pixel_mm,
            "mode": mode, "log": log}
    return a, plan, info


def step_exponent(mode, pixel_mm):
    """
    Expoente m do passo da grade g = pixel * 2^m (seção 5.1): Qualidade (maximo) = -1 (meio pixel, piso de Nyquist do projeto);
    os demais modos, 0. Piso absoluto g >= ENGINE_FLOOR_MM: m sobe até cumprir.
    """
    m = -1 if mode == prec.MAXIMUM else 0
    while pixel_mm * (2.0 ** m) < prec.ENGINE_FLOOR_MM - 1e-12:
        m += 1
    return m


# ---------------------------------------------------------------------------
# Altura nos vértices
# ---------------------------------------------------------------------------

class HeightField:
    """
    Altura h(p, n) em cada ponto: a MESMA função triplanar do motor atual (apply.displacement_triplanar), com a pirâmide de
    médias (antialias.MipDepth) lida na escala `footprint_mm` da grade. Nas partes planas (normal igual a um eixo) os 3 pesos
    do triplanar viram (1, 0, 0) e a leitura cai no próprio pixel (sem interpolação), então o aspecto da textura não muda.
    """

    def __init__(self, depth, tile_mm, step_mm):
        from texture_engine import antialias
        self.depth = np.asarray(depth, dtype=np.float64)
        self.tile_mm = float(tile_mm)
        self.footprint_mm = float(step_mm)
        self.pixel_mm = self.tile_mm / self.depth.shape[1]
        self.mip = antialias.MipDepth(self.depth)

    def __call__(self, points, normals):
        from texture_engine import apply as ap
        points = np.asarray(points, dtype=np.float64)
        if not len(points):
            return np.zeros(0, dtype=np.float64)
        footprint = np.full(len(points), self.footprint_mm, dtype=np.float64)
        return ap.displacement_triplanar(points, normals, self.depth, self.tile_mm, footprint_mm=footprint, mip=self.mip)
