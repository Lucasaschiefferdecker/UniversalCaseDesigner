"""
0_47_0: deslocamento GEODÉSICO da textura (numpy + scipy, sem Qt e sem Boolean).

"Geodésico" aqui = a textura é posicionada pelo COMPRIMENTO DE ARCO sobre a própria superfície, e não pela sombra
(projeção) dela num plano. Três peças:

  1. region_pixels(): UMA função que devolve a coordenada (coluna, linha) do mapa de profundidade de qualquer ponto de
     uma região. O deslocamento e o campo de tamanho da malha adaptativa usam esta mesma função, então a malha é
     refinada exatamente onde o relevo será amostrado.
       - paredes e lábio: fita desenrolada (mapping.py, já geodésica no contorno e no perfil);
       - fundo externo (tampa) e fundo do bolso: projeção plana CORRIGIDA no arredondamento da borda (peça 2).
  2. unfold_bottom_xy(): o arredondamento da borda do fundo (raio edge_r) vira arco de círculo; na projeção plana o
     arco é "espremido" (cos do ângulo) e a textura esticava até 2x a 60 graus. Aqui cada ponto do arco é empurrado
     para fora, no plano, até a distância ao longo da superfície (e * ângulo) medida a partir do miolo plano: é a
     aplicação exponencial a partir do contorno do miolo, exata na direção radial.
  3. geodesic_distance(): distância sobre a MALHA (não em linha reta) a partir de um conjunto de vértices-fonte:
     Dijkstra nas arestas (limite superior, erro até ~15%) + atualizações de Eikonal por triângulo (Kimmel-Sethian,
     vetorizadas) que tiram o viés da malha (erro típico < 2-3%). Usada para apagar o relevo perto dos furos e do lábio
     seguindo a superfície (a distância em linha reta atravessava o ar nas quinas).
"""

import numpy as np

from engine.mesh_utils import sorted_unique

# regiões planas (projeção em XY): só estas têm o arredondamento do fundo desenrolado pela peça 2
PLANAR_REGIONS = ("back_outer", "floor_inner")


# ---------------------------------------------------------------------------
# 2) Arredondamento do fundo desenrolado (comprimento de arco)
# ---------------------------------------------------------------------------

def _plan_distance_and_normal(x, y, a, b, r):
    """Distância com sinal ao retângulo de cantos arredondados (negativa dentro) e a normal unitária no plano."""
    r = min(max(float(r), 0.0), a, b)
    qx, qy = np.abs(x) - (a - r), np.abs(y) - (b - r)
    mx, my = np.maximum(qx, 0.0), np.maximum(qy, 0.0)
    out = np.hypot(mx, my)
    dist = out + np.minimum(np.maximum(qx, qy), 0.0) - r
    sx, sy = np.where(x >= 0, 1.0, -1.0), np.where(y >= 0, 1.0, -1.0)
    safe = np.where(out > 1e-12, out, 1.0)
    corner_n = np.stack([sx * mx / safe, sy * my / safe], axis=1)
    side_n = np.where((qx >= qy)[:, None], np.stack([sx, np.zeros_like(sx)], axis=1),
                      np.stack([np.zeros_like(sy), sy], axis=1))
    return dist, np.where((out > 1e-12)[:, None], corner_n, side_n)


def unfold_bottom_xy(points, frame):
    """
    (x', y') dos pontos com o arredondamento da borda do FUNDO (z perto de z_min) desenrolado: no arco, o ponto vai
    para fora (normal do contorno, no plano) ate a distancia ao longo da superficie, e*theta, contada do miolo plano.
    Fora do arco (miolo plano) devolve (x, y) sem mudar. frame: width, height, z_min, z_max, corner_r, edge_r.
    """
    p = np.asarray(points, dtype=np.float64)
    out = p[:, :2].copy()
    z_min, z_max = float(frame["z_min"]), float(frame["z_max"])
    e = max(0.0, min(float(frame.get("edge_r", 0.0)), 0.5 * (z_max - z_min)))
    if e <= 0.0 or not len(p):
        return out
    a, b = frame["width"] / 2.0, frame["height"] / 2.0
    dist, n_plan = _plan_distance_and_normal(p[:, 0], p[:, 1], a, b, float(frame["corner_r"]))
    horiz = dist + e                          # quanto o ponto ja entrou na zona do arco (>0 = dentro dela)
    vert = (z_min + e) - p[:, 2]              # quanto abaixo do centro do arco (>0 = dentro dela)
    in_arc = (horiz > 0.0) & (vert > 0.0)
    if not in_arc.any():
        return out
    theta = np.arctan2(horiz[in_arc], vert[in_arc])               # 0 = fundo plano, pi/2 = parede
    extra = e * theta - horiz[in_arc]                              # arco real - sombra no plano (>= 0)
    out[in_arc] += n_plan[in_arc] * extra[:, None]
    return out


