"""
0_28_13 - A interface e o projeto trabalham com TRÊS níveis automáticos (Essencial, Básico, Qualidade); ver a seção
"TRÊS PREDEFINIÇÕES AUTOMÁTICAS" mais abaixo. Os modos de faces/pixel e o Limitado seguem no motor (não aparecem mais na interface).

0_28_9 - POLÍTICA DE PRECISÃO da texturização (sem Qt, numpy puro).

A qualidade deixa de ser "um tamanho de aresta e um teto de triângulos" e passa a ser a capacidade da malha de
representar o mapa de profundidade dentro de uma TOLERÂNCIA, com uma densidade de referência de faces por pixel:

  modo        faces/pixel   tolerância (fração da profundidade)   passo máx. de altura por aresta
  Econômico   1             10 %                                  35 %
  Baixo       2              6 %                                  30 %
  Médio       3              4 %                                  25 %
  Alto        4              2,5 %                                20 %
  Ultra       5              1,5 %                                15 %
  Máximo      sem alvo       0,8 %                                10 %   (refina até convergir; sem teto de passes/qualidade)
  Limitado    1 aresta/pixel (2,3)  4 %                           25 %   (o mapa é REDUZIDO antes da escultura)

POLÍTICA DE PRECISÃO (documentada, vale para todos os modos)
  tolerância (mm) = max( fração do modo x profundidade máxima,
                         3 x ruído estimado da imagem (limitado a 50 % da profundidade),
                         meio nível de cinza (a quantização de 8 bits da própria imagem),
                         0,002 mm )
  - A tolerância é o erro de altura (mm) que a malha pode ter ao interpolar linearmente o mapa de alturas.
  - O ruído é estimado por análise de sinal (Laplaciano robusto, MAD): variação do tamanho de um pixel que não
    forma estrutura NÃO é perseguida pelo refinamento (é o que impede o refinamento explosivo em imagem ruidosa).
  - Nenhuma aresta fica menor que MEIO PIXEL da fonte de altura (Nyquist): abaixo disso a imagem não tem informação,
    então o Máximo converge sozinho sem "teto de passes" e sem inventar detalhe por interpolação.
  - Densidade de referência: a aresta-alvo de n faces por pixel é pixel x sqrt(2,309 / n) (triângulos equiláteros).
    É um alvo para as regiões com relevo: o refino local pode passar dele (até o piso) quando o erro ainda é alto
    (fator EXCEED_FACTOR x tolerância) e regiões planas NÃO são subdivididas.

SEM LIMITE DE MEMÓRIA NEM DE TRIÂNGULOS: o que não couber na RAM vai para o disco (memória secundária, texture_engine/memory.py)
em vez de reduzir a qualidade ou parar. Só restam como segurança o tempo máximo, a estagnação do erro e as passadas máximas
de última instância; atingido algum, o refino para de forma controlada, mantém o último resultado válido e informa o motivo.

COMPATIBILIDADE COM PROJETOS ANTIGOS: as predefinições antigas (Baixa/Média/Alta/Altíssima/Personalizada e os modos
automáticos) são lidas como o modo equivalente (`LEGACY`); as que eram "detalhe mínimo em mm" viram Limitado com o MESMO
detalhe, então o resultado de um projeto salvo não muda.
"""

import math

import numpy as np

# ---------------------------------------------------------------------------
# Modos
# ---------------------------------------------------------------------------

DENS_1, DENS_2, DENS_3, DENS_4, DENS_5 = "dens_1", "dens_2", "dens_3", "dens_4", "dens_5"
MAXIMUM = "maximo"
LIMITED = "limitado"
DENSITY_MODES = (DENS_1, DENS_2, DENS_3, DENS_4, DENS_5)
MODES = DENSITY_MODES + (MAXIMUM, LIMITED)

FACES_PER_PIXEL = {DENS_1: 1.0, DENS_2: 2.0, DENS_3: 3.0, DENS_4: 4.0, DENS_5: 5.0}
LABELS = {
    DENS_1: "Econômico (1 face/pixel)", DENS_2: "Baixo (2 faces/pixel)", DENS_3: "Médio (3 faces/pixel)",
    DENS_4: "Alto (4 faces/pixel)", DENS_5: "Ultra (5 faces/pixel)", MAXIMUM: "Máximo (adaptativo)",
    LIMITED: "Limitado (tamanho mínimo em mm)",
}

