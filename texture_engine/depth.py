"""
Profundidade das marcas e interpretação dos pixels (Etapa 3).

Escala de cinza -> deslocamento da superfície, SIMÉTRICO em relação à superfície original:

    255 (branco)       -> +profundidade   (relevo)
    128 (cinza médio)  ->  0              (neutro, não gera geometria)
      0 (preto)        -> -profundidade   (depressão)

Valores entre os pontos são lineares de cada lado do neutro. "Inverter relevo" troca relevos por depressões
sem mexer na imagem. A profundidade é configurável (padrão 0,30 mm, valor inicial para testes e não um limite).
"""

import numpy as np

from texture_engine.edits import NEUTRAL, _num

DEFAULT_SETTINGS = {
    "depth_mm": 0.20,
    "invert_relief": False,
    "melt_low_memory": True,    # 0_28_31: suavização com vetores de aresta em float32 (menos RAM; muda ~1e-7). 0_28_39: padrão LIGADO (muda em Configurações Globais > Texturização)
    "inner_relief": False,      # 0_28_29: permite RELEVO (não só depressão) nas regiões internas, limitado à folga do aparelho
    # Superfície de teste (Etapa 4)
    "regions": ["edge_back_outer", "walls_outer", "corners_outer", "edge_lip_outer", "lip_outer"],   # Etapa 7; 0_28_39: padrão = "Laterais + suaves" (ver texture_engine/apply.py DEFAULT_REGIONS)
    "holes_margin_mm": 0.6,     # Etapa 11: distância da borda dos recortes (furos/lábio) sem relevo; 0 = desliga
    "regularize": True,         # 0_46_4: refaz a região como malha regular antes de texturizar
    "quad_mesh": True,          # 0_46_5: a malha regular vira malha de quadriláteros (só vale com regularize)
    "adaptive_mesh": True,      # 0_47_0: malha ADAPTATIVA que preserva feições (tamanho segue textura/curvatura/borda); tem precedência sobre quads
    "geodesic_displacement": True,  # 0_47_0: deslocamento geodésico (arco real no fundo arredondado; relevo some pela distância sobre a superfície)
    "seam_blend": True,         # 0_47_2: mistura o relevo na fronteira entre regiões de mapeamento diferente (tampa x parede)
    "auto_seam": True,          # 0_29_17: detecta e mistura as emendas da imagem na prévia (qualquer malha)
    "edge_blend_mm": 1.0,       # 0_47_2: o relevo desce suave até a borda de uma região vizinha de superfície NÃO texturizada; 0 = desliga
    "surface_mapping": True,    # 0_46_8: textura acompanha a superfície (paredes+lábio como fita contínua), sem esticar
    "seamless_wrap": True,      # 0_46_8: ajusta o ladrilho para a volta da capinha fechar sem emenda
    "isolate_areas": True,      # 0_46_7: remalhagem e correção de malha só nas áreas texturizadas (o resto da capinha não é tocado)
    "remesh_cache": True,       # 0_47_7: guarda em disco a malha já preparada para texturizar (trocar textura/suavização não refaz a remalhagem)
    "before_cuts": False,       # 0_29_16: desligada por padrão (o motor direto aplica sempre antes dos furos)
    "smoothing": "low",         # Etapa 8: off | low | medium | high | light | heavy | custom (0_46_6: padrão Baixa)
    "smoothing_mm": 0.10,       # raio em mm, usado quando smoothing = "custom"
    "quality": "dens_1",        # 0_28_13: três níveis automáticos: dens_1 (Essencial) | dens_3 (Básico) | maximo (Qualidade); ids antigos viram o nível equivalente (precision.preset_for)
    "detail_mm": 0.15,          # 0_28_13: sem efeito nos três níveis (campo mantido só por compatibilidade com projetos salvos)
    "max_triangles": 10 ** 12,   # 0_28_9: sem limite de triângulos (campo mantido por compatibilidade; a RAM que faltar vai para o disco)
    "tile_mm": 20.0,            # largura da imagem na capinha (a imagem repete a cada tile_mm)
    "test_width_mm": 30.0,
    "test_base_mm": 1.5,
    "test_model_version": 2,    # 0_28_32: < 2 = projeto antigo, cujo "slab" (placa grande) vira o bloco pequeno
    "test_model": "plate",      # modelo do teste: mini | slab (placa arredondada) | plate (placa plana); "custom" (STL) e "boat" antigos abrem como plate
    "test_model_path": "",      # (sem uso desde o motor direto; mantido para abrir projetos antigos)
}

MIN_DEPTH_MM = 0.01
MAX_DEPTH_MM = 2.00


REGIONS_VERSION = 3     # 3 (0_28_30): cantos verticais saíram das paredes; lábio dividido (face, biséis, sulco, face de baixo)


def sanitize_regions(value, version=REGIONS_VERSION):
    """
    Lista de regiões válidas (sem repetir, na ordem canônica). Ausente/inválido = padrão; lista vazia é permitida.
    `version` < 3: lista salva por uma versão antiga. As paredes incluíam os cantos e o lábio interno incluía biséis e sulco:
    para o projeto antigo continuar texturizando o mesmo, entram "corners_outer" (com paredes) e "lip_bevel"/"lip_recess"
    (com lábio interno). A face de baixo do lábio nunca foi texturizada, então não entra sozinha.
    """

    from texture_engine.apply import DEFAULT_REGIONS, REGION_ORDER
    if not isinstance(value, (list, tuple, set)):
        return list(DEFAULT_REGIONS)
    chosen = {name for name in value if isinstance(name, str)}
    if version < 3:
        if "walls_outer" in chosen:
            chosen.add("corners_outer")
        if "lip_inner" in chosen:
            chosen.update(("lip_bevel", "lip_recess"))
    return [name for name in REGION_ORDER if name in chosen]