def stretch_of_projection(theta):
    """Fator de esticamento da textura na projecao plana (1/cos theta) que o desenrolar elimina (so para relatorio)."""
    return 1.0 / np.maximum(np.cos(np.asarray(theta, dtype=np.float64)), 1e-9)


# ---------------------------------------------------------------------------
# 0_29_15: lado EXTERNO inteiro numa abertura única (sem emenda entre tampa, arredondamentos, paredes e topo)
# ---------------------------------------------------------------------------

CONTINUOUS_REGIONS = ("back_outer", "edge_back_outer", "walls_outer", "corners_outer", "edge_lip_outer", "lip_outer")


def unfold_outer_xy(points, frame):
    """
    (x', y') de pontos do envelope externo "aberto" no plano da tampa: cada ponto sai do miolo plano na direção da normal
    do contorno até a distância percorrida SOBRE o perfil (arredondamento de baixo, parede, arredondamento de cima, topo).
    Na tampa plana é o próprio (x, y). Contínuo em toda a volta. Nos lados retos não deforma; nos cantos verticais o
    desenho fica comprimido ao longo do contorno (um canto em forma de tigela não abre no plano sem deformar).
    """
    p = np.asarray(points, dtype=np.float64)
    out = p[:, :2].copy()
    z_min, z_max = float(frame["z_min"]), float(frame["z_max"])
    e = max(0.0, min(float(frame.get("edge_r", 0.0)), 0.5 * (z_max - z_min)))
    if not len(p):
        return out
    dist, n_plan = _plan_distance_and_normal(p[:, 0], p[:, 1], frame["width"] / 2.0, frame["height"] / 2.0,
                                             float(frame["corner_r"]))
    horiz = np.maximum(dist + e, 0.0)                       # quanto entrou na faixa do arredondamento / parede
    inward = np.maximum(-(dist + e), 0.0)                   # quanto está para dentro dessa faixa
    z = p[:, 2]
    low, high = z_min + e, z_max - e
    arc = 0.5 * np.pi * e
    wall = high - low
    s = arc + (z - low)                                      # parede
    bottom = z <= low
    s[bottom] = e * np.arctan2(horiz[bottom], np.maximum(low - z[bottom], 0.0))
    top = (z >= high) & ~bottom
    s[top] = arc + wall + e * np.arctan2(np.maximum(z[top] - high, 0.0), horiz[top]) + inward[top]
    flat_back = (z < 0.5 * (z_min + z_max)) & (horiz <= 0.0)
    move = np.where(flat_back, 0.0, s - e - dist)
    return out + n_plan * move[:, None]


# ---------------------------------------------------------------------------
# 1) Mapeamento unico para deslocamento e campo de tamanho
# ---------------------------------------------------------------------------

def region_pixels(points, normals, spec, shape, tile_mm, surface_mapping=True, seamless=True, geodesic=True):
    """
    (coluna, linha, pixel_mm) do mapa de profundidade para cada ponto da regiao `spec`; a amostra bilinear do mapa nesses
    valores e o deslocamento. Com o mesmo `spec`, devolve o mesmo que o caminho antigo quando geodesic=False.
    """
    from texture_engine.apply import box_uv
    from texture_engine.mapping import RIBBON_REGIONS, ribbon_uv

    h, w = shape
    pts = np.asarray(points, dtype=np.float64)
    if surface_mapping and spec["name"] in CONTINUOUS_REGIONS and spec.get("frame") is not None:
        pixel = float(tile_mm) / w
        xy = unfold_outer_xy(pts, spec["frame"])
        u, v = -xy[:, 0], xy[:, 1]                            # visto de fora da tampa: sem espelhar
    elif surface_mapping and spec["name"] in RIBBON_REGIONS:
        u, v, scale = ribbon_uv(pts, spec, tile_mm, seamless)
        pixel = float(tile_mm) * scale / w
    else:
        pixel = float(tile_mm) / w
        if geodesic and spec["name"] in PLANAR_REGIONS:
            xy = unfold_bottom_xy(pts, spec["frame"])
            nz = np.asarray(normals)[:, 2]
            sign = np.where(nz >= 0, 1.0, -1.0)
            u, v = sign * xy[:, 0], xy[:, 1]          # sempre projecao em Z: o eixo dominante nao troca mais a 45 graus
        else:
            u, v = box_uv(pts, np.asarray(normals))
    return u / pixel - 0.5, -v / pixel - 0.5, pixel