TOLERANCE_FRACTION = {DENS_1: 0.10, DENS_2: 0.06, DENS_3: 0.04, DENS_4: 0.025, DENS_5: 0.015, MAXIMUM: 0.008,
                      LIMITED: 0.04}
STEP_FRACTION = {DENS_1: 0.35, DENS_2: 0.30, DENS_3: 0.25, DENS_4: 0.20, DENS_5: 0.15, MAXIMUM: 0.10, LIMITED: 0.25}
EXCEED_FACTOR = {DENS_1: 3.0, DENS_2: 3.0, DENS_3: 3.0, DENS_4: 3.0, DENS_5: 3.0, MAXIMUM: 1.0, LIMITED: 3.0}

# Legado (projetos salvos antes de 0_28_9): id antigo -> (modo novo, detalhe em mm do Limitado ou None)
LEGACY = {
    "low": (LIMITED, 0.30), "medium": (LIMITED, 0.15), "high": (LIMITED, 0.08), "ultra": (LIMITED, 0.08),
    "custom": (LIMITED, None), "auto_quality": (MAXIMUM, None), "auto_needed": (DENS_2, None),
}

DEFAULT_MODE = LIMITED
DEFAULT_LIMITED_MM = 0.15              # o mesmo detalhe da antiga predefinição "Média" (padrão de antes)

EQUILATERAL_FACES = 4.0 / math.sqrt(3.0)   # triângulos por L^2 de área numa malha de equiláteros de aresta L (= 2,309)
LIMITED_FACES_PER_PIXEL = EQUILATERAL_FACES   # Limitado: 1 aresta por pixel do mapa JÁ reduzido (o que o motor antigo fazia)
FLOOR_PIXEL_FRACTION = 0.5             # nenhuma aresta abaixo de meio pixel da fonte de altura
ENGINE_FLOOR_MM = 0.02                 # piso absoluto (igual a texture_engine.apply.ENGINE_MIN_DETAIL_MM)
LIMITED_MIN_MM = 0.02
LIMITED_MAX_MM = 2.0
ABS_MIN_TOL_MM = 0.002
NOISE_TOL_FACTOR = 3.0                 # o erro contra uma fonte ruidosa nunca cai abaixo de ~3 desvios (picos do ruído)
NOISE_TOL_MAX_FRACTION = 0.5
GRAY_LEVELS = 127.5                    # níveis de cinza de cada lado do neutro
NOISE_WINDOW = 2048                    # a estimativa de ruído usa no máximo uma janela 2048 x 2048 (rápida em imagem enorme)

UNLIMITED_TRIANGLES = 10 ** 12          # 0_28_9: SEM limite de triângulos nem de memória (a RAM que faltar vai para o disco)
DEFAULT_SAFETY_TRIANGLES = UNLIMITED_TRIANGLES
MIN_SAFETY_TRIANGLES = 100_000
MAX_SAFETY_TRIANGLES = UNLIMITED_TRIANGLES
MAX_SECONDS_SAFETY = 3600.0            # tempo máximo do refino (só segurança)
HARD_PASS_LIMIT = 40                   # última instância: cada passada divide as arestas ao meio, então se chega no piso em ~8


# ---------------------------------------------------------------------------
# 0_28_13 - TRÊS PREDEFINIÇÕES AUTOMÁTICAS (é o que a interface mostra)
# ---------------------------------------------------------------------------
#
# Medido (mesma textura, tolerância do Médio mantida, só as faces/pixel mudando): 1 -> 3 faces/pixel mexe um pouco
# (p95 0,0246 -> 0,0188 mm); 3 -> 5 NÃO muda nada (823 mil contra 829 mil triângulos, p95 0,0188 contra 0,0186 mm).
# O que decide a qualidade é a TOLERÂNCIA (o p95 medido acompanha a tolerância de cada modo); as faces/pixel eram só um
# piso de tamanho e um número enganoso ("5 faces/pixel" não é "melhor": a malha é adaptativa). Por isso a interface
# deixa de oferecer faces/pixel e o tamanho mínimo em mm: tudo é automático, em três níveis. Eles NÃO são modos novos:
# são nomes para três modos que o motor já tinha (nada muda no refino), então projetos e testes continuam valendo.
#
#   Essencial  = dens_1   tolerância 10 %  - o que importa para ver e imprimir; o mais rápido e leve
#   Básico     = dens_3   tolerância  4 %  - equilíbrio para a maioria das texturas
#   Qualidade  = maximo   tolerância 0,8 % - refina até convergir (só o detalhe real da imagem limita)

