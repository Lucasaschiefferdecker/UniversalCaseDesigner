"""Matriz da luz FIXA do visualizador 3D (sem Qt): a sombra é calculada uma vez por modelo e não anda com a câmera."""

import numpy as np

# Direção até a luz no espaço do modelo (+Z = cima).
LIGHT_DIR = (-0.35, 0.45, 0.82)


def light_matrix(radius, shadow_size, light_dir=LIGHT_DIR):
    """
    Projeção ortográfica da luz que enquadra a esfera envolvente do modelo (`radius`).
    Devolve (matriz 4x4 linha-maior achatada, deslocamento pela normal em mm). O deslocamento afasta um pouco o
    ponto consultado da superfície (evita a "acne" da sombra) e acompanha o tamanho do texel do mapa.
    """
    radius = max(float(radius), 1e-3) * 1.05
    light = np.asarray(light_dir, dtype=np.float64)
    light = light / np.linalg.norm(light)
    eye = light * 2.0 * radius
    forward = -light
    up = np.array([0.0, 0.0, 1.0]) if abs(light[2]) < 0.99 else np.array([0.0, 1.0, 0.0])
    side = np.cross(forward, up)
    side /= np.linalg.norm(side)
    up2 = np.cross(side, forward)
    view = np.identity(4)
    view[0, :3], view[1, :3], view[2, :3] = side, up2, -forward
    view[:3, 3] = -view[:3, :3] @ eye
    near, far = 0.1 * radius, 4.0 * radius
    proj = np.zeros((4, 4))
    proj[0, 0] = proj[1, 1] = 1.0 / radius
    proj[2, 2] = -2.0 / (far - near)
    proj[2, 3] = -(far + near) / (far - near)
    proj[3, 3] = 1.0
    texel_mm = 2.0 * radius / float(shadow_size)
    return (proj @ view).flatten().tolist(), 1.5 * texel_mm


def translucent_layer_alpha(total_opacity):
    """
    Modo translúcido: cada ponto da tela recebe exatamente 2 camadas (a face de trás e a da frente mais próximas).
    Devolve o alfa de CADA camada para que a opacidade TOTAL do objeto seja `total_opacity` (0..1):
    1 - (1 - alfa)^2 = total  ->  alfa = 1 - sqrt(1 - total).
    """
    total = max(0.0, min(0.999, float(total_opacity)))
    return 1.0 - (1.0 - total) ** 0.5
