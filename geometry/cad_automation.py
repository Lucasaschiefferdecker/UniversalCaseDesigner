"""
Automações do CAD que agilizam o desenho (sem Qt): calculam QUAIS objetos
criar e ONDE; a interface (ui/cad_automation_controller.py) só instancia.

Coordenadas: milímetros LOCAIS da face (u horizontal, v vertical para cima),
origem no centro da guia do aparelho -- as mesmas de
geometry/face_transform.py. (1 unidade de cena = 1 mm.)

Cada "spec" é um dict:
    shape ("rectangle"/"circle"), role, name, u_mm, v_mm,
    width_mm/height_mm (retângulo)  ou  radius_mm (círculo),
    corner_radius_mm (retângulo)
"""

ROLE_USB_C = "conector_usb_c"
ROLE_V8 = "conector_v8"
CONNECTOR_ROLES = (ROLE_USB_C, ROLE_V8)

CAMERA_RADIUS_MM = 7.5
CAMERA_MARGIN_MM = 6.0
SIDE_GAP_MM = 6.0                 # espaço entre o conector e o alto-falante/microfone
SPEAKER_SIZE_MM = (10.0, 1.5)     # largura x altura do alto-falante
FALLBACK_MIC_RADIUS_MM = 1.5      # se "tamanho padrão do json" estiver desligado
POWER_LENGTH_MM = 9.0
VOLUME_LENGTH_MM = 10.0
BUTTON_DEPTH_MM = 3.0             # lado do botão ao longo da espessura
POWER_POSITION_FRACTION = 0.20    # centro do power: 20 % da altura acima do centro
POWER_VOLUME_GAP_MM = 6.0
VOLUME_VOLUME_GAP_MM = 2.0


def real_connector_size(settings, role):
    """(largura, altura) REAL do conector, das Configurações Globais -> CAD."""
    if role == ROLE_V8:
        return settings.v8_width_mm, settings.v8_height_mm
    return settings.usb_c_width_mm, settings.usb_c_height_mm


def connector_spec(role, settings, u_mm=0.0, v_mm=0.0):
    w, h = real_connector_size(settings, role)
    w, h = max(w, h), min(w, h)             # lado maior na horizontal (face Inferior)
    corner = h / 2.0 if role == ROLE_USB_C else min(0.6, h / 2.0)
    return {
        "shape": "rectangle", "role": role,
        "name": "Conector USB-C" if role == ROLE_USB_C else "Conector V8",
        "u_mm": u_mm, "v_mm": v_mm,
        "width_mm": w, "height_mm": h, "corner_radius_mm": corner,
    }


def should_center_connector(face, role, settings, existing_roles):
    """Regra do item 18: conector na face Inferior, centralizado, se ainda não houver outro."""
    return (
        settings.cad_auto_center_connector
        and face == "Inferior"
        and role in CONNECTOR_ROLES
        and not any(r in CONNECTOR_ROLES for r in existing_roles)
    )


def microphone_radius(settings, sizes):
    if settings.cad_mic_default_size:
        return float(sizes["microfone"]["raio_mm"])
    return FALLBACK_MIC_RADIUS_MM


def companion_specs(connector_u_mm, connector_width_mm, guide_width_mm, settings, sizes, existing_roles):
    """
    Itens 20 e 21: alto-falante (retângulo) à DIREITA e microfone (círculo) à
    ESQUERDA do conector. Só cria o que ainda não existe na face e que cabe
    dentro da guia.
    """
    specs = []
    half_guide = guide_width_mm / 2.0
    half_conn = connector_width_mm / 2.0

    if settings.cad_auto_speaker and "furo_alto_falante" not in existing_roles:
        w, h = SPEAKER_SIZE_MM
        u = connector_u_mm + half_conn + SIDE_GAP_MM + w / 2.0
        if u + w / 2.0 <= half_guide:
            specs.append({
                "shape": "rectangle", "role": "furo_alto_falante", "name": "Alto-falante",
                "u_mm": u, "v_mm": 0.0, "width_mm": w, "height_mm": h, "corner_radius_mm": h / 2.0,
            })

    if settings.cad_auto_microphone and "furo_microfone" not in existing_roles:
        r = microphone_radius(settings, sizes)
        u = connector_u_mm - half_conn - SIDE_GAP_MM - r
        if u - r >= -half_guide:
            specs.append({
                "shape": "circle", "role": "furo_microfone", "name": "Microfone",
                "u_mm": u, "v_mm": 0.0, "radius_mm": r,
            })

    return specs


def new_project_specs(width_mm, height_mm, thickness_mm, settings):
    """
    Itens 19, 23 e 24: objetos iniciais de um projeto novo, por face.
    Retorna {face: [spec, ...]}.
    """
    result = {"Traseira": [], "Direita": []}

    if settings.cad_start_with_camera:
        r = min(CAMERA_RADIUS_MM, max(1.0, min(width_mm, height_mm) / 4.0))
        edge = CAMERA_MARGIN_MM + r
        result["Traseira"].append({
            "shape": "circle", "role": "camera", "name": "Câmera",
            "u_mm": -width_mm / 2.0 + edge, "v_mm": height_mm / 2.0 - edge, "radius_mm": r,
        })

    depth = min(BUTTON_DEPTH_MM, 0.6 * thickness_mm)
    corner = min(1.0, depth / 2.0)
    power_v = POWER_POSITION_FRACTION * height_mm

    def button(role, name, v, length):
        return {
            "shape": "rectangle", "role": role, "name": name,
            "u_mm": 0.0, "v_mm": v, "width_mm": depth, "height_mm": length,
            "corner_radius_mm": corner,
        }

    if settings.cad_start_power_button:
        result["Direita"].append(button("botao_power", "Botão power", power_v, POWER_LENGTH_MM))

    if settings.cad_start_volume_buttons:
        # abaixo do power; sem power, ocupam o lugar dele
        top = power_v - POWER_LENGTH_MM / 2.0 - POWER_VOLUME_GAP_MM if settings.cad_start_power_button \
            else power_v + POWER_LENGTH_MM / 2.0
        for index in (1, 2):
            center = top - VOLUME_LENGTH_MM / 2.0
            result["Direita"].append(button("botao_volume", f"Botão volume {index}", center, VOLUME_LENGTH_MM))
            top = center - VOLUME_LENGTH_MM / 2.0 - VOLUME_VOLUME_GAP_MM

    return result
