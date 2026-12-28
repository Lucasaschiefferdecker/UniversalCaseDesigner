"""
Marcas de aparelho oferecidas ao criar um projeto e validação dos requisitos
obrigatórios do novo projeto (marca, modelo e medidas).

Sem Qt: a interface (ui/new_project_dimensions_dialog.py) só chama
`validate_new_project_requirements`, e os testes cobrem as regras aqui.
"""

from geometry.constraints import clamp_corner_radius, validate_device_dimensions

# Lista pedida para o diálogo de novo projeto. "Redmi/Xiaomi" é uma única opção.
BRANDS = (
    "Samsung",
    "Motorola",
    "Redmi/Xiaomi",
    "Apple",
    "Realme",
    "LG",
    "Infinix",
    "Itel",
    "Oppo",
)

CUSTOM_BRAND_LABEL = "Personalizada..."

MAX_BRAND_LENGTH = 80    # mesmo limite do pacote compartilhado (sharing/package.py)
MAX_MODEL_LENGTH = 80
MAX_PROJECT_NAME_LENGTH = 80


def clean_text(value):
    """Tira espaços das pontas e junta espaços repetidos."""
    return " ".join(str(value or "").split())


def validate_brand(brand):
    brand = clean_text(brand)
    if not brand:
        raise ValueError("Informe a marca do aparelho.")
    if len(brand) > MAX_BRAND_LENGTH:
        raise ValueError(f"A marca deve ter no máximo {MAX_BRAND_LENGTH} caracteres.")
    return brand


def validate_model(model):
    model = clean_text(model)
    if not model:
        raise ValueError("Informe o modelo do aparelho (ex.: A06).")
    if len(model) > MAX_MODEL_LENGTH:
        raise ValueError(f"O modelo deve ter no máximo {MAX_MODEL_LENGTH} caracteres.")
    return model


def validate_project_name(name):
    name = clean_text(name)
    if not name:
        raise ValueError("Informe o nome do projeto.")
    if len(name) > MAX_PROJECT_NAME_LENGTH:
        raise ValueError(f"O nome do projeto deve ter no máximo {MAX_PROJECT_NAME_LENGTH} caracteres.")
    return name


def validate_new_project_requirements(brand, model, height_mm, width_mm, thickness_mm, corner_radius_mm=0.0,
                                      project_name=None):
    """
    Requisitos obrigatórios para criar uma capinha: marca, modelo e as três medidas
    (altura, largura e espessura > 0). Só o raio de canto é opcional (padrão 0).

    `project_name` (opcional para quem chama sem interface): se informado, é validado e devolvido em
    "project_name" (a janela "Novo projeto" sempre o informa: o nome do projeto é obrigatório).

    Retorna {"brand", "model", "height_mm", "width_mm", "thickness_mm", "corner_radius_mm"[, "project_name"]}.
    Levanta ValueError com mensagem pronta para o usuário.
    """
    name = validate_project_name(project_name) if project_name is not None else None
    brand = validate_brand(brand)
    model = validate_model(model)
    height, width, thickness = validate_device_dimensions(height_mm, width_mm, thickness_mm)
    radius = clamp_corner_radius(corner_radius_mm, width, height)
    result = {
        "brand": brand,
        "model": model,
        "height_mm": height,
        "width_mm": width,
        "thickness_mm": thickness,
        "corner_radius_mm": radius,
    }
    if name is not None:
        result["project_name"] = name
    return result
