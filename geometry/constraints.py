"""Regras geométricas centrais do Universal Case Designer."""
import math

MIN_OBJECT_SIZE = 0.01
MIN_OBJECT_RADIUS = MIN_OBJECT_SIZE / 2.0
MIN_IMAGE_SCALE = 0.001
MAX_IMAGE_SCALE = 100.0
MAX_OBJECT_SCALE_FACTOR = 10000.0
MIN_OBJECT_SCALE_FACTOR = 0.0001


def _finite(value, field):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError(f"{field} deve ser um número finito.")
    return value


def validate_positive(value, field):
    value = _finite(value, field)
    if value <= 0:
        raise ValueError(f"{field} deve ser maior que zero.")
    return value


def validate_device_dimensions(height_mm, width_mm, thickness_mm):
    return (
        validate_positive(height_mm, "Altura"),
        validate_positive(width_mm, "Largura"),
        validate_positive(thickness_mm, "Espessura"),
    )


def clamp_corner_radius(radius_mm, width_mm, height_mm):
    radius = max(0.0, _finite(radius_mm, "Raio de canto"))
    width = validate_positive(width_mm, "Largura")
    height = validate_positive(height_mm, "Altura")
    return min(radius, min(width, height) / 2.0)


def clamp_object_size(value):
    return max(MIN_OBJECT_SIZE, _finite(value, "Tamanho"))


def clamp_object_radius(value):
    return max(MIN_OBJECT_RADIUS, _finite(value, "Raio"))


def clamp_image_scale(value):
    return max(MIN_IMAGE_SCALE, min(MAX_IMAGE_SCALE, _finite(value, "Escala da imagem")))


def clamp_scale_factor(value):
    return max(MIN_OBJECT_SCALE_FACTOR, min(MAX_OBJECT_SCALE_FACTOR, _finite(value, "Fator de escala")))


def uniform_scale_factor(fx, fy):
    """Fator uniforme para arraste diagonal sem média artificial entre eixos."""
    fx, fy = float(fx), float(fy)
    positive = [abs(v) for v in (fx, fy) if v > 0]
    if not positive:
        return MIN_OBJECT_SCALE_FACTOR
    return clamp_scale_factor(min(positive))
