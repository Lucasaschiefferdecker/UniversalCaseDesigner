"""
Preferências de EXPORTAÇÃO guardadas junto com o projeto (.ucdproj).

Além dos parâmetros da capinha (geometry/case_parameters.py), o projeto
lembra como o usuário costuma exportar: formato, pasta, se exporta os
objetos de corte em .zip e quais tipos ficaram DESmarcados (assim um
tipo novo aparece marcado por padrão).

Lógica pura (sem Qt): sempre sanitiza o que entra, então um arquivo
antigo ou corrompido nunca quebra o carregamento do projeto.
"""

# Mesmos valores de geometry/background_export.FORMATS (copiados aqui para
# o módulo do projeto não depender do exportador).
FORMATS = ("stl", "json")

DEFAULT_EXPORT_SETTINGS = {
    "format": "stl",
    "folder": "",
    "export_cutters": False,
    "cutter_roles_unchecked": [],
}


def sanitize_export_settings(data):
    """Devolve SEMPRE um dict completo e válido (campos ruins -> padrão)."""

    result = {
        "format": DEFAULT_EXPORT_SETTINGS["format"],
        "folder": "",
        "export_cutters": False,
        "cutter_roles_unchecked": [],
        }

    if not isinstance(data, dict):
        return result

    if data.get("format") in FORMATS:
        result["format"] = data["format"]

    folder = data.get("folder")
    if isinstance(folder, str):
        result["folder"] = folder

    result["export_cutters"] = bool(data.get("export_cutters", False))

    roles = data.get("cutter_roles_unchecked")
    if isinstance(roles, (list, tuple)):
        seen = []
        for role in roles:
            if isinstance(role, str) and role and role not in seen:
                seen.append(role)
        result["cutter_roles_unchecked"] = seen

    return result
