"""
MOTOR DIRETO - Fase 3b: relevo no PERFIL DO LÁBIO (face reta, sulco, biséis e face de baixo); numpy puro, sem Qt.

O lábio é um perfil 2D (d, z) varrido pelo contorno do bolso (engine.primitives.lip_ring; d = distância para dentro a partir da
parede do bolso). A grade sai direto da fórmula: u = posição no contorno (periódica), v = comprimento de arco no trecho EXPOSTO do
perfil. O resultado é a CAMADA A REMOVER (malha fechada entre duas folhas), que o case_builder subtrai da casca:

    folha de fora  = superfície + 2 x LIP_BIAS_MM (no ar)
    folha de dentro = superfície - profundidade (onde não há relevo ela fica LIP_BIAS_MM no ar)

Então a camada nunca tem espessura zero e, onde não há relevo, não toca no material. O lábio só AFUNDA.

Suavização (Fase 4 do plano PLANO_SUAVIZACAO_NA_MALHA): a PROFUNDIDADE da grade passa pelo mesh_melt antes dos limites de
espessura e de curvatura; o mapa entra cru.
"""

import numpy as np

from texture_engine import mesh_cache

LIP_BIAS_MM = 0.02          # folga no ar (cobre a diferença entre o arco exato e o polígono inscrito do lábio real)
MIN_STEP_MM = 0.03          # passo mínimo e máximo da grade
MAX_STEP_MM = 0.15
SHARP_TURN_DEG = 30.0       # virada maior que isto num vértice do perfil = quina viva (o relevo vai a zero nela)
START_D_MM = 0.02           # a camada começa um pouco para dentro do bolso (nunca entra na parede)


class LipError(ValueError):
    """O perfil do lábio não é atendido (mensagem em português para o usuário)."""


def exposed_chain(info, start_d=START_D_MM):
    """
    (pontos (n, 2), tipos (n-1,)) do trecho exposto do perfil, em ordem (face de baixo -> ... -> topo), começando em d >= start_d.
    `info` = {"pocket", "points", "kinds"} (engine.case_builder.lip_profile_info).
    """
    from texture_engine.lip_field import EXPOSED_KINDS

    pts = np.asarray(info["points"], dtype=np.float64)
    kinds = list(info["kinds"])
    n = len(pts)
    exposed = [k in EXPOSED_KINDS for k in kinds]
    if not any(exposed) or all(exposed):
        raise LipError("perfil do lábio sem trecho exposto reconhecível")
    first = next(i for i in range(n) if exposed[i] and not exposed[i - 1])
    chain, chain_kinds = [pts[first]], []
    i = first
    while exposed[i % n]:
        chain.append(pts[(i + 1) % n])
        chain_kinds.append(kinds[i % n])
        i += 1
    # corta o começo (parte escondida dentro da parede ou coberta pelo arredondamento interno do topo)
    while chain_kinds:
        a, b = chain[0], chain[1]
        if a[0] >= start_d - 1e-9:
            break
        if b[0] <= start_d + 1e-9:
            chain.pop(0)
            chain_kinds.pop(0)
            continue
        chain[0] = a + (b - a) * ((start_d - a[0]) / (b[0] - a[0]))
        break
    if not chain_kinds:
        raise LipError("o arredondamento interno do topo cobre todo o perfil do lábio")
    return np.array(chain), chain_kinds


