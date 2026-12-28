"""
Parâmetros configuráveis da geração 3D da capinha (Case3DParameters).

Centraliza TODOS os valores usados na construção da capinha 3D
(espessuras, folgas, lábio frontal, bevel...) em um único lugar,
em vez de espalhados como números mágicos pelo motor 3D
ou pela UI (ver seção 36 do briefing de continuidade).

Guardado em Project.case_parameters (dict simples, ver
project/project.py), serializado dentro do .ucdproj como mais um
campo — com default retrocompatível para projetos salvos antes
deste recurso existir (ver CaseParameters.from_dict()).

Este módulo é independente de PySide6: é só um contêiner
de números com validação.
"""

from geometry.constraints import _finite
from geometry.edge_profile import (
    DEFAULT_EDGE_ANGLE_DEG,
    DEFAULT_EDGE_RADIUS_MM,
    clamp_edge_angle,
)


# ==========================================================
# Valores padrão (usados só como default inicial — o usuário
# pode ajustar cada um deles no painel de exportação 3D)
# ==========================================================

DEFAULT_WALL_THICKNESS_MM = 1.5
DEFAULT_BACK_THICKNESS_MM = 1.5
DEFAULT_CLEARANCE_MM = 0.0   # sem folga por padrão (0,00 mm)
DEFAULT_FRONT_LIP_HEIGHT_MM = 0.8
DEFAULT_FRONT_LIP_THICKNESS_MM = 1.0
DEFAULT_CASE_CORNER_RADIUS_MM = None  # None = acompanha o raio do aparelho
# Espessura MÍNIMA de qualquer ponto da capa já pronta (mm): abaixo disso a peça trinca com o tempo.
# 0 = não verificar. A conferência (engine/thickness_analysis.py) só LÊ a malha final; nunca altera o projeto.
DEFAULT_MIN_THICKNESS_MM = 0.8      # só como último recurso (sem raio de borda conhecido)
# Espessura mínima NÃO definida (None) = "Raio borda Z" do aparelho + 5 mm.
AUTO_MIN_THICKNESS_EXTRA_MM = 5.0
MAX_MIN_THICKNESS_MM = 20.0
# Mesmos limites do painel de propriedades: valores vindos de arquivo/rede (sem passar pela interface) não podem
# gerar parede negativa/zero ou gigante.
MIN_WALL_THICKNESS_MM = 0.1
MAX_WALL_THICKNESS_MM = 20.0
MAX_CLEARANCE_MM = 5.0
DEFAULT_OUTER_BEVEL_MM = 1.0
DEFAULT_INNER_BEVEL_MM = 0.3
# DOIS parâmetros independentes (0.25):
#   - outer_bevel_mm  = BEVEL EXTERNO da capinha: raio do arco das bordas em Z
#                       (base/topo) só do lado de FORA. É o "Raio borda Z" da base do
#                       aparelho, mas só para o exterior; o bolso interno continua vindo
#                       da base do aparelho.
#   - cutout_bevel_mm = SUAVIZAÇÃO DOS FUROS: tamanho do arredondamento da boca de
#                       todos os furos e rebaixos.
DEFAULT_CUTOUT_BEVEL_MM = 1.2
# Perfil da boca dos furos PASSANTES (0.28.33): "straight_flanks" = como o clássico (reto no centro, aberto até a boca nas duas
# faces), mas com as laterais RETAS e a cintura suave só no centro; "classic" = o perfil antigo (laterais em S).
DEFAULT_CUTOUT_PROFILE = "straight_flanks"
CUTOUT_PROFILES = ("straight_flanks", "classic")
# MARGEM DE ERRO DE PERFURAÇÃO (mm): todo furo/rebaixo é aumentado por esta folga em TODAS as
# direções (o tamanho cresce 2 x a margem; o raio de canto de um retângulo cresce 1 x) logo no
# início, ANTES de qualquer outro cálculo. As substituições de medida (conector USB-C/V8,
# microfone otimizado) vêm depois e usam a medida do medidas_padrao.json como está.
DEFAULT_HOLE_ERROR_MARGIN_MM = 0.2
MAX_HOLE_ERROR_MARGIN_MM = 50.0
# Marcador de versão: projetos sem ele tinham um único campo para os dois papéis
# e o exterior seguia o "Raio borda Z" do aparelho (ver Project.load).
OUTER_BEVEL_VERSION = 2
DEFAULT_EDGE_SEGMENTS = 6

