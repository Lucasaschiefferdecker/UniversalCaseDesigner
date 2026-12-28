"""
Modelo CAD intermediário 3D: a representação paramétrica que fica
ENTRE o projeto 2D (Project, QGraphicsItem) e o motor 3D em Python
(engine/).

Esta camada:

- não importa PySide6;
- só descreve GEOMETRIA e OPERAÇÕES (nunca pixels de tela, nunca
  conceitos de UI como seleção/handles/undo);
- pode ser serializada para JSON diretamente (só dicts/listas/
  números/strings), e é o formato gravado em disco como
  `<projeto>_cad.json` na exportação em JSON.

Fluxo (ver seção 3 do briefing de continuidade):

    Project (2D, px, Qt)
        -> build_cad_model(project, case_parameters)
        -> CadModel (3D, mm, sem Qt)
        -> engine/ (motor Python: numpy + manifold3d)
        -> malha 3D (STL)
"""

from geometry.case_parameters import CaseParameters
from geometry.edge_profile import (
    DEFAULT_EDGE_ANGLE_DEG,
    DEFAULT_EDGE_RADIUS_MM,
    clamp_edge_angle,
)
from geometry.face_transform import (
    known_faces,
    scene_px_to_face_local_mm,
    length_px_to_mm,
    face_point_to_3d,
    face_size_to_3d,
    face_normal,
    face_rotation_deg,
)
from geometry.export_validation import calculate_effective_geometry, apply_hole_error_margin
from objects.roles import OPERATION_FURO_PASSANTE, resolve_operation
from geometry.default_sizes import (
    ROLE_MIC,
    ROLE_USB_C,
    ROLE_V8,
    connector_hole_size,
    load_default_sizes,
    microphone_hole_radius,
)


CAD_MODEL_FORMAT = "ucd_cad_model_v1"
CAD_EXPORT_FORMAT_V2 = "ucd_cad_export_v2"


# ==========================================================
# Aparelho de referência (3D)
# ==========================================================

class DeviceModel:
    """
    Representação 3D do aparelho de referência: uma caixa reta com
    cantos arredondados, centrada na origem do sistema de
    coordenadas CAD (ver geometry/face_transform.py).
    """

    def __init__(
        self,
        width_mm,
        height_mm,
        thickness_mm,
        corner_radius_mm,
        edge_angle_deg=DEFAULT_EDGE_ANGLE_DEG,
        edge_radius_mm=DEFAULT_EDGE_RADIUS_MM,
    ):
        self.width_mm = float(width_mm)
        self.height_mm = float(height_mm)
        self.thickness_mm = float(thickness_mm)
        self.corner_radius_mm = float(corner_radius_mm)

        # Suavização INTERNA das bordas em Z (base/topo do aparelho e,
        # derivado dele, o bolso interno da capinha). Editada no painel
        # "Base do aparelho" (ver geometry/edge_profile.py).
        self.edge_angle_deg = clamp_edge_angle(edge_angle_deg)
        self.edge_radius_mm = max(0.0, float(edge_radius_mm))

    @classmethod
    def from_project(cls, project):
        dims = project.get_device_dimensions()
        return cls(
            width_mm=dims["largura_mm"],
            height_mm=dims["altura_mm"],
            thickness_mm=dims["espessura_mm"],
            corner_radius_mm=dims["raio_canto_mm"],
            edge_angle_deg=dims.get("angulo_borda_z_deg", DEFAULT_EDGE_ANGLE_DEG),
            edge_radius_mm=dims.get("raio_borda_z_mm", DEFAULT_EDGE_RADIUS_MM),
        )

    def is_valid(self):
        return self.width_mm > 0 and self.height_mm > 0 and self.thickness_mm > 0

    def to_dict(self):
        return {
            "width_mm": self.width_mm,
            "height_mm": self.height_mm,
            "thickness_mm": self.thickness_mm,
            "corner_radius_mm": self.corner_radius_mm,
            "edge_angle_deg": self.edge_angle_deg,
            "edge_radius_mm": self.edge_radius_mm,
        }


# ==========================================================
# Objeto 3D (operação geométrica derivada de um objeto 2D)
# ==========================================================

