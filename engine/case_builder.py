"""
Monta a capinha 3D a partir do JSON `ucd_cad_export_v2` (gerado por
geometry/cad_model.py). Fluxo de construção:

    casco (caixa externa - bolso + lábio)
      -> cutters sólidos (UNION)
      -> interseção com o envelope externo (raio da borda Z)
      -> FUROS por último: laterais/frontais (DIFFERENCE)
      -> RECOMPOSIÇÃO DO FUNDO (junção que devolve o fundo plano e homogêneo)
      -> furos da tampa (DIFFERENCE, face Traseira)
      -> RECOMPOSIÇÃO DO LÁBIO (`restore_lip`: devolve o que um furo lateral arrancou do lábio da tela)
      -> furos da tela (DIFFERENCE, face Frontal, normal +Z)

Os furos são SEMPRE cortados no final da capa (lábio, sólidos e raio da borda Z já concluídos).

A suavização da boca dos furos laterais (ex.: USB-C) e a margem de segurança do cutter entram
alguns décimos de mm no bolso e podem morder o fundo por dentro. Por isso os furos da tampa só
são calculados DEPOIS de o fundo ser recomposto (ver `restore_floor`).
"""

import math
import time
from dataclasses import dataclass, field

import numpy as np

from texture_engine import melt as texture_melt
from engine import cutters as ct
from engine.booleans import InvalidSolid, get_backend
from engine.mesh_utils import clean_mesh, edge_report, horizontal_slivers, signed_volume
from engine.postprocess import postprocess_mesh
from engine.parallel import TaskRunner, resolve_workers, split_chunks
from engine.primitives import build_lip_profile, edge_arc_height, fillet_profile, lip_ring, profile_issue, rounded_box
from engine.stl_io import to_stl_bytes


@dataclass
class CaseResult:
    vertices: np.ndarray
    triangles: np.ndarray
    report: list = field(default_factory=list)
    failed_cutters: int = 0
    seconds: float = 0.0
    workers: int = 1            # threads realmente usadas (1 = sem paralelismo)
    lip: "LipZone" = None       # onde o lábio começa/termina em Z

    def to_stl_bytes(self):
        return to_stl_bytes(self.vertices, self.triangles)

    def volume_mm3(self):
        return signed_volume(self.vertices, self.triangles)

    def is_watertight(self):
        return edge_report(self.triangles) == (0, 0)


def resolve_edge_smoothing(case_params, device, scope):
    def pick(*keys):
        for k in keys:
            v = case_params.get(k)
            if v is not None:
                return v
        return None

    if scope == "inner":
        angle = pick("inner_smoothing_angle_deg", "device_smoothing_angle_deg", "side_smoothing_angle_deg")
        radius = pick("inner_smoothing_radius_mm", "device_edge_radius_mm",
                      "side_smoothing_radius_mm", "outer_bevel_mm")
    else:
        angle = pick("outer_smoothing_angle_deg", "side_smoothing_angle_deg")
        radius = pick("outer_smoothing_radius_mm", "side_smoothing_radius_mm", "outer_bevel_mm")
    angle = max(0.0, min(90.0, float(angle or 0.0)))
    radius = max(0.0, float(radius or 0.0))
    sin_t = math.sin(math.radians(angle))
    thickness = float(device["thickness_mm"])
    if radius > 1e-9 and sin_t > 1e-9 and thickness > 0.0:
        radius = min(radius, max(0.0, (thickness * 0.5 - 1e-4) / sin_t))
    return angle, radius


def _outer_dims(cp, device):
    wall, back, clr = cp["wall_thickness_mm"], cp["back_thickness_mm"], cp["clearance_mm"]
    w = device["width_mm"] + 2 * clr + 2 * wall
    h = device["height_mm"] + 2 * clr + 2 * wall
    z_min = -device["thickness_mm"] / 2.0 - back
    z_max = device["thickness_mm"] / 2.0 + clr + cp["front_lip_height_mm"]
    return w, h, z_min, z_max


def _resolved_case_radius(cp, device):
    if cp.get("resolved_case_corner_radius_mm") is not None:
        return float(cp["resolved_case_corner_radius_mm"])
    explicit = cp.get("case_corner_radius_mm")
    if explicit is not None:
        return float(explicit)
    return float(device["corner_radius_mm"]) + float(cp["wall_thickness_mm"])


_FILLET_FLUSH_MM = 0.1       # degrau menor que isso entre a ponta do arredondamento e o plano do lábio é eliminado (vira rente)
LIP_SIMPLIFY_MM = 0.004        # tolerância da simplificação da camada do lábio (bem menor que a folga de 0,02 mm)
CAVITY_TOP_MM = 0.02           # faixa da cavidade repetida acima do topo (tira o filme coplanar do Boolean)
_FILLET_OVERLAP_MM = 0.1     # quanto o arredondamento interno do topo entra no corpo do lábio (evita planos coincidentes)


@dataclass(frozen=True)
class LipZone:
    """
    Onde fica o LÁBIO frontal (a moldura que segura a tela), em coordenadas do modelo (mm).
    z_start = onde o lábio COMEÇA (topo do bolso: p_top = metade da espessura do aparelho + folga);
    z_end   = onde ele TERMINA (topo da capinha). Horizontalmente ocupa de `wall_overlap` mm dentro da parede
    (d < 0) até `thickness` mm para dentro do bolso (d > 0), seguindo o contorno do bolso.
    """
    z_start: float
    z_end: float
    thickness: float
    wall_overlap: float
    pocket_w: float
    pocket_h: float
    pocket_r: float

    @property
    def height(self):
        return self.z_end - self.z_start

    def contains_z(self, z, tol=1e-6):
        return self.z_start - tol <= float(z) <= self.z_end + tol

    def describe(self):
        return ("Lábio: começa em Z=%.3f mm e termina em Z=%.3f mm (altura %.3f mm, %.3f mm para dentro do bolso, "
                "%.3f mm dentro da parede)" % (self.z_start, self.z_end, self.height, self.thickness,
                                                self.wall_overlap))


def lip_zone(cp, device):
    """Zona do lábio a partir dos parâmetros da capa e do aparelho (mesma conta do `build_shell`)."""
    clr = cp["clearance_mm"]
    _w, _h, _zmin, z_max = _outer_dims(cp, device)
    return LipZone(
        z_start=device["thickness_mm"] / 2.0 + clr,
        z_end=z_max,
        thickness=float(cp["front_lip_thickness_mm"]),
        wall_overlap=float(cp.get("lip_wall_overlap_mm", 0.3)),
        pocket_w=device["width_mm"] + 2 * clr,
        pocket_h=device["height_mm"] + 2 * clr,
        pocket_r=max(0.0, device["corner_radius_mm"] + clr),
    )


@dataclass
class _Chunk:
    """Resultado de um pedaço de cutters: sólidos prontos + (opcional) a união deles."""
    items: list                       # [(objeto, handle)] na ordem original
    tool: object = None               # união dos handles do pedaço (None se não pedida/falhou)
    error: Exception = None           # por que a união falhou (vai para o fallback um a um)
    logs: list = field(default_factory=list)
    failed: int = 0


def _with_stall_watch(method):
    """
    0_28_10: roda `method` com o vigia de travamento (engine/stall_watch.py): parado 60 s na mesma etapa de progresso =
    grava a pilha das threads em data/logs/travamento.log. Decorador (e não um método a mais) para o corpo de
    CaseBuilder.build continuar sendo o mesmo texto; functools.wraps mantém o nome e o código-fonte acessíveis.
    """
    import functools

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        self._progress_mark = (0, "iniciando")
        watch = None
        try:
            from engine import stall_watch
            watch = stall_watch.start(lambda: self._progress_mark)
        except Exception:  # noqa: BLE001 - o vigia nunca impede a geração
            watch = None
        try:
            return method(self, *args, **kwargs)
        finally:
            if watch is not None:
                watch.stop()
    return wrapper


def final_lip_profile(cp, zone, wall_overlap=None, log=None):
    """
    Perfil (d, z) FINAL do lábio (recesso + bevel, com os mesmos recuos de segurança do `_lip_mesh`) e a faixa em z do
    recesso (None se não há). Extraído para a texturização enxergar exatamente o mesmo perfil que vira malha.
    """
    log = log or (lambda _msg: None)
    overlap = zone.wall_overlap if wall_overlap is None else float(wall_overlap)
    lip_h, lip_t = cp["front_lip_height_mm"], cp["front_lip_thickness_mm"]
    seg = max(1, int(cp.get("edge_segments", 6)))
    rec_h_def = lip_h - 0.6
    rec_h_def = rec_h_def if rec_h_def >= 0.3 else 0.0
    rec_h = float(cp.get("lip_recess_height_mm", rec_h_def) or 0.0)
    rec_d = float(cp.get("lip_recess_depth_mm", min(0.5 * lip_t, rec_h * 0.5)) or 0.0)
    profile = build_lip_profile(lip_t, zone.z_start, zone.z_end, overlap, rec_d, rec_h, seg)
    bevel = float(cp.get("lip_bevel_mm", cp.get("inner_bevel_mm", 0.3)) or 0.0)
    bevel = min(bevel, lip_h * 0.4, lip_t * 0.4)
    raw_issue = profile_issue(profile)
    if raw_issue:
        log("AVISO lábio (altura %.2f mm): perfil com recesso inválido (%s); lábio feito sem o recesso"
            % (lip_h, raw_issue))
        profile = build_lip_profile(lip_t, zone.z_start, zone.z_end, overlap, 0.0, 0.0, seg)
    recess = None
    h = min(max(0.0, rec_h), (zone.z_end - zone.z_start) - 0.6)
    s_d = min(max(0.0, rec_d), h * 0.5, max(0.0, lip_t - 0.4))
    if not raw_issue and h > 0.05 and s_d > 0.05:
        mid = (zone.z_start + zone.z_end) * 0.5
        recess = (mid - h * 0.5, mid + h * 0.5)
    if bevel > 1e-6:
        rounded = fillet_profile(profile, bevel, seg, protect_ends=bool(cp.get("lip_square_outer", True)))
        issue = profile_issue(rounded)
        if issue:
            log("AVISO lábio (altura %.2f mm): bevel gerou perfil inválido (%s); lábio feito sem bevel"
                % (lip_h, issue))
        else:
            profile = rounded
    return profile, recess


