"""
0_46_8: mapeamento da textura que ACOMPANHA a superfície (numpy puro, sem Qt).

O mapeamento antigo (apply.box_uv) projetava cada vértice no plano do eixo dominante da normal. Nas quinas
arredondadas e nos arredondamentos de borda o eixo dominante muda de repente (a ~45 graus): a textura sai com emenda
diagonal, e a faixa de transição fica esticada (projeção rasante, até 1,4x nas quinas e 2x no arredondamento).
O lábio, que é a faixa curva entre a parede e o topo, pegava as duas trocas de uma vez.

Aqui a superfície é "desenrolada" como uma fita:
  u = comprimento de arco ao longo do contorno da capinha (retângulo de cantos arredondados), contínuo nas quinas;
  v = comprimento de arco no perfil: parede (em z), arredondamento da borda (raio*ângulo) e topo plano (para dentro).
Parede, arredondamento e topo/lábio viram UMA faixa contínua e (quase) isométrica: sem emenda e sem esticar.

Com `seamless`, o ladrilho é ajustado levemente (mesmo fator em u e v, para não deformar) para a volta fechar num
número inteiro de repetições: a emenda do início/fim do contorno some.
"""

import numpy as np

# regiões desenroladas como fita; as planas (fundo externo, fundo do bolso) continuam em projeção plana
RIBBON_REGIONS = ("walls_outer", "corners_outer", "edge_back_outer", "edge_lip_outer", "lip_outer", "walls_inner",
                  "edge_floor_inner", "lip_inner", "lip_under", "lip_bevel", "lip_recess")
INNER_RIBBONS = ("walls_inner", "edge_floor_inner", "lip_inner", "lip_under", "lip_bevel", "lip_recess")
LIP_PROFILE_NAMES = ("lip_inner", "lip_under", "lip_bevel", "lip_recess")


def outline_length(a, b, r):
    r = min(max(float(r), 0.0), a, b)
    return 4.0 * (a - r) + 4.0 * (b - r) + 2.0 * np.pi * r


def outline_param(x, y, a, b, r):
    """
    (s, dist, L) do contorno: retângulo centrado de semi-eixos a, b e cantos de raio r.
    s = comprimento de arco no sentido anti-horário visto de cima, a partir do meio do lado de baixo (-y), em [0, L);
    dist = distância com sinal ao contorno (positiva fora); L = perímetro.
    """
    x, y = np.asarray(x, dtype=np.float64), np.asarray(y, dtype=np.float64)
    r = min(max(float(r), 1e-9), a, b)
    X, Y = np.abs(x), np.abs(y)
    px, py = X - (a - r), Y - (b - r)
    dist = np.hypot(np.maximum(px, 0.0), np.maximum(py, 0.0)) + np.minimum(np.maximum(px, py), 0.0) - r
    side_len = b - r                                   # lado reto vertical de cada quadrante
    arc_len = 0.5 * np.pi * r
    top_len = a - r
    quarter = side_len + arc_len + top_len

    corner = (px > 0) & (py > 0)
    phi = np.arctan2(np.maximum(py, 0.0), np.maximum(px, 1e-300))
    q_right = np.clip(Y, 0.0, side_len)
    q_top = side_len + arc_len + (top_len - np.clip(X, 0.0, top_len))
    use_right = ~corner & (py <= 0) & (px >= py)       # lado x (inclui o interior mais perto dele)
    q = np.where(corner, side_len + r * phi, np.where(use_right, q_right, q_top))
    s = np.where((x >= 0) & (y >= 0), q,
        np.where((x < 0) & (y >= 0), 2.0 * quarter - q,
        np.where((x < 0) & (y < 0), 2.0 * quarter + q, 4.0 * quarter - q)))
    length = 4.0 * quarter
    s = np.mod(s - 3.0 * quarter, length)
    return s, dist, length


def profile_param(dist, z, z_min, z_max, edge_r):
    """Coordenada v (mm, arco no perfil; 0 no meio da altura, positiva para cima/para dentro no topo)."""
    dist, z = np.asarray(dist, dtype=np.float64), np.asarray(z, dtype=np.float64)
    zc = 0.5 * (z_min + z_max)
    e = max(0.0, min(float(edge_r), 0.5 * (z_max - z_min)))
    top0 = z_max - e
    bot0 = z_min + e
    out_d = np.maximum(dist + e, 0.0)
    inward = np.maximum(-(dist + e), 0.0)
    th_top = np.arctan2(np.maximum(z - top0, 0.0), out_d)
    t_top = (top0 - zc) + e * th_top + inward
    th_bot = np.arctan2(np.maximum(bot0 - z, 0.0), out_d)
    t_bot = -((zc - bot0) + e * th_bot + inward)
    return np.where(z >= top0, t_top, np.where(z <= bot0, t_bot, z - zc))


