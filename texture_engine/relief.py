"""
Geração do relevo numa SUPERFÍCIE DE TESTE (Etapa 4, sem Qt).

Transforma o mapa de profundidade (texture_engine/depth.py) numa malha de altura: uma placa plana com a textura
em cima. É a base para validar a textura antes de integrá-la à capinha (Etapa 5).

Geometria (mm):
  - o topo tem UM vértice por pixel; x cresce para a direita, y para cima (linha 0 da imagem = borda superior);
  - z = 0 é a superfície original; z = deslocamento do pixel (branco sobe, preto desce, neutro = 0);
  - a base fica em z = -base_mm (plana); as laterais ligam topo e base.
A malha é FECHADA (toda aresta é compartilhada por exatamente 2 triângulos), com normais para fora, pronta para
imprimir/exportar. Pixels neutros ficam exatamente em z = 0 (sem geometria de relevo).

Limite de elementos: imagens muito grandes são reamostradas (média por blocos) até caberem em max_triangles;
o resultado informa isso em "resampled". A reamostragem inteligente completa vem na Etapa 6.
"""

import numpy as np
from PIL import Image

from engine.mesh_utils import has_duplicates
from texture_engine.depth import depth_map

DEFAULT_TEST_WIDTH_MM = 30.0
DEFAULT_TEST_BASE_MM = 1.5
MIN_TEST_WIDTH_MM = 1.0
MAX_TEST_WIDTH_MM = 300.0
MIN_TEST_BASE_MM = 0.2
MAX_TEST_BASE_MM = 10.0

DEFAULT_MAX_TRIANGLES = 3_000_000


class ReliefError(ValueError):
    """Parâmetros inválidos para gerar o relevo (mensagem em português, mostrável ao usuário)."""


def triangle_count(nx, ny):
    """Triângulos da placa fechada para uma grade de nx x ny vértices (sem gerar nada)."""

    top = 2 * (nx - 1) * (ny - 1)
    walls = 4 * (nx - 1) + 4 * (ny - 1)     # 2 triângulos por segmento da borda
    base = 2 * (nx - 1) + 2 * (ny - 1)      # leque a partir do centro
    return top + walls + base


def estimate(width_px, height_px):
    """Estimativa para a interface: vértices e triângulos da malha sem reamostragem."""

    nx, ny = int(width_px), int(height_px)
    if nx < 2 or ny < 2:
        return {"vertices": 0, "triangles": 0}
    return {
        "vertices": nx * ny + 2 * (nx + ny - 2) + 1,
        "triangles": triangle_count(nx, ny),
    }


def fit_size(width_px, height_px, max_triangles=DEFAULT_MAX_TRIANGLES):
    """Menor redução (fator 0..1) que faz a grade caber em max_triangles; devolve (nx, ny, fator)."""

    nx, ny = int(width_px), int(height_px)
    if triangle_count(nx, ny) <= max_triangles:
        return nx, ny, 1.0
    scale = (max_triangles / float(triangle_count(nx, ny))) ** 0.5
    for _ in range(40):
        new_x, new_y = max(2, int(nx * scale)), max(2, int(ny * scale))
        if triangle_count(new_x, new_y) <= max_triangles or (new_x == 2 and new_y == 2):
            return new_x, new_y, new_x / float(nx)
        scale *= 0.98
    return 2, 2, 2.0 / nx


def _clamp(value, low, high, name):
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise ReliefError(f"{name} inválido.")
    if not (low <= value <= high) or value != value:
        raise ReliefError(f"{name} deve ficar entre {low:g} e {high:g} mm.")
    return value