def lip_profile_info(cp, device):
    """Perfil do lábio para a texturização (texture_engine.lip_field.LipField.from_dict), sem criar um CaseBuilder."""
    from texture_engine.lip_field import classify_segments
    cp = dict(cp)
    zone = lip_zone(cp, device)
    profile, recess = final_lip_profile(cp, zone, None)
    pts = [(float(d), float(z)) for d, z in profile]
    kinds = classify_segments(pts, zone.z_start, zone.z_end, zone.thickness, recess)
    pts, kinds, fillet = _add_top_fillet(pts, kinds, cp, device, zone)
    return {"pocket": [zone.pocket_w, zone.pocket_h, zone.pocket_r], "points": pts, "kinds": kinds, "fillet": fillet}


def _add_top_fillet(pts, kinds, cp, device, zone):
    """
    0_29_16: o arredondamento parede -> face de baixo do lábio (peça `_top_fillet_mesh`) passa a fazer parte do perfil
    texturizado, como "under". Antes nenhuma região o cobria e ele saía liso. Devolve (pontos, tipos, incluído?).
    """
    arc = top_fillet_arc(cp, device, zone)
    if arc is None:
        return pts, kinds, False
    z_top, wall = zone.z_start, min(d for d, _z in pts)
    for i, kind in enumerate(kinds):
        a, b = pts[i], pts[(i + 1) % len(pts)]
        if kind == "under" and abs(a[0] - wall) < 1e-6 and abs(a[1] - z_top) < 1e-6 and b[0] > arc[-1][0]:
            added = [(wall, arc[0][1])] + arc
            if z_top - arc[-1][1] > 1e-6:                    # arco cortado pelo lábio estreito: degrau até a face de baixo
                added.append((arc[-1][0], z_top))
            else:
                added[-1] = (arc[-1][0], z_top)
            new_pts = pts[:i] + added + pts[i + 1:]
            new_kinds = kinds[:i] + ["wall"] + ["under"] * (len(added) - 1) + kinds[i + 1:]
            return new_pts, new_kinds, True
    return pts, kinds, False


def top_fillet_arc(cp, device, zone, wall_overlap=None):
    """Arco (d, z) do arredondamento interno do topo do bolso, ou None. Usado pela peça sólida e pela textura."""
    in_angle, in_radius = resolve_edge_smoothing(cp, device, "inner")
    theta = math.radians(max(0.0, min(90.0, float(in_angle))))
    sin_t = math.sin(theta)
    edge_r = max(0.0, float(in_radius))
    if edge_r <= 1e-9 or sin_t <= 1e-9:
        return None
    pw, ph = zone.pocket_w, zone.pocket_h
    depth = zone.z_start - (-device["thickness_mm"] / 2.0)
    edge_r = min(edge_r, min(pw, ph) * 0.25)
    edge_rv = min(edge_r, (depth * 0.5 - 1e-4) / sin_t)
    seg = max(1, int(cp.get("edge_segments", 6)))
    bevel = float(cp.get("lip_bevel_mm", cp.get("inner_bevel_mm", 0.3)) or 0.0)
    bevel = min(bevel, cp["front_lip_height_mm"] * 0.4, zone.thickness * 0.4)
    d_max = max(0.05, zone.thickness - max(bevel, 0.0) - 0.05)
    n_arc = max(3, int(math.ceil(seg * theta / (math.pi * 0.5))))
    arc = []
    for k in range(n_arc + 1):
        phi = theta * k / n_arc
        d, z = edge_r * (1.0 - math.cos(phi)), zone.z_start - edge_rv * (sin_t - math.sin(phi))
        if d > d_max:
            if arc:
                d0, z0 = arc[-1]
                f = (d_max - d0) / (d - d0) if d - d0 > 1e-12 else 0.0
                arc.append((d_max, z0 + f * (z - z0)))
            break
        arc.append((d, z))
    return arc if len(arc) >= 2 else None


def texture_geometry(cp, device):
    """
    (envelope externo, bolso, espessura do lábio) no formato de texture_engine.apply, a partir dos parâmetros da capa e do
    aparelho (sem criar um CaseBuilder/backend). 0_28_29: também usada pela PRÉVIA da textura do 3D Viewer, que aplica a
    imagem sobre o modelo liso com exatamente o mesmo mapeamento do cálculo final. `cp` aceita o dict cru do projeto.
    """
    cp = dict(cp)
    device = dict(device)
    cp["resolved_case_corner_radius_mm"] = _resolved_case_radius(cp, device)
    ow, oh, z_min, z_max = _outer_dims(cp, device)
    _angle, radius = resolve_edge_smoothing(cp, device, "outer")
    outer = {"width": ow, "height": oh, "z_min": z_min, "z_max": z_max,
             "corner_r": cp["resolved_case_corner_radius_mm"], "edge_r": radius}
    clr = cp["clearance_mm"]
    _a, in_radius = resolve_edge_smoothing(cp, device, "inner")
    inner = {"width": device["width_mm"] + 2 * clr, "height": device["height_mm"] + 2 * clr,
             "z_min": -device["thickness_mm"] / 2.0, "z_max": z_max + 50.0,
             "corner_r": max(0.0, device["corner_radius_mm"] + clr), "edge_r": in_radius,
             "lip_z_start": device["thickness_mm"] / 2.0 + clr}
    try:
        inner["lip_profile"] = lip_profile_info(cp, device)     # 0_28_30: regiões do lábio (sulco, biséis, face de baixo)
    except Exception as exc:                                    # noqa: BLE001 - sem perfil só some essas regiões
        import logging                                          # 0_28_40: não some em silêncio (as regiões do lábio ficam sem textura)
        logging.getLogger(__name__).warning("perfil do lábio indisponível (%s: %s): as regiões do lábio interno não serão "
                                            "texturizadas", type(exc).__name__, exc)
    return outer, inner, cp["front_lip_thickness_mm"]


