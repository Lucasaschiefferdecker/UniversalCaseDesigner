"""0_29_14: a prévia da textura usa um eixo de projeção por triângulo (sem faixas riscadas nas bordas curvas)."""

import numpy as np
import pytest
from PIL import Image

from texture_engine import test_model as tm


@pytest.mark.parametrize("kind", [tm.MODEL_MINI, tm.MODEL_SLAB])
def test_preview_has_no_streaked_triangles(kind):
    tile = 12.0
    result = tm.preview_test_model(kind, Image.new("L", (64, 64), 128), dict(
        tile_mm=tile, invert_relief=False, test_width_mm=40, test_base_mm=2, regions=["surface"]))
    corners = result["verts"][result["tris"]]
    uv = result["uv"][:, :2].reshape(-1, 3, 2) * tile
    # Projeção plana de um triângulo nunca ESTICA: nenhuma aresta fica maior na imagem que no modelo.
    for i, j in ((0, 1), (1, 2), (2, 0)):
        on_model = np.linalg.norm(corners[:, i] - corners[:, j], axis=1)
        on_image = np.linalg.norm(uv[:, i] - uv[:, j], axis=1)
        assert np.all(on_image <= on_model + 1e-3)