def sample_chain(chain, kinds, step):
    """
    Reamostra o trecho em passos <= step mantendo os vértices originais. Devolve dict com, por amostra: p (d, z), v (arco),
    normal (d, z) para o ar, miter (fator do deslocamento no vértice), cap (profundidade máxima pela curvatura), seg (trecho).
    """
    seg = np.diff(chain, axis=0)
    length = np.linalg.norm(seg, axis=1)
    keep = length > 1e-9
    chain = np.vstack([chain[:1], chain[1:][keep]])
    kinds = [k for k, ok in zip(kinds, keep) if ok]
    seg, length = seg[keep], length[keep]
    direction = seg / length[:, None]
    normal = np.stack([direction[:, 1], -direction[:, 0]], axis=1)      # perfil anti-horário: normal para o ar
    cum = np.concatenate([[0.0], np.cumsum(length)])

    bends = []                                                          # (v, raio) das curvas CONVEXAS (dobram sob o relevo)
    vertex_n = [normal[0]]
    vertex_miter = [1.0]
    for i in range(1, len(seg)):
        a, b = direction[i - 1], direction[i]
        turn = float(np.arctan2(a[0] * b[1] - a[1] * b[0], np.dot(a, b)))
        m = normal[i - 1] + normal[i]
        m = m / max(float(np.linalg.norm(m)), 1e-12)
        vertex_n.append(m)
        vertex_miter.append(min(1.5, 1.0 / max(float(np.dot(m, normal[i])), 1e-6)))
        if turn > 1e-3:
            sharp = np.degrees(turn) > SHARP_TURN_DEG
            bends.append((cum[i], 0.0 if sharp else 0.9 * 0.5 * (length[i - 1] + length[i]) / turn))
    vertex_n.append(normal[-1])
    vertex_miter.append(1.0)

    p, v, nrm, miter, owner = [chain[0]], [0.0], [vertex_n[0]], [vertex_miter[0]], [0]
    for i in range(len(seg)):
        count = max(1, int(np.ceil(length[i] / step - 1e-9)))
        for k in range(1, count + 1):
            end = k == count
            p.append(chain[i] + seg[i] * (k / count))
            v.append(cum[i] + length[i] * (k / count))
            nrm.append(vertex_n[i + 1] if end else normal[i])
            miter.append(vertex_miter[i + 1] if end else 1.0)
            owner.append(i)
    v = np.array(v)
    cap = np.full(len(v), np.inf)
    for at, radius in bends:
        cap = np.minimum(cap, radius + np.abs(v - at))
    return {"p": np.array(p), "v": v, "normal": np.array(nrm), "miter": np.array(miter), "seg": np.array(owner),
            "kinds": kinds, "cum": cum, "cap": cap}


def chosen_fade(samples, chosen_kinds, blend_mm):
    """
    Fator 0..1 por amostra: 0 fora dos trechos escolhidos e nas fronteiras deles, 1 no miolo. A rampa nunca passa da metade do
    trecho contínuo escolhido (o lábio é estreito: com 1 mm de cada lado o relevo sumiria).
    """
    from texture_engine.case_direct import _smooth01

    v, cum, kinds = samples["v"], samples["cum"], samples["kinds"]
    fade = np.zeros(len(v))
    i = 0
    while i < len(kinds):
        if kinds[i] not in chosen_kinds:
            i += 1
            continue
        j = i
        while j + 1 < len(kinds) and kinds[j + 1] in chosen_kinds:
            j += 1
        lo, hi = cum[i], cum[j + 1]
        inside = (v >= lo - 1e-9) & (v <= hi + 1e-9)
        ramp = min(float(blend_mm), 0.5 * (hi - lo))
        if ramp > 0:
            fade[inside] = _smooth01(np.minimum(v[inside] - lo, hi - v[inside]) / ramp)
        else:
            fade[inside] = 1.0
        i = j + 1
    return fade