def build_test_surface(gray, depth_mm, width_mm=DEFAULT_TEST_WIDTH_MM, base_mm=DEFAULT_TEST_BASE_MM,
                       invert_relief=False, max_triangles=DEFAULT_MAX_TRIANGLES):
    """
    PIL 'L' (imagem final editada) -> dict com:
      verts (N,3) float32 em mm, tris (M,3) int32, size_mm (largura, altura, espessura total),
      grid (nx, ny), pixel_mm, resampled (bool), relief_min_mm, relief_max_mm.
    A altura da placa mantém a proporção da imagem.
    """

    width_mm = _clamp(width_mm, MIN_TEST_WIDTH_MM, MAX_TEST_WIDTH_MM, "Largura da superfície")
    base_mm = _clamp(base_mm, MIN_TEST_BASE_MM, MAX_TEST_BASE_MM, "Espessura da base")

    gray = gray.convert("L")
    src_w, src_h = gray.size
    if src_w < 2 or src_h < 2:
        raise ReliefError("A imagem precisa ter pelo menos 2 x 2 pixels.")

    nx, ny, factor = fit_size(src_w, src_h, max_triangles)
    resampled = (nx, ny) != (src_w, src_h)
    if resampled:
        gray = gray.resize((nx, ny), Image.BOX)

    heights = depth_map(gray, depth_mm, invert_relief).astype(np.float64)   # (ny, nx), linha 0 = topo

    pixel_mm = width_mm / (nx - 1)
    height_mm = pixel_mm * (ny - 1)

    # ---- vértices do topo (índice = j*nx + i) ----
    xs = np.arange(nx, dtype=np.float64) * pixel_mm
    ys = (ny - 1 - np.arange(ny, dtype=np.float64)) * pixel_mm
    gx, gy = np.meshgrid(xs, ys)
    top = np.stack([gx.ravel(), gy.ravel(), heights.ravel()], axis=1)
    n_top = nx * ny

    # ---- contorno (sentido anti-horário visto de cima): inferior, direita, superior, esquerda ----
    idx = np.arange(n_top).reshape(ny, nx)
    loop = np.concatenate([
        idx[ny - 1, 0:nx - 1],            # borda inferior, esquerda -> direita
        idx[ny - 1:0:-1, nx - 1],         # borda direita, de baixo para cima
        idx[0, nx - 1:0:-1],              # borda superior, direita -> esquerda
        idx[0:ny - 1, 0],                 # borda esquerda, de cima para baixo
    ])
    n_loop = len(loop)

    # vértices da base: um por vértice do contorno (mesma x,y), mais o centro
    bottom_loop = top[loop].copy()
    bottom_loop[:, 2] = -base_mm
    center = np.array([[width_mm / 2.0, height_mm / 2.0, -base_mm]])
    verts = np.concatenate([top, bottom_loop, center], axis=0)
    bot_start = n_top
    center_index = n_top + n_loop

    # ---- topo (normal +z) ----
    a = idx[:-1, :-1].ravel()
    b = idx[:-1, 1:].ravel()
    c = idx[1:, :-1].ravel()
    d = idx[1:, 1:].ravel()
    # a=(linha j, col i) b=(j, i+1) c=(j+1, i) d=(j+1, i+1); y decresce com j
    top_tris = np.concatenate([
        np.stack([c, d, b], axis=1),
        np.stack([c, b, a], axis=1),
    ])

    # ---- laterais (normais para fora) e base ----
    k = np.arange(n_loop)
    k2 = (k + 1) % n_loop
    t1, t2 = loop[k], loop[k2]
    b1, b2 = bot_start + k, bot_start + k2
    wall_tris = np.concatenate([
        np.stack([t1, b1, b2], axis=1),
        np.stack([t1, b2, t2], axis=1),
    ])
    base_tris = np.stack([np.full(n_loop, center_index), b2, b1], axis=1)

    tris = np.concatenate([top_tris, wall_tris, base_tris]).astype(np.int32)

    return {
        "verts": verts.astype(np.float32),
        "tris": tris,
        "size_mm": (float(width_mm), float(height_mm), float(base_mm + max(0.0, heights.max()))),
        "grid": (nx, ny),
        "pixel_mm": float(pixel_mm),
        "resampled": bool(resampled),
        "relief_min_mm": float(heights.min()),
        "relief_max_mm": float(heights.max()),
    }


def is_closed_manifold(tris):
    """Toda aresta aparece exatamente 2 vezes, uma em cada sentido (malha fechada e orientada)."""

    t = np.asarray(tris, dtype=np.int64)
    edges = np.concatenate([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]])
    n = int(t.max()) + 1
    forward = edges[:, 0] * n + edges[:, 1]
    backward = edges[:, 1] * n + edges[:, 0]
    forward.sort()
    backward.sort()
    if has_duplicates(forward):
        return False
    return bool(np.array_equal(forward, backward))


def mesh_volume(verts, tris):
    """Volume (mm³) pelo teorema da divergência; positivo = normais para fora."""

    v = np.asarray(verts, dtype=np.float64)
    t = np.asarray(tris, dtype=np.int64)
    a, b, c = v[t[:, 0]], v[t[:, 1]], v[t[:, 2]]
    return float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6.0)
