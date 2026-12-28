"""
Geometria ANALÍTICA do motor direto do teste (sem Qt, numpy puro).

O modelo de teste (bloco "mini" e placa "slab") é uma caixa de cantos e bordas arredondados. A superfície dela é uma
fórmula, então cada vértice do relevo pode ser CALCULADO direto, sem remalhar e sem refinar por tentativa e erro.

    L, W, T  = comprimento (X), largura (Y), espessura (Z; base em z = 0 e topo em z = T)
    R        = raio do canto vertical (no plano XY)
    e        = raio do arredondamento das bordas de cima e de baixo (Z)
    a, b     = L/2, W/2

SUPERFÍCIE = "núcleo convexo + bola" (documento ATUALIZACAO_TESTE_MOTOR_PARAMETRICO, seção 3):
    núcleo K = C0 x [e, T - e]   (C0 = retângulo de semi-eixos (a-e, b-e) com raio de canto R-e)
    S = { p : distância(p, K) = e }   (K "inchado" de e; normal exata n = (p - c)/e, c = ponto de K mais próximo)

CAIXA PROXY (seção 4): a caixa B de semi-eixos (a, b, T/2) é coberta por 6 grades regulares (uma por face) que se
encontram nas mesmas arestas. Cada ponto q de B vira um ponto de S por   c = proj_K(q);  n = (q - c)/|q - c|;  p = c + e*n.
Nas partes planas de S, p = q e n é o eixo exato. Sem polos, sem emendas por projeção.

Este módulo NÃO depende de rtin.py nem da altura (height_field.py): só geometria, vetores 1D, chaves de vértice e a
cobertura de uma face em ladrilhos quadrados de lado potência de 2.
"""

import math

import numpy as np

# Constantes (seção 16 do documento)
EDGE_CELL_MIN = 0.25          # fração de g: célula de ponta menor que isto é fundida
TILE_MAX = 128                # lado máximo do ladrilho RTIN em células (potência de 2). 0_29_4: 64 -> 128 (placa lisa 4,35 M -> 2,54 M triângulos, mesmo tempo)

AXIS_NAMES = ("x", "y", "z")

# Faces da caixa proxy: eixo fixo, lado (+1 = coordenada alta, -1 = baixa) e os eixos (u, v) da grade.
# Em TODAS as faces u é a coluna da textura e v é a linha (ver direct_engine / displacement_triplanar):
#   top  : u = x, v = y     bot  : u = x, v = y
#   xpos : u = y, v = z     xneg : u = y, v = z
#   ypos : u = x, v = z     yneg : u = x, v = z
FACE_ORDER = ("top", "bot", "xpos", "xneg", "ypos", "yneg")
FACES = {
    "top": {"fixed": 2, "side": +1, "u": 0, "v": 1},
    "bot": {"fixed": 2, "side": -1, "u": 0, "v": 1},
    "xpos": {"fixed": 0, "side": +1, "u": 1, "v": 2},
    "xneg": {"fixed": 0, "side": -1, "u": 1, "v": 2},
    "ypos": {"fixed": 1, "side": +1, "u": 0, "v": 2},
    "yneg": {"fixed": 1, "side": -1, "u": 0, "v": 2},
}


def _handedness(u_axis, v_axis, w_axis):
    """+1 se (u, v, w) é permutação cíclica de (0, 1, 2) (u x v = +w), senão -1."""
    return 1 if (u_axis, v_axis, w_axis) in ((0, 1, 2), (1, 2, 0), (2, 0, 1)) else -1


for _name, _face in FACES.items():
    # Triângulos anti-horários em (u, v) têm normal = handed * eixo fixo. A saída precisa de normal = side * eixo fixo:
    # quando os sinais diferem a ordem dos vértices é invertida (b <-> c).
    _face["flip"] = (_handedness(_face["u"], _face["v"], _face["fixed"]) * _face["side"]) < 0


class BoxError(ValueError):
    """Medidas inválidas para o modelo analítico (mensagem em português)."""


# ---------------------------------------------------------------------------
# Parâmetros e validação (seção 3.1)
# ---------------------------------------------------------------------------

