"""
Modelos de TESTE em 3D para a texturização (sem Qt).

O usuário testa a textura num objeto de verdade antes de aplicá-la à capinha:
  - "plate"  : a placa plana de sempre (texture_engine/relief.py);
  - "mini"   : bloco pequeno de cantos e bordas arredondados (36 x 24 x 5 mm);
  - "slab"   : placa arredondada do tamanho de uma capinha (um só prisma, sem Boolean).

    render_test_model(kind, gray, settings, path=None, progress=None, cancel_check=None) -> dict
    build_slab() / build_mini()      -- malhas LISAS (prévia da textura e testes de geometria)

MOTOR DIRETO (a partir da versão que trouxe texture_engine/direct_engine.py): o relevo do "mini" e do "slab" NÃO usa mais a
remalhagem iterativa da capinha. A superfície do modelo é analítica (caixa de bordas arredondadas), a textura é um mapa de
altura, então a malha final é construída direto (grades paramétricas + decimação RTIN + instanciação de ladrilhos planos).
Ver docs/MELHORIAS_MOTOR_DIRETO_TESTE.md e ATUALIZACAO_TESTE_MOTOR_PARAMETRICO.txt.

A capinha real (exportação e 3D Viewer) usa o mesmo motor direto (case_direct.py). O modelo personalizado (STL) saiu do
teste: o motor é analítico.
"""

import math

import numpy as np

from texture_engine import melt
from texture_engine import mesh_melt as mm

from engine.mesh_utils import clean_mesh, edge_report, fan, loft_rings, orient_outward, signed_volume
from engine.primitives import rounded_box
from texture_engine.depth import depth_map
from texture_engine.quality import is_auto, resolve_quality
from texture_engine import box_param
from texture_engine.envelope import (CREASE_COS_HI, CREASE_COS_LO, CREASE_SPREAD, SURFACE_REGION,  # noqa: F401
                                     MeshEnvelope, crease_fade)
from texture_engine.relief import ReliefError, build_test_surface

MODEL_MINI = "mini"
MODEL_SLAB = "slab"
MODEL_PLATE = "plate"
MODEL_CUSTOM = "custom"          # REMOVIDO do teste (o motor direto é analítico); a constante fica só para reconhecer projetos antigos
LEGACY_MODEL_IDS = {"boat": MODEL_SLAB}          # projetos antigos guardaram "boat" (barquinho): viram a placa
# 0_28_44: a PLACA PLANA é o modelo padrão e a primeira da lista (o relevo dela é o mais direto de avaliar).
MODEL_LABELS = {MODEL_PLATE: "Placa plana (padrão)", MODEL_MINI: "Bloco pequeno de teste (rápido)",
                MODEL_SLAB: "Placa do tamanho da capinha"}
DEFAULT_MODEL = MODEL_PLATE

# 0_28_30: o barquinho foi trocado por uma placa arredondada com o COMPRIMENTO e a LARGURA de uma capinha de celular
# (a janela usa as medidas da capinha do projeto quando conhece). Forma simples de propósito: um só prisma de cantos
# arredondados, sem cabine/chaminé nem quinas internas, então tem poucos triângulos e a textura é calculada bem mais rápido,
# mas ainda mostra o comportamento da textura no plano e na borda curva e dá a noção de tamanho real.
# 0_28_32: o modelo padrão passou a ser um BLOCO PEQUENO (36 x 24 x 5 mm, ~1/15 da área da placa do tamanho da capinha): um só
# prisma de cantos e bordas arredondados, com topo plano, lateral reta, canto vertical e borda curva (o que a capinha tem),
# calculado em segundos. A placa do tamanho da capinha texturizava as DUAS faces e a lateral inteira: mais área que a própria capinha.
MINI_LENGTH_MM = 36.0
MINI_WIDTH_MM = 24.0
MINI_THICKNESS_MM = 5.0
MINI_CORNER_MM = 5.0
MINI_EDGE_MM = 1.0
SLAB_LENGTH_MM = 160.0
SLAB_WIDTH_MM = 75.0
SLAB_THICKNESS_MM = 9.0
SLAB_CORNER_MM = 10.0
SLAB_EDGE_MM = 1.5
SLAB_LENGTH_RANGE_MM = (40.0, 300.0)
SLAB_WIDTH_RANGE_MM = (20.0, 200.0)
SLAB_THICKNESS_RANGE_MM = (3.0, 40.0)
VIEW_MAX_TRIANGLES = 3_000_000       # teto do teste: o visualizador e o STL de teste não precisam de mais que isso