ESSENTIAL, BASIC, QUALITY = DENS_1, DENS_3, MAXIMUM
PRESETS = (ESSENTIAL, BASIC, QUALITY)
PRESET_LABELS = {ESSENTIAL: "Essencial", BASIC: "Básico", QUALITY: "Qualidade"}
DEFAULT_PRESET = ESSENTIAL           # o mesmo peso da antiga predefinição padrão (Média, 0,15 mm), agora automática


def preset_hint(preset):
    """Texto curto do nível (a tolerância vem das tabelas, então o texto nunca fica desatualizado)."""

    tol = 100.0 * TOLERANCE_FRACTION[preset]
    tol_text = ("%.1f" % tol).replace(".", ",").rstrip("0").rstrip(",") + " %"
    if preset == ESSENTIAL:
        return ("O que importa para ver e imprimir: o relevo pode errar até %s da profundidade. O mais rápido e leve. "
                "Regiões planas não ganham triângulos." % tol_text)
    if preset == BASIC:
        return ("Equilíbrio entre fidelidade e peso: erro de até %s da profundidade. Bom para a maioria das texturas." % tol_text)
    return ("Máxima fidelidade: refina até o erro cair a %s da profundidade (só o detalhe real da imagem limita). "
            "Mais pesado e demorado." % tol_text)


def preset_for(mode, detail_mm=None):
    """
    Nível (ESSENTIAL/BASIC/QUALITY) de qualquer id salvo. Sempre ARREDONDA PARA CIMA (nunca piora a qualidade de um projeto antigo):
      dens_1 -> Essencial; dens_2, dens_3 -> Básico; dens_4, dens_5, maximo -> Qualidade;
      Limitado (e as predefinições antigas, que eram Limitado): detalhe >= 0,12 mm -> Essencial; 0,06 a 0,12 -> Básico; abaixo -> Qualidade.
    """

    mode, legacy_detail = normalize_mode(mode)
    if mode in PRESETS:
        return mode
    if mode == DENS_2:
        return BASIC
    if mode in (DENS_4, DENS_5):
        return QUALITY
    detail = legacy_detail if legacy_detail is not None else detail_mm
    if detail is None:
        return DEFAULT_PRESET
    detail = float(detail)
    return ESSENTIAL if detail >= 0.12 else (BASIC if detail >= 0.06 else QUALITY)


LABELS.update(PRESET_LABELS)         # relatórios e textos do motor mostram o nome do nível (Baixo/Alto/Ultra seguem como estavam)


class RefineCancelled(Exception):
    """O chamador pediu para parar o refino (cancel_check devolveu True)."""


def normalize_mode(quality):
    """(modo, detalhe_legado_mm) para qualquer id salvo: ids antigos são convertidos (ver LEGACY); desconhecido = padrão."""

    if quality in MODES:
        return quality, None
    if quality in LEGACY:
        return LEGACY[quality]
    return DEFAULT_MODE, None


def is_density_mode(mode):
    return mode in DENSITY_MODES


# ---------------------------------------------------------------------------
# Densidade
# ---------------------------------------------------------------------------

def edge_for_density(pixel_mm, faces_per_pixel):
    """Aresta (mm) de uma malha de triângulos equiláteros com `faces_per_pixel` faces dentro da área de um pixel."""

    return float(pixel_mm) * math.sqrt(EQUILATERAL_FACES / max(float(faces_per_pixel), 1e-9))


def density_for_edge(pixel_mm, edge_mm):
    """Inverso de edge_for_density: faces por pixel de uma malha equilátera de aresta `edge_mm`."""

    return EQUILATERAL_FACES * (float(pixel_mm) / max(float(edge_mm), 1e-12)) ** 2