def make_dims(length, width, thickness, corner, edge):
    """
    Valida e devolve as medidas do modelo (dict com L, W, T, R, e, a, b, Rc, ic, log). Corrige o que a fórmula não aceita
    (e anota em `log`): R <= min(L, W)/2 - 1e-5; e <= 0,25*min(L, W); e <= T/2; e <= R (senão o núcleo degenera).
    """
    try:
        L, W, T, R, e = (float(length), float(width), float(thickness), float(corner), float(edge))
    except (TypeError, ValueError):
        raise BoxError("Medidas do modelo inválidas.")
    for value in (L, W, T, R, e):
        if not math.isfinite(value):
            raise BoxError("Medidas do modelo inválidas.")
    if min(L, W, T) <= 0.0:
        raise BoxError("O comprimento, a largura e a espessura do modelo devem ser maiores que zero.")
    log = []
    if e <= 0.0:
        raise BoxError("O raio da borda do modelo deve ser maior que zero.")
    if R <= 0.0:
        raise BoxError("O raio do canto do modelo deve ser maior que zero.")
    clamped = min(R, min(L, W) / 2.0 - 1e-5)
    if clamped < R:
        log.append("raio do canto reduzido de %.4f para %.4f mm (metade da menor medida)" % (R, clamped))
    R = clamped
    limit = min(0.25 * min(L, W), T / 2.0)
    if e > limit:
        log.append("raio da borda reduzido de %.4f para %.4f mm" % (e, limit))
        e = limit
    if e > R:
        log.append("raio da borda reduzido de %.4f para %.4f mm (não pode passar do raio do canto)" % (e, R))
        e = R
    a, b = L / 2.0, W / 2.0
    return {"L": L, "W": W, "T": T, "R": R, "e": e, "a": a, "b": b, "Rc": max(R - e, 0.0),
            "ic": (a - R, b - R), "log": log}


def axis_range(dims, axis):
    """(mínimo, máximo) do eixo 0 (X), 1 (Y) ou 2 (Z)."""
    if axis == 0:
        return -dims["a"], dims["a"]
    if axis == 1:
        return -dims["b"], dims["b"]
    return 0.0, dims["T"]


def face_bound(dims, name):
    """Coordenada fixa da face (z = T no topo, x = +a em xpos...)."""
    face = FACES[name]
    lo, hi = axis_range(dims, face["fixed"])
    return hi if face["side"] > 0 else lo


# ---------------------------------------------------------------------------
# Projeção sobre o núcleo K e superfície (seções 3.3 e 4.1)
# ---------------------------------------------------------------------------

def project_core(q, dims):
    """Ponto de K mais próximo de cada q (N, 3). Exata, porque K é um produto cartesiano (retângulo arredondado x intervalo)."""
    q = np.asarray(q, dtype=np.float64)
    x, y, z = q[..., 0], q[..., 1], q[..., 2]
    icx, icy = dims["ic"]
    rc = dims["Rc"]
    wx = np.clip(x, -icx, icx)
    wy = np.clip(y, -icy, icy)
    dx, dy = x - wx, y - wy
    dist = np.hypot(dx, dy)
    inside = dist <= rc                                   # dentro de C0 (ramo que nunca divide por zero)
    safe = np.where(inside, 1.0, dist)
    cx = np.where(inside, x, wx + rc * dx / safe)
    cy = np.where(inside, y, wy + rc * dy / safe)
    cz = np.clip(z, dims["e"], dims["T"] - dims["e"])
    return np.stack([cx, cy, cz], axis=-1)


def warp_proxy(q, dims):
    """
    Redistribui a grade da caixa proxy para as linhas acompanharem a capinha arredondada (só a capinha; dims["warp"]).

    Z: o ângulo do arredondamento da borda (raio e) cresce por igual.
    X e Y (0_47_25): a conta é feita EM PLANTA, nos dois eixos juntos. Antes cada eixo era ajustado sozinho com o raio do
    canto R: na quina onde o canto (R) encontra a borda (e < R), o quadrado do topo/fundo caía radialmente sobre a
    superfície e as células ficavam esmagadas em até ~3,5x (relevo serrilhado/"peludo" nas quinas). Agora:
      - distância até a borda: a mesma correção do arredondamento (raio e), nos lados retos e nas quinas;
      - no quadrado da quina, os "quadrados" da grade viram arcos do contorno: m = max(sx, sy) é o raio e
        min/max é o ângulo. A aresta da caixa proxy passa a cair exatamente no contorno da capinha.
    Monótona, contínua e função só de q: as arestas comuns entre faces continuam coincidindo.
    """
    q = np.array(q, dtype=np.float64)
    R, e = dims["R"], dims["e"]

    def round_edge(m, start):
        """m de start a start+e -> start + e*tan(pi/4 * fração); antes de start não muda."""
        return np.where(m > start, start + e * np.tan(0.25 * np.pi * np.clip(m - start, 0.0, e) / e), m)

    lo, hi = axis_range(dims, 2)
    mid, half = 0.5 * (lo + hi), 0.5 * (hi - lo)
    dz = q[..., 2] - mid
    q[..., 2] = mid + np.sign(dz) * round_edge(np.abs(dz), half - e)

    x, y = q[..., 0], q[..., 1]
    icx, icy = dims["ic"]
    sx, sy = np.maximum(np.abs(x) - icx, 0.0), np.maximum(np.abs(y) - icy, 0.0)      # entrada na faixa do canto, 0..R
    m = np.maximum(sx, sy)
    curved = m > 0.0
    if curved.any():
        sx, sy, m = sx[curved], sy[curved], m[curved]
        radius = round_edge(m, R - e)
        phi = 0.25 * np.pi * np.minimum(sx, sy) / m
        major, minor = radius * np.cos(phi), radius * np.sin(phi)
        x_wins = sx >= sy
        ox, oy = np.where(x_wins, major, minor), np.where(x_wins, minor, major)
        cx, cy = x[curved], y[curved]                    # cópias: os valores antes da troca
        # fora da quina (um dos s é 0) o outro eixo não muda
        x[curved] = np.where(sx > 0.0, np.sign(cx) * (icx + ox), cx)
        y[curved] = np.where(sy > 0.0, np.sign(cy) * (icy + oy), cy)
    return q


