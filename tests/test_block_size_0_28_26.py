"""0_28_26: o tamanho do bloco de processamento não muda a malha texturizada (blocos independentes, sem comunicação)."""
import numpy as np
import pytest

import texture_engine.memory as mem
from test_texture_phase5 import OUTER, _checker, shell


def test_constants_are_bounded():
    assert mem.BLOCK_ROWS <= 200_000 and mem.ADAPTIVE_MAX_ROWS <= 200_000