class CadObject3D:
    """
    Um único objeto 2D (RectangleItem/CircleItem) já totalmente
    convertido para uma OPERAÇÃO geométrica 3D: posição, tamanho e
    profundidade em mm, no sistema de coordenadas CAD comum a
    todas as faces — pronta para o motor Python decidir a
    operação booleana correta (furo passante, rebaixo, sólido, gravura).

    Ver seção 22 do briefing de continuidade: o objeto 2D nunca
    vira diretamente um objeto 3D permanente — ele é só esta
    descrição, reconstruível do zero a qualquer momento a partir
    do Project.
    """

    def __init__(
        self,
        uuid,
        name,
        role,
        operation,
        face,
        shape,
        position_mm,
        size_mm,
        normal,
        rotation_deg,
        radius_mm=None,
        corner_radius_mm=None,
        depth_mm=None,
        tolerance_mm=0.0,
        anchor=None,
        relative_to=None,
        wall_offset_mm=0.0,
        cutter_scale=(1.0, 1.0, 1.0),
        cutout_bevel_mm=None,
    ):
        self.uuid = uuid
        self.name = name
        self.role = role
        self.operation = operation
        self.face = face
        self.shape = shape

        self.position_mm = tuple(position_mm)
        self.size_mm = tuple(size_mm)
        self.normal = tuple(normal)
        self.rotation_deg = tuple(rotation_deg)

        self.radius_mm = radius_mm
        self.corner_radius_mm = corner_radius_mm
        self.depth_mm = depth_mm
        self.tolerance_mm = tolerance_mm

        self.anchor = anchor
        self.relative_to = relative_to

        # Distância (mm, sempre >= 0) entre a posição nominal do
        # objeto (que é a posição do APARELHO naquele ponto -- ver
        # geometry/face_transform.py) e a superfície externa REAL
        # da capinha ao longo do eixo normal: folga (clearance) +
        # espessura da parede (wall/back) naquele ponto. Calculado
        # uma única vez aqui (Python, testado) a partir dos
        # case_parameters -- ver build_cad_model -- para que quem
        # consome o modelo não precise repetir essa conta.
        # Serve para que rebaixo/gravura/solido meçam a profundidade a partir da
        # superfície externa de verdade, e não do piso do bolso
        # interno onde o aparelho encosta (bug encontrado numa
        # revisão: sem isso, um rebaixo de câmera de 1mm nunca
        # rompia uma parede de 1.5mm, ficando escondido dentro do
        # material).
        self.wall_offset_mm = wall_offset_mm

        # Escala (x, y, z) do mundo CAD aplicada ao cutter DEPOIS de pronto,
        # em torno do centro do furo. (1, 1, 1) = sem deformação. Usada pelo
        # microfone "ovulado": o círculo vira um ovo em pé (ver
        # _microphone_scale / CaseParameters.microphone_compression_pct).
        self.cutter_scale = tuple(float(v) for v in cutter_scale)

        # Suavização (mm) da boca DESTE furo. None = usa o valor global
        # (case_parameters["cutout_bevel_mm"]); 0 = boca reta.
        self.cutout_bevel_mm = (
            None if cutout_bevel_mm is None else max(0.0, float(cutout_bevel_mm))
        )

    def to_dict(self):
        data = self._to_dict_base()
        if self.cutout_bevel_mm is not None:
            data["cutout_bevel_mm"] = self.cutout_bevel_mm
        if any(abs(v - 1.0) > 1e-9 for v in self.cutter_scale):
            data["cutter_scale"] = {
                "x": self.cutter_scale[0],
                "y": self.cutter_scale[1],
                "z": self.cutter_scale[2],
            }
        return data

    def _to_dict_base(self):
        return {
            "uuid": self.uuid,
            "name": self.name,
            "role": self.role,
            "role_operation": self.operation,
            "face": self.face,
            "shape": self.shape,

            "position_x_mm": self.position_mm[0],
            "position_y_mm": self.position_mm[1],
            "position_z_mm": self.position_mm[2],

            "size_x_mm": self.size_mm[0],
            "size_y_mm": self.size_mm[1],
            "size_z_mm": self.size_mm[2],

            "normal": {"x": self.normal[0], "y": self.normal[1], "z": self.normal[2]},

            "rotation_x_deg": self.rotation_deg[0],
            "rotation_y_deg": self.rotation_deg[1],
            "rotation_z_deg": self.rotation_deg[2],

            "radius_mm": self.radius_mm,
            "corner_radius_mm": self.corner_radius_mm,
            "depth_mm": self.depth_mm,
            "tolerance_mm": self.tolerance_mm,
            "wall_offset_mm": self.wall_offset_mm,

            "anchor": self.anchor,
            "relative_to": self.relative_to,
        }


