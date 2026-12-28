"""
Fábrica de objetos desenháveis.

Reconstrói instâncias de RectangleItem / CircleItem a partir dos
dicionários gerados por BaseItem.get_properties() / to_json().

Usado principalmente ao carregar um projeto salvo em disco (Project.load_from_dict),
onde os objetos precisam ser recriados como QGraphicsItem reais para
serem adicionados de volta à cena.
"""

from objects.rectangle_item import RectangleItem
from objects.circle_item import CircleItem
from objects.roles import DEFAULT_ROLE
from objects.anchors import DEFAULT_ANCHOR
from geometry.constraints import clamp_object_size, clamp_object_radius


def create_object_from_dict(data, keep_id=True):
    """
    Recebe um dicionário (como o retornado por get_properties())
    e devolve uma instância do objeto gráfico correspondente.

    Retorna None se o tipo não for reconhecido, para que o chamador
    possa ignorar objetos inválidos/corrompidos sem quebrar o
    carregamento do restante do projeto.

    `keep_id` controla se o UUID salvo no dicionário (campo "id")
    é reaproveitado no objeto novo:

    - True (padrão): usado ao CARREGAR um projeto (Project.load_from_dict),
      onde o UUID precisa ser preservado entre sessões.
    - False: usado sempre que o objeto resultante é uma NOVA entidade
      lógica (colar, duplicar, inserir forma/conjunto da biblioteca),
      para nunca duplicar o UUID do objeto de origem — cada chamador
      desses contextos deve passar keep_id=False explicitamente.
    """

    tipo = data.get("tipo")

    if tipo == "rectangle":

        obj = RectangleItem(
            data.get("x", 0.0),
            data.get("y", 0.0),
            clamp_object_size(data.get("largura", 120)),
            clamp_object_size(data.get("altura", 80)),
        )

        if "raio_canto" in data:

            obj.update_corner_radius(
                data["raio_canto"]
            )

        _apply_common_fields(obj, data, keep_id=keep_id)

        return obj

    if tipo == "circle":

        obj = CircleItem(
            data.get("x", 0.0),
            data.get("y", 0.0),
            clamp_object_radius(data.get("raio", 30)),
        )

        _apply_common_fields(obj, data, keep_id=keep_id)

        return obj

    # Tipo desconhecido: ignora silenciosamente.
    return None


def _apply_common_fields(obj, data, keep_id=True):

    if "nome" in data:
        obj.object_name = data["nome"]

    # IDs de projeto são persistentes entre sessões (ver docstring de
    # create_object_from_dict). Projetos antigos recebem UUID durante
    # a migração antes de chegar à fábrica. Quando keep_id é False,
    # o UUID novo já foi gerado no __init__ de BaseItem e não deve
    # ser sobrescrito pelo UUID salvo no dicionário de origem.
    if keep_id:
        saved_id = data.get("id")
        if saved_id:
            obj.object_id = str(saved_id)

    # Papel funcional (object_role): projetos salvos ANTES deste
    # campo existir não têm a chave "papel" no dict, então caem
    # para DEFAULT_ROLE ("personalizado") sem quebrar o carregamento.
    #
    # Restaura os campos diretamente (em vez de usar obj.set_role(),
    # que sugeriria automaticamente a profundidade padrão do papel),
    # para preservar exatamente a profundidade que estava salva.
    obj.object_role = data.get(
        "papel",
        DEFAULT_ROLE
    )

    obj.depth_mm = data.get(
        "profundidade_mm",
        None
    )

    # Marcação "Perfurante" (ver objects/base_item.py): projetos
    # salvos antes deste campo existir não têm a chave no dict,
    # então caem para False (comportamento antigo, sem override).
    obj.perfurante_forcado = bool(
        data.get("perfurante_forcado", False)
    )

    # Suavização própria do furo (ver objects/base_item.py). Ausente/None =
    # segue o valor global; projetos antigos não têm a chave.
    suavizacao = data.get("suavizacao_furo_mm")
    obj.suavizacao_furo_mm = (
        None if suavizacao is None else max(0.0, float(suavizacao))
    )

    obj.tolerance_mm = float(data.get("tolerancia_mm", 0.0) or 0.0)
    obj.anchor = data.get("anchor", DEFAULT_ANCHOR) or DEFAULT_ANCHOR
    obj.relative_to = data.get("relative_to")

    if hasattr(obj, "apply_role_visual"):

        obj.apply_role_visual()