_LIP_CACHE = {}


def _lip_field(info):
    key = id(info)
    hit = _LIP_CACHE.get(key)
    if hit is None or hit[0] is not info:
        from texture_engine.lip_field import LipField
        if len(_LIP_CACHE) > 8:
            _LIP_CACHE.clear()
        hit = _LIP_CACHE[key] = (info, LipField.from_dict(info))
    return hit[1]


def ribbon_uv(points, spec, tile_mm, seamless=True):
    """
    (u, v, scale): coordenadas em mm da fita da região `spec` (precisa de spec["frame"]).
    scale = fator aplicado ao ladrilho (1.0 sem ajuste); o pixel da textura passa a medir tile_mm*scale/largura.
    """
    f = spec["frame"]
    p = np.asarray(points, dtype=np.float64)
    inset = float(f.get("inset", 0.0))
    a, b = f["width"] / 2.0 - inset, f["height"] / 2.0 - inset
    r = max(0.0, float(f["corner_r"]) - inset)
    s, dist, length = outline_param(p[:, 0], p[:, 1], a, b, r)
    # no perfil, a distância é medida ao contorno do ENVELOPE (sem o recuo do lábio interno)
    if inset:
        _s, dist, _l = outline_param(p[:, 0], p[:, 1], f["width"] / 2.0, f["height"] / 2.0, float(f["corner_r"]))
    if f.get("lip_profile") and spec["name"] in LIP_PROFILE_NAMES:
        # 0_28_30: no lábio o "v" é o comprimento de arco sobre o PERFIL real (face de baixo -> biséis -> sulco -> face reta),
        # contínuo entre as quatro regiões do lábio; a imagem acompanha a superfície em vez de projetar na vertical.
        v = _lip_field(f["lip_profile"]).arclen(p)
    else:
        v = profile_param(dist, p[:, 2], f["z_min"], f["z_max"], f["edge_r"])
    scale = 1.0
    if seamless and length > 0:
        n = max(1, int(round(length / float(tile_mm))))
        scale = (length / n) / float(tile_mm)
    u = (-s) if spec["name"] in INNER_RIBBONS else s          # de dentro do bolso a imagem não pode sair espelhada
    return u, v, scale


def surface_displacement(points, normals, spec, depth, tile_mm, seamless=True):
    """Deslocamento (mm) de cada ponto da região `spec` com o mapeamento que acompanha a superfície."""
    from texture_engine.apply import sample_depth
    h, w = depth.shape
    u, v, scale = ribbon_uv(points, spec, tile_mm, seamless)
    pixel = float(tile_mm) * scale / w
    return sample_depth(depth, u / pixel - 0.5, -v / pixel - 0.5)


def stretch_stats(verts, tris, uv):
    """
    Distorção por triângulo do mapa (u, v) em mm: max(sigma1, 1/sigma2) do jacobiano (1 = tamanho real, sem esticar).
    uv: (n, 2). Triângulos que cruzam a emenda do contorno são ignorados. Devolve array de razões.
    """
    verts = np.asarray(verts, dtype=np.float64)
    t = np.asarray(tris)
    p0, p1, p2 = verts[t[:, 0]], verts[t[:, 1]], verts[t[:, 2]]
    e1, e2 = p1 - p0, p2 - p0
    n = np.cross(e1, e2)
    area2 = np.linalg.norm(n, axis=1)
    ok = area2 > 1e-12
    x1 = np.linalg.norm(e1, axis=1)
    ex = e1 / np.where(x1 > 0, x1, 1)[:, None]
    ey = np.cross(n / np.where(area2 > 0, area2, 1)[:, None], ex)
    loc = np.stack([x1, np.einsum("ij,ij->i", e2, ex), np.einsum("ij,ij->i", e2, ey)], axis=1)
    A = np.stack([np.stack([x1, loc[:, 1]], axis=1), np.stack([np.zeros(len(t)), loc[:, 2]], axis=1)], axis=1)
    d1 = uv[t[:, 1]] - uv[t[:, 0]]
    d2 = uv[t[:, 2]] - uv[t[:, 0]]
    B = np.stack([d1, d2], axis=2)                      # colunas = diferenças em (u, v)
    with np.errstate(all="ignore"):
        J = B @ np.linalg.inv(A)
        sv = np.linalg.svd(J, compute_uv=False)
    ratio = np.maximum(sv[:, 0], 1.0 / sv[:, 1])        # 1 = tamanho real; 1,4 = esticado/encolhido 40%
    ratio[~ok | ~np.isfinite(ratio)] = np.nan
    return ratio