def contour(pocket_w, pocket_h, pocket_r, step, segments):
    """
    Contorno do bolso como (centros (n, 2), direções (n, 2)): o ponto a distância d para dentro é
    centro + (pocket_r - d) x direção. Os cantos são o MESMO polígono inscrito do lábio real (engine.primitives.lip_ring, com
    `segments` cordas por canto), cada corda subdividida em passos <= `step`; assim a camada cola na malha sem atravessá-la.
    Periódico (o último liga no primeiro), anti-horário.
    """
    a, b, r = pocket_w / 2.0 - pocket_r, pocket_h / 2.0 - pocket_r, pocket_r
    segments = max(1, int(segments))
    chord = 2.0 * r * np.sin(0.25 * np.pi / segments)
    per_chord = max(1, int(np.ceil(chord / step)))
    ends = ((a, b), (-a, b), (-a, -b), (a, -b))                          # fim de cada lado reto
    centers, directions = [], []
    for k, start in enumerate(((a, -b), (a, b), (-a, b), (-a, -b))):
        ang = (k - 1) * 0.5 * np.pi + 0.5 * np.pi * np.arange(segments + 1) / segments
        ring = np.stack([np.cos(ang), np.sin(ang)], axis=1)
        t = (np.arange(per_chord) / per_chord)[None, :, None]
        arc = (ring[:-1, None, :] * (1.0 - t) + ring[1:, None, :] * t).reshape(-1, 2)
        centers.append(np.tile(start, (len(arc), 1)))
        directions.append(arc)
        nxt = np.array(ends[k])
        span = float(np.hypot(*(nxt - np.array(start))))
        n_side = max(1, int(np.ceil(span / step)))
        t = np.arange(n_side)[:, None] / n_side
        centers.append(np.array(start) + t * (nxt - np.array(start)))
        directions.append(np.tile(ring[-1], (n_side, 1)))
    return np.concatenate(centers), np.concatenate(directions)


def grid_triangles(nu, nv):
    """Triângulos de uma grade (nu, nv) periódica em u e aberta em v (índice do vértice = u * nv + v)."""
    ids = np.arange(nu * nv).reshape(nu, nv)
    nxt = np.roll(ids, -1, axis=0)
    a, b, c, d = (x.reshape(-1) for x in (ids[:, :-1], nxt[:, :-1], nxt[:, 1:], ids[:, 1:]))
    return np.concatenate([np.stack([a, b, c], axis=1), np.stack([a, c, d], axis=1)])


def closed_sheets(outer, inner):
    """Malha fechada entre duas grades (nu, nv, 3) periódicas em u, com tampas nas pontas de v. Normal para fora."""
    nu, nv = outer.shape[:2]
    verts = np.concatenate([outer.reshape(-1, 3), inner.reshape(-1, 3)])
    ids = np.arange(nu * nv).reshape(nu, nv)
    nxt = np.roll(ids, -1, axis=0)

    def quads(a, b, c, d):
        a, b, c, d = (x.reshape(-1) for x in (a, b, c, d))
        return np.concatenate([np.stack([a, b, c], axis=1), np.stack([a, c, d], axis=1)])

    off = nu * nv
    tris = np.concatenate([
        quads(ids[:, :-1], nxt[:, :-1], nxt[:, 1:], ids[:, 1:]),                              # folha de fora
        quads(ids[:, :-1] + off, ids[:, 1:] + off, nxt[:, 1:] + off, nxt[:, :-1] + off),      # folha de dentro
        quads(ids[:, 0], ids[:, 0] + off, nxt[:, 0] + off, nxt[:, 0]),                        # ponta v = 0
        quads(ids[:, -1], nxt[:, -1], nxt[:, -1] + off, ids[:, -1] + off),                    # ponta v = fim
    ])
    t = verts[tris]
    if np.einsum("ij,ij->i", t[:, 0], np.cross(t[:, 1], t[:, 2])).sum() < 0:
        tris = tris[:, [0, 2, 1]]
    return verts, tris


def build_lip_layer(depth, inner, settings, regions, lip_thickness_mm=0.8, max_inward_mm=None, start_d_mm=0.0,
                    workers=1, cancel_check=None, segments=6):
    """_build_lip_layer com ponto de retorno em cache (mesh_cache)."""
    key = mesh_cache.make_key(lip=True, depth=depth, inner=inner, settings=settings, regions=sorted(regions),
                              thickness=lip_thickness_mm, max_inward=max_inward_mm, start=start_d_mm, segments=segments)
    saved = mesh_cache.load(key)
    if saved is not None:
        return {"verts": saved[0]["verts"], "tris": saved[0]["tris"], "info": saved[1]}
    out = _build_lip_layer(depth, inner, settings, regions, lip_thickness_mm, max_inward_mm, start_d_mm, workers,
                           cancel_check, segments)
    if out is not None:
        mesh_cache.save(key, {"verts": out["verts"], "tris": out["tris"]}, out["info"])
    return out