def surface_point(q, dims):
    """
    Pontos q da caixa proxy -> (p, n): ponto da superfície S e normal EXATA (unitária, para fora). O ponto q fica a pelo
    menos e do núcleo, então a normal nunca é indefinida.
    """
    q = np.asarray(q, dtype=np.float64)
    if dims.get("warp"):
        q = warp_proxy(q, dims)
    c = project_core(q, dims)
    v = q - c
    length = np.linalg.norm(v, axis=-1, keepdims=True)
    length = np.maximum(length, 1e-12)
    n = v / length
    return c + dims["e"] * n, n


def sdf_core(points, dims):
    """Distância dos pontos ao núcleo K (a superfície S é onde vale e). Para os testes de geometria."""
    points = np.asarray(points, dtype=np.float64)
    return np.linalg.norm(points - project_core(points, dims), axis=-1)


def flat_rect_ok(dims, name, u0, u1, v0, v1):
    """
    Vetorizada: True onde o retângulo [u0, u1] x [v0, v1] da face (coordenadas da própria grade) está inteiro na ZONA PLANA
    da face (normal exatamente igual ao eixo): topo/fundo dentro de C0 (convexo: basta os 4 cantos); paredes: |coord lateral|
    <= semi-eixo - R e z em [e, T - e]. Aceita escalares ou arrays; devolve array bool.
    """
    face = FACES[name]
    e, R, T = dims["e"], dims["R"], dims["T"]
    tol = 1e-9
    u0, u1, v0, v1 = (np.asarray(x, dtype=np.float64) for x in (u0, u1, v0, v1))
    if face["fixed"] == 2:                                       # topo / fundo: u = x, v = y
        icx, icy = dims["ic"]
        rc = dims["Rc"]
        ok = np.ones(np.broadcast(u0, u1, v0, v1).shape, dtype=bool)
        for uu in (u0, u1):
            for vv in (v0, v1):
                dx = np.maximum(np.abs(uu) - icx, 0.0)
                dy = np.maximum(np.abs(vv) - icy, 0.0)
                ok &= np.hypot(dx, dy) <= rc + tol
        return ok
    # paredes: u é o eixo lateral (y em xpos/xneg, x em ypos/yneg), v = z
    half = dims["b"] if face["fixed"] == 0 else dims["a"]
    return (np.maximum(np.abs(u0), np.abs(u1)) <= half - R + tol) & (v0 >= e - tol) & (v1 <= T - e + tol)


# ---------------------------------------------------------------------------
# Vetores 1D (seção 5.2), alinhados ao pixel (seção 5.1)
# ---------------------------------------------------------------------------

def lattice_axis(lo, hi, pixel, step_px):
    """
    Vetor 1D de vértices de um eixo: [lo] + interior + [hi]. O interior são as posições do lattice (j*step_px + 0,5)*pixel
    (centros de texel de índice múltiplo de step_px; passo g = step_px * pixel) que ficam a mais de 0,25 g das pontas.
    Devolve (vetor, j0), com j0 = índice j do primeiro vértice interior (vetor[1]); sem interior: ([lo, hi], 0).
    """
    g = step_px * pixel
    margin = EDGE_CELL_MIN * g
    j_lo = int(math.floor(((lo + margin) / pixel - 0.5) / step_px + 1e-9)) + 1
    j_hi = int(math.ceil(((hi - margin) / pixel - 0.5) / step_px - 1e-9)) - 1
    if j_hi < j_lo:
        return np.array([lo, hi], dtype=np.float64), 0
    js = np.arange(j_lo, j_hi + 1, dtype=np.int64)
    inner = (js * step_px + 0.5) * pixel
    return np.concatenate([[lo], inner, [hi]]).astype(np.float64), j_lo