def displacement_pixels(points, normals, spec, depth, tile_mm, surface_mapping=True, seamless=True, geodesic=True,
                        footprint_mm=None, mip=None):
    """
    Deslocamento (mm) de cada ponto de `spec` (a amostragem do mapa nas coordenadas de region_pixels).
    0_28_18: com `mip` (antialias.MipDepth) e `footprint_mm` (escala da malha em cada ponto, mm), o ponto lê o mapa FILTRADO
    nessa escala (média do detalhe que a malha não consegue representar) em vez de um pixel solto. Sem eles: igual a antes.
    """
    from texture_engine.apply import sample_depth

    if spec["name"] == "surface":          # 0_28_11: malha genérica -> triplanar misturado (sem troca brusca de eixo)
        from texture_engine.apply import displacement_triplanar
        return displacement_triplanar(points, normals, depth, tile_mm, footprint_mm=footprint_mm, mip=mip)
    col, row, pixel = region_pixels(points, normals, spec, depth.shape, tile_mm, surface_mapping, seamless, geodesic)
    if mip is not None and footprint_mm is not None:
        return mip.sample(col, row, np.asarray(footprint_mm, dtype=np.float64) / pixel)
    return sample_depth(depth, col, row)


# ---------------------------------------------------------------------------
# 3) Distancia geodesica sobre a malha
# ---------------------------------------------------------------------------

def _eikonal_candidates(verts, tris, dist):
    """
    Para cada triangulo e cada vertice C com os outros dois (A, B) conhecidos: u_C da frente de onda plana |grad u| = 1
    (Kimmel-Sethian) e se o raio da fonte cai dentro da aresta AB. Devolve (indice de C, candidato) so dos validos.
    """
    out_idx, out_val = [], []
    for rot in range(3):
        ia, ib, ic = tris[:, rot], tris[:, (rot + 1) % 3], tris[:, (rot + 2) % 3]
        ua, ub = dist[ia], dist[ib]
        known = np.isfinite(ua) & np.isfinite(ub)
        if not known.any():
            continue
        ia, ib, ic, ua, ub = ia[known], ib[known], ic[known], ua[known], ub[known]
        pa, pb, pc = verts[ia], verts[ib], verts[ic]
        ab, ac = pb - pa, pc - pa
        c = np.linalg.norm(ab, axis=1)
        cx = (ab * ac).sum(axis=1) / np.maximum(c, 1e-300)                      # C no sistema A=(0,0), B=(c,0)
        cy = np.sqrt(np.maximum((ac * ac).sum(axis=1) - cx * cx, 0.0))
        gx = (ub - ua) / np.maximum(c, 1e-300)
        ok = (np.abs(gx) < 1.0) & (cy > 1e-12) & (c > 1e-12)
        gy = np.sqrt(np.maximum(1.0 - gx * gx, 0.0))
        gy_safe = np.where(gy > 1e-12, gy, 1.0)
        hit = cx - cy * gx / gy_safe                                            # onde o raio que chega em C cruza AB
        ok &= (gy > 1e-12) & (hit >= 0.0) & (hit <= c)
        cand = ua + gx * cx + gy * cy
        out_idx.append(ic[ok])
        out_val.append(cand[ok])
    if not out_idx:
        return np.zeros(0, dtype=np.int64), np.zeros(0)
    return np.concatenate(out_idx), np.concatenate(out_val)