# ==========================================================
# Modelo CAD completo
# ==========================================================

class CadModel:

    def __init__(self, device, case_parameters, objects_by_face):
        self.device = device
        self.case_parameters = case_parameters
        self.objects_by_face = objects_by_face  # {face: [CadObject3D, ...]}

    def all_objects(self):
        for face_objects in self.objects_by_face.values():
            for obj in face_objects:
                yield obj

    def to_dict(self):
        case_parameters_dict = self.case_parameters.to_dict()

        # Resolvido AQUI (Python, testado), uma única vez, para que
        # o motor 3D nunca precise conhecer a regra
        # "None = acompanha o raio do aparelho" — ele só lê um
        # número já pronto. Ver CaseParameters.resolved_case_corner_radius_mm
        # e a revisão que identificou essa lógica duplicada (e
        # divergente) dentro do próprio texto do script gerado.
        case_parameters_dict["resolved_case_corner_radius_mm"] = (
            self.case_parameters.resolved_case_corner_radius_mm(self.device.corner_radius_mm)
        )

        # A suavização INTERNA (aparelho + bolso da capinha) vem da
        # base do aparelho, não dos parâmetros da capinha: é copiada
        # para as chaves que o motor 3D lê
        # (resolve_edge_smoothing(scope='inner')), garantindo uma
        # única fonte para o 2D e para o 3D.
        case_parameters_dict["inner_smoothing_angle_deg"] = self.device.edge_angle_deg
        case_parameters_dict["inner_smoothing_radius_mm"] = self.device.edge_radius_mm

        # "Bevel interno" segue o "Raio borda Z" da interface (base do
        # aparelho), uma única fonte para o 2D e para o 3D.
        case_parameters_dict["inner_bevel_mm"] = self.device.edge_radius_mm
        # O raio da borda EXTERNA em Z (base/topo, só o lado de fora da capinha)
        # tem parâmetro próprio: o "Bevel externo" (outer_bevel_mm). A
        # suavização dos furos (cutout_bevel_mm) é independente dele.
        case_parameters_dict["outer_smoothing_radius_mm"] = self.case_parameters.outer_bevel_mm

        return {
            "format": CAD_MODEL_FORMAT,
            "device": self.device.to_dict(),
            "case_parameters": case_parameters_dict,
            "objects": {
                face: [obj.to_dict() for obj in objects]
                for face, objects in self.objects_by_face.items()
            },
        }


# ==========================================================
# Construção: Project (2D/px/Qt) -> CadModel (3D/mm)
# ==========================================================

# Em quais faces o furo de microfone vira "ovo em pé" e em qual eixo do PLANO
# da face (u = horizontal da foto, v = vertical) ele é comprimido. Na
# impressão a capinha fica deitada sobre o fundo (Z para cima), então "em pé"
# = dimensão maior ao longo de Z:
#   Superior/Inferior: u -> X, v -> Z  => comprime u (X), mantém Z inteiro
#   Esquerda/Direita:  u -> Z, v -> Y  => comprime v (Y), mantém Z inteiro
#   Traseira: o furo é vertical (eixo Z), um círculo imprime sem suporte
_MIC_COMPRESSED_PLANE_AXIS = {
    "Superior": "u_axis",
    "Inferior": "u_axis",
    "Esquerda": "v_axis",
    "Direita": "v_axis",
}


def _microphone_cutter_scale(face, compression):
    """Escala (x, y, z) do cutter do microfone, ou (1, 1, 1) sem ovalização."""

    key = _MIC_COMPRESSED_PLANE_AXIS.get(face)

    if key is None or compression >= 1.0 - 1e-9:
        return (1.0, 1.0, 1.0)

    from geometry.face_transform import FACE_DEFINITIONS

    axis = FACE_DEFINITIONS[face][key]
    scale = {"x": 1.0, "y": 1.0, "z": 1.0}
    scale[axis] = float(compression)

    return (scale["x"], scale["y"], scale["z"])