class CaseBuilder:
    def __init__(self, data, backend=None, overrides=None, workers=None, progress=None):
        self.progress = progress      # callable(percentual 0-100, texto) opcional; só informa, nunca interrompe
        self.workers = workers        # None = padrão global (engine.parallel); 0 = automático; 1 = sem threads
        self.failed = 0
        self.data = data
        self.device = dict(data["device"])
        self.cp = dict(data["case_parameters"])
        if overrides:
            self.cp.update(overrides)
        self.cp["resolved_case_corner_radius_mm"] = _resolved_case_radius(self.cp, self.device)
        self.be = backend if backend is not None else get_backend()
        self.report = []

    def log(self, msg):
        self.report.append(msg)

    def _report_progress(self, percent, text):
        """Informa a etapa atual à interface (0_45_0). Falha do callback nunca derruba a geração."""
        self._progress_mark = (int(percent), str(text))     # 0_28_10: o vigia de travamento compara isto
        if self.progress is None:
            return
        try:
            self.progress(int(percent), str(text))
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------
    def _solid(self, mesh, label):
        return self.be.solid(mesh[0], mesh[1], label)

    def build_shell(self):
        cp, dev = self.cp, self.device
        clr = cp["clearance_mm"]
        seg = max(1, int(cp.get("edge_segments", 6)))
        margin = cp.get("cutter_margin_mm", 1.0)
        ow, oh, z_min, z_max = _outer_dims(cp, dev)
        out_angle, out_radius = resolve_edge_smoothing(cp, dev, "outer")
        in_angle, in_radius = resolve_edge_smoothing(cp, dev, "inner")

        outer = rounded_box(ow, oh, z_max - z_min, cp["resolved_case_corner_radius_mm"], seg,
                            center=(0, 0, (z_min + z_max) / 2), profile="edge_rounded",
                            edge_radius=out_radius, edge_angle_deg=out_angle)

        pw, ph = dev["width_mm"] + 2 * clr, dev["height_mm"] + 2 * clr
        p_zmin = -dev["thickness_mm"] / 2.0
        p_r = max(0.0, dev["corner_radius_mm"] + clr)
        # CAVIDADE EM UMA PEÇA SÓ. O fundo mantém a suavização interna; o arco de CIMA do bolso foi empurrado para
        # fora da capa (acima de z_max + margem), onde já é ar. Antes o bolso terminava em p_top com a borda
        # arredondada e uma "parede reta" começava no mesmo plano: sobrava um dente de espessura zero e planos
        # coincidentes (lâmina/fresta de ~0,005 mm que o analisador lia como parede de 0,00 mm).
        top_cut = z_max + margin
        arc_h = 0.0
        for _ in range(3):                     # o arco depende da altura total (só muda se a altura o limitar)
            arc_h = edge_arc_height(pw, ph, top_cut + arc_h - p_zmin, in_radius, in_angle)
        pocket_top = top_cut + arc_h
        pocket = rounded_box(pw, ph, pocket_top - p_zmin, p_r, seg, center=(0, 0, (p_zmin + pocket_top) / 2),
                             profile="edge_rounded", edge_radius=in_radius, edge_angle_deg=in_angle)

        lip = self._lip_mesh()

        be = self.be
        shell = be.difference(self._solid(outer, "caixa externa"), self._solid(pocket, "cavidade"))
        shell = be.union([shell, self._solid(lip, "lábio")])
        fillet = self._top_fillet_mesh()
        if fillet is not None:
            shell = be.union([shell, self._solid(fillet, "arredondamento interno do topo")])
        return shell

    def lip_zone(self):
        """Onde o lábio começa e termina em Z (e o resto da geometria dele)."""
        return lip_zone(self.cp, self.device)

    def _top_fillet_mesh(self, wall_overlap=None):
        """
        ARREDONDAMENTO INTERNO DO TOPO DO BOLSO (o "Raio borda Z" do aparelho, lado de cima).

        Na 0.25 o bolso era um `rounded_box(edge_rounded)` que terminava em p_top: o arco do topo fechava a cavidade
        logo abaixo do lábio (uma concordância parede -> lábio, igual à do fundo). A 0.27 empurrou esse arco para fora
        da capa (acima de z_max) para evitar planos coincidentes, e com isso o canto sob o lábio ficou reto (90 graus).

        Aqui o arco volta, mas como PEÇA SÓLIDA somada ao lábio (e não como degrau do bolso): o perfil (d, z) fica entre
        a parede (d = 0) e o mesmo arco do `rounded_box` (inset = r*(1-cos(phi)), z = p_top - rv*(sen(theta)-sen(phi))),
        e SOBE `_FILLET_OVERLAP_MM` para dentro do corpo do lábio. Sobrepor (em vez de encostar no plano p_top) é o que
        evita a lâmina/fresta de ~0,005 mm que existia antes. Devolve None se o raio/ângulo interno for 0.
        """
        cp, dev = self.cp, self.device
        zone = self.lip_zone()
        arc = top_fillet_arc(cp, dev, zone, wall_overlap)
        if arc is None:
            return None
        clr = cp["clearance_mm"]
        pw, ph = zone.pocket_w, zone.pocket_h
        overlap = zone.wall_overlap if wall_overlap is None else float(wall_overlap)
        z_top = zone.z_start
        seg = max(1, int(cp.get("edge_segments", 6)))
        # O arco é TANGENTE ao plano do lábio (z_top) na ponta. Cortado em d_max ele termina a poucos centésimos de mm
        # ABAIXO desse plano (0,009 mm com 6 segmentos, 0,002 mm com 32): vira um degrau de ~0,01 mm colado na face de
        # baixo do lábio (faces quase coincidentes -> "lâmina/fresta" no relatório de espessura, nos cantos). Se o
        # degrau é menor que _FILLET_FLUSH_MM a ponta vai para o plano do lábio e o degrau deixa de existir.
        if z_top - _FILLET_FLUSH_MM < arc[-1][1] < z_top:
            arc[-1] = (arc[-1][0], z_top)
        top = z_top + _FILLET_OVERLAP_MM
        profile = [(-overlap, arc[0][1])] + arc + [(arc[-1][0], top), (-overlap, top)]
        return lip_ring(zone.pocket_w, zone.pocket_h, zone.pocket_r, profile, seg)

    def _lip_mesh(self, wall_overlap=None):
        """
        Malha do lábio (perfil 2D varrido pelo contorno do bolso, já com recesso e bevel). `wall_overlap` None = o
        padrão (lip_wall_overlap_mm, o lábio entra na parede para soldar); 0 = só a parte DENTRO do bolso.
        """
        zone = self.lip_zone()
        seg = max(1, int(self.cp.get("edge_segments", 6)))
        profile, _rec = final_lip_profile(self.cp, zone, wall_overlap, log=self.log)
        return lip_ring(zone.pocket_w, zone.pocket_h, zone.pocket_r, profile, seg)

    # ------------------------------------------------------------------
    @staticmethod
    def _is_back_cutter(obj):
        """Corte da TAMPA (face Traseira): eixo Z com a normal para -Z, o mesmo critério de cutter_from_object."""
        try:
            normal = obj["normal"]
            return ct.axis_from_normal(normal) == "Z" and float(normal["z"]) < 0
        except (KeyError, TypeError, ValueError):
            return False

    def _restore_floor_enabled(self):
        return bool(self.cp.get("restore_floor_after_side_cutters", True))

    def _restore_lip_enabled(self):
        return bool(self.cp.get("restore_lip_after_side_cutters", True))

    @staticmethod
    def _is_front_cutter(obj):
        """Corte da TELA (face Frontal): eixo Z com a normal para +Z (espelho de `_is_back_cutter`)."""
        try:
            normal = obj["normal"]
            return ct.axis_from_normal(normal) == "Z" and float(normal["z"]) > 0
        except (KeyError, TypeError, ValueError):
            return False

    def _group_cutter_objects(self):
        """
        UNION = sólidos; DIFFERENCE = furos, rebaixos e gravuras laterais/frontais (na ordem de sempre);
        BACK = os mesmos tipos, só os da tampa (Traseira), que passam a ser aplicados por último;
        FRONT = idem, só os da TELA (Frontal, normal +Z), aplicados depois da recomposição do lábio.
        Com `restore_floor_after_side_cutters` / `restore_lip_after_side_cutters` desligados, BACK / FRONT ficam
        vazios (tudo em DIFFERENCE, como antes).
        """
        by_op = {ct.OP_SOLIDO: [], ct.OP_FURO: [], ct.OP_REBAIXO: [], ct.OP_GRAVURA: []}
        for face_objects in self.data["objects"].values():
            for obj in face_objects:
                op = obj.get("role_operation")
                if op in by_op:
                    by_op[op].append(obj)
        cuts = by_op[ct.OP_FURO] + by_op[ct.OP_REBAIXO] + by_op[ct.OP_GRAVURA]
        back, front = [], []
        if self._restore_floor_enabled():
            back = [o for o in cuts if self._is_back_cutter(o)]
            cuts = [o for o in cuts if not self._is_back_cutter(o)]
        if self._restore_lip_enabled():
            front = [o for o in cuts if self._is_front_cutter(o)]
            cuts = [o for o in cuts if not self._is_front_cutter(o)]
        return {"UNION": list(by_op[ct.OP_SOLIDO]), "DIFFERENCE": cuts, "BACK": back, "FRONT": front}

    @staticmethod
    def _label(o):
        return f"{o.get('role') or 'objeto'} [{(o.get('uuid') or '')[:8]}]"

    def _prepare_chunk(self, objs, want_tool):
        """
        Gera as malhas e os sólidos de um pedaço de cutters e (se pedido) já une os sólidos.
        Roda em thread: NÃO mexe em self.report/self.failed (devolve tudo no _Chunk).
        """
        chunk = _Chunk(items=[])
        for obj in objs:
            try:
                verts, tris = ct.cutter_from_object(obj, self.cp, self.device)
                handle = self._solid((verts, tris), self._label(obj))
            except (InvalidSolid, KeyError, ValueError) as exc:
                chunk.logs.append(f"cutter ignorado: {self._label(obj)}: {exc}")
                chunk.failed += 1
                continue
            chunk.items.append((obj, handle))
        if want_tool and chunk.items:
            try:
                chunk.tool = self._union_handles([h for _, h in chunk.items])
            except Exception as exc:  # noqa: BLE001 - vira o fallback "um a um" em apply_cutters
                chunk.error = exc
        return chunk

    def _union_handles(self, handles):
        return handles[0] if len(handles) == 1 else self.be.union(handles)

    def prepare_cutters(self, runner, workers):
        """
        Dispara (no `runner`) a geração dos cutters, em pedaços. Devolve
        {"UNION": [Future...], "DIFFERENCE": [Future...]} ou None se os cutters estão desligados.
        """
        if not self.cp.get("include_cutters", True):
            return None
        batch = bool(self.cp.get("batch_cutters", True))
        prepared = {}
        for kind, objs in self._group_cutter_objects().items():
            want_tool = batch and len(objs) > 1
            prepared[kind] = [runner.submit(self._prepare_chunk, part, want_tool)
                              for part in split_chunks(objs, workers)]
        return prepared

    def apply_cutters(self, shell, prepared=None, phase="all"):
        """
        phase = "all"    -> sólidos e furos, de uma vez (uso direto/testes);
                "solids" -> só os sólidos (UNION);
                "holes"  -> furos/rebaixos/gravuras (laterais, tampa e tela), com fundo e lábio protegidos.
        """
        if not self.cp.get("include_cutters", True):
            return shell
        be = self.be
        if prepared is None:                       # chamada direta (testes/uso antigo): tudo em sequência
            prepared = self.prepare_cutters(TaskRunner(1), 1)
        kinds = {"all": ("UNION", "DIFFERENCE", "BACK", "FRONT"),
                 "solids": ("UNION",),
                 "holes": ("DIFFERENCE", "BACK", "FRONT")}[phase]

        # 1) junta o que as threads prepararam (na ordem original: resultado e log determinísticos)
        groups = {"UNION": ([], []), "DIFFERENCE": ([], []), "BACK": ([], []), "FRONT": ([], [])}
        for kind in kinds:
            chunks = [f.result() for f in prepared.get(kind, [])]
            group = []
            for chunk in chunks:
                self.report.extend(chunk.logs)
                self.failed += chunk.failed
                group.extend(chunk.items)
            groups[kind] = (group, chunks)

        # 2) aplica: sólidos (UNION) e, depois, todos os furos de uma vez (ver _apply_holes)
        def note(fraction, text):                  # 0_29_25: cada operação dos furos é uma etapa visível
            if phase == "holes":
                self._stage("holes", text, fraction)

        if "UNION" in kinds:
            shell = self._apply_group(shell, "UNION", *groups["UNION"])
        if "DIFFERENCE" in kinds:
            shell = self._apply_holes(shell, groups, note)
        return shell

    def _apply_group(self, shell, kind, group, chunks):
        """Une os sólidos (UNION) ao casco: em lote e, se o lote falhar, um a um."""
        if not group:
            return shell
        be = self.be
        if bool(self.cp.get("batch_cutters", True)) and len(group) > 1:
            try:
                for chunk in chunks:
                    if chunk.error is not None:
                        raise chunk.error
                tool = self._union_handles([c.tool for c in chunks if c.tool is not None])
                new = be.union([shell, tool])
                if self._sane(new, shell, "UNION"):
                    self.log(f"Boolean em lote OK: {len(group)} cutters ({kind})")
                    return new
            except Exception as exc:  # noqa: BLE001
                self.log(f"lote {kind} falhou ({exc}); refazendo um a um")
        for obj, handle in group:
            new = be.union([shell, handle])
            if self._sane(new, shell, "UNION"):
                shell = new
            else:
                self.failed += 1
                self.log(f"Boolean FALHOU: {self._label(obj)} -> {kind}")
        return shell

    def _apply_holes(self, shell, groups, note):
        """
        0_47_30: TODOS os furos (laterais, tampa e tela) saem do casco num ÚNICO Boolean. Com textura o casco tem milhões de
        triângulos e cada Boolean sobre ele custa gigabytes (faltava memória). Fundo e lábio são descontados dos CORTADORES
        laterais antes: (casco - furos) U protetor é o mesmo que casco - (furos - protetor), sem União com o casco.
        """
        be = self.be
        side = groups["DIFFERENCE"][0]
        everything = [(kind, obj, handle) for kind in ("DIFFERENCE", "BACK", "FRONT")
                      for obj, handle in groups[kind][0]]
        if not everything:
            return shell
        note(0.0, "Preparando os cortadores")
        protectors = self._protectors() if side else []

        if bool(self.cp.get("batch_cutters", True)) and len(everything) > 1:
            try:
                tools = []
                for kind in ("DIFFERENCE", "BACK", "FRONT"):
                    group, chunks = groups[kind]
                    if not group:
                        continue
                    for chunk in chunks:
                        if chunk.error is not None:
                            raise chunk.error
                    tool = self._union_handles([c.tool if c.tool is not None else self._union_handles(
                        [h for _, h in c.items]) for c in chunks if c.items])
                    if kind == "DIFFERENCE" and protectors:
                        note(0.2, "Protegendo o fundo e o lábio dos furos laterais")
                        tool = self._shield(tool, protectors)
                    tools.append(tool)
                note(0.42, "Cortando todos os furos e recortes")
                new = be.difference(shell, self._union_handles(tools))
                if self._sane(new, shell, "DIFFERENCE"):
                    self.log(f"Boolean em lote OK: {len(everything)} cutters (furos)")
                    return new
            except MemoryError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.log(f"lote dos furos falhou ({exc}); refazendo um a um")
        note(0.42, "Cortando os furos um a um")
        for kind, obj, handle in everything:
            if kind == "DIFFERENCE" and protectors:
                handle = self._shield(handle, protectors, report=False)
            new = be.difference(shell, handle)
            if self._sane(new, shell, "DIFFERENCE"):
                shell = new
            else:
                self.failed += 1
                self.log(f"Boolean FALHOU: {self._label(obj)} -> {kind}")
        return shell

    # ------------------------------------------------------------------
    def _floor_prism(self):
        """
        Objeto de recomposição da tampa: a BASE DO APARELHO (contorno do bolso, com o raio de canto do
        aparelho + folga) SEM nenhum raio de borda Z, extrudada para baixo a partir do fundo do bolso
        (face inferior da base) com METADE da espessura da tampa. A face superior fica colada na face
        superior interna da capa (z = -espessura/2 do aparelho) e o resto da base é descartado: sobra
        só esse extrude, que fica inteiro dentro do material da tampa.
        """
        cp, dev = self.cp, self.device
        clr = cp["clearance_mm"]
        seg = max(1, int(cp.get("edge_segments", 6)))
        pw, ph = dev["width_mm"] + 2 * clr, dev["height_mm"] + 2 * clr
        p_r = max(0.0, dev["corner_radius_mm"] + clr)
        z_hi = -dev["thickness_mm"] / 2.0                  # face superior interna da tampa (piso do bolso)
        height = float(cp["back_thickness_mm"]) / 2.0      # metade da espessura da tampa
        return rounded_box(pw, ph, height, p_r, seg,
                           center=(0, 0, z_hi - height / 2.0), profile="rounded")

    def _clip_to_envelope(self, piece, label):
        """
        Recorta uma peça de RECOMPOSIÇÃO (fundo/lábio) pelo envelope externo (raio da borda Z). As recomposições
        entram DEPOIS da interseção com o envelope; sem este recorte elas devolvem material com quina viva (90 graus)
        por fora do arredondamento -- principalmente no topo, onde o lábio chega até z_max e o arco da borda
        Z já comeu a parede. Se o recorte falhar, devolve a peça inteira (comportamento anterior).
        """
        if not self.cp.get("intersect_envelope", True):
            return piece
        try:
            inset = self._texture_inset()
            if inset > 0.0:
                # 0_47_1: com relevo, a peça (union) NÃO pode chegar até o envelope liso: ela preencheria os vales da
                # textura (a faixa "plana" ao longo da borda do lábio). Recua o recorte pela profundidade do relevo.
                solid, error = self._make_envelope(inset)
                self.log("Recomposição %s recuada %.2f mm da superfície (relevo aplicado antes dos furos)" % (label, inset))
            else:
                cached = getattr(self, "_envelope_cache", None)
                solid, error = cached if cached is not None else self._make_envelope()
            if error is not None or solid is None:
                return piece
            clipped = self.be.intersect(piece, solid)
            if clipped.is_empty():
                return clipped
            if self.be.volume(clipped) > self.be.volume(piece) * (1 + 1e-6):
                self.log(f"Recorte do {label} pelo envelope descartado (resultado inválido)")
                return piece
            return clipped
        except Exception as exc:  # noqa: BLE001
            self.log(f"Recorte do {label} pelo envelope falhou ({exc}); peça mantida inteira")
            return piece

    def _protector(self, mesh_of, label):
        """Sólido de proteção (já recortado pelo envelope) ou None se não der para montar."""
        try:
            solid = self._clip_to_envelope(self._solid(mesh_of(), label), label)
            return None if solid.is_empty() else solid
        except Exception as exc:  # noqa: BLE001 - sem o protetor, os furos são cortados como estão
            self.log(f"Proteção ({label}) falhou ({exc}); furos laterais cortados sem ela")
            return None

    def _protectors(self):
        """
        [(nome, sólido)] do que os furos LATERAIS não podem arrancar.

        fundo: `_floor_prism`, a base do aparelho sem raio de borda Z, com metade da espessura da tampa, colada na face
        interna. Os furos da tampa (BACK) são cortados depois, sem proteção.

        lábio: `_lip_mesh`, só o que fica DENTRO do bolso (sem a sobreposição com a parede): um furo que atravessa a
        parede continua aberto. O arredondamento interno do topo (`_top_fillet_mesh`) NÃO entra: o arco dele desce
        abaixo de z_start e taparia por dentro a boca dos furos laterais altos. Os furos da tela (FRONT) vêm depois.

        Os dois ficam dentro do material do casco, por isso descontá-los do cortador dá o mesmo que recompor depois.
        """
        out = []
        if self._restore_floor_enabled():
            out.append(("fundo", self._protector(self._floor_prism, "fundo (extrude da base)")))
        if self._restore_lip_enabled():
            out.append(("lábio", self._protector(lambda: self._lip_mesh(wall_overlap=0.0), "lábio (protetor)")))
        return [(name, solid) for name, solid in out if solid is not None]

    def _shield(self, tool, protectors, report=True):
        """Desconta os protetores do cortador. Só malhas pequenas: a casca não entra nestes Booleans."""
        be = self.be
        for name, solid in protectors:
            try:
                new = be.difference(tool, solid)
                saved = be.volume(tool) - be.volume(new)
                if saved < -1e-6:
                    raise ValueError("resultado inválido")
                tool = new
            except Exception as exc:  # noqa: BLE001
                self.log(f"Proteção do {name} falhou ({exc}); furos laterais cortados sem ela")
                continue
            if not report:
                continue
            extra = " (%s)" % self.lip_zone().describe() if name == "lábio" else ""
            if saved <= 1e-4:
                self.log(f"{name.capitalize()} íntegro: os furos laterais não o atingem{extra}")
            else:
                self.log("%s recomposto: +%.3f mm3 preservados dos furos laterais%s" % (name.capitalize(), saved, extra))
        return tool

    def _sane(self, new, old, kind):
        """O resultado não pode sumir, nem crescer num DIFFERENCE, nem encolher num UNION."""
        try:
            if new.is_empty():
                return False
            v_new, v_old = self.be.volume(new), self.be.volume(old)
        except Exception:  # noqa: BLE001
            return False
        if kind == "DIFFERENCE":
            return v_new <= v_old * (1 + 1e-6)
        return v_new >= v_old * (1 - 1e-6)

    # ------------------------------------------------------------------
    def _make_envelope(self, inset=0.0):
        """
        Sólido do envelope externo. Devolve (sólido, None) ou (None, erro). Roda em thread.
        0_47_1: `inset` (mm) recua o envelope para dentro (usado nas peças de recomposição quando há relevo, ver
        `_texture_inset`); a margem de segurança de sempre continua valendo quando inset = 0.
        """
        cp, dev = self.cp, self.device
        # 0_30_4: margem padrão 0 (era 0,002). Com o envelope MAIOR que a capa, o lábio (que entra na parede) sobrava
        # por fora do arredondamento e deixava um degrau de 0,002 mm em volta da capa (pintado de azul como quina viva).
        m = max(0.0, float(cp.get("envelope_margin_mm", 0.0) or 0.0)) - max(0.0, float(inset or 0.0))
        ow, oh, z_min, z_max = _outer_dims(cp, dev)
        angle, radius = resolve_edge_smoothing(cp, dev, "outer")
        env = rounded_box(ow + 2 * m, oh + 2 * m, (z_max - z_min) + 2 * m,
                          max(0.0, cp["resolved_case_corner_radius_mm"] + m),
                          max(1, int(cp.get("edge_segments", 6))),
                          center=(0, 0, (z_min + z_max) / 2), profile="edge_rounded",
                          edge_radius=max(0.0, radius + m) if radius > 0 else 0.0, edge_angle_deg=angle)
        try:
            return self._solid(env, "envelope"), None
        except Exception as exc:  # noqa: BLE001
            return None, exc

    def intersect_envelope(self, shell, envelope=None):
        if not self.cp.get("intersect_envelope", True):
            return shell
        solid, error = envelope if envelope is not None else self._make_envelope()
        try:
            if error is not None:
                raise error
            new = self.be.intersect(shell, solid)
        except Exception as exc:  # noqa: BLE001
            self.log(f"interseção com o envelope falhou ({exc}); capinha mantida")
            return shell
        if new.is_empty() or self.be.volume(new) > self.be.volume(shell) * (1 + 1e-6):
            self.log("interseção com o envelope descartada (resultado inválido)")
            return shell
        return new

    # 0_28_40: plano de progresso por ETAPA. Antes a texturização (a etapa mais demorada) ocupava só 10-21% da barra e não
    # relatava nada por dentro: a barra travava e o tempo restante só crescia. Agora cada etapa tem uma faixa (início, fim)
    # proporcional ao tempo que costuma levar, e a texturização relata o andamento interno.
    _PLANS = {
        "plain":  {"shell": (10, 30), "solids": (30, 42), "envelope": (42, 58), "holes": (58, 65), "convert": (65, 95),
                   "check": (95, 99)},
        "after":  {"shell": (1, 6), "solids": (6, 9), "envelope": (9, 11), "holes": (11, 14), "convert": (14, 16),
                   "correct_before": (16, 21), "texture": (21, 84), "correct_after": (84, 95), "check": (95, 99)},
        # 0_29_25: faixas medidas num projeto real; os furos (antes 8 pontos e um aviso só) agora têm 18 e 6 sub-etapas
        "before": {"shell": (1, 4), "solids": (4, 6), "envelope": (6, 8), "correct_before": (8, 8), "texture": (8, 60),
                   "holes": (60, 78), "convert": (78, 81), "correct_after": (81, 94), "check": (94, 99)},
    }

    def _plan_name(self):
        if not self._texture_enabled():
            return "plain"
        return "before" if self._texture_before_cut_wanted() else "after"

    def _stage(self, name, text, fraction=0.0):
        """Informa `fraction` (0..1) da etapa `name` na faixa dela da barra; a barra nunca anda para trás."""
        plan = self._PLANS.get(getattr(self, "_plan_override", None) or self._plan_name(), self._PLANS["plain"])
        cur = getattr(self, "_progress_max", 0.0)
        wins = self.__dict__.setdefault("_stage_wins", {})
        if name not in wins:                                  # a faixa da etapa é fixada na ENTRADA dela
            lo, hi = plan.get(name, (0, 0))
            if lo < cur and name in ("correct_before", "texture", "correct_after"):
                # a textura caiu para o modo "depois dos recortes" (o antes não serviu): cabe o resto na faixa que sobra
                end = 95.0
                ratio = max(0.0, (end - cur)) / max(1.0, end - lo)
                lo, hi = cur, cur + (hi - lo) * ratio
            wins[name] = (lo, hi)
        lo, hi = wins[name]
        percent = max(cur, lo + (hi - lo) * min(1.0, max(0.0, float(fraction))))
        self._progress_max = percent
        shown = int(round(percent))
        now = time.monotonic()
        last = getattr(self, "_stage_last", None)       # (percentual mostrado, texto, instante): não inunda a interface
        # só o contador de lotes é limitado no tempo: o aviso de uma operação nova (e demorada) nunca é engolido
        if last is not None and last[0] == shown and (last[1] == text or ("lotes)" in text and now - last[2] < 0.4)):
            return
        self._stage_last = (shown, text, now)
        self._report_progress(shown, text)

    # ------------------------------------------------------------------
    def _build_handle(self, workers):
        """Casco, cutters e envelope; devolve o sólido final (ainda no backend)."""
        self.failed = 0
        self._texture_done = False
        self._texture_relief_mm = 0.0
        self._inner_layers = []
        if float(self.cp.get("final_edge_break_mm", 0.0) or 0.0) > 1e-8:
            self.log("final_edge_break_mm ignorado: o motor Python não faz bevel global pós-Boolean")
        self._progress_max = 0.0
        self._stage_last = None
        self._stage_wins = {}
        self._plan_override = None
        self._stage("shell", "Gerando o casco e os objetos de corte")
        with TaskRunner(workers) as runner:
            shell_job = runner.submit(self.build_shell)
            prepared = self.prepare_cutters(runner, workers)
            env_job = runner.submit(self._make_envelope) if self.cp.get("intersect_envelope", True) else None
            shell = shell_job.result()
            envelope = env_job.result() if env_job is not None else None
            self._envelope_cache = envelope
            # Furos SEMPRE por último: casco + lábio -> sólidos -> raio de borda Z (envelope) -> FUROS.
            self._stage("solids", "Unindo os sólidos ao casco")
            shell = self.apply_cutters(shell, prepared, phase="solids")
            self._stage("envelope", "Aplicando o raio das bordas")
            shell = self.intersect_envelope(shell, envelope)
            if self._texture_before_cut_wanted():
                self._stage("texture", "Aplicando a textura antes dos recortes (pode demorar)")
            shell = self._texture_before_cuts(shell)        # relevo ANTES dos furos (se o projeto pediu)
            self._stage("holes", "Fazendo os furos e recortes")
            shell = self.apply_cutters(shell, prepared, phase="holes")
            shell = self._apply_inner_layers(shell)
        return shell

    def _texture_before_cut_wanted(self):
        """True se há textura ligada: ela é SEMPRE aplicada pelo motor direto, ANTES dos furos (0_29_8; sem o modo antigo)."""
        return self._texture_enabled()

    def _texture_before_cuts(self, shell):
        """
        0_29_8: texturiza o casco (com lábio e sólidos, sem furos) pelo MOTOR DIRETO e o devolve ao backend para os furos cortarem o
        relevo com o diâmetro exato. NÃO há volta ao motor antigo nem ao modo "depois dos recortes": se a textura não puder ser
        feita, levanta texture_engine.case_direct.TextureEngineError com a mensagem para o usuário e a exportação para.
        """
        if not self._texture_before_cut_wanted():
            return shell
        return self._texture_before_cuts_direct(shell)

    # ------------------------------------------------------------------
    # Motor direto da capinha (texture_engine/case_direct.py)
    # ------------------------------------------------------------------
    def _texture_before_cuts_direct(self, shell):
        """
        Texturiza a casca pelo MOTOR DIRETO e devolve o novo sólido. Qualquer falha levanta TextureEngineError (mensagem em
        português; não há motor antigo). Passos (a textura é sempre feita ANTES dos furos):
          1. regiões EXTERNAS: envelope externo texturizado por fórmula (case_direct.build_textured_envelope), com a MESMA altura
             de hoje; cavidade = envelope liso - casca; casca = envelope texturizado - cavidade (Boolean);
          2. regiões do BOLSO (Fase 3a: fundo, arredondamento do fundo e paredes internas; só afundam): camada = bolso texturizado
             - bolso base (case_direct.build_textured_pocket), recortada abaixo do lábio; casca = casca - camada (Boolean).
          3. regiões do LÁBIO (Fase 3b: face, sulco, biséis, face de baixo; só afundam): camada direta (case_lip).
        As camadas 2 e 3 só são subtraídas DEPOIS dos furos e das recomposições (_apply_inner_layers).
        """
        import time
        from texture_engine import case_direct
        t0 = time.perf_counter()
        try:
            from geometry.case_parameters import resolve_min_thickness_mm
            from engine.parallel import in_worker
            from texture_engine import engine_options
            from texture_engine.depth import depth_map
            from texture_engine.model import TextureState

            block = self.data.get("texture")
            state = TextureState.from_dict(block)
            if state is None:
                raise case_direct.TextureEngineError("Os dados de textura do projeto estão inválidos; reabra a janela Texturizar e salve de novo.")
            settings = engine_options.overlay(state.settings)
            depth = depth_map(state.final_image(), settings["depth_mm"], settings["invert_relief"])
            if not np.any(depth):
                self._texture_done = True                  # imagem neutra: nada a deslocar
                return shell
            outer_regions, inner_regions = case_direct.split_regions(settings)
            lip_wanted = case_direct.lip_regions(settings)
            self._inner_layers = []
            cp, dev = self.cp, self.device
            outer, inner, lip = self._texture_geometry()
            min_thickness = resolve_min_thickness_mm(cp.get("min_thickness_mm"), cp.get("inner_bevel_mm"))
            max_inward, lip_inward = self._relief_budget(depth, set(settings.get("regions") or ()), min_thickness)
            workers = 1 if in_worker() else resolve_workers(self.workers)
            parts = (1 if outer_regions else 0) + (1 if inner_regions else 0) + (1 if lip_wanted else 0)
            done = [0]

            def note(fraction, text):
                """Informa `fraction` (0..1) da PARTE atual (externo, bolso ou lábio) da texturização."""
                self._stage("texture", text, (done[0] + min(1.0, max(0.0, fraction))) / parts)

            def reporter(first, last, curve=((0, 0.0), (100, 1.0))):
                """Converte o andamento 0..100 do motor na faixa [first, last] da parte atual; `curve` pesa pelo tempo."""
                xs, ys = zip(*curve)
                return lambda percent, text: note(first + (last - first) * float(np.interp(percent, xs, ys)), text)

            v_old = self.be.volume(shell)
            current = shell
            summary = []
            if outer_regions:
                angle, _radius = resolve_edge_smoothing(cp, dev, "outer")
                note(0.0, "Gerando o relevo direto sobre o envelope externo")
                # (andamento do motor, fração do tempo): a suavização (88 a 92) é a parte mais lenta quando ligada
                curve = (((0, 0.0), (25, 0.03), (86, 0.36), (88, 0.38), (92, 0.94), (100, 1.0))
                         if texture_melt.level_of(settings) != "off" else
                         ((0, 0.0), (25, 0.05), (86, 0.75), (92, 0.85), (100, 1.0)))
                out = case_direct.build_textured_envelope(
                    depth, outer, settings, max_inward_mm=max_inward, lip_thickness_mm=lip, edge_angle_deg=angle,
                    workers=workers, progress=reporter(0.0, 0.7, curve), inner=inner)
                t_mesh = time.perf_counter() - t0
                current = self._compose_outer_cached(current, out, cp, note=lambda f, text: note(0.7 + 0.3 * f, text))
                info = out["info"]
                summary.append("externo: %d triângulos no envelope, malha em %.1f s, regiões %s, deslocamento máx. %.3f mm"
                               % (info["triangles_after"], t_mesh, ", ".join(out["wanted"]), info["max_displacement_mm"]))
                regions = out.get("regions") or {}
                self.log("textura (motor direto): rampa de borda %.2f mm, margem da abertura do lábio %.2f mm, emenda %s; vértices "
                         "avaliados com rampa: %d, na emenda: %d (contagem aproximada)"
                         % (float(settings.get("edge_blend_mm", 0.0) or 0.0), float(settings.get("holes_margin_mm", 0.0) or 0.0),
                            "ligada" if settings.get("seam_blend", True) else "desligada", regions.get("rampa", 0),
                            regions.get("emenda", 0)))
                for line in info.get("log", ()):
                    self.log("textura (motor direto): " + str(line))
                if out.get("note"):
                    self.log("AVISO textura (motor direto): " + str(out["note"]))
                done[0] += 1
            if inner_regions:
                in_angle, _in_radius = resolve_edge_smoothing(cp, dev, "inner")
                t1 = time.perf_counter()
                note(0.0, "Gerando o relevo direto no bolso")
                pocket = case_direct.build_textured_pocket(
                    depth, outer, inner, settings, max_inward_mm=max_inward, lip_thickness_mm=lip, edge_angle_deg=in_angle,
                    workers=workers, progress=reporter(0.0, 0.8))
                note(0.8, "Preparando a camada do relevo do bolso (Boolean)")
                layer = self._pocket_layer(pocket, inner, max_inward)
                if layer is not None:
                    self._inner_layers.append(("bolso", layer))
                info = pocket["tex"]["info"]
                summary.append("bolso: %d triângulos, malha em %.1f s, regiões %s, relevo termina em z=%.2f mm (abaixo do lábio)"
                               % (info["triangles_after"], time.perf_counter() - t1, ", ".join(pocket["wanted"]),
                                  pocket["z_crop"]))
                for line in info.get("log", ()):
                    self.log("textura (motor direto, bolso): " + str(line))
                done[0] += 1
            if lip_wanted:
                t2 = time.perf_counter()
                note(0.0, "Gerando o relevo direto no lábio")
                summary.append(self._prepare_lip_layer(depth, inner, settings, lip_wanted, lip, lip_inward, workers, t2))
                done[0] += 1
            v_new = self.be.volume(current)
        except MemoryError:
            raise                                          # a escada de memória de build_case refaz usando o disco
        except case_direct.TextureEngineError as exc:
            self.log("ERRO textura (motor direto): %s" % exc)
            raise                                          # a mensagem já é para o usuário; NÃO há motor antigo para tentar
        except Exception as exc:  # noqa: BLE001
            self.log("ERRO textura (motor direto): %s: %s" % (type(exc).__name__, exc))
            raise case_direct.TextureEngineError(
                "Falha ao gerar a textura da capinha no motor direto (%s: %s). Não há motor alternativo: a exportação foi "
                "interrompida. Envie o UniversalCaseDesigner.log para análise." % (type(exc).__name__, exc)) from exc
        self._texture_done = True
        self._texture_relief_mm = float(settings["depth_mm"])
        self.log("textura (motor direto da capinha): %s; total %.1f s; volume da casca %.1f -> %.1f mm3%s"
                 % (" | ".join(summary), time.perf_counter() - t0, v_old, v_new,
                    " (bolso/lábio entram depois dos furos)" if self._inner_layers else ""))
        self.log("textura aplicada ANTES dos recortes (os furos cortam o relevo)")
        return current

    def _compose_outer_cached(self, shell, out, cp, note=None):
        """_compose_outer_relief com ponto de retorno: mudar furos, lábio ou bolso não repete esta união."""
        from texture_engine import mesh_cache
        key = None
        if mesh_cache.folder() is not None:
            key = mesh_cache.make_key(composed=list(self.be.export(shell)), verts=out["verts"], tris=out["tris"], cp=cp,
                                      device=self.device)
        saved = mesh_cache.load(key)
        if saved is not None:
            arrays, meta = saved
            try:
                solid = self._solid((arrays["verts"], arrays["tris"]), "casca com relevo (cache)")
                if abs(self.be.volume(solid) - meta["volume"]) <= 1e-5 * meta["volume"]:
                    self.log("textura: casca com o relevo externo reaproveitada da cache")
                    return solid
            except Exception as exc:  # noqa: BLE001 - cache ruim nunca para a exportação
                self.log("textura: casca em cache descartada (%s)" % exc)
        new = self._compose_outer_relief(shell, out, cp, note=note)
        if key is not None:
            verts, tris = self.be.export(new)
            mesh_cache.save(key, {"verts": verts, "tris": tris}, {"volume": self.be.volume(new)})
        return new

    def _compose_outer_relief(self, shell, out, cp, note=None):
        """casca texturizada = envelope texturizado - (envelope liso - casca)."""
        from texture_engine.case_direct import TextureEngineError
        note = note or (lambda _fraction, _text: None)
        note(0.0, "Montando o sólido do relevo externo")
        textured = self._solid((out["verts"], out["tris"]), "envelope texturizado")
        if textured.is_empty() or self.be.volume(textured) <= 0:
            raise TextureEngineError("o envelope texturizado saiu vazio ou invertido")
        margin = max(0.0, float(cp.get("envelope_margin_mm", 0.0) or 0.0))
        smooth, error = self._make_envelope(inset=margin)          # envelope liso EXATO (sem a margem de segurança)
        if error is not None:
            raise TextureEngineError("não foi possível gerar o envelope liso da capinha: %s" % error)
        note(0.35, "Abrindo a cavidade interna (Boolean)")
        cavity = self.be.difference(smooth, shell)
        if cavity.is_empty():
            raise TextureEngineError("a cavidade (envelope liso menos a casca) saiu vazia; a casca preenche o envelope?")
        cavity = self._open_cavity_top(cavity, smooth)
        note(0.55, "Unindo o relevo externo à casca (Boolean)")
        new = self.be.difference(textured, cavity)
        if new.is_empty():
            raise TextureEngineError("a casca texturizada saiu vazia depois do Boolean com o envelope")
        v_new, v_env = self.be.volume(new), self.be.volume(smooth)
        if v_new <= 0 or v_new > v_env * (1 + 1e-6):
            raise TextureEngineError("o volume da casca texturizada é inválido (%.1f mm3; envelope %.1f mm3)" % (v_new, v_env))
        return new

    def _open_cavity_top(self, cavity, smooth):
        """
        O topo do envelope texturizado e o da cavidade são o MESMO plano (z_max): no Boolean sobrava um filme de micrômetros
        sobre o bisel e a abertura da tela. Aqui a faixa de cima da cavidade é repetida um pouco acima, atravessando o plano.
        """
        if not hasattr(cavity, "translate"):
            return cavity
        from texture_engine.case_direct import box_mesh
        ow, oh, _z_min, z_max = _outer_dims(self.cp, self.device)
        top = self.be.intersect(cavity, self._solid(box_mesh(-ow, ow, -oh, oh, z_max - CAVITY_TOP_MM, z_max + 1.0),
                                                    "faixa do topo"))
        if top.is_empty():
            return cavity
        return self.be.union([cavity, top.translate((0.0, 0.0, CAVITY_TOP_MM))])

    def _relief_budget(self, depth, chosen, min_thickness):
        """
        (afundamento máximo das paredes/fundo, afundamento máximo do lábio) em mm, para a espessura mínima ser respeitada também
        quando os DOIS lados do mesmo material afundam: nesse caso cada lado fica com a metade do que sobra.
        """
        cp = self.cp
        budget = max(0.0, float(cp["wall_thickness_mm"]) - float(min_thickness))
        if chosen & {"back_outer", "floor_inner"}:
            budget = min(budget, max(0.0, float(cp.get("back_thickness_mm", cp["wall_thickness_mm"])) - float(min_thickness)))
        deepest = max(0.0, -float(np.min(depth)))
        both = ((chosen & {"walls_outer", "corners_outer"} and "walls_inner" in chosen)
                or ("edge_back_outer" in chosen and "edge_floor_inner" in chosen)
                or ("back_outer" in chosen and "floor_inner" in chosen))
        if both and 2.0 * min(deepest, budget) > budget:
            budget *= 0.5
            self.log("textura: os dois lados da parede afundam; cada lado limitado a %.3f mm para manter a espessura mínima "
                     "de %.2f mm" % (budget, float(min_thickness)))
        lip_budget = max(0.0, self.lip_zone().height - float(min_thickness))
        if "lip_outer" in chosen and 2.0 * min(deepest, lip_budget) > lip_budget:
            lip_budget *= 0.5
        return budget, min(lip_budget, max(0.0, float(cp["wall_thickness_mm"]) - float(min_thickness)))

    def _top_fillet_reach(self, inner):
        """Até que distância para dentro do bolso (mm) o arredondamento interno do topo cobre a face de baixo do lábio."""
        fillet = self._top_fillet_mesh()
        if fillet is None:
            return 0.0
        verts = np.asarray(fillet[0], dtype=np.float64)
        half = float(inner["width"]) / 2.0
        side = verts[np.abs(verts[:, 1]) < 1e-6 + float(inner["height"]) / 2.0 - float(inner["corner_r"])]
        side = side[side[:, 0] > 0]
        return max(0.0, half - float(side[:, 0].min())) if len(side) else 0.0

    def _prepare_lip_layer(self, depth, inner, settings, wanted, lip, lip_inward, workers, started):
        import time
        from texture_engine import case_lip
        from texture_engine.case_direct import TextureEngineError
        if lip_inward <= 0.0:
            self.log("AVISO textura (lábio): a altura do lábio (%.2f mm) não passa da espessura mínima; o lábio fica liso"
                     % self.lip_zone().height)
            return "lábio: liso (sem folga de espessura)"
        # com o arco dentro do perfil a camada começa na parede; sem ele, depois da parte coberta pela peça
        reach = 0.0 if (inner.get("lip_profile") or {}).get("fillet") else self._top_fillet_reach(inner)
        try:
            out = case_lip.build_lip_layer(depth, inner, settings, wanted, lip_thickness_mm=lip, max_inward_mm=lip_inward,
                                           start_d_mm=reach, workers=workers,
                                           segments=max(1, int(self.cp.get("edge_segments", 6))))
        except case_lip.LipError as exc:
            raise TextureEngineError("lábio: %s. Desmarque as regiões do lábio na janela Texturizar." % exc) from exc
        if out is None:
            self.log("AVISO textura (lábio): nenhuma depressão nas regiões escolhidas (o arredondamento interno do topo pode "
                     "estar cobrindo a face de baixo); o lábio fica liso")
            return "lábio: liso"
        layer = self._solid((out["verts"], out["tris"]), "relevo do lábio")
        if hasattr(layer, "simplify"):                      # a grade é uniforme: tira os triângulos que não mudam a forma
            layer = layer.simplify(LIP_SIMPLIFY_MM)
        if layer.is_empty() or self.be.volume(layer) <= 0:
            raise TextureEngineError("a camada de relevo do lábio saiu vazia ou invertida")
        self._inner_layers.append(("lábio", layer))
        info = out["info"]
        melted = info.get("suavizacao_malha")
        if melted:
            self.log("textura (motor direto, lábio): suavização %s na malha: %d picos, %d inclinações, %d passadas de difusão"
                     % (melted["level"], melted["spikes"], melted["slope_limited"], melted["diffuse_passes"]))
        return ("lábio: %d triângulos, passo %.3f mm, em %.1f s, regiões %s, afundamento máx. %.3f mm"
                % (info["triangles"], info["step_mm"], time.perf_counter() - started, ", ".join(wanted), info["max_depth_mm"]))

    def _pocket_layer(self, pocket, inner, max_inward):
        """Camada a remover do bolso = (bolso texturizado - bolso base) recortada em z <= z_crop; None se não há depressão."""
        from texture_engine import case_direct
        from texture_engine.case_direct import TextureEngineError
        tex = self._solid((pocket["tex"]["verts"], pocket["tex"]["tris"]), "bolso texturizado")
        base = self._solid((pocket["base"]["verts"], pocket["base"]["tris"]), "bolso base")
        if tex.is_empty() or self.be.volume(tex) <= 0 or base.is_empty() or self.be.volume(base) <= 0:
            raise TextureEngineError("o bolso texturizado saiu vazio ou invertido")
        layer = self.be.difference(tex, base)
        if not layer.is_empty():
            half_x, half_y = float(inner["width"]) / 2.0 + 5.0, float(inner["height"]) / 2.0 + 5.0
            slab = self._solid(case_direct.box_mesh(-half_x, half_x, -half_y, half_y,
                                                    float(inner["z_min"]) - float(max_inward) - 2.0, pocket["z_crop"]),
                               "faixa do bolso")
            layer = self.be.intersect(layer, slab)
        if layer.is_empty():
            self.log("AVISO textura (motor direto, bolso): nenhuma depressão no bolso (relevo menor que a folga de %.2f mm ou "
                     "região sem imagem); a casca ficou como estava" % case_direct.POCKET_BIAS_MM)
            return None
        return layer

    def _apply_inner_layers(self, shell):
        """
        Subtrai o relevo INTERNO (bolso e lábio) DEPOIS dos furos e das recomposições: antes disso, restore_floor/restore_lip
        uniam o fundo e o lábio maciços de volta e apagavam o relevo.
        """
        from texture_engine.case_direct import TextureEngineError
        layers, self._inner_layers = getattr(self, "_inner_layers", []), []
        for name, layer in layers:
            self._stage("holes", "Aplicando o relevo interno (%s)" % name, 0.9)
            v_before = self.be.volume(shell)
            new = self.be.difference(shell, layer)
            if new.is_empty():
                raise TextureEngineError("a casca saiu vazia depois de aplicar o relevo (%s)" % name)
            v_after = self.be.volume(new)
            if v_after <= 0 or v_after > v_before * (1 + 1e-6):
                raise TextureEngineError("o volume da casca depois do relevo (%s) é inválido (%.1f -> %.1f mm3)"
                                         % (name, v_before, v_after))
            self.log("textura: relevo do %s aplicado depois dos furos (-%.1f mm3)" % (name, v_before - v_after))
            shell = new
        return shell

    def _texture_inset(self):
        """Profundidade (mm) do relevo já aplicado ao casco ANTES dos furos (0 se não há): as recomposições recuam isso."""
        return max(0.0, float(getattr(self, "_texture_relief_mm", 0.0) or 0.0))

    def _texture_enabled(self):
        """True se o projeto tem uma textura ligada (a texturização vai rodar)."""
        block = self.data.get("texture")
        return isinstance(block, dict) and bool(block.get("enabled", True))

    def _correct_mesh_for_texture(self, verts, tris, stage="antes"):
        """
        Corrige a malha (faces inválidas, vértices próximos, faces repetidas/buracos e normais)
        antes e depois da texturização. A reconstrução/remalhagem da superfície continua sendo
        responsabilidade exclusiva do motor direto e acontece uma única vez, antes dos furos.
        """
        if not self._texture_enabled():
            return verts, tris
        stage = "depois" if str(stage).lower().startswith("dep") else "antes"
        stage_name = "correct_before" if stage == "antes" else "correct_after"
        self._stage(stage_name, "Corrigindo a malha " + stage + " da texturização")
        work = self._texture_work_mask(verts, tris)         # 0_46_7: só a área texturizada (None = malha inteira)
        steps_done = [0]

        def step(text):                                      # 0_28_10: a barra mostra o passo atual (não fica mais parada)
            steps_done[0] += 1                               # 0_28_40: e anda a cada passo (até 90% da faixa da etapa)
            self._stage(stage_name, "Corrigindo a malha " + stage + " da texturização: " + text,
                        min(0.9, 0.15 * steps_done[0]))

        verts, tris, post_log = postprocess_mesh(
            verts, tris,
            repair=bool(self.cp.get("post_repair_mesh", True)),
            remove_bad=bool(self.cp.get("post_remove_bad_vertices", True)),
            recalc_normals=_fix_normals_always(),        # 0_28_17: só com "Ativar sempre correções de normais" (Config. Globais)
            weld_close=bool(self.cp.get("post_weld_close_vertices", True)),
            weld_tol=_weld_tolerance(self.cp),
            work_mask=work,
            progress=step,
        )
        self.report.extend(post_log)
        self.report.append("correção de malha: aplicada " + stage + " da texturização"
                           + (" e só nas áreas texturizadas" if work is not None else ""))
        return verts, tris

    def _texture_work_mask(self, verts, tris):
        """
        0_46_7: máscara dos triângulos da ÁREA DE TRABALHO da textura (regiões escolhidas + 2 anéis de contorno), ou None
        quando o isolamento está desligado, não compensa (a área é quase a malha toda) ou algo falhou.
        """
        try:
            from texture_engine.apply import DEFAULT_TOL_MM, ISOLATE_MAX_FRACTION, _region_specs, classify_triangles
            from texture_engine.isolate import dilate_triangles
            from texture_engine.depth import sanitize_settings
            block = self.data.get("texture")
            from texture_engine import engine_options
            settings = engine_options.overlay(sanitize_settings(block.get("settings") if isinstance(block, dict) else None))
            if not settings.get("isolate_areas", True):
                return None
            outer, inner, lip = self._texture_geometry()
            specs = _region_specs(outer, inner, set(settings.get("regions") or ()), lip)
            label = classify_triangles(verts, tris, specs, DEFAULT_TOL_MM)
            work = dilate_triangles(tris, len(verts), label > 0, rings=2)
            if len(work) and work.sum() > ISOLATE_MAX_FRACTION * len(work):
                return None
            return work
        except MemoryError:
            raise
        except Exception as exc:  # noqa: BLE001 - o isolamento é uma otimização: falhou, corrige a malha inteira
            self.log(f"isolamento da correção de malha ignorado ({type(exc).__name__}: {exc})")
            return None

    def _texture_geometry(self):
        """(envelope externo, bolso, espessura do lábio) no formato de texture_engine.apply."""
        return texture_geometry(self.cp, self.device)

    def _check_export_defects(self, verts, tris):
        """Verificação barata do resultado: arestas não-manifold e lâminas/frestas de planos quase coincidentes."""
        try:
            if len(tris) == 0:
                return
            _open, bad = edge_report(tris)
            if bad:
                self.log(f"AVISO: {bad} aresta(s) não-manifold na malha final (compartilhadas por mais de 2 faces).")
            count, where = horizontal_slivers(verts, tris)
            if count:
                x, y, z = where[0]
                self.log(f"AVISO: {count} faixa(s) estreita(s) (face +Z a menos de 0,05 mm de uma face -Z), "
                         f"ex.: perto de X={x:.1f} Y={y:.1f} Z={z:.2f}. Planos de corte quase coincidentes.")
        except Exception as exc:  # noqa: BLE001 - checagem nunca derruba a exportação
            self.log(f"verificação de defeitos ignorada: {exc}")

    @_with_stall_watch
    def build(self):
        t0 = time.perf_counter()
        workers = resolve_workers(self.workers)
        report_start = len(self.report)
        try:
            shell = self._build_handle(workers)
        except Exception as exc:  # noqa: BLE001
            from texture_engine.case_direct import TextureEngineError
            if workers <= 1 or isinstance(exc, TextureEngineError):
                raise                                      # erro de textura não se resolve sem paralelismo: a mensagem vai ao usuário
            # Rede de segurança: se algo falhar com threads, refaz uma vez sem paralelismo.
            del self.report[report_start:]
            self.log(f"modo paralelo falhou ({type(exc).__name__}: {exc}); refeito sem paralelismo")
            workers = 1
            shell = self._build_handle(1)
        self._stage("convert", "Convertendo e limpando a malha")
        verts, tris = self.be.export(shell)
        verts, tris = clean_mesh(verts, tris, tol=1e-6)      # limpeza base (solda de vértices)
        if self._texture_enabled():                           # a textura é feita antes dos furos (motor direto): corrige após os furos
            if not getattr(self, "_texture_done", False):
                from texture_engine.case_direct import TextureEngineError
                raise TextureEngineError("A textura da capinha não foi aplicada (estado interno inesperado). Envie o "
                                         "UniversalCaseDesigner.log para análise.")
            verts, tris = self._correct_mesh_for_texture(verts, tris, stage="depois")
        self._stage("check", "Conferindo defeitos na malha")
        self._check_export_defects(verts, tris)
        self.log(self.lip_zone().describe())
        return CaseResult(verts, tris, self.report, self.failed, time.perf_counter() - t0, workers,
                          lip=self.lip_zone())