# Suavização das bordas em Z do lado de FORA da capinha (ângulo +
# raio, ver geometry/edge_profile.py). O lado de DENTRO (bolso do
# aparelho) NÃO fica aqui: vem da própria base do aparelho
# (Project.device_edge_angle_deg / device_edge_radius_mm), editada
# no painel "Base do aparelho" -- fonte única, sem duplicar o dado.
DEFAULT_OUTER_SMOOTHING_ANGLE_DEG = DEFAULT_EDGE_ANGLE_DEG
DEFAULT_OUTER_SMOOTHING_RADIUS_MM = DEFAULT_EDGE_RADIUS_MM

# Margem de segurança (mm) que todo cutter/corte ganha além da
# medida exata, para o Boolean do motor Python (manifold3d) conseguir
# "varar" de verdade o material. Um cutter exatamente do tamanho do
# material costuma deixar faces coincidentes (coplanares), que o
# Boolean não corta de forma limpa — o resultado visual é um furo que parece "não cortado"
# ou cortado pela metade. Valor generoso por padrão; aumente se
# ainda restarem cortes incompletos, ou diminua se cortes vizinhos
# muito próximos começarem a se sobrepor de forma indesejada.
DEFAULT_CUTTER_MARGIN_MM = 1.0
# Suportes exportados (cortes/*.stl): % da margem de corte que é REMOVIDA do tamanho para o suporte encaixar no furo.
DEFAULT_SUPPORT_SHRINK_PERCENT = 80.0
# Suportes exportados: já posicionados para imprimir (extremidade plana para baixo, boca chanfrada para cima).
DEFAULT_SUPPORT_PRINT_ORIENT = True

# Modo de aplicação dos cutters no motor Python. Ligado (padrão): TODOS os
# cutters são construídos primeiro e aplicados de uma só vez (um único
# Boolean de soma e um único Boolean de subtração) -- bem mais rápido,
# com retorno automático ao modo antigo se algo falhar. Desligado:
# modo antigo, um Boolean por cutter (mais lento, porém isolado).
DEFAULT_BATCH_CUTTERS = True

# Recomposição do fundo (0.25.2). A boca suavizada e a margem de segurança dos furos LATERAIS (ex.: USB-C)
# entram no bolso e podem morder o fundo (a tampa) por dentro. Ligado (padrão): depois dos furos laterais o
# fundo é recomposto e SÓ ENTÃO os furos da tampa são feitos. O objeto de recomposição é a base do aparelho
# SEM raio de borda Z, extrudada para baixo a partir do fundo do bolso com METADE da espessura da tampa
# (face superior colada na face interna da capa). Desligado: todos os furos de uma vez.
# Obs.: os furos são SEMPRE cortados por último (não existe mais opção para isso).
DEFAULT_RESTORE_FLOOR = True

# Proteção do lábio (espelho da recomposição do fundo, mas para a TELA). Os furos laterais também podem arrancar
# pedaços do lábio frontal. Ligado (padrão): depois dos furos laterais o lábio é recomposto (o próprio lábio, entre
# o topo do bolso e o topo da capinha) e SÓ ENTÃO os furos da tela (normal +Z) são feitos. Desligado: todos os
# furos de uma vez, como antes.
DEFAULT_RESTORE_LIP = True

# União de vértices e faces muito próximos na exportação (item 3 da lista de melhorias).
# O algoritmo fica em engine/vertex_merge.py; a distância padrão em engine/postprocess.py (WELD_CLOSE_TOL_MM).
DEFAULT_POST_WELD_CLOSE_VERTICES = True

