"""
Níveis da suavização por "derretimento" do relevo, aplicada sobre os vértices da malha (texture_engine/mesh_melt.py).
"""

import numpy as np

# nível -> (raio da difusão em PIXELS da textura, teto do pico como fração do relevo, inclinação máxima altura/comprimento,
#           inclinação de "borda real" (None = sem proteção), raio do acabamento em pixels)
# 0_47_14: SEM limitações de efeito. O raio é o MAIOR entre LEVEL_SIGMA_MM (em mm, não depende da textura) e o raio em
# pixels; não há proteção de borda (tudo derrete) e, depois da altura, a malha é alisada em 3D (RELAX_PASSES).
LEVELS = {
    "low": (0.5, 0.30, 5.7, None, 0.0),
    "medium": (1.0, 0.15, 3.5, None, 0.0),
    "high": (1.5, 0.0, 1.7, None, 0.0),      # ~60°
}
LEVEL_SIGMA_MM = {"low": 0.10, "medium": 0.20, "high": 0.40}
RELAX_PASSES = {"low": 3, "medium": 8, "high": 20}     # passadas de Taubin em 3D (não encolhe)
SIGMA_MIN_MM = 0.03
SPIKE_PASSES = 2
SLOPE_PASSES = 8

# Valor escolhido pela pessoa: o número é o RAIO da suavização em mm; os outros parâmetros acompanham esse raio,
# passando exatamente pelos de Baixa (0,10), Média (0,20) e Alta (0,40).
CUSTOM_MAX_MM = 1.00
_CURVE_MM = (0.0, 0.10, 0.20, 0.40, CUSTOM_MAX_MM)
_CURVE_PEAK = (1.0, 0.30, 0.15, 0.0, 0.0)
_CURVE_SLOPE = (20.0, 5.7, 3.5, 1.7, 1.2)
_CURVE_PASSES = (0, 3, 8, 20, 40)


def custom_mm(level):
    """Raio em mm de um nível numérico ("0.25mm"); None quando não é um."""
    if not isinstance(level, str) or not level.endswith("mm"):
        return None
    try:
        value = float(level[:-2])
    except ValueError:
        return None
    return min(value, CUSTOM_MAX_MM) if value > 0 else None


# predefinições que usam a mesma curva do valor personalizado
NAMED_MM = {"light": 0.05, "heavy": 0.80}


def level_of(settings):
    """Nível efetivo das configurações: "off", "low", "medium", "high" ou "0.25mm" (Leve, Pesada e valor personalizado)."""
    level = settings.get("smoothing", "off")
    if level != "custom" and level not in NAMED_MM:
        return level if level in LEVELS else "off"
    text = "%.2fmm" % float(NAMED_MM.get(level, settings.get("smoothing_mm", 0.0)) or 0.0)
    return text if custom_mm(text) else "off"


def is_on(level):
    return level in LEVELS or custom_mm(level) is not None


def params(level):
    """(raio em pixels, teto do pico, inclinação máxima, borda real, acabamento em pixels, raio em mm, passadas 3D)."""
    if level in LEVELS:
        return LEVELS[level] + (LEVEL_SIGMA_MM[level], RELAX_PASSES[level])
    mm = custom_mm(level)
    peak, slope, passes = (float(np.interp(mm, _CURVE_MM, curve)) for curve in (_CURVE_PEAK, _CURVE_SLOPE, _CURVE_PASSES))
    return (0.0, peak, slope, None, 0.0, mm, int(round(passes)))