class TestModelError(ValueError):
    """Problema com o modelo de teste (mensagem em português, mostrável ao usuário)."""


class Cancelled(Exception):
    """O usuário cancelou a geração."""


# ---------------------------------------------------------------------------
# Placa arredondada de teste (substitui o barquinho)
# ---------------------------------------------------------------------------

def clamp_slab_dims(length=None, width=None, thickness=None):
    """Medidas da placa dentro de limites sensatos (valor inválido = medida padrão de capinha)."""
    def pick(value, default, lo_hi):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return default
        if not number == number:                # NaN
            return default
        return min(max(number, lo_hi[0]), lo_hi[1])
    return (pick(length, SLAB_LENGTH_MM, SLAB_LENGTH_RANGE_MM),
            pick(width, SLAB_WIDTH_MM, SLAB_WIDTH_RANGE_MM),
            pick(thickness, SLAB_THICKNESS_MM, SLAB_THICKNESS_RANGE_MM))


def build_slab(length=SLAB_LENGTH_MM, width=SLAB_WIDTH_MM, thickness=SLAB_THICKNESS_MM):
    """
    Placa arredondada de teste: UM prisma de cantos e bordas arredondados, sem peças extras e sem Boolean. Devolve
    (verts, tris, nota). Fica com a face de baixo em z = 0, centrada em X/Y (comprimento ao longo de X).
    Poucos triângulos e só superfícies suaves (topo plano + borda curva): o relevo é calculado rápido e mostra o essencial.
    """
    length, width, thickness = clamp_slab_dims(length, width, thickness)
    corner = min(SLAB_CORNER_MM, width * 0.25)
    edge = min(SLAB_EDGE_MM, thickness * 0.4)
    verts, tris = rounded_box(length, width, thickness, corner, 8, center=(0.0, 0.0, thickness / 2.0),
                              profile="edge_rounded", edge_radius=edge, edge_angle_deg=90.0)
    verts, tris = clean_mesh(verts, tris, tol=1e-6)
    verts, tris = orient_outward(verts, tris)
    lo = verts.min(axis=0)
    verts = verts - np.array([0.0, 0.0, lo[2]])
    return verts, tris, ""


def build_mini(length=MINI_LENGTH_MM, width=MINI_WIDTH_MM, thickness=MINI_THICKNESS_MM):
    """Bloco pequeno de teste (um prisma arredondado, sem Boolean). Devolve (verts, tris, nota); base em z = 0, centrado em X/Y."""
    verts, tris = rounded_box(length, width, thickness, MINI_CORNER_MM, 8, center=(0.0, 0.0, thickness / 2.0),
                              profile="edge_rounded", edge_radius=MINI_EDGE_MM, edge_angle_deg=90.0)
    verts, tris = clean_mesh(verts, tris, tol=1e-6)
    verts, tris = orient_outward(verts, tris)
    verts = verts - np.array([0.0, 0.0, verts.min(axis=0)[2]])
    return verts, tris, ""


# ---------------------------------------------------------------------------
# Ponto de entrada da janela
# ---------------------------------------------------------------------------

