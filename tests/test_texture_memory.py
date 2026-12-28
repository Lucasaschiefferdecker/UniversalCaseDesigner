"""Texturização 0_46_1: memória (blocos, disco como memória secundária, limite automático). Sem Qt."""

import numpy as np

from texture_engine import memory as mem
from test_texture_phase5 import OUTER, shell


def _depth():
    rng = np.random.default_rng(3)
    return ((rng.random((64, 64)) - 0.5) * 0.4).astype(np.float32)


def test_alloc_small_stays_in_ram():
    assert not mem.is_on_disk(mem.alloc((100, 3), np.float64, fill=0))
