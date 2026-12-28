"""
0_28_29: PRÉVIA DA TEXTURA COMO IMAGEM (numpy puro, sem Qt).

A prévia do 3D Viewer NÃO mexe na malha: a imagem da textura (a mesma que vira o mapa de altura do cálculo) é colada sobre
o modelo liso, para o olho ver como a textura vai cair. Para a prévia ser fiel, a imagem é posicionada pelo MESMO
mapeamento do cálculo final (texture_engine.geodesic.region_pixels: paredes e lábio em fita contínua, tampa e fundo do bolso
em projeção plana com o arredondamento desenrolado, ladrilho ajustado para a volta fechar sem emenda). Cada canto de cada
triângulo recebe a coordenada (s, t) da imagem; a placa de vídeo só interpola e repete a imagem (GL_REPEAT).

    preview_uv(corners, outer, inner, lip_mm, settings, image_shape) -> (uv (N*3, 3) float32, info)
        uv[:, :2] = (s, t) em fração da imagem (linha 0 da imagem = t 0); uv[:, 2] = 1 onde há textura, 0 onde não há.
    preview_image(gray, invert, max_side) -> array uint8 (H, W), lado em potência de 2 (repetição + mipmap em qualquer GPU).
"""

import numpy as np

MAX_SIDE = 2048


def _ribbon_period(spec, tile_mm, seamless):
    """Período de s (em voltas da imagem) do contorno da fita: s e s + período são o mesmo ponto do contorno."""
    from texture_engine.mapping import outline_length
    f = spec["frame"]
    inset = float(f.get("inset", 0.0))
    a, b = f["width"] / 2.0 - inset, f["height"] / 2.0 - inset
    r = max(0.0, float(f["corner_r"]) - inset)
    length = outline_length(a, b, r)
    scale = 1.0
    if seamless and length > 0:
        n = max(1, int(round(length / float(tile_mm))))
        scale = (length / n) / float(tile_mm)
    return length / (float(tile_mm) * scale)


def preview_uv(corners, outer, inner, lip_mm, settings, image_shape):
    """
    corners: (T*3, 3) cantos dos triângulos (coordenadas do modelo, mm), 3 seguidos = 1 triângulo.
    settings: as da textura do projeto (regions, tile_mm, surface_mapping, seamless_wrap, geodesic_displacement).
    image_shape: (altura, largura) da imagem final (a proporção do pixel é quadrada, como no cálculo).
    """
    from texture_engine import apply as ap
    from texture_engine.geodesic import CONTINUOUS_REGIONS, region_pixels
    from texture_engine.mapping import RIBBON_REGIONS

    corners = np.asarray(corners, dtype=np.float64)
    count = len(corners) // 3
    tris = np.arange(count * 3, dtype=np.int64).reshape(-1, 3)
    uv = np.zeros((count * 3, 3), dtype=np.float32)
    tile = float(settings.get("tile_mm", 20.0))
    surface = bool(settings.get("surface_mapping", True))
    seamless = bool(settings.get("seamless_wrap", True))
    geodesic = bool(settings.get("geodesic_displacement", True))
    h, w = int(image_shape[0]), int(image_shape[1])

    specs = ap._region_specs(outer, inner, set(settings.get("regions") or ()), float(lip_mm))
    label = ap.classify_triangles(corners, tris, specs, ap.DEFAULT_TOL_MM)
    info = {"triangles": int(count), "textured_triangles": 0, "regions": {}}
    for k, spec in enumerate(specs, start=1):
        sel = np.nonzero(label == k)[0]
        info["regions"][spec["name"]] = int(len(sel))
        if not len(sel):
            continue
        corner_ids = (sel[:, None] * 3 + np.arange(3)[None, :]).reshape(-1)
        pts = corners[corner_ids]
        normals = spec["sign"] * ap.sdf_normals(pts, spec["sdf"])
        # 0_29_14: o eixo da projeção é UM por triângulo (média das 3 normais). Com um por canto, o triângulo que cruzava
        # os 45 graus misturava duas projeções sem relação e a placa de vídeo interpolava entre elas: faixas riscadas.
        normals = np.repeat(normals.reshape(-1, 3, 3).sum(axis=1), 3, axis=0)
        col, row, _pixel = region_pixels(pts, normals, spec, (h, w), tile, surface, seamless, geodesic)
        s = ((col + 0.5) / w).reshape(-1, 3)
        t = ((row + 0.5) / h).reshape(-1, 3)
        if surface and spec["name"] in RIBBON_REGIONS and spec["name"] not in CONTINUOUS_REGIONS:
            # Triângulo que atravessa a emenda do contorno: os cantos ficam em pontas opostas de s. Como s e s + período
            # são o mesmo ponto, traz todos para perto do primeiro canto (a repetição da imagem cuida do resto).
            period = _ribbon_period(spec, tile, seamless)
            if period > 0:
                d = s - s[:, :1]
                d -= period * np.round(d / period)
                s = s[:, :1] + d
        out = np.empty((len(sel), 3, 3), dtype=np.float32)
        out[:, :, 0] = s
        out[:, :, 1] = t
        out[:, :, 2] = 1.0
        uv.reshape(count, 3, 3)[sel] = out
    info["textured_triangles"] = int(np.count_nonzero(label))
    if settings.get("auto_seam", True):
        from texture_engine import auto_seam
        info["seam"], info["seam_edges"] = auto_seam.compute(corners, uv, tile)
    return uv, info


def preview_image(gray, invert=False, max_side=MAX_SIDE):
    """
    Imagem final (PIL 'L') -> array uint8 (H, W) com lados em potência de 2 (até max_side). Com `invert` (mesma opção do
    cálculo) o brilho é invertido: claro = relevo, escuro = depressão, como o mapa de altura. O reamostrado é por média de área.
    """
    from PIL import Image

    img = gray.convert("L")
    w, h = img.size

    def pot(n):
        n = max(1, min(int(n), int(max_side)))
        p = 1
        while p * 2 <= n:
            p *= 2
        return p if n - p < p * 2 - n or p * 2 > max_side else p * 2

    target = (pot(w), pot(h))
    if target != (w, h):
        img = img.resize(target, Image.BOX if (target[0] < w or target[1] < h) else Image.BICUBIC)
    arr = np.asarray(img, dtype=np.uint8)
    if invert:
        arr = 255 - arr
    return np.ascontiguousarray(arr)