def render_test_model(kind, gray, settings, path=None, progress=None, cancel_check=None):
    """
    Gera o modelo de teste texturizado. `gray` = imagem final editada (PIL 'L'); `settings` = configurações da
    textura (profundidade, largura, qualidade, suavização...). Devolve dict: verts, tris, size_mm, info, note, kind.
    """
    kind = LEGACY_MODEL_IDS.get(kind, kind)
    if kind != MODEL_CUSTOM:
        kind = kind if kind in MODEL_LABELS else DEFAULT_MODEL
    detail, limit = resolve_quality(settings)
    limit = min(int(limit), VIEW_MAX_TRIANGLES)

    def auto_quality(area_mm2, tile_mm, base_triangles=0):
        """0_47_3: nos modos automáticos o detalhe e o limite saem da textura (teto do teste: VIEW_MAX_TRIANGLES)."""
        if not is_auto(settings):
            return detail, limit
        map_mm = depth_map(gray, settings["depth_mm"], settings["invert_relief"])
        auto_detail, auto_limit = resolve_quality(
            settings, image=map_mm, tile_mm=tile_mm, area_mm2=area_mm2, base_triangles=base_triangles)
        return auto_detail, min(int(auto_limit), VIEW_MAX_TRIANGLES)

    def report(percent, text):
        if cancel_check is not None and cancel_check():
            raise Cancelled()
        if progress is not None:
            progress(int(percent), str(text))

    if kind == MODEL_PLATE:
        report(15, "Gerando a placa de teste")
        plate_w = float(settings["test_width_mm"])
        _plate_detail, limit = auto_quality(plate_w * plate_w * gray.size[1] / max(1, gray.size[0]), plate_w)
        try:
            result = build_test_surface(gray, settings["depth_mm"], settings["test_width_mm"],
                                        settings["test_base_mm"], settings["invert_relief"], max_triangles=limit)
        except ReliefError as exc:
            raise TestModelError(str(exc))
        verts = np.array(result["verts"], dtype=np.float64)
        tris = np.asarray(result["tris"], dtype=np.int64)
        info = {"triangles_after": int(len(tris)), "resampled_depth": bool(result["resampled"]), "truncated": False,
                "edge_mm": result["pixel_mm"], "max_displacement_mm": float(settings["depth_mm"])}
        level = melt.level_of(settings)
        if melt.is_on(level):                    # 0_47_29: a placa plana ignorava a suavização escolhida
            nx, ny = result["grid"]
            count, top = nx * ny, tris[:2 * (nx - 1) * (ny - 1)]     # o topo vem primeiro, nos vértices 0..nx*ny-1
            base = np.array(verts[:count])
            base[:, 2] = 0.0

            def melt_step(fraction, text):
                report(20 + 75 * fraction, "Suavizando a placa: " + text)

            report(20, "Suavizando a placa")
            verts[:count, 2], info["suavizacao_malha"] = mm.melt_mesh(
                base, top, verts[:count, 2], np.ones(count, dtype=bool), level, result["pixel_mm"],
                cancel_check=cancel_check, low_memory=bool(settings.get("melt_low_memory", True)), progress=melt_step)
        return _result(kind, verts, tris, info, "")

    if kind == MODEL_CUSTOM:
        raise TestModelError("O modelo personalizado (STL) foi removido do teste: o motor novo precisa da fórmula da superfície. "
                             "Use o bloco pequeno, a placa do tamanho da capinha ou a placa plana.")
    from texture_engine import direct_engine
    if kind == MODEL_MINI:
        report(3, "Preparando o bloco de teste")
        dims = box_param.make_dims(MINI_LENGTH_MM, MINI_WIDTH_MM, MINI_THICKNESS_MM, MINI_CORNER_MM, MINI_EDGE_MM)
    else:
        report(3, "Preparando a placa de teste (tamanho de capinha)")
        length, width, thickness = clamp_slab_dims(settings.get("test_slab_length_mm"), settings.get("test_slab_width_mm"),
                                                   settings.get("test_slab_thickness_mm"))
        dims = box_param.make_dims(length, width, thickness, min(SLAB_CORNER_MM, width * 0.25),
                                   min(SLAB_EDGE_MM, thickness * 0.4))
    depth = depth_map(gray, settings["depth_mm"], settings["invert_relief"])
    try:
        out = direct_engine.render_box(dims, depth, settings, progress=progress, cancel_check=cancel_check,
                                         max_triangles=_view_cap(settings))
    except box_param.BoxError as exc:
        raise TestModelError(str(exc))
    return _result(kind, out["verts"], out["tris"], out["info"], out["note"])