def build_cutter_meshes(data, uuids=None, overrides=None, for_support=False):
    """
    Malhas dos cutters (antes de qualquer Boolean), sem precisar do manifold3d.
    Devolve {uuid: (verts, tris)} só dos objetos de corte cujo uuid está em `uuids`
    (None = todos). Objetos que falharem ficam de fora.
    for_support=True: malhas para EXPORTAR como suportes de furo (reduzidas por `support_shrink_percent`);
    a geometria da capinha nunca usa isto.
    """
    builder = CaseBuilder(data, backend=_NoBackend(), overrides=overrides)
    wanted = None if uuids is None else set(uuids)
    out = {}
    for face_objects in data["objects"].values():
        for obj in face_objects:
            if obj.get("role_operation") not in (ct.OP_SOLIDO, ct.OP_FURO, ct.OP_REBAIXO, ct.OP_GRAVURA):
                continue
            uid = obj.get("uuid")
            if not uid or (wanted is not None and uid not in wanted):
                continue
            try:
                verts, tris = ct.cutter_from_object(obj, builder.cp, builder.device)
                if for_support:
                    verts = ct.shrink_support_mesh(
                        verts, ct.axis_from_normal(obj["normal"]), builder.cp.get("cutter_margin_mm", 1.0),
                        builder.cp.get("support_shrink_percent", 0.0))
                    if builder.cp.get("support_print_orient", True):
                        axis = ct.axis_from_normal(obj["normal"])
                        verts = ct.orient_for_print(verts, axis, 1.0 if obj["normal"][axis.lower()] >= 0 else -1.0)
                out[uid] = (verts, tris)
            except (KeyError, ValueError):
                continue
    return out