def _build_lip_layer(depth, inner, settings, regions, lip_thickness_mm, max_inward_mm, start_d_mm, workers,
                     cancel_check, segments):
    """
    Camada a remover do lábio para as `regions` (nomes "lip_*") escolhidas. Devolve None se não sobra relevo, ou
    {"verts", "tris", "info"} no sistema da capinha. `depth` = mapa (H, W) em mm; `inner` = bolso de texture_geometry (com
    "lip_profile"); `start_d_mm` = até onde o arredondamento interno do topo cobre a face de baixo; `segments` = segmentos por
    canto do lábio real (parâmetro edge_segments).
    """
    from texture_engine import antialias as aa
    from texture_engine import apply as ap
    from texture_engine import height_field as hf
    from texture_engine import melt
    from texture_engine import mesh_melt as mm
    from texture_engine.geodesic import displacement_pixels
    from texture_engine.quality import sanitize_quality
    from texture_engine.test_model import Cancelled

    info = (inner or {}).get("lip_profile")
    if not info:
        raise LipError("o perfil do lábio não está disponível para este projeto")
    pocket_w, pocket_h, pocket_r = (float(v) for v in info["pocket"])
    tile_mm = float(settings["tile_mm"])
    level = melt.level_of(settings)
    mesh_level = level if melt.is_on(level) else None
    a_map, plan, prep = hf.prepare_map(depth, tile_mm, settings)
    pixel = prep["pixel_mm"]
    step = float(np.clip(pixel * 2.0 ** hf.step_exponent(plan["mode"], pixel), MIN_STEP_MM, MAX_STEP_MM))

    chain, kinds = exposed_chain(info, max(START_D_MM, float(start_d_mm)))
    deepest = float(chain[:, 0].max()) + 2.0 * LIP_BIAS_MM
    if pocket_r <= deepest + 0.05:
        raise LipError("o raio do canto do bolso (%.2f mm) é pequeno demais para texturizar o lábio (precisa passar de %.2f mm)"
                       % (pocket_r, deepest + 0.05))

    cap_triangles = int(sanitize_quality(settings)["max_triangles"])
    perimeter = 2.0 * (pocket_w + pocket_h)
    length = float(np.linalg.norm(np.diff(chain, axis=0), axis=1).sum())
    estimate = 4.0 * (perimeter / step) * (length / step)
    if estimate > cap_triangles:
        step *= float(np.sqrt(estimate / cap_triangles))

    samples = sample_chain(chain, kinds, step)
    chosen_kinds = {ap.LIP_PROFILE_REGIONS[name] for name in regions}
    fade = chosen_fade(samples, chosen_kinds, max(0.0, float(settings.get("edge_blend_mm", 0.0) or 0.0)))
    if not fade.any():
        return None
    centers, normals = contour(pocket_w, pocket_h, pocket_r, step, segments)
    nu, nv = len(centers), len(fade)

    specs = {spec["kind"]: spec for spec in ap._region_specs({"width": pocket_w, "height": pocket_h, "z_min": 0.0, "z_max": 1.0,
                                                              "corner_r": pocket_r, "edge_r": 0.0}, inner,
                                                             set(regions), float(lip_thickness_mm))}
    mip = aa.MipDepth(a_map)
    p_d, p_z = samples["p"][:, 0], samples["p"][:, 1]
    n_d, n_z = samples["normal"][:, 0], samples["normal"][:, 1]
    # 0_47_28: as profundidades SEM suavização têm a própria cache; ligar/trocar a suavização não as recalcula
    raw = {k: v for k, v in settings.items() if k not in ("smoothing", "smoothing_mm", "melt_low_memory")}
    key = mesh_cache.make_key(lip_raw=True, depth=depth, inner=inner, settings=raw, regions=sorted(regions),
                              thickness=lip_thickness_mm, start=start_d_mm, segments=segments)
    saved = mesh_cache.load(key)
    if saved is not None:
        depth_in, active = saved[0]["depth_in"], saved[0]["active"]
    else:
        depth_in = np.zeros((nu, nv))
        active = np.zeros((nu, nv), dtype=bool)      # o que a suavização pode mudar: trecho escolhido com rampa > 0
        for j in range(nv):
            if fade[j] <= 0.0:
                continue
            if cancel_check is not None and j % 8 == 0 and cancel_check():
                raise Cancelled()
            owner = samples["seg"][j]
            kind = samples["kinds"][owner]
            if kind not in specs:                       # amostra na junção: usa o trecho vizinho escolhido
                kind = samples["kinds"][min(owner + 1, len(samples["kinds"]) - 1)]
            if kind not in specs:
                continue
            points = np.empty((nu, 3))
            points[:, :2] = centers + (pocket_r - p_d[j]) * normals
            points[:, 2] = p_z[j]
            material_n = np.empty((nu, 3))
            material_n[:, :2] = -n_d[j] * normals
            material_n[:, 2] = n_z[j]
            value = displacement_pixels(points, material_n, specs[kind], a_map, tile_mm,
                                        bool(settings.get("surface_mapping", True)), bool(settings.get("seamless_wrap", True)),
                                        bool(settings.get("geodesic_displacement", True)), np.full(nu, step), mip)
            depth_in[:, j] = -np.minimum(value, 0.0) * fade[j]
            active[:, j] = True
        mesh_cache.save(key, {"depth_in": depth_in, "active": active}, {})
    melt_info = None
    if mesh_level:
        base = np.empty((nu, nv, 3))                 # a folha sem relevo
        base[:, :, :2] = centers[:, None, :] + (pocket_r - p_d)[None, :, None] * normals[:, None, :]
        base[:, :, 2] = p_z[None, :]
        melted, melt_info = mm.melt_mesh(base.reshape(-1, 3), grid_triangles(nu, nv), depth_in.reshape(-1),
                                         active.reshape(-1), mesh_level, pixel, cancel_check=cancel_check,
                                         low_memory=bool(settings.get("melt_low_memory", True)))
        depth_in = np.maximum(melted, 0.0).reshape(nu, nv)          # o lábio só afunda
    if max_inward_mm is not None:
        np.minimum(depth_in, max(0.0, float(max_inward_mm)), out=depth_in)
    np.minimum(depth_in, samples["cap"][None, :], out=depth_in)
    if not np.any(depth_in > 0):
        return None

    def sheet(offset):
        off = offset * samples["miter"][None, :]
        d = p_d[None, :] + off * n_d[None, :]
        out = np.empty((nu, nv, 3))
        out[:, :, :2] = centers[:, None, :] + (pocket_r - d)[:, :, None] * normals[:, None, :]
        out[:, :, 2] = p_z[None, :] + off * n_z[None, :]
        return out

    ratio = np.clip(depth_in / (2.0 * LIP_BIAS_MM), 0.0, 1.0)
    h_inner = LIP_BIAS_MM * (1.0 - ratio * ratio * (3.0 - 2.0 * ratio)) - depth_in
    verts, tris = closed_sheets(sheet(np.full((nu, nv), 2.0 * LIP_BIAS_MM)), sheet(h_inner))
    return {"verts": verts, "tris": tris,
            "info": {"triangles": int(len(tris)), "step_mm": step, "max_depth_mm": float(depth_in.max()),
                     "suavizacao_malha": melt_info}}
