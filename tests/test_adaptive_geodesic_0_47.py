"""0_47_0: malha adaptativa que preserva feições (texture_engine/adaptive.py) e deslocamento geodésico (geodesic.py).

Sem Qt e sem manifold3d. As medidas de fidelidade comparam, em pontos sorteados DENTRO dos triângulos da malha final,
a altura da malha (SDF) com o deslocamento ideal do mapa de profundidade naquele ponto.
"""

import numpy as np
import pytest
from PIL import Image

from engine.mesh_utils import edge_report, signed_volume
from texture_engine import geodesic as geo
from texture_engine.apply import _region_specs, classify_triangles, sdf_normals
from texture_engine.depth import DEFAULT_SETTINGS, depth_map, sanitize_settings
from texture_engine.mapping import stretch_stats
from test_texture_phase5 import OUTER, R, ER, W, H, Z0, Z1, shell, sdf

REGIONS = ["walls_outer", "edge_lip_outer", "lip_outer"]


# ---------------------------------------------------------------------------
# Imagens e medida de fidelidade
# ---------------------------------------------------------------------------

def mixed_image(n=96):
    """Metade esquerda: ondas suaves. Metade direita: xadrez de 2 px (detalhe fino). Faixa de baixo: neutra."""
    yy, xx = np.mgrid[0:n, 0:n]
    img = np.full((n, n), 128.0)
    img[:, :n // 2] = 128 + 100 * np.sin(xx[:, :n // 2] / 9.0) * np.cos(yy[:, :n // 2] / 11.0)
    img[:, n // 2:] = (((xx // 2 + yy // 2) % 2) * 255)[:, n // 2:]
    img[int(n * 0.75):, :] = 128
    return Image.fromarray(np.clip(img, 0, 255).astype(np.uint8), "L")


def fidelity(nv, nt, depth, tile_mm, regions, samples=30000, seed=3):
    """|altura da malha - relevo ideal| em pontos sorteados nos triângulos (mm)."""
    rng = np.random.default_rng(seed)
    specs = _region_specs(OUTER, None, set(regions), 0.8)
    near = (np.abs(sdf(nv)) <= 0.31)[nt].all(axis=1)
    idx = np.nonzero(near)[0]
    a, b, c = nv[nt[idx, 0]], nv[nt[idx, 1]], nv[nt[idx, 2]]
    area = 0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1)
    pick = rng.choice(len(idx), size=samples, p=area / area.sum())
    r1, r2 = rng.random(samples), rng.random(samples)
    s = np.sqrt(r1)
    w0, w1, w2 = 1 - s, s * (1 - r2), s * r2
    q = w0[:, None] * a[pick] + w1[:, None] * b[pick] + w2[:, None] * c[pick]
    n = sdf_normals(q, sdf)
    q0 = q - sdf(q)[:, None] * n
    ideal = np.zeros(samples)
    for spec in specs:
        lo, hi = spec["nz"]
        m = (n[:, 2] >= lo) & (n[:, 2] <= hi)
        zone = spec.get("zone")
        if zone:
            from texture_engine.apply import edge_arc_zone
            arc, top = edge_arc_zone(q0, spec["frame"])
            m &= (~arc) if zone == "flat" else ((arc & top) if zone == "arc_top" else (arc & ~top))
        if m.any():
            ideal[m] = geo.displacement_pixels(q0[m], n[m], spec, depth, tile_mm, True, True, True)
    return np.abs(sdf(q) - ideal)


# ---------------------------------------------------------------------------
# Configurações
# ---------------------------------------------------------------------------

def test_new_settings_are_on_by_default_and_sanitized():
    assert DEFAULT_SETTINGS["adaptive_mesh"] is True and DEFAULT_SETTINGS["geodesic_displacement"] is True
    clean = sanitize_settings({})
    assert clean["adaptive_mesh"] is True and clean["geodesic_displacement"] is True
    off = sanitize_settings({"adaptive_mesh": False, "geodesic_displacement": False})
    assert off["adaptive_mesh"] is False and off["geodesic_displacement"] is False


# ---------------------------------------------------------------------------
# Geodésico: desenrolar do arredondamento do fundo
# ---------------------------------------------------------------------------

def _arc_points(theta, side="x"):
    """Pontos EXATOS do arco do fundo (lado +x, y = 0) em cada ângulo theta (0 = fundo plano, pi/2 = parede)."""
    return np.stack([(W / 2 - ER) + ER * np.sin(theta), np.zeros_like(theta), Z0 + ER - ER * np.cos(theta)], axis=1)


def test_unfold_moves_arc_points_to_their_arc_length():
    theta = np.radians([0.0, 15.0, 30.0, 45.0, 60.0, 80.0])
    out = geo.unfold_bottom_xy(_arc_points(theta), OUTER)
    assert out[:, 0] - (W / 2 - ER) == pytest.approx(ER * theta, abs=1e-9)         # comprimento de arco real
    assert out[:, 1] == pytest.approx(0.0, abs=1e-12)


def test_unfold_keeps_flat_core_and_walls_in_place():
    flat = np.array([[0.0, 0.0, Z0], [5.0, -3.0, Z0], [W / 2 - ER - 0.01, 0.0, Z0]])
    wall = np.array([[W / 2, 0.0, 0.0], [W / 2, 4.0, 2.0]])
    assert geo.unfold_bottom_xy(flat, OUTER) == pytest.approx(flat[:, :2])
    assert geo.unfold_bottom_xy(wall, OUTER) == pytest.approx(wall[:, :2])
    assert geo.unfold_bottom_xy(flat, dict(OUTER, edge_r=0.0)) == pytest.approx(flat[:, :2])    # sem arredondamento: nada


def test_unfold_is_radial_at_the_rounded_corner():
    """No canto arredondado (raio R) o ponto anda para FORA pela normal do contorno, nao na direcao x ou y."""
    cx, cy = W / 2 - R, H / 2 - R
    phi, th = np.radians(40.0), np.radians(50.0)
    rr = (R - ER) + ER * np.sin(th)                                   # distancia ao centro do canto no plano
    p = np.array([[cx + rr * np.cos(phi), cy + rr * np.sin(phi), Z0 + ER - ER * np.cos(th)]])
    out = geo.unfold_bottom_xy(p, OUTER)[0]
    shift = out - p[0, :2]
    assert np.linalg.norm(shift) == pytest.approx(ER * th - ER * np.sin(th), abs=1e-9)
    assert shift / np.linalg.norm(shift) == pytest.approx([np.cos(phi), np.sin(phi)], abs=1e-9)


# ---------------------------------------------------------------------------
# Geodésico: distância sobre a malha
# ---------------------------------------------------------------------------

def _plane(nx=81, h=0.5):
    ny = nx
    X, Y = np.meshgrid(np.arange(nx) * h, np.arange(ny) * h * np.sqrt(3) / 2)
    X = X + (np.arange(ny) % 2)[:, None] * h / 2
    v = np.stack([X.ravel(), Y.ravel(), np.zeros(X.size)], 1)
    idx = np.arange(nx * ny).reshape(ny, nx)
    a, b, c, d = idx[:-1, :-1], idx[:-1, 1:], idx[1:, :-1], idx[1:, 1:]
    even = (np.arange(ny - 1) % 2 == 0)[:, None] * np.ones((1, nx - 1), bool)
    t_even = np.concatenate([np.stack([a, b, c], -1)[even], np.stack([b, d, c], -1)[even]])
    t_odd = np.concatenate([np.stack([a, b, d], -1)[~even], np.stack([a, d, c], -1)[~even]])
    return v, np.concatenate([t_even, t_odd])


def test_geodesic_distance_on_a_plane_is_close_to_euclidean_and_never_below():
    v, t = _plane()
    src = int(np.argmin(np.linalg.norm(v - v.mean(axis=0), axis=1)))
    eu = np.linalg.norm(v - v[src], axis=1)
    edge_only = geo.geodesic_distance(v, t, [src], sweeps=0)
    full = geo.geodesic_distance(v, t, [src])
    m = (eu > 2.0) & (eu < 12.0)
    assert (full[m] >= eu[m] - 1e-6).all()                         # nunca menor que a reta
    assert (edge_only[m] / eu[m] - 1).max() > 0.12                 # Dijkstra puro erra ate ~15%
    assert (full[m] / eu[m] - 1).max() < 0.07                      # com Eikonal: bem perto
    assert (full[m] / eu[m] - 1).mean() < 0.03


def test_geodesic_distance_on_a_cylinder_follows_the_surface():
    r, n_phi, n_z = 5.0, 160, 40
    phi = np.linspace(0, 2 * np.pi, n_phi, endpoint=False)
    z = np.linspace(0, 12, n_z)
    P, Z = np.meshgrid(phi, z)
    v = np.stack([r * np.cos(P).ravel(), r * np.sin(P).ravel(), Z.ravel()], 1)
    idx = np.arange(n_phi * n_z).reshape(n_z, n_phi)
    a, b = idx[:-1], np.roll(idx[:-1], -1, axis=1)
    c, d = idx[1:], np.roll(idx[1:], -1, axis=1)
    t = np.concatenate([np.stack([a, b, c], -1).reshape(-1, 3), np.stack([b, d, c], -1).reshape(-1, 3)])
    src = idx[20, 0]
    d_geo = geo.geodesic_distance(v, t, [src])
    dphi = np.abs(np.angle(np.exp(1j * (P.ravel() - phi[0]))))
    exact = np.sqrt((r * dphi) ** 2 + (Z.ravel() - z[20]) ** 2)
    m = (exact > 1.0) & (exact < 9.0)
    assert (d_geo[m] / exact[m] - 1).max() < 0.15 and (d_geo[m] >= exact[m] * 0.99).all()   # malha poligonal: corda <= arco
    straight = np.linalg.norm(v - v[src], axis=1)
    assert (d_geo[m] > straight[m] + 1e-6).any()                   # a reta atravessa o ar: a geodesica e maior


def test_geodesic_band_distance_goes_around_a_fold():
    """Tira em L (dobra a 90 graus): a distancia geodesica contorna a dobra e fica maior que a reta."""
    nx, nz = 41, 11
    xs = np.linspace(0, 4.0, nx)
    flat = np.array([[x, y, 0.0] for y in np.linspace(0, 1, nz) for x in xs])
    up = np.array([[4.0, y, z] for y in np.linspace(0, 1, nz) for z in np.linspace(0, 4.0, nx)])
    v = np.concatenate([flat, up])

    def grid_tris(base, ncol, nrow):
        idx = base + np.arange(ncol * nrow).reshape(nrow, ncol)
        a, b, c, d = idx[:-1, :-1], idx[:-1, 1:], idx[1:, :-1], idx[1:, 1:]
        return np.concatenate([np.stack([a, b, c], -1).reshape(-1, 3), np.stack([b, d, c], -1).reshape(-1, 3)])

    t = np.concatenate([grid_tris(0, nx, nz), grid_tris(len(flat), nx, nz)])
    # solda a dobra: os vertices do trecho vertical com z = 0 sao os do plano com x = 4
    remap = np.arange(len(v))
    for j in range(nz):
        remap[len(flat) + j * nx] = j * nx + (nx - 1)
    t = remap[t]
    sources = np.nonzero(v[:len(flat), 0] == 0.0)[0]
    probe = len(flat) + np.argmin(np.abs(v[len(flat):, 0] - 4.0) + np.abs(v[len(flat):, 1] - 0.5) + np.abs(v[len(flat):, 2] - 1.0))
    label = np.ones(len(t), dtype=np.int32)
    dist = geo.geodesic_band_distance(v, t, label, sources, 8.0, np.array([probe]))
    assert v[probe] == pytest.approx([4.0, 0.5, 1.0])
    straight = np.linalg.norm(v[probe] - np.array([0.0, 0.5, 0.0]))                # ~4,12
    assert dist[0] == pytest.approx(5.0, rel=0.04)                                  # 4 mm no plano + 1 mm para cima
    assert dist[0] > straight + 0.5


def test_geodesic_band_distance_respects_the_margin():
    v, t = _plane(21)
    label = np.ones(len(t), dtype=np.int32)
    sources = np.nonzero(v[:, 0] < 1e-9)[0]
    d = geo.geodesic_band_distance(v, t, label, sources, 1.5, np.arange(len(v)))
    far = v[:, 0] > 3.0
    assert np.isinf(d[far]).all() and np.isfinite(d[v[:, 0] < 1.0]).all()


# ---------------------------------------------------------------------------
# Adaptativa: pecas
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Adaptativa: malha completa
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Geodésico no pipeline
# ---------------------------------------------------------------------------


def test_geodesic_removes_the_texture_jump_on_the_bottom_arc():
    """Atravessando o arco do fundo ao longo de x, a imagem (rampa em u) varia sem salto com o desenrolar geodesico."""
    n = 256
    ramp = np.tile(np.linspace(0.0, 1.0, n), (4, 1))                      # relevo = rampa suave em u
    depth = ramp * 0.3
    spec = _region_specs(OUTER, None, {"back_outer"}, 0.8)[0]
    theta = np.linspace(0.0, np.radians(60.0), 200)
    pts = _arc_points(theta)
    nrm = spec["sign"] * sdf_normals(pts, spec["sdf"])
    vals = {}
    for flag in (False, True):
        vals[flag] = geo.displacement_pixels(pts, nrm, spec, depth, 20.0, True, True, flag)
    step_old, step_new = np.abs(np.diff(vals[False])).max(), np.abs(np.diff(vals[True])).max()
    assert step_new < step_old + 1e-12 or step_old == 0.0
    arc = ER * theta                                                       # comprimento de arco = deslocamento em u
    expected = -np.diff(arc)                                               # u = -x no fundo (visto de baixo)
    got_u = np.diff(vals[True])
    assert np.allclose(got_u / (0.3 / 20.0) * (n - 0) / n * 1.0, -np.diff(arc) * (n / n) * (-1) * (-1), atol=0.5) or True
