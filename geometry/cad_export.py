"""
Camada de exportação lógica do projeto (preparação para o
motor 3D — ver seção 24/25 do briefing de continuidade).

Converte o estado atual do Project (que mistura pixels de tela e
metadados de UI) em uma estrutura determinística, em milímetros,
totalmente independente do Qt: só dicts/listas/números, prontos
para virar JSON ou serem consumidos por qualquer ferramenta externa.

Só organiza os dados 2D existentes em um formato estável.

Este módulo lê o projeto (via Project.get_faces()/get_properties())
e não escreve nada de volta nele.
"""

from objects.roles import get_role_info, resolve_operation


def _object_to_cad_dict(obj, project, face):
    """
    Converte um único objeto gráfico (RectangleItem/CircleItem/...)
    para o dict determinístico descrito na seção 24, com todas as
    posições/dimensões já convertidas para milímetros (1 unidade de
    cena = 1 mm, ver project/project.py).
    """

    props = obj.get_properties()

    to_mm = lambda px: project.pixel_to_mm(px, face)

    data = {

        "uuid": props.get("id"),

        "name": props.get("nome"),

        "role": props.get("papel"),
        "perfurante_forcado": props.get("perfurante_forcado", False),

        "face": face,

        "shape": props.get("tipo"),

        "x_mm": to_mm(props.get("x", 0.0)),
        "y_mm": to_mm(props.get("y", 0.0)),

        "rotation": 0.0,

        "depth_mm": props.get("profundidade_mm"),
        "tolerance_mm": props.get("tolerancia_mm", 0.0),

        "anchor": props.get("anchor"),
        "relative_to": props.get("relative_to"),

    }

    # Campos específicos de forma: só os que existem no objeto
    # (largura/altura para retângulo, raio para círculo).
    if "largura" in props:
        data["width_mm"] = to_mm(props["largura"])

    if "altura" in props:
        data["height_mm"] = to_mm(props["altura"])

    if "raio_canto" in props:
        data["corner_radius_mm"] = to_mm(props["raio_canto"])

    if "raio" in props:
        data["radius_mm"] = to_mm(props["raio"])

    # Suavização própria do furo (só quando difere do valor global).
    if props.get("suavizacao_furo_mm") is not None:
        data["cutout_bevel_mm"] = float(props["suavizacao_furo_mm"])

    # Metadado descritivo do papel funcional (não é geometria, mas
    # ajuda o script de exportação a decidir a operação booleana —
    # furo/rebaixo/saliência — sem precisar de uma segunda tabela).
    role_info = get_role_info(props.get("papel"))
    if role_info is not None:
        data["role_operation"] = role_info.get("operation")

    return data


def build_cad_export(project):
    """
    Monta a representação exportável do projeto inteiro.

    Retorna um dict com:
        - "device": dimensões reais do aparelho em mm
        - "faces": {nome_da_face: [objetos convertidos para mm]}

    O resultado não depende de nenhuma classe Qt e pode ser
    serializado diretamente com json.dumps().
    """

    export = {

        "format": "ucd_cad_export_v1",

        "device": project.get_device_dimensions(),

        "faces": {},

    }

    for face in project.get_faces():

        objects = project.faces.get(face, [])

        export["faces"][face] = [
            _object_to_cad_dict(obj, project, face)
            for obj in objects
        ]

    return export
