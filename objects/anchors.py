"""
Registro central de âncoras (anchor).

Uma âncora descreve, hoje, apenas um DADO guardado no objeto —
qual ponto de referência do aparelho (ou do próprio objeto) foi
usado como base ao posicioná-lo. Não tem nenhum efeito funcional
ainda: não existe solver de posicionamento relativo, e mover o
aparelho ou o objeto não recalcula nada a partir da âncora.

Este módulo é a ÚNICA fonte de verdade sobre quais valores de
anchor existem, do mesmo jeito que objects/roles.py já é a fonte
central para object_role. Antes deste arquivo, o valor padrão
("device_center") aparecia como string solta em objects/base_item.py
e objects/factory.py, sem nenhum registro central.

Para adicionar uma nova âncora, basta acrescentar uma entrada em
ANCHORS abaixo.
"""

# ==========================================================
# Âncoras relativas ao aparelho (bounding box do device inteiro)
# ==========================================================

ANCHOR_DEVICE_CENTER = "device_center"
ANCHOR_DEVICE_TOP = "device_top"
ANCHOR_DEVICE_BOTTOM = "device_bottom"
ANCHOR_DEVICE_LEFT = "device_left"
ANCHOR_DEVICE_RIGHT = "device_right"
ANCHOR_DEVICE_TOP_LEFT = "device_top_left"
ANCHOR_DEVICE_TOP_RIGHT = "device_top_right"
ANCHOR_DEVICE_BOTTOM_LEFT = "device_bottom_left"
ANCHOR_DEVICE_BOTTOM_RIGHT = "device_bottom_right"


# ==========================================================
# Âncoras relativas ao próprio objeto
# ==========================================================

ANCHOR_OBJECT_CENTER = "object_center"
ANCHOR_OBJECT_EDGE = "object_edge"


# ==========================================================
# Âncora padrão (fallback), usada quando:
# - o objeto ainda não teve nenhuma âncora escolhida
# - um projeto antigo (.ucdproj) não tem o campo "anchor" salvo
# ==========================================================

DEFAULT_ANCHOR = ANCHOR_DEVICE_CENTER


# ==========================================================
# Registro central de âncoras
# ==========================================================

ANCHORS = {

    ANCHOR_DEVICE_CENTER: {
        "label": "Centro do aparelho",
    },

    ANCHOR_DEVICE_TOP: {
        "label": "Topo do aparelho",
    },

    ANCHOR_DEVICE_BOTTOM: {
        "label": "Base do aparelho",
    },

    ANCHOR_DEVICE_LEFT: {
        "label": "Esquerda do aparelho",
    },

    ANCHOR_DEVICE_RIGHT: {
        "label": "Direita do aparelho",
    },

    ANCHOR_DEVICE_TOP_LEFT: {
        "label": "Superior esquerdo do aparelho",
    },

    ANCHOR_DEVICE_TOP_RIGHT: {
        "label": "Superior direito do aparelho",
    },

    ANCHOR_DEVICE_BOTTOM_LEFT: {
        "label": "Inferior esquerdo do aparelho",
    },

    ANCHOR_DEVICE_BOTTOM_RIGHT: {
        "label": "Inferior direito do aparelho",
    },

    ANCHOR_OBJECT_CENTER: {
        "label": "Centro do objeto",
    },

    ANCHOR_OBJECT_EDGE: {
        "label": "Borda do objeto",
    },

}


# ==========================================================
# Utilidades
# ==========================================================

def is_known_anchor(anchor_id):
    """
    True se `anchor_id` é um valor de âncora reconhecido.

    Usado por project/validation.py para rejeitar um valor de
    anchor desconhecido, do mesmo jeito que já se rejeita um tipo
    de objeto desconhecido.
    """

    return anchor_id in ANCHORS