def _quality(data):
    """Qualidade do PROJETO: sempre um dos três níveis automáticos (0_28_13). O motor continua aceitando qualquer modo."""
    from texture_engine import precision as prec
    from texture_engine.quality import sanitize_quality
    q = sanitize_quality(data)
    q["quality"] = prec.preset_for(q["quality"], q["detail_mm"])     # arredonda para cima: nunca piora um projeto antigo
    return q


def _test_model(data):
    """
    "plate" (padrão desde a 0_28_44) | "mini" | "slab". Projeto antigo (sem versão): "slab"/"boat" viram "plate".
    "custom" (STL) saiu do teste com o motor direto: projetos salvos com ele abrem como "plate" (a chave test_model_path é
    mantida e ignorada, para o arquivo salvo abrir sem erro).
    """
    value = data.get("test_model")
    if _int_version(data.get("test_model_version")) < 2 and value in ("slab", "boat"):
        return "plate"
    return value if value in ("mini", "slab", "plate") else "plate"


def _int_version(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 1


def sanitize_settings(data):
    data = data if isinstance(data, dict) else {}
    return {
        "depth_mm": round(_num(data.get("depth_mm"), DEFAULT_SETTINGS["depth_mm"], MIN_DEPTH_MM, MAX_DEPTH_MM), 3),
        "invert_relief": bool(data.get("invert_relief", False)),
        "inner_relief": bool(data.get("inner_relief", False)),
        "melt_low_memory": bool(data.get("melt_low_memory", True)),
        "holes_margin_mm": round(_num(data.get("holes_margin_mm"), DEFAULT_SETTINGS["holes_margin_mm"], 0.0, 10.0), 2),
        "regularize": bool(data.get("regularize", True)),
        "quad_mesh": bool(data.get("quad_mesh", True)),
        "adaptive_mesh": bool(data.get("adaptive_mesh", True)),
        "geodesic_displacement": bool(data.get("geodesic_displacement", True)),
        "seam_blend": bool(data.get("seam_blend", True)),
        "auto_seam": bool(data.get("auto_seam", True)),
        "edge_blend_mm": round(_num(data.get("edge_blend_mm"), DEFAULT_SETTINGS["edge_blend_mm"], 0.0, 10.0), 2),
        "surface_mapping": bool(data.get("surface_mapping", True)),
        "seamless_wrap": bool(data.get("seamless_wrap", True)),
        "isolate_areas": bool(data.get("isolate_areas", True)),
        "remesh_cache": bool(data.get("remesh_cache", True)),
        "before_cuts": bool(data.get("before_cuts", False)),
        "smoothing": data.get("smoothing") if data.get("smoothing") in ("off", "low", "medium", "high", "light", "heavy", "custom") else DEFAULT_SETTINGS["smoothing"],
        "smoothing_mm": round(_num(data.get("smoothing_mm"), DEFAULT_SETTINGS["smoothing_mm"], 0.0, 1.0), 2),
        "regions": sanitize_regions(data.get("regions"), _int_version(data.get("regions_version"))),
        "regions_version": REGIONS_VERSION,
        **_quality(data),
        "tile_mm": round(_num(data.get("tile_mm"), DEFAULT_SETTINGS["tile_mm"], 1.0, 300.0), 2),
        "test_width_mm": round(_num(data.get("test_width_mm"), DEFAULT_SETTINGS["test_width_mm"], 1.0, 300.0), 2),
        "test_base_mm": round(_num(data.get("test_base_mm"), DEFAULT_SETTINGS["test_base_mm"], 0.2, 10.0), 2),
        "test_model": _test_model(data),
        "test_model_version": 2,
        "test_model_path": data.get("test_model_path") if isinstance(data.get("test_model_path"), str) else "",
    }


def depth_map(gray, depth_mm, invert=False):
    """PIL 'L' -> array float32 (mm) com o deslocamento de cada pixel. Pixel neutro (128) vale exatamente 0."""

    values = np.asarray(gray.convert("L"), dtype=np.float32)
    up = (values - NEUTRAL) / (255.0 - NEUTRAL)       # 0..1 acima do neutro
    down = (values - NEUTRAL) / float(NEUTRAL)        # -1..0 abaixo do neutro
    unit = np.where(values >= NEUTRAL, up, down)
    result = unit * float(depth_mm)
    if invert:
        result = -result
    return result.astype(np.float32, copy=False)


def depth_stats(gray, depth_mm, invert=False):
    """Resumo para a interface: fração de pixels em relevo / depressão / neutro e a faixa em mm."""

    mapped = depth_map(gray, depth_mm, invert)
    total = float(mapped.size) or 1.0
    relief = int(np.count_nonzero(mapped > 0))
    depression = int(np.count_nonzero(mapped < 0))
    neutral = int(mapped.size) - relief - depression
    return {
        "pixels": int(mapped.size),
        "relief": relief / total,
        "depression": depression / total,
        "neutral": neutral / total,
        "min_mm": float(mapped.min()) if mapped.size else 0.0,
        "max_mm": float(mapped.max()) if mapped.size else 0.0,
    }