# ---------------------------------------------------------------------------
# Fonte de altura: validação, ruído, redução por área (modo Limitado)
# ---------------------------------------------------------------------------

def validate_height(depth):
    """
    (mapa limpo, quantos pixels eram inválidos). NaN/inf viram 0 (neutro): dado de altura inválido nunca chega à malha.
    Devolve o próprio array quando está tudo certo (sem cópia).
    """

    a = np.asarray(depth)
    finite = np.isfinite(a)
    if finite.all():
        return a, 0
    bad = int(a.size - int(finite.sum()))
    return np.where(finite, a, 0.0), bad


def amplitude(depth):
    """Maior deslocamento absoluto do mapa (mm)."""

    a = np.asarray(depth)
    return float(np.abs(a).max()) if a.size else 0.0


def noise_sigma(depth):
    """
    Desvio-padrão (mm) do ruído de pixel do mapa, por análise de sinal: Laplaciano 3x3 de Immerkaer com a MEDIANA do
    resultado (robusta: bordas e linhas, que são poucas, não contam; ruído em toda a imagem sim). Imagem lisa/sintética
    sem ruído = 0. Usa no máximo uma janela central de NOISE_WINDOW x NOISE_WINDOW pixels.
    """

    a = np.asarray(depth, dtype=np.float32)
    if a.ndim != 2 or min(a.shape) < 5:
        return 0.0
    h, w = a.shape
    y0, x0 = max(0, (h - NOISE_WINDOW) // 2), max(0, (w - NOISE_WINDOW) // 2)
    a = a[y0:y0 + NOISE_WINDOW, x0:x0 + NOISE_WINDOW]
    lap = (a[:-2, :-2] + a[:-2, 2:] + a[2:, :-2] + a[2:, 2:]
           - 2.0 * (a[:-2, 1:-1] + a[2:, 1:-1] + a[1:-1, :-2] + a[1:-1, 2:]) + 4.0 * a[1:-1, 1:-1])
    mad = float(np.median(np.abs(lap)))
    return mad / (0.6745 * 6.0)


def tolerance_mm(mode, depth, noise_mm=None):
    """Tolerância de erro de altura (mm) do modo, pela política do módulo (ver o texto no topo)."""

    amp = amplitude(depth)
    if amp <= 0.0:
        return ABS_MIN_TOL_MM
    noise = noise_sigma(depth) if noise_mm is None else float(noise_mm)
    floor_noise = min(NOISE_TOL_FACTOR * noise, NOISE_TOL_MAX_FRACTION * amp)
    quantization = 0.5 * amp / GRAY_LEVELS
    return float(max(TOLERANCE_FRACTION.get(mode, TOLERANCE_FRACTION[DENS_3]) * amp, floor_noise, quantization,
                     ABS_MIN_TOL_MM))


def area_resample(depth, new_h, new_w):
    """
    Redução por MÉDIA DE ÁREA exata (integração de caixa, com frações nas bordas), separável e em float64: cada pixel novo é a
    média dos pixels antigos que ele cobre, ponderada pela área coberta. Preserva a média global (soma ponderada) e não
    cria nada fora da faixa [mínimo, máximo] da fonte (não há overshoot como num filtro bicúbico). Só reduz.
    """

    a = np.asarray(depth, dtype=np.float64)
    h, w = a.shape
    new_h, new_w = max(1, min(int(new_h), h)), max(1, min(int(new_w), w))
    if (new_h, new_w) == (h, w):
        return a
    out = a
    for axis, (old, new) in enumerate(((h, new_h), (w, new_w))):
        if old == new:
            continue
        edges = np.linspace(0.0, float(old), new + 1)
        i0 = np.minimum(np.floor(edges).astype(np.int64), old - 1)
        frac = edges - i0
        cum = np.concatenate([np.zeros_like(np.take(out, [0], axis=axis)), np.cumsum(out, axis=axis)], axis=axis)
        # integral acumulada F(x) = soma dos pixels inteiros antes de x + fração do pixel em x (linear por pedaços)
        shape = [1, 1]
        shape[axis] = -1
        f = np.take(cum, i0, axis=axis) + frac.reshape(shape) * np.take(out, i0, axis=axis)
        out = np.diff(f, axis=axis) / (float(old) / new)
    return out


def limited_resolution(tile_mm, shape, limited_mm):
    """(altura, largura) em pixels do mapa reduzido para que o pixel tenha `limited_mm` (nunca maior que o original)."""

    h, w = int(shape[0]), int(shape[1])
    new_w = int(max(1, min(w, round(float(tile_mm) / max(float(limited_mm), 1e-9)))))
    new_h = int(max(1, min(h, round(h * new_w / float(w)))))
    return new_h, new_w


def downscale_for_limit(depth, tile_mm, limited_mm):
    """
    Modo Limitado: reduz o mapa de altura (mm) por média de área para o tamanho mínimo de pixel pedido. Devolve
    (mapa, info). Se o pixel original já é maior ou igual ao pedido, o mapa passa sem mudar (info["reduced"] = False).
    A fonte reduzida é a ÚNICA fonte de escultura (a imagem original deixa de ser consultada), então a simplificação é
    explícita e previsível.
    """

    a = np.asarray(depth, dtype=np.float64)
    h, w = a.shape
    pixel = float(tile_mm) / w
    info = {"limited_mm": float(limited_mm), "pixel_before_mm": pixel, "pixels_before": (w, h), "reduced": False,
            "pixels_after": (w, h), "pixel_after_mm": pixel}
    if pixel >= float(limited_mm) * 0.999:
        return a, info
    new_h, new_w = limited_resolution(tile_mm, a.shape, limited_mm)
    if new_w >= w and new_h >= h:
        return a, info
    reduced = area_resample(a, new_h, new_w)
    info.update(reduced=True, pixels_after=(int(reduced.shape[1]), int(reduced.shape[0])),
                pixel_after_mm=float(tile_mm) / reduced.shape[1], mean_before=float(a.mean()),
                mean_after=float(reduced.mean()))
    return reduced, info


# ---------------------------------------------------------------------------
# Plano de precisão de uma aplicação
# ---------------------------------------------------------------------------

def make_plan(mode, depth, tile_mm, safety_limit=DEFAULT_SAFETY_TRIANGLES, limited_mm=None):
    """
    Plano do refino. `depth` = mapa que será a fonte de escultura (já reduzido no Limitado). Devolve dict:
      mode, faces_per_pixel (alvo; None no Máximo), pixel_mm, target_edge_mm, floor_edge_mm, tol_mm, tol_fraction,
      noise_mm, amplitude_mm, step_limit_mm, exceed_factor, safety_limit.
    Máximo: alvo = piso = meio pixel (refina até a precisão, sem alvo de densidade). Nunca fica abaixo do piso absoluto.
    """

    mode, _legacy = normalize_mode(mode)
    a = np.asarray(depth)
    pixel = float(tile_mm) / a.shape[1]
    floor = max(pixel * FLOOR_PIXEL_FRACTION, ENGINE_FLOOR_MM)
    if mode == MAXIMUM:
        fpp, target = None, floor
    else:
        fpp = LIMITED_FACES_PER_PIXEL if mode == LIMITED else FACES_PER_PIXEL[mode]
        target = max(edge_for_density(pixel, fpp), floor)
    amp = amplitude(a)
    noise = noise_sigma(a)
    tol = tolerance_mm(mode, a, noise)
    return {
        "mode": mode, "faces_per_pixel": fpp, "pixel_mm": pixel, "target_edge_mm": float(target),
        "floor_edge_mm": float(floor), "tol_mm": tol, "tol_fraction": tol / amp if amp > 0 else 0.0,
        "noise_mm": float(noise), "amplitude_mm": amp, "limited_mm": None if limited_mm is None else float(limited_mm),
        "step_limit_mm": max(STEP_FRACTION.get(mode, 0.25) * amp, 2.0 * tol), "exceed_factor": EXCEED_FACTOR[mode],
        "safety_limit": int(safety_limit),
    }


def plan_signature(plan):
    """Parte do plano que muda a MALHA (entra na chave do cache em disco)."""

    keys = ("mode", "target_edge_mm", "floor_edge_mm", "tol_mm", "step_limit_mm", "exceed_factor")
    return {k: (round(float(plan[k]), 6) if isinstance(plan[k], float) else plan[k]) for k in keys}
