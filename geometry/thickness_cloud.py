"""
Nuvem de pontos PRECISOS do sistema de verificação preciso (sem Qt).

No sistema preciso (engine/thickness_features.sample_cloud) cada ponto da nuvem é medido. Aqui cada ponto vira um
vértice colorido para o visualizador 3D desenhar como ponto (GL_POINTS), independente da malha:

    vermelho = abaixo do mínimo | amarelo = perto do mínimo (< 115 %) | verde = OK

    build_cloud(report, center, lift_mm=0.03) -> np.ndarray (N, 6) float32: x, y, z (centralizados como a malha de
                                                  pré-visualização, levantados `lift_mm` ao longo da normal) + r, g, b
                                                  None se o relatório não tem a nuvem
"""

import numpy as np

CLOUD_RED = (1.0, 0.04, 0.06)
CLOUD_YELLOW = (1.0, 0.86, 0.0)
CLOUD_OK = (0.18, 0.80, 0.52)


def build_cloud(report, center=(0.0, 0.0, 0.0), lift_mm=0.03):
    if report is None or getattr(report, "sampled_points", None) is None \
            or getattr(report, "sampled_thickness", None) is None:
        return None
    pts = np.asarray(report.sampled_points, dtype=np.float64).reshape(-1, 3)
    vals = np.asarray(report.sampled_thickness, dtype=np.float64).reshape(-1)
    count = min(len(pts), len(vals))
    if count == 0:
        return None
    pts, vals = pts[:count], vals[:count]
    normals = getattr(report, "sampled_normals", None)
    if normals is not None and len(normals) >= count:
        pts = pts + np.asarray(normals, dtype=np.float64).reshape(-1, 3)[:count] * float(lift_mm)
    pts = pts - np.asarray(center, dtype=np.float64)

    minimum = float(report.min_required_mm)
    tolerance = float(getattr(getattr(report, "config", None), "tolerance_mm", 0.02) or 0.0)
    colors = np.empty((count, 3), dtype=np.float32)
    colors[:] = CLOUD_OK
    colors[vals < minimum * 1.15] = CLOUD_YELLOW
    colors[vals < minimum - tolerance] = CLOUD_RED
    # os vermelhos por último no desenho: ordena OK -> amarelo -> vermelho (o que vem depois fica por cima em empate)
    rank = np.zeros(count, dtype=np.int8)
    rank[vals < minimum * 1.15] = 1
    rank[vals < minimum - tolerance] = 2
    order = np.argsort(rank, kind="stable")
    out = np.empty((count, 6), dtype=np.float32)
    out[:, :3] = pts[order]
    out[:, 3:] = colors[order]
    return np.ascontiguousarray(out)
