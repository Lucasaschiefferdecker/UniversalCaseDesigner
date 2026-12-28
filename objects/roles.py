"""
Registro central de papéis funcionais (object_role).

Um objeto (RectangleItem, CircleItem, etc.) tem duas classificações
independentes:

    object_type  -> descreve a FORMA geométrica ("rectangle", "circle", ...)
    object_role  -> descreve a FUNÇÃO no aparelho ("camera", "botao_power", ...)

Este módulo é a ÚNICA fonte de verdade sobre quais papéis existem e
como cada um deve se comportar (cor de contorno, ícone exibido no
canvas, e principalmente a operação geométrica que o motor 3D
deve aplicar).

Para adicionar um novo papel, basta acrescentar uma entrada em
ROLES abaixo — nenhum outro arquivo (editor, painel de propriedades,
exportador) precisa ser alterado.
"""

# ==========================================================
# Operações geométricas possíveis (usadas pelo
# motor 3D para decidir a operação booleana)
# ==========================================================

OPERATION_FURO_PASSANTE = "furo_passante"   # subtração através de toda a espessura
OPERATION_REBAIXO = "rebaixo"               # subtração parcial, com profundidade em mm
OPERATION_SOLIDO = "solido"                 # soma de geometria (relevo/proteção elevada)
OPERATION_GRAVURA = "gravura"               # marcação rasa na superfície (ex.: logo)
OPERATION_NENHUMA = "nenhuma"               # objeto apenas de referência/medição


# ==========================================================
# Papel padrão (fallback), usado quando:
# - o usuário não escolheu nenhum papel específico
# - um projeto antigo (.ucdproj) não tem o campo "papel" salvo
# ==========================================================

DEFAULT_ROLE = "personalizado"


# ==========================================================
# Registro central de papéis
# ==========================================================

ROLES = {

    "base_aparelho": {
        "label": "Base do aparelho",
        "operation": OPERATION_NENHUMA,
        "default_depth_mm": None,
        "icon": "📱",
        "color": "#8E44AD",
    },

    "camera": {
        "label": "Câmera",
        "operation": OPERATION_FURO_PASSANTE,
        "default_depth_mm": None,
        "icon": "📷",
        "color": "#2C3E50",
    },

    "flash": {
        "label": "Flash",
        "operation": OPERATION_FURO_PASSANTE,
        "default_depth_mm": None,
        "icon": "💡",
        "color": "#F1C40F",
    },

    "botao_generico": {
        "label": "Botão genérico",
        "operation": OPERATION_FURO_PASSANTE,
        "default_depth_mm": None,
        "icon": "🔘",
        "color": "#7F8C8D",
    },

    "botao_power": {
        "label": "Botão de power",
        "operation": OPERATION_FURO_PASSANTE,
        "default_depth_mm": None,
        "icon": "⏻",
        "color": "#E74C3C",
    },

    "botao_volume": {
        "label": "Botão de volume",
        "operation": OPERATION_FURO_PASSANTE,
        "default_depth_mm": None,
        "icon": "🔈",
        "color": "#E67E22",
    },

    "furo_alto_falante": {
        "label": "Furo de alto-falante",
        "operation": OPERATION_FURO_PASSANTE,
        "default_depth_mm": None,
        "icon": "🔊",
        "color": "#16A085",
    },

    "furo_microfone": {
        "label": "Furo de microfone",
        "operation": OPERATION_FURO_PASSANTE,
        "default_depth_mm": None,
        "icon": "🎙",
        "color": "#27AE60",
    },

    "conector_usb_c": {
        "label": "Conector USB-C",
        "operation": OPERATION_FURO_PASSANTE,
        "default_depth_mm": None,
        "icon": "🔌",
        "color": "#2980B9",
    },

    "conector_v8": {
        "label": "Conector V8",
        "operation": OPERATION_FURO_PASSANTE,
        "default_depth_mm": None,
        "icon": "🔌",
        "color": "#8E5BD0",
    },

    "conector_p2": {
        "label": "Conector P2",
        "operation": OPERATION_FURO_PASSANTE,
        "default_depth_mm": None,
        "icon": "🎧",
        "color": "#2980B9",
    },

    DEFAULT_ROLE: {
        "label": "Personalizado",
        "operation": OPERATION_NENHUMA,
        "default_depth_mm": None,
        "icon": "❓",
        "color": "#3498DB",
    },

}


# ==========================================================
# Utilidades
# ==========================================================

def get_role_info(role_id):
    """
    Retorna o dicionário de informações do papel informado,
    ou o do papel padrão (DEFAULT_ROLE) se o id for desconhecido
    (ex.: papel removido do registro, dado corrompido).
    """

    return ROLES.get(
        role_id,
        ROLES[DEFAULT_ROLE]
    )


def role_choices():
    """
    Lista de tuplas (role_id, label) na ordem de definição do
    dicionário ROLES, pronta para popular um combo/dropdown na UI.
    """

    return [
        (role_id, info["label"])
        for role_id, info in ROLES.items()
    ]


def resolve_operation(role_id, perfurante_forcado=False):
    """
    Única fonte de verdade sobre qual operação geométrica um objeto
    deve receber no motor 3D, combinando duas coisas
    INDEPENDENTES:

    - o papel funcional (`role_id`), que é uma lista fixa e
      curada (câmera, botão de power, furo de microfone, ...);
    - a marcação avulsa "Perfurante" (`perfurante_forcado`), que
      qualquer objeto do editor pode ligar/desligar pelo painel de
      propriedades (ver ui/property_panel.py), INDEPENDENTE do
      papel escolhido -- inclusive um objeto "Personalizado" ou
      qualquer papel futuro ainda não coberto por ROLES.

    Corrige o bug em que um objeto cuja função ainda não tem (ou
    perdeu, por qualquer motivo -- cópia, forma desconhecida, papel
    "Personalizado", um papel novo esquecido no registro) uma
    operação de corte mapeada simplesmente não perfurava a capinha
    no modelo 3D: agora, marcando "Perfurante" no painel, QUALQUER
    objeto -- de qualquer forma, papel ou categoria -- vira um furo
    passante, sem precisar que o papel específico já exista aqui em
    ROLES.

    `perfurante_forcado` sempre GANHA da operação do papel (nunca o
    contrário): não faz sentido marcar um objeto como perfurante e
    ele continuar não cortando por causa do papel selecionado.
    """

    if perfurante_forcado:
        return OPERATION_FURO_PASSANTE

    return get_role_info(role_id).get("operation", OPERATION_NENHUMA)