def geodesic_distance(verts, tris, sources, limit=np.inf, sweeps=64):
    """
    Distancia geodesica (mm) de cada vertice ao conjunto `sources` (indices), sobre a malha de triangulos `tris`
    (so as arestas/triangulos dados contam). Vertices alem de `limit` ou sem caminho ficam inf.
    Dijkstra nas arestas + ate `sweeps` passadas de atualizacao Eikonal por triangulo (para na convergencia).
    """
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import dijkstra

    verts = np.asarray(verts, dtype=np.float64)
    tris = np.asarray(tris, dtype=np.int64)
    n = len(verts)
    sources = sorted_unique(np.asarray(sources, dtype=np.int64))
    dist = np.full(n, np.inf)
    if not len(sources) or not len(tris):
        if len(sources):
            dist[sources] = 0.0
        return dist
    e = np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])
    key = sorted_unique(np.minimum(e[:, 0], e[:, 1]) * n + np.maximum(e[:, 0], e[:, 1]))
    lo, hi = key // n, key % n
    w = np.linalg.norm(verts[lo] - verts[hi], axis=1)
    graph = coo_matrix((np.concatenate([w, w]), (np.concatenate([lo, hi]), np.concatenate([hi, lo]))), shape=(n, n)).tocsr()
    dist = dijkstra(graph, directed=False, indices=sources, min_only=True,
                    limit=(np.inf if not np.isfinite(limit) else float(limit) * 1.2))
    band = np.isfinite(dist)
    if sweeps > 0 and band.sum() > len(sources):
        touch = band[tris].any(axis=1)
        sub = tris[touch]
        for _ in range(int(sweeps)):
            idx, val = _eikonal_candidates(verts, sub, dist)
            if not len(idx):
                break
            best = np.full(n, np.inf)
            np.minimum.at(best, idx, val)
            better = best < dist - 1e-9
            better[sources] = False
            if not better.any():
                break
            dist = np.where(better, best, dist)
    if np.isfinite(limit):
        dist = np.where(dist <= float(limit), dist, np.inf)
    return dist


def rim_vertices(verts, tris, label):
    """Vertices na borda da regiao: de um triangulo com rotulo > 0 e tambem de um triangulo sem rotulo."""
    n = len(verts)
    labeled = np.zeros(n, dtype=bool)
    other = np.zeros(n, dtype=bool)
    from texture_engine import memory as mem
    for lo, hi in mem.block_ranges(len(tris)):
        t = tris[lo:hi]
        lab = np.asarray(label[lo:hi]) > 0
        if lab.any():
            labeled[t[lab].ravel()] = True
        if (~lab).any():
            other[t[~lab].ravel()] = True
    return np.nonzero(labeled & other)[0]


def geodesic_band_distance(verts, tris, label, sources, margin_mm, vertex_ids):
    """
    Distancia geodesica (mm, ao longo da SUPERFICIE texturizada) de cada vertice de `vertex_ids` ate o conjunto
    `sources`, so dentro de `margin_mm` (alem disso: inf). So triangulos da regiao (rotulo > 0) com algum vertice a
    menos de `margin_mm` em linha reta de uma fonte entram no grafo (a distancia geodesica nunca e menor que a reta).
    """
    from scipy.spatial import cKDTree

    from texture_engine import memory as mem

    verts = np.asarray(verts, dtype=np.float64)
    tris = np.asarray(tris)
    out = np.full(len(vertex_ids), np.inf)
    if not len(sources) or margin_mm <= 0:
        return out
    tree = cKDTree(verts[sources])
    near = np.zeros(len(verts), dtype=bool)
    limit = float(margin_mm) * 1.25
    for lo, hi in mem.block_ranges(len(verts)):
        d, _ = tree.query(verts[lo:hi], distance_upper_bound=limit)
        near[lo:hi] = np.isfinite(d)
    keep_parts = []
    for lo, hi in mem.block_ranges(len(tris)):
        t = np.asarray(tris[lo:hi])
        ok = (np.asarray(label[lo:hi]) > 0) & near[t].any(axis=1)
        if ok.any():
            keep_parts.append(t[ok])
    if not keep_parts:
        return out
    sub = np.concatenate(keep_parts)
    dist = geodesic_distance(verts, sub, sources, limit=margin_mm)
    return dist[vertex_ids]
