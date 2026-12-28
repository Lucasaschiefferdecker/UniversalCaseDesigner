"""
Primitivas do corpo da capinha:
caixa arredondada (3 perfis), lábio frontal (perfil 2D varrido pelo bolso).
Tudo em numpy.
"""

import math

import numpy as np

from engine.mesh_utils import loft_rings, local_to_world


def rounded_profile(width, height, radius, nseg):
    """Retângulo com cantos circulares, anti-horário, arcos completos (nseg+1 pontos por canto)."""
    width = max(float(width), 1e-6)
    height = max(float(height), 1e-6)
    nseg = max(1, int(nseg))                      # 0 (ou negativo) dividia por zero no passo do arco
    radius = min(max(float(radius), 0.0), max(0.0, min(width, height) * 0.5 - 1e-5))
    if radius <= 1e-8:
        return np.array([(-width / 2, -height / 2), (width / 2, -height / 2),
                         (width / 2, height / 2), (-width / 2, height / 2)])
    pts = []
    corners = [
        (width / 2 - radius, height / 2 - radius, 0.0),
        (-width / 2 + radius, height / 2 - radius, 90.0),
        (-width / 2 + radius, -height / 2 + radius, 180.0),
        (width / 2 - radius, -height / 2 + radius, 270.0),
    ]
    for cx, cy, start in corners:
        for j in range(nseg + 1):
            a = math.radians(start + j * 90.0 / nseg)
            pts.append((cx + radius * math.cos(a), cy + radius * math.sin(a)))
    return np.array(pts)


def circle_profile(radius, n):
    ang = 2.0 * math.pi * np.arange(n) / n
    r = max(float(radius), 1e-6)
    return np.stack([r * np.cos(ang), r * np.sin(ang)], axis=1)


def _box_axes(size_x, size_y, size_z, axis):
    dims = {
        "X": (size_y, size_z, size_x),
        "Y": (size_x, size_z, size_y),
        "Z": (size_x, size_y, size_z),
    }
    axis = axis if axis in dims else "Z"
    u, v, d = (max(float(s), 1e-6) for s in dims[axis])
    return axis, u, v, d


def _ring_to_world(pts, z, axis):
    u = pts[:, 0]
    v = pts[:, 1]
    d = np.full(len(pts), z)
    return local_to_world(u, v, d, axis)


def edge_arc_height(size_x, size_y, size_z, edge_radius, edge_angle_deg, axis="Z"):
    """
    Altura (ao longo do eixo) do arco de cada borda de um `rounded_box(profile='edge_rounded')`: é o trecho em que o
    contorno ainda diminui. Acima de (topo - altura) o contorno é o cheio. 0 se a borda não é arredondada.
    Usa a mesma conta do rounded_box, para as duas coincidirem.
    """
    _axis, u_size, v_size, depth = _box_axes(size_x, size_y, size_z, axis)
    sin_t = math.sin(math.radians(max(0.0, min(90.0, float(edge_angle_deg)))))
    edge_r = max(0.0, float(edge_radius))
    if edge_r <= 1e-9 or sin_t <= 1e-9:
        return 0.0
    edge_r = min(edge_r, min(u_size, v_size) * 0.25)
    return min(edge_r, (depth * 0.5 - 1e-4) / sin_t) * sin_t


def rounded_box(size_x, size_y, size_z, corner_radius, segments,
                center=(0.0, 0.0, 0.0), axis="Z", profile="rounded",
                edge_radius=0.0, edge_angle_deg=0.0):
    """
    Prisma de contorno arredondado.

    profile='rounded'      : prisma reto.
    profile='edge_rounded' : as duas bordas do eixo `axis` arredondadas por um arco
                             de raio `edge_radius` varrendo `edge_angle_deg`
                             (0 = quina viva; 90 = quarto de círculo). O contorno
                             de cada anel é um offset concêntrico do original.
    """
    axis, u_size, v_size, depth = _box_axes(size_x, size_y, size_z, axis)
    seg = max(1, int(segments))
    r = max(0.0, float(corner_radius))
    r = min(r, max(0.0, min(u_size, v_size) * 0.5 - 1e-5))

    if profile == "edge_rounded":
        theta = math.radians(max(0.0, min(90.0, float(edge_angle_deg))))
        sin_t = math.sin(theta)
        edge_r = max(0.0, float(edge_radius))
        if edge_r > 1e-9 and sin_t > 1e-9:
            edge_r = min(edge_r, min(u_size, v_size) * 0.25)
            edge_rv = min(edge_r, (depth * 0.5 - 1e-4) / sin_t)
        else:
            edge_r = edge_rv = 0.0

        levels = []
        if edge_r > 0.0:
            n_arc = max(3, int(math.ceil(seg * theta / (math.pi * 0.5))))
            for k in range(n_arc + 1):
                phi = theta * (1.0 - k / n_arc)
                levels.append((-depth * 0.5 + edge_rv * (sin_t - math.sin(phi)),
                               edge_r * (1.0 - math.cos(phi))))
            for k in range(n_arc + 1):
                phi = theta * k / n_arc
                levels.append((depth * 0.5 - edge_rv * (sin_t - math.sin(phi)),
                               edge_r * (1.0 - math.cos(phi))))
        else:
            levels = [(-depth * 0.5, 0.0), (depth * 0.5, 0.0)]

        rings = []
        for z, inset in levels:
            ring_r = max(r - inset, 0.05) if r > 1e-8 else 0.0
            pts = rounded_profile(u_size - 2 * inset, v_size - 2 * inset, ring_r, seg)
            rings.append(_ring_to_world(pts, z, axis))
    else:
        pts = rounded_profile(u_size, v_size, r, seg)
        rings = [_ring_to_world(pts, -depth * 0.5, axis), _ring_to_world(pts, depth * 0.5, axis)]

    verts, tris = loft_rings(rings)
    return verts + np.asarray(center, dtype=np.float64), tris