# Distância (mm) abaixo da qual dois vértices são unidos (0_45_0: editável no diálogo de exportação).
# Padrão 0,03 mm: maior que o antigo 0,01 mm (costuras de boolean somem melhor) e ainda bem abaixo do menor
# detalhe imprimível (0,08 mm), então não apaga feições reais. Faixa aceita: 0,001 a 0,50 mm.
DEFAULT_POST_WELD_TOLERANCE_MM = 0.03
MIN_POST_WELD_TOLERANCE_MM = 0.001
MAX_POST_WELD_TOLERANCE_MM = 0.50


def _sanitize_weld_tolerance(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return DEFAULT_POST_WELD_TOLERANCE_MM
    if number != number:   # NaN
        return DEFAULT_POST_WELD_TOLERANCE_MM
    return round(max(MIN_POST_WELD_TOLERANCE_MM, min(MAX_POST_WELD_TOLERANCE_MM, number)), 4)

# "Otimizar buracos para impressão" (diálogo de exportação). Ligados por
# padrão: projetos antigos, sem estes campos, também nascem ligados.
#   - conectores: o furo USB-C / V8 usa a medida ideal de medidas_padrao.json
#   - microfones: todos os furos de microfone ficam com o mesmo tamanho e
#     "ovulados" (ovo em pé) para imprimir sem suporte
# A compressão é QUANTO o furo é achatado: quanto MAIOR, mais estreito
# (0 % = círculo; 70 % = largura de 30 % da altura; o eixo vertical da
# impressão fica inteiro). Antes (versão antiga) o valor era a largura
# restante; por isso projetos salvos sem o marcador de versão voltam ao padrão.
DEFAULT_OPTIMIZE_CONNECTORS = True
DEFAULT_OPTIMIZE_MICROPHONES = True
DEFAULT_MICROPHONE_COMPRESSION_PCT = 70.0
MIN_MICROPHONE_COMPRESSION_PCT = 0.0
MAX_MICROPHONE_COMPRESSION_PCT = 90.0     # largura mínima = 10 % da altura
MICROPHONE_COMPRESSION_VERSION = 2        # 1 = antigo (largura restante); 2 = quanto comprime

# Pós-processamento da malha final (todos ligados por
# padrão; o usuário pode desligar cada um no diálogo de exportação).
# "Bevel de acabamento" e "Suavizar" foram removidos; projetos antigos que
# ainda tragam esses campos são aceitos e eles são simplesmente ignorados.


def resolve_min_thickness_mm(value, edge_radius_mm=None):
    """`value` (mm) se definido; senão "Raio borda Z" + 5 mm (ou o padrão antigo sem raio conhecido)."""
    if value is not None:
        return float(value)
    try:
        edge = float(edge_radius_mm)
    except (TypeError, ValueError):
        return DEFAULT_MIN_THICKNESS_MM
    if edge != edge or edge < 0.0:
        return DEFAULT_MIN_THICKNESS_MM
    return min(MAX_MIN_THICKNESS_MM, edge + AUTO_MIN_THICKNESS_EXTRA_MM)


class CaseParameters:
    """
    Conjunto completo de parâmetros usados para reconstruir a
    capinha 3D a partir do modelo CAD intermediário
    (geometry/cad_model.py) pelo motor Python (engine/).

    Nenhum destes valores é geometria do aparelho em si (isso
    continua vindo de Project.device_*_mm) — são só as escolhas de
    fabricação da capinha (parede, fundo, folga, lábio, bevel).
    """

    def __init__(
        self,
        wall_thickness_mm=DEFAULT_WALL_THICKNESS_MM,
        back_thickness_mm=DEFAULT_BACK_THICKNESS_MM,
        clearance_mm=DEFAULT_CLEARANCE_MM,
        front_lip_height_mm=DEFAULT_FRONT_LIP_HEIGHT_MM,
        front_lip_thickness_mm=DEFAULT_FRONT_LIP_THICKNESS_MM,
        case_corner_radius_mm=DEFAULT_CASE_CORNER_RADIUS_MM,
        outer_bevel_mm=DEFAULT_OUTER_BEVEL_MM,
        inner_bevel_mm=DEFAULT_INNER_BEVEL_MM,
        edge_segments=DEFAULT_EDGE_SEGMENTS,
        cutter_margin_mm=DEFAULT_CUTTER_MARGIN_MM,
        support_shrink_percent=DEFAULT_SUPPORT_SHRINK_PERCENT,
        support_print_orient=DEFAULT_SUPPORT_PRINT_ORIENT,
        cutout_bevel_mm=DEFAULT_CUTOUT_BEVEL_MM,
        cutout_profile=DEFAULT_CUTOUT_PROFILE,
        outer_smoothing_angle_deg=DEFAULT_OUTER_SMOOTHING_ANGLE_DEG,
        outer_smoothing_radius_mm=DEFAULT_OUTER_SMOOTHING_RADIUS_MM,
        include_reference_device=True,
        include_cutters=True,
        batch_cutters=DEFAULT_BATCH_CUTTERS,
        restore_floor_after_side_cutters=DEFAULT_RESTORE_FLOOR,
        restore_lip_after_side_cutters=DEFAULT_RESTORE_LIP,
        post_repair_mesh=True,
        post_remove_bad_vertices=True,
        post_recalc_normals=True,
        post_weld_close_vertices=DEFAULT_POST_WELD_CLOSE_VERTICES,
        post_weld_tolerance_mm=DEFAULT_POST_WELD_TOLERANCE_MM,
        optimize_connectors=DEFAULT_OPTIMIZE_CONNECTORS,
        optimize_microphones=DEFAULT_OPTIMIZE_MICROPHONES,
        microphone_compression_pct=DEFAULT_MICROPHONE_COMPRESSION_PCT,
        min_thickness_mm=None,
        hole_error_margin_mm=DEFAULT_HOLE_ERROR_MARGIN_MM,
    ):
        self.wall_thickness_mm = max(MIN_WALL_THICKNESS_MM, min(
            MAX_WALL_THICKNESS_MM, _finite(wall_thickness_mm, "Espessura da parede")))
        self.back_thickness_mm = max(MIN_WALL_THICKNESS_MM, min(
            MAX_WALL_THICKNESS_MM, _finite(back_thickness_mm, "Espessura do fundo")))
        self.clearance_mm = max(0.0, min(MAX_CLEARANCE_MM, _finite(clearance_mm, "Folga (clearance)")))
        self.front_lip_height_mm = max(0.0, _finite(front_lip_height_mm, "Altura do lábio frontal"))
        self.front_lip_thickness_mm = max(0.0, _finite(front_lip_thickness_mm, "Espessura do lábio frontal"))
        # None = não definida: vale "Raio borda Z" + 5 mm (ver resolved_min_thickness_mm).
        self.min_thickness_mm = None if min_thickness_mm is None else max(
            0.0, min(MAX_MIN_THICKNESS_MM, _finite(min_thickness_mm, "Espessura mínima de impressão")))
        self.hole_error_margin_mm = max(
            0.0,
            min(MAX_HOLE_ERROR_MARGIN_MM,
                _finite(hole_error_margin_mm, "Margem de erro de perfuração")),
        )

        # None = "acompanha o raio do aparelho" (device_corner_radius_mm
        # + wall_thickness_mm), resolvido só na hora de montar o
        # CadModel (ver geometry/cad_model.py), pois depende do
        # aparelho de um projeto específico.
        self.case_corner_radius_mm = (
            None if case_corner_radius_mm is None
            else max(0.0, _finite(case_corner_radius_mm, "Raio de canto da capinha"))
        )

        self.outer_bevel_mm = max(0.0, _finite(outer_bevel_mm, "Bevel externo"))
        self.inner_bevel_mm = max(0.0, _finite(inner_bevel_mm, "Bevel interno"))
        self.edge_segments = max(1, int(edge_segments))
        # None = acompanha o bevel externo (projetos antigos, onde um só valor fazia os dois papéis).
        # Hoje os dois são independentes (ver OUTER_BEVEL_VERSION).
        self.cutout_bevel_mm = max(
            0.0,
            _finite(self.outer_bevel_mm if cutout_bevel_mm is None else cutout_bevel_mm,
                    "Suavização dos furos"),
        )
        self.cutout_profile = cutout_profile if cutout_profile in CUTOUT_PROFILES else DEFAULT_CUTOUT_PROFILE
        self.cutter_margin_mm = max(0.0, _finite(cutter_margin_mm, "Margem de corte"))
        self.support_shrink_percent = min(100.0, max(0.0, _finite(support_shrink_percent, "Redução dos suportes")))
        self.support_print_orient = bool(support_print_orient)

        self.outer_smoothing_angle_deg = clamp_edge_angle(
            _finite(outer_smoothing_angle_deg, "Ângulo da borda externa")
        )
        self.outer_smoothing_radius_mm = max(
            0.0, _finite(outer_smoothing_radius_mm, "Raio da borda externa")
        )

        self.include_reference_device = bool(include_reference_device)
        self.include_cutters = bool(include_cutters)
        self.batch_cutters = bool(batch_cutters)
        self.restore_floor_after_side_cutters = bool(restore_floor_after_side_cutters)
        self.restore_lip_after_side_cutters = bool(restore_lip_after_side_cutters)

        self.post_repair_mesh = bool(post_repair_mesh)
        self.post_remove_bad_vertices = bool(post_remove_bad_vertices)
        self.post_recalc_normals = bool(post_recalc_normals)
        self.post_weld_close_vertices = bool(post_weld_close_vertices)
        self.post_weld_tolerance_mm = _sanitize_weld_tolerance(post_weld_tolerance_mm)

        self.optimize_connectors = bool(optimize_connectors)
        self.optimize_microphones = bool(optimize_microphones)
        self.microphone_compression_pct = max(
            MIN_MICROPHONE_COMPRESSION_PCT,
            min(
                MAX_MICROPHONE_COMPRESSION_PCT,
                _finite(microphone_compression_pct, "Compressão do círculo"),
            ),
        )

    # ==================================================
    # Serialização
    # ==================================================

    def resolved_min_thickness_mm(self, edge_radius_mm=None):
        """Espessura mínima em uso: a definida, ou "Raio borda Z" + 5 mm quando não definida."""
        return resolve_min_thickness_mm(self.min_thickness_mm, edge_radius_mm)

    def to_dict(self):
        return {
            "wall_thickness_mm": self.wall_thickness_mm,
            "back_thickness_mm": self.back_thickness_mm,
            "clearance_mm": self.clearance_mm,
            "front_lip_height_mm": self.front_lip_height_mm,
            "front_lip_thickness_mm": self.front_lip_thickness_mm,
            "min_thickness_mm": self.min_thickness_mm,
            "hole_error_margin_mm": self.hole_error_margin_mm,
            "case_corner_radius_mm": self.case_corner_radius_mm,
            "outer_bevel_mm": self.outer_bevel_mm,
            "inner_bevel_mm": self.inner_bevel_mm,
            "edge_segments": self.edge_segments,
            "cutout_bevel_mm": self.cutout_bevel_mm,
            "cutout_profile": self.cutout_profile,
            "cutter_margin_mm": self.cutter_margin_mm,
            "support_shrink_percent": self.support_shrink_percent,
            "support_print_orient": self.support_print_orient,
            "outer_smoothing_angle_deg": self.outer_smoothing_angle_deg,
            "outer_smoothing_radius_mm": self.outer_smoothing_radius_mm,
            "outer_bevel_version": OUTER_BEVEL_VERSION,
            "include_reference_device": self.include_reference_device,
            "include_cutters": self.include_cutters,
            "batch_cutters": self.batch_cutters,
            "restore_floor_after_side_cutters": self.restore_floor_after_side_cutters,
            "restore_lip_after_side_cutters": self.restore_lip_after_side_cutters,
            "post_repair_mesh": self.post_repair_mesh,
            "post_remove_bad_vertices": self.post_remove_bad_vertices,
            "post_recalc_normals": self.post_recalc_normals,
            "post_weld_close_vertices": self.post_weld_close_vertices,
            "post_weld_tolerance_mm": self.post_weld_tolerance_mm,
            "optimize_connectors": self.optimize_connectors,
            "optimize_microphones": self.optimize_microphones,
            "microphone_compression_pct": self.microphone_compression_pct,
            "microphone_compression_version": MICROPHONE_COMPRESSION_VERSION,
        }

    @classmethod
    def from_dict(cls, data):
        """
        Reconstrói a partir de um dict salvo no .ucdproj.

        Retrocompatível: qualquer campo ausente (projeto salvo
        antes deste campo existir, ou antes de um novo parâmetro
        ter sido acrescentado aqui) cai no default da classe, nunca
        quebra o carregamento.
        """

        data = data or {}
        defaults = cls()

        return cls(
            wall_thickness_mm=data.get("wall_thickness_mm", defaults.wall_thickness_mm),
            back_thickness_mm=data.get("back_thickness_mm", defaults.back_thickness_mm),
            clearance_mm=data.get("clearance_mm", defaults.clearance_mm),
            front_lip_height_mm=data.get("front_lip_height_mm", defaults.front_lip_height_mm),
            front_lip_thickness_mm=data.get("front_lip_thickness_mm", defaults.front_lip_thickness_mm),
            min_thickness_mm=data.get("min_thickness_mm"),
            hole_error_margin_mm=data.get("hole_error_margin_mm", defaults.hole_error_margin_mm),
            case_corner_radius_mm=data.get("case_corner_radius_mm", defaults.case_corner_radius_mm),
            outer_bevel_mm=data.get("outer_bevel_mm", defaults.outer_bevel_mm),
            inner_bevel_mm=data.get("inner_bevel_mm", defaults.inner_bevel_mm),
            edge_segments=data.get("edge_segments", defaults.edge_segments),
            cutout_bevel_mm=data.get("cutout_bevel_mm", data.get("outer_bevel_mm", defaults.cutout_bevel_mm)),
            cutout_profile=data.get("cutout_profile", defaults.cutout_profile),
            cutter_margin_mm=data.get("cutter_margin_mm", defaults.cutter_margin_mm),
            support_shrink_percent=data.get("support_shrink_percent", defaults.support_shrink_percent),
            support_print_orient=data.get("support_print_orient", defaults.support_print_orient),
            # O ângulo não é mais configurável (sempre o padrão, 90°):
            # projetos antigos com outro valor salvo são normalizados.
            outer_smoothing_radius_mm=data.get(
                "outer_smoothing_radius_mm", defaults.outer_smoothing_radius_mm
            ),
            include_reference_device=data.get("include_reference_device", defaults.include_reference_device),
            include_cutters=data.get("include_cutters", defaults.include_cutters),
            batch_cutters=data.get("batch_cutters", defaults.batch_cutters),
            restore_floor_after_side_cutters=data.get(
                "restore_floor_after_side_cutters", defaults.restore_floor_after_side_cutters
            ),
            restore_lip_after_side_cutters=data.get(
                "restore_lip_after_side_cutters", defaults.restore_lip_after_side_cutters
            ),
            post_repair_mesh=data.get("post_repair_mesh", defaults.post_repair_mesh),
            post_remove_bad_vertices=data.get(
                "post_remove_bad_vertices", defaults.post_remove_bad_vertices
            ),
            post_recalc_normals=data.get("post_recalc_normals", defaults.post_recalc_normals),
            post_weld_close_vertices=data.get(
                "post_weld_close_vertices", defaults.post_weld_close_vertices
            ),
            post_weld_tolerance_mm=data.get(
                "post_weld_tolerance_mm", defaults.post_weld_tolerance_mm
            ),
            optimize_connectors=data.get("optimize_connectors", defaults.optimize_connectors),
            optimize_microphones=data.get("optimize_microphones", defaults.optimize_microphones),
            microphone_compression_pct=(
                data.get("microphone_compression_pct", defaults.microphone_compression_pct)
                if data.get("microphone_compression_version") == MICROPHONE_COMPRESSION_VERSION
                else defaults.microphone_compression_pct
            ),
        )

    def resolved_case_corner_radius_mm(self, device_corner_radius_mm):
        """
        Raio de canto EXTERNO da capinha: o valor explícito do
        usuário, se houver, ou o raio do aparelho + espessura da
        parede (garante que a parede tenha espessura constante no
        canto arredondado).
        """

        if self.case_corner_radius_mm is not None:
            return self.case_corner_radius_mm

        return max(0.0, float(device_corner_radius_mm) + self.wall_thickness_mm)