class HoleOptimization:
    """
    "Otimizar buracos para impressão": decide, a partir dos CaseParameters
    e do medidas_padrao.json, como conectores e microfones são ajustados
    ANTES de virarem cutters. `None` em `_object_to_cad_object_3d` = sem
    otimização (comportamento antigo).
    """

    def __init__(self, connectors, microphones, compression, sizes):
        self.connectors = bool(connectors)
        self.microphones = bool(microphones)
        self.compression = float(compression)
        self.sizes = sizes

    @classmethod
    def from_case_parameters(cls, case_parameters, sizes=None):
        if not (case_parameters.optimize_connectors or case_parameters.optimize_microphones):
            return None

        return cls(
            case_parameters.optimize_connectors,
            case_parameters.optimize_microphones,
            # compressão em % -> fator de largura (70 % comprime para 30 %)
            1.0 - case_parameters.microphone_compression_pct / 100.0,
            sizes if sizes is not None else load_default_sizes(create=False),
        )


def _object_to_cad_object_3d(
    obj, project, face, device, wall_offset_mm=0.0, optimization=None, hole_error_margin_mm=0.0
):
    """
    Converte um único objeto gráfico (via `get_properties()`, o
    mesmo dict já usado por to_json()/cad_export v1 — não exige
    QGraphicsItem, qualquer objeto com essa API funciona, o que
    mantém esta função testável sem PySide6) para um CadObject3D.

    `wall_offset_mm`: distância entre a posição do aparelho e a
    superfície externa real da capinha naquele ponto (folga +
    espessura da parede/fundo), calculada por `build_cad_model`
    (que conhece os case_parameters) e só repassada aqui -- ver
    CadObject3D.wall_offset_mm.

    `hole_error_margin_mm`: margem de erro de perfuração (CaseParameters), aplicada PRIMEIRO a
    todo furo/rebaixo, antes das substituições de medida (conectores e microfone otimizados).
    """

    props = obj.get_properties()

    # Única fonte de verdade sobre a operação de corte deste objeto:
    # combina o papel funcional com a marcação avulsa "Perfurante"
    # (perfurante_forcado), que qualquer objeto pode ligar
    # independente da Função/papel escolhido -- ver
    # objects/roles.py:resolve_operation(). Isso corrige o bug de
    # objetos de qualquer categoria (volume, power, microfone, ou
    # qualquer outro, inclusive "Personalizado") que deveriam
    # perfurar a capinha e não perfuravam por dependerem só do
    # papel já estar mapeado para uma operação de corte.
    perfurante_forcado = bool(props.get("perfurante_forcado", False))
    operation = resolve_operation(props.get("papel"), perfurante_forcado)

    tolerance_mm = float(props.get("tolerancia_mm") or 0.0)

    u_mm, v_mm = scene_px_to_face_local_mm(
        project, face, props.get("x", 0.0), props.get("y", 0.0)
    )

    shape = props.get("tipo")

    radius_mm = None
    corner_radius_mm = None
    cutter_scale = (1.0, 1.0, 1.0)
    role_id = props.get("papel")

    if shape == "rectangle":

        du_mm = length_px_to_mm(project, face, props.get("largura", 0.0))
        dv_mm = length_px_to_mm(project, face, props.get("altura", 0.0))

        du_mm = calculate_effective_geometry(du_mm, tolerance_mm, operation)
        dv_mm = calculate_effective_geometry(dv_mm, tolerance_mm, operation)

        if "raio_canto" in props:
            corner_radius_mm = length_px_to_mm(project, face, props["raio_canto"])

        # 1) MARGEM DE ERRO DE PERFURAÇÃO: primeiro de tudo (só furos/rebaixos).
        du_mm, dv_mm, corner_radius_mm = apply_hole_error_margin(
            du_mm, dv_mm, corner_radius_mm, hole_error_margin_mm, operation
        )

        # 2) Substituição de medida (conector otimizado): usa a medida do JSON como está.
        hole = (
            connector_hole_size(optimization.sizes, role_id)
            if optimization is not None and optimization.connectors and role_id in (ROLE_USB_C, ROLE_V8)
            else None
        )

        if hole is not None:
            # Conector otimizado: medida ideal do JSON (já com folga para o
            # cabo), mantendo o lado maior na MESMA direção do desenho.
            hole_w, hole_h, hole_corner = hole
            long_side, short_side = max(hole_w, hole_h), min(hole_w, hole_h)

            if du_mm >= dv_mm:
                du_mm, dv_mm = long_side, short_side
            else:
                du_mm, dv_mm = short_side, long_side

            corner_radius_mm = min(hole_corner, short_side / 2.0)

    elif shape == "circle":

        radius_mm = length_px_to_mm(project, face, props.get("raio", 0.0))
        diameter_mm = calculate_effective_geometry(radius_mm * 2.0, tolerance_mm, operation)

        # 1) MARGEM DE ERRO DE PERFURAÇÃO: primeiro de tudo (só furos/rebaixos).
        diameter_mm, _, _ = apply_hole_error_margin(
            diameter_mm, diameter_mm, None, hole_error_margin_mm, operation
        )
        radius_mm = diameter_mm / 2.0

        du_mm = diameter_mm
        dv_mm = diameter_mm

        if (
            optimization is not None
            and optimization.microphones
            and role_id == ROLE_MIC
        ):
            # Todos os microfones com o MESMO tamanho (medidas_padrao.json)
            # e, nas paredes, "ovo em pé" para imprimir sem suporte.
            radius_mm = microphone_hole_radius(optimization.sizes)
            du_mm = dv_mm = radius_mm * 2.0
            cutter_scale = _microphone_cutter_scale(face, optimization.compression)

            if cutter_scale[0] != 1.0 or cutter_scale[1] != 1.0 or cutter_scale[2] != 1.0:
                if _MIC_COMPRESSED_PLANE_AXIS[face] == "u_axis":
                    du_mm *= optimization.compression
                else:
                    dv_mm *= optimization.compression

    else:
        # Forma desconhecida (extensão futura ainda não suportada
        # por este exportador): tamanho zero, o motor 3D
        # simplesmente ignora objetos com todas as dimensões nulas.
        du_mm = 0.0
        dv_mm = 0.0

    if perfurante_forcado or operation == OPERATION_FURO_PASSANTE:
        # Furo passante SEMPRE atravessa a parede inteira: ignora qualquer
        # profundidade salva (projetos antigos tinham câmera/flash como
        # "rebaixo" de 1,0 / 0,5 mm). "Perfurante" sempre significa furo PASSANTE completo --
        # ignora qualquer profundidade salva que o objeto já tivesse
        # (ex.: de um papel "rebaixo" como câmera/flash, antes de
        # marcar a caixinha). Sem isso, o objeto viraria a operação
        # certa (furo_passante) mas com uma profundidade rasa
        # herdada do papel anterior, cortando só parcialmente em vez
        # de atravessar a parede -- ver build_cad_model logo abaixo,
        # que resolve depth_mm=None para a espessura real da parede.
        depth_mm = None
    else:
        depth_mm = props.get("profundidade_mm")

    if depth_mm is None:
        # Papéis sem profundidade própria (furo passante, âncoras
        # de referência...) usam a espessura da parede real naquele
        # ponto: a parede do casco (wall_thickness) para faces
        # laterais, ou o fundo (back_thickness) para a Traseira.
        # Resolvido por quem monta o CadModel (precisa dos
        # case_parameters) — aqui fica None e é resolvido abaixo.
        depth_mm = None

    position_mm = face_point_to_3d(face, u_mm, v_mm, device)
    size_mm = face_size_to_3d(face, du_mm, dv_mm, depth_mm or 0.0)
    normal = face_normal(face)
    rotation_deg = face_rotation_deg(face)

    return CadObject3D(
        uuid=props.get("id"),
        name=props.get("nome"),
        role=props.get("papel"),
        operation=operation,
        face=face,
        shape=shape,
        position_mm=position_mm,
        size_mm=size_mm,
        normal=normal,
        rotation_deg=rotation_deg,
        radius_mm=radius_mm,
        corner_radius_mm=corner_radius_mm,
        depth_mm=depth_mm,
        tolerance_mm=tolerance_mm,
        anchor=props.get("anchor"),
        relative_to=props.get("relative_to"),
        wall_offset_mm=wall_offset_mm,
        cutter_scale=cutter_scale,
        cutout_bevel_mm=props.get("suavizacao_furo_mm"),
    )