# ----------------------------------------------------------------------
# Lábio frontal
# ----------------------------------------------------------------------

def build_lip_profile(thickness, z_bottom, z_top, wall_overlap,
                      recess_depth, recess_height, arc_segments):
    """Perfil 2D (d, z) do lábio: d = distância para dentro a partir da parede do bolso."""
    d0 = -float(wall_overlap)
    t = float(thickness)
    zb, zt = float(z_bottom), float(z_top)
    height = zt - zb
    s = max(0.0, float(recess_depth))
    h = max(0.0, float(recess_height))
    h = min(h, height - 2.0 * 0.3)
    s = min(s, h * 0.5, max(0.0, t - 0.4))
    use_recess = h > 0.05 and s > 0.05

    pts = [(d0, zb), (t, zb)]
    if use_recess:
        mid = (zb + zt) * 0.5
        z0, z1 = mid - h * 0.5, mid + h * 0.5
        R = (s * s + (h * 0.5) ** 2) / (2.0 * s)
        cd = t - s + R
        a_lo = math.atan2(-h * 0.5, s - R)
        a_hi = math.atan2(h * 0.5, s - R) - 2.0 * math.pi
        n = max(2, int(arc_segments))
        pts.append((t, z0))
        for k in range(1, n):
            a = a_lo + (a_hi - a_lo) * k / n
            pts.append((cd + R * math.cos(a), mid + R * math.sin(a)))
        pts.append((t, z1))
    pts += [(t, zt), (d0, zt)]
    return [tuple(p) for p in pts]


def fillet_profile(pts, width, segments, angle_limit_deg=30.0, protect_ends=True):
    """
    Bevel 2D do lábio: arredonda com um arco tangente
    (offset `width` a partir do vértice) cada vértice cujo ângulo de virada
    excede `angle_limit_deg`. Com protect_ends=True o primeiro e o último
    vértices (lado EXTERNO, junto à parede) ficam em quina reta.
    """
    pts = [np.asarray(p, dtype=np.float64) for p in pts]
    m = len(pts)
    seg = max(1, int(segments))
    out = []
    for i, v in enumerate(pts):
        if protect_ends and i in (0, m - 1):
            out.append(v)
            continue
        prev, nxt = pts[i - 1], pts[(i + 1) % m]
        e_in, e_out = v - prev, nxt - v
        l_in, l_out = np.linalg.norm(e_in), np.linalg.norm(e_out)
        if l_in < 1e-9 or l_out < 1e-9:
            out.append(v)
            continue
        d_in, d_out = e_in / l_in, e_out / l_out
        cosang = float(np.clip(np.dot(d_in, d_out), -1.0, 1.0))
        alpha = math.acos(cosang)                      # ângulo de virada
        if math.degrees(alpha) <= angle_limit_deg:
            out.append(v)
            continue
        tan_len = min(float(width), 0.5 * l_in, 0.5 * l_out)
        if tan_len < 1e-6:
            out.append(v)
            continue
        radius = tan_len / math.tan(alpha / 2.0)
        p1 = v - d_in * tan_len
        bis = d_out - d_in
        nb = np.linalg.norm(bis)
        if nb < 1e-9:
            out.append(v)
            continue
        center = v + bis / nb * (radius / math.cos(alpha / 2.0))
        p2 = v + d_out * tan_len
        a1 = math.atan2(*(p1 - center)[::-1])
        a2 = math.atan2(*(p2 - center)[::-1])
        delta = (a2 - a1 + math.pi) % (2 * math.pi) - math.pi
        for k in range(seg + 1):
            a = a1 + delta * k / seg
            out.append(center + radius * np.array([math.cos(a), math.sin(a)]))
    return out


def profile_issue(pts):
    """Texto do problema de um perfil 2D fechado do lábio (autointerseção, área nula/invertida) ou None se está ok."""

    p = [(float(a), float(b)) for a, b in pts]
    n = len(p)
    if n < 3:
        return "perfil com menos de 3 pontos"

    def orient(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    for i in range(n):
        a, b = p[i], p[(i + 1) % n]
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            c, d = p[j], p[(j + 1) % n]
            if orient(a, b, c) * orient(a, b, d) < -1e-12 and orient(c, d, a) * orient(c, d, b) < -1e-12:
                return "o perfil se cruza (arestas %d e %d)" % (i, j)
    area = 0.5 * sum(p[i][0] * p[(i + 1) % n][1] - p[(i + 1) % n][0] * p[i][1] for i in range(n))
    if abs(area) < 1e-4:
        return "área do perfil praticamente nula"
    return None


def lip_ring(pocket_w, pocket_h, pocket_r, profile_pts, segments, center=(0.0, 0.0, 0.0)):
    """Lábio como sólido próprio: o perfil (d, z) varrido ao longo do contorno do bolso."""
    seg = max(1, int(segments))
    base_r = max(float(pocket_r), 0.0)
    rings = []
    for d, z in profile_pts:
        pts = rounded_profile(pocket_w - 2.0 * d, pocket_h - 2.0 * d, max(base_r - d, 0.05), seg)
        rings.append(np.column_stack([pts, np.full(len(pts), z)]))
    verts, tris = loft_rings(rings, closed=True)
    return verts + np.asarray(center, dtype=np.float64), tris
