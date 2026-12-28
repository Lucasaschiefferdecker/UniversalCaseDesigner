"""Sugestões semânticas configuráveis; não impõem uma forma ao usuário."""
COMPONENT_RULES = {
    "camera": {"preferred_shapes": ("circle", "rectangle")},
    "flash": {"preferred_shapes": ("circle", "rectangle")},
    "furo_microfone": {"preferred_shapes": ("circle",)},
    "furo_alto_falante": {"preferred_shapes": ("circle", "rectangle")},
    "conector_usb_c": {"preferred_shapes": ("rectangle",)},
    "conector_v8": {"preferred_shapes": ("rectangle",)},
    "botao_power": {"preferred_shapes": ("rectangle", "circle")},
    "botao_volume": {"preferred_shapes": ("rectangle", "circle")},
    "personalizado": {"preferred_shapes": ("rectangle", "circle")},
}


def get_component_rule(role):
    return COMPONENT_RULES.get(role, COMPONENT_RULES["personalizado"])