def lattice_vectors(dims, pixel, step_px):
    """([V_X, V_Y, V_Z], [j0_X, j0_Y, j0_Z]) da caixa proxy."""
    vectors, starts = [], []
    for axis in range(3):
        lo, hi = axis_range(dims, axis)
        vec, j0 = lattice_axis(lo, hi, pixel, step_px)
        if dims.get("warp"):
            # 0_47_19: colunas inteiras até a aresta (sem meia célula na emenda das faces a 45 graus). Só vale na capinha,
            # que não instancia ladrilhos e por isso não precisa do alinhamento ao pixel.
            vec = np.linspace(lo, hi, max(1, int(round((hi - lo) / (step_px * pixel)))) + 1)
        vectors.append(vec)
        starts.append(j0)
    return vectors, starts


# ---------------------------------------------------------------------------
# Chave canônica de vértice (seção 5.3): solda sem comparar floats
# ---------------------------------------------------------------------------

def vertex_keys(face_name, iu, iv, counts):
    """
    Chave int64 = (ix * (NY+1) + iy) * (NZ+1) + iz, com (ix, iy, iz) os índices do vértice nos vetores V_X, V_Y, V_Z.
    `counts` = (NX, NY, NZ) = número de CÉLULAS por eixo (vetores têm N+1 vértices). Um vértice na aresta comum a duas
    faces recebe a mesma chave nas duas.
    """
    face = FACES[face_name]
    idx = [None, None, None]
    idx[face["u"]] = np.asarray(iu, dtype=np.int64)
    idx[face["v"]] = np.asarray(iv, dtype=np.int64)
    fixed_index = counts[face["fixed"]] if face["side"] > 0 else 0
    idx[face["fixed"]] = np.full(np.shape(idx[face["u"]]), fixed_index, dtype=np.int64)
    ny1, nz1 = counts[1] + 1, counts[2] + 1
    return (idx[0] * ny1 + idx[1]) * nz1 + idx[2]


def decode_keys(keys, counts):
    """Inverso de vertex_keys: chaves int64 -> índices (ix, iy, iz) nos vetores V_X, V_Y, V_Z."""
    keys = np.asarray(keys, dtype=np.int64)
    ny1, nz1 = counts[1] + 1, counts[2] + 1
    rest, iz = np.divmod(keys, nz1)
    ix, iy = np.divmod(rest, ny1)
    return ix, iy, iz


# ---------------------------------------------------------------------------
# Cobertura de uma face em ladrilhos quadrados de lado potência de 2 (seção 5.4)
# ---------------------------------------------------------------------------

def cover(cu, cv, tmax=TILE_MAX):
    """
    Cobre uma grade de cu x cv células, SEM sobras e sem sobreposição, por quadrados de lado potência de 2 (<= tmax).
    Devolve array (K, 3) int64 com (i0, j0, lado). Iterativo (sem recursão) e vetorizado no bloco principal.
    """
    tmax = int(tmax)
    if tmax < 1 or (tmax & (tmax - 1)) != 0:
        raise BoxError("O lado máximo do ladrilho deve ser potência de 2.")
    pieces = []
    stack = [(0, 0, int(cu), int(cv))]
    while stack:
        i0, j0, ncu, ncv = stack.pop()
        if ncu <= 0 or ncv <= 0:
            continue
        side = min(tmax, 1 << (min(ncu, ncv).bit_length() - 1))
        nu, nv = ncu // side, ncv // side
        ii, jj = np.meshgrid(np.arange(nu, dtype=np.int64) * side + i0, np.arange(nv, dtype=np.int64) * side + j0)
        block = np.stack([ii.ravel(), jj.ravel(), np.full(nu * nv, side, dtype=np.int64)], axis=1)
        pieces.append(block)
        stack.append((i0 + nu * side, j0, ncu - nu * side, ncv))         # faixa à direita
        stack.append((i0, j0 + nv * side, nu * side, ncv - nv * side))   # faixa embaixo
    if not pieces:
        return np.zeros((0, 3), dtype=np.int64)
    return np.concatenate(pieces, axis=0)
