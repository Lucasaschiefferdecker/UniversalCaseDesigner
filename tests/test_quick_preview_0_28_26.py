"""0_28_26: a pré-visualização rápida usa o mesmo motor: a altura em cada ponto da superfície é a mesma do cálculo final."""
import numpy as np
from PIL import Image
from scipy.spatial import cKDTree

from texture_engine import case_hook
from texture_engine.depth import depth_map, sanitize_settings
from test_texture_phase5 import OUTER, sdf, shell

REGIONS = ["back_outer", "walls_outer", "lip_outer"]


def _smooth_depth(depth=0.4, size=96):
    y, x = np.mgrid[0:size, 0:size] / float(size)
    img = (128 + 100 * np.sin(2 * np.pi * 2 * x) * np.cos(2 * np.pi * 2 * y)).astype(np.uint8)
    return depth_map(Image.fromarray(img, "L"), depth)


def test_quick_job_signature_differs_and_forces_after_cuts():
    from geometry import preview_export as pe
    class T:
        enabled = True
        settings = {"regions": ["back_outer"]}
        def to_dict(self):
            return {"enabled": True, "settings": dict(self.settings)}
    class P:
        def get_texture(self):
            return T()
    data = {}
    pe._with_texture(data, P(), quick=True)
    assert data["texture"][case_hook.QUICK_KEY] is True and data["texture"]["settings"]["before_cuts"] is False
    data2 = {}
    pe._with_texture(data2, P())
    assert case_hook.QUICK_KEY not in data2["texture"] and pe._hash(data) != pe._hash(data2)