class _NoBackend:
    """Marcador: o CaseBuilder só gera malhas de cutter, não usa Boolean."""


# 0_28_9 - SEM LIMITE DE MEMÓRIA: se faltar memória (MemoryError, inclusive "std::bad_alloc" do numpy/scipy/manifold3d), a
# capinha é refeita com o DISCO como memória secundária (tudo grande vai para arquivos temporários), na MESMA qualidade.
# Nada de reduzir a textura ou o número de triângulos: só falha se nem o disco comportar.
MEMORY_RETRIES = 2


def build_case(data, backend=None, overrides=None, workers=None, progress=None):
    """Atalho: dict `ucd_cad_export_v2` -> CaseResult. workers: None = padrão global, 0 = auto, 1 = sem threads.
    progress: callable(percentual, texto) opcional (barra de progresso da exportação).
    0_28_9: falta de memória = refaz usando o disco como memória secundária (mesma qualidade, mais lento)."""
    import gc
    from texture_engine import memory as mem
    was_forced = mem.force_disk()
    try:
        for attempt in range(MEMORY_RETRIES + 1):
            try:
                result = CaseBuilder(data, backend, overrides, workers, progress).build()
                if attempt:
                    result.report.append("AVISO (memória): faltou RAM; a capinha foi refeita usando o disco como memória "
                                         "secundária, na mesma qualidade (%d tentativa(s))" % attempt)
                return result
            except MemoryError:
                if attempt == MEMORY_RETRIES:
                    raise
                gc.collect()
                mem.cleanup_scratch()
                mem.set_force_disk(True)
    finally:
        mem.set_force_disk(was_forced)


def _fix_normals_always():
    """Configuração global "Ativar sempre correções de normais" (padrão desligado)."""
    try:
        from texture_engine import engine_options
        return bool(engine_options.fix_normals_always())
    except Exception:  # noqa: BLE001 - sem a configuração, vale o padrão (desligado)
        return False


def _weld_tolerance(cp):
    """Tolerância (mm) da união de vértices do pós-processamento; valor inválido cai no padrão."""
    from engine.postprocess import WELD_CLOSE_TOL_MM
    try:
        value = float(cp.get("post_weld_tolerance_mm", WELD_CLOSE_TOL_MM))
    except (TypeError, ValueError):
        return WELD_CLOSE_TOL_MM
    if not (value == value) or value <= 0.0:
        return WELD_CLOSE_TOL_MM
    return min(value, 0.5)