def _view_cap(settings):
    """Teto de triângulos do teste (VIEW_MAX_TRIANGLES; a chave "test_max_triangles" das configurações pode mudar; 0 = sem teto)."""
    try:
        value = int(settings.get("test_max_triangles", VIEW_MAX_TRIANGLES))
    except (TypeError, ValueError):
        value = VIEW_MAX_TRIANGLES
    return value if value > 0 else None


def _result(kind, verts, tris, info, note):
    lo, hi = verts.min(axis=0), verts.max(axis=0)
    return {"kind": kind, "verts": verts, "tris": tris, "size_mm": tuple(float(v) for v in (hi - lo)),
            "info": info, "note": note}


# ---------------------------------------------------------------------------
# Prévia da textura (imagem colada no modelo liso, sem calcular relevo)
# ---------------------------------------------------------------------------

def preview_test_model(kind, gray, settings, path=None, cancel_check=None):
    """
    "Prévia textura" da janela Texturizar: o MESMO modelo de teste, mas liso (sem relevo), com a IMAGEM da textura colada
    por cima, como a prévia do 3D Viewer (texture_engine/image_preview.py). Instantânea: serve para ver tamanho e posição
    antes de "Renderizar teste". Devolve dict: verts, tris, uv (N*3, 3) float32, image (H, W) uint8, size_mm, info, note, kind.
    A ordem dos cantos de uv é a de verts[tris].reshape(-1, 3).
    """
    from texture_engine import image_preview as ip

    kind = LEGACY_MODEL_IDS.get(kind, kind)
    kind = kind if kind in MODEL_LABELS else DEFAULT_MODEL

    def check():
        if cancel_check is not None and cancel_check():
            raise Cancelled()

    invert = bool(settings.get("invert_relief", False))
    image = ip.preview_image(gray, invert)
    note = ""
    if kind == MODEL_PLATE:
        flat = build_test_surface(gray, 0.0, settings["test_width_mm"], settings["test_base_mm"], False)
        verts = np.asarray(flat["verts"], dtype=np.float64)
        tris = np.asarray(flat["tris"], dtype=np.int64)
        nx, ny = flat["grid"]
        n_top = nx * ny
        # Só o topo recebe a imagem: a coluna/linha do vértice dá (s, t) direto (linha 0 = topo da imagem).
        corner = tris.reshape(-1)
        uv = np.zeros((len(corner), 3), dtype=np.float32)
        on_top = corner < n_top
        uv[on_top, 0] = (corner[on_top] % nx) / float(max(1, nx - 1))
        uv[on_top, 1] = (corner[on_top] // nx) / float(max(1, ny - 1))
        top_tri = on_top.reshape(-1, 3).all(axis=1)
        uv[:, 2] = np.repeat(top_tri, 3).astype(np.float32)
        uv[~np.repeat(top_tri, 3), :2] = 0.0
        info = {"triangles": int(len(tris)), "textured_triangles": int(top_tri.sum())}
        return _preview_result(kind, verts, tris, uv, image, info, note)

    if kind == MODEL_MINI:
        verts, tris, note = build_mini()
    elif kind == MODEL_SLAB:
        verts, tris, note = build_slab(settings.get("test_slab_length_mm"), settings.get("test_slab_width_mm"),
                                       settings.get("test_slab_thickness_mm"))
    else:
        raise TestModelError("O modelo personalizado (STL) foi removido do teste.")
    check()
    verts = np.asarray(verts, dtype=np.float64)
    tris = np.asarray(tris, dtype=np.int64)
    try:
        envelope = MeshEnvelope(verts, tris)
    except ValueError as exc:
        raise TestModelError(str(exc))
    check()
    from texture_engine import engine_options
    eff = engine_options.overlay(settings)
    eff["regions"] = [SURFACE_REGION]
    corners = verts[tris].reshape(-1, 3)
    uv, info = ip.preview_uv(corners, envelope, None, 0.0, eff, (gray.size[1], gray.size[0]))
    check()
    return _preview_result(kind, verts, tris, uv, image, info, note)


def _preview_result(kind, verts, tris, uv, image, info, note):
    result = _result(kind, verts, tris, info, note)
    result["uv"] = np.ascontiguousarray(uv, dtype=np.float32)
    result["image"] = image
    return result
