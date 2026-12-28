"""0_28_28: tipos menores e amostrador em blocos: resultado idêntico, menos RAM."""
import numpy as np

import texture_engine.apply as ap
from test_texture_phase5 import shell


def test_sample_bicubic_blocks_are_identical(monkeypatch):
    rng = np.random.default_rng(3)
    img = rng.random((37, 53))
    col, row = rng.random(5000) * 60 - 3, rng.random(5000) * 40 - 2
    whole = ap.sample_bicubic(img, col, row)
    monkeypatch.setattr(ap, "SAMPLE_BLOCK", 777)
    assert np.array_equal(ap.sample_bicubic(img, col, row), whole)