def build_cad_model(project, case_parameters=None, default_sizes=None):
    """
    Monta o CadModel completo a partir do estado atual do projeto.

    `case_parameters`: geometry.case_parameters.CaseParameters ou
    None (usa Project.get_case_parameters(), se existir, ou os
    defaults da classe).
    """

    if case_parameters is None:
        get_case_parameters = getattr(project, "get_case_parameters", None)
        if callable(get_case_parameters):
            case_parameters = CaseParameters.from_dict(get_case_parameters())
        else:
            case_parameters = CaseParameters()

    device = DeviceModel.from_project(project)

    optimization = HoleOptimization.from_case_parameters(case_parameters, default_sizes)

    objects_by_face = {}

    for face in known_faces():

        if not project.has_face(face):
            objects_by_face[face] = []
            continue

        face_wall_mm = (
            case_parameters.back_thickness_mm if face == "Traseira"
            else case_parameters.wall_thickness_mm
        )

        # Distância entre a borda do aparelho (onde `position_mm`
        # está, ver geometry/face_transform.py) e a superfície
        # interna REAL da parede da capinha naquele ponto:
        #   - Traseira: 0 -- o aparelho encosta direto no fundo,
        #     sem folga na espessura (ver engine/case_builder.py: o
        #     fundo do bolso fica em -thickness/2 exato).
        #   - As 4 faces de borda: `clearance_mm` -- a cavidade tem
        #     largura/altura = aparelho + 2*clearance, então a
        #     parede real só começa `clearance_mm` além da borda do
        #     aparelho, não na própria borda.
        # Sem somar isso, um furo passante (botão, USB-C...) podia
        # nem chegar a atravessar a parede de verdade -- bug
        # encontrado numa revisão pós-implementação.
        gap_to_wall_mm = 0.0 if face == "Traseira" else case_parameters.clearance_mm

        # Mesma soma usada logo abaixo para furo_passante, mas agora
        # calculada uma vez por face e repassada a TODO objeto (não
        # só aos que ainda não tinham profundidade própria): é o
        # `wall_offset_mm` que rebaixo/gravura/solido precisam
        # para medir a partir da
        # superfície externa real da capinha, e não do piso do
        # bolso interno onde o aparelho encosta.
        wall_offset_mm = gap_to_wall_mm + face_wall_mm

        cad_objects = []

        for obj in project.get_objects(face):

            cad_obj = _object_to_cad_object_3d(
                obj, project, face, device, wall_offset_mm, optimization,
                case_parameters.hole_error_margin_mm,
            )

            if cad_obj.depth_mm is None:
                # Furo passante (ou papel sem profundidade própria):
                # atravessa a folga + a espessura real da parede
                # naquele ponto, com a tolerância já embutida no
                # tamanho no plano (não na profundidade).
                total_depth_mm = wall_offset_mm
                cad_obj.depth_mm = total_depth_mm
                cad_obj.size_mm = face_size_to_3d(
                    face,
                    *_plane_size_mm(face, cad_obj.size_mm),
                    total_depth_mm,
                )

            cad_objects.append(cad_obj)

        objects_by_face[face] = cad_objects

    return CadModel(device, case_parameters, objects_by_face)


def _plane_size_mm(face, size_mm):
    """
    Extrai (du_mm, dv_mm) — o tamanho no PLANO da face — de uma
    tupla (size_x_mm, size_y_mm, size_z_mm) já mapeada por
    face_size_to_3d(), descartando o componente ao longo do eixo
    normal (usado internamente só para poder recalcular esse
    componente com uma profundidade diferente).
    """

    from geometry.face_transform import FACE_DEFINITIONS

    definition = FACE_DEFINITIONS[face]
    size = {"x": size_mm[0], "y": size_mm[1], "z": size_mm[2]}

    u_value = size[definition["u_axis"]]
    v_value = size[definition["v_axis"]]

    return u_value, v_value


def build_cad_export_v2(project, case_parameters=None, default_sizes=None):
    """
    Monta o dict pronto para JSON do formato `ucd_cad_export_v2`
    (ver SCHEMA.md): CadModel serializado, mais os metadados de
    formato/versão. Não substitui `build_cad_export` (v1, em
    geometry/cad_export.py) — os dois convivem.
    """

    model = build_cad_model(project, case_parameters, default_sizes)

    data = model.to_dict()
    data["format"] = CAD_EXPORT_FORMAT_V2

    return data
