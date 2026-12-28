"""Item 5: recuo de memória no sistema preciso (sem 'unable to allocate ... float')."""

import numpy as np

from engine import thickness_analysis as ta
from engine import thickness_features as tf


def _plate(n=8):
    """Placa 20x20 mm feita de 2*n*n triângulos."""
    tris = []
    for i in range(n):
        for j in range(n):
            x0, x1 = 20.0 * i / n, 20.0 * (i + 1) / n
            y0, y1 = 20.0 * j / n, 20.0 * (j + 1) / n
            tris.append([[x0, y0, 0], [x1, y0, 0], [x1, y1, 0]])
            tris.append([[x0, y0, 0], [x1, y1, 0], [x0, y1, 0]])
    tris = np.array(tris, dtype=float)
    v0 = tris[:, 0]
    e1 = tris[:, 1] - tris[:, 0]
    e2 = tris[:, 2] - tris[:, 0]
    cr = np.cross(e1, e2)
    areas = 0.5 * np.linalg.norm(cr, axis=1)
    normals = cr / np.linalg.norm(cr, axis=1)[:, None]
    return v0, e1, e2, normals, areas


def test_sample_cloud_retries_with_smaller_cap_on_memory_error(monkeypatch):
    v0, e1, e2, normals, areas = _plate()
    caps = []
    real = tf._sample_cloud_once

    def flaky(*args, **kwargs):
        cap = args[7]
        caps.append(cap)
        if len(caps) < 3:
            raise MemoryError("Unable to allocate 1.0 GiB for an array with data type float64")
        return real(*args, **kwargs)

    monkeypatch.setattr(tf, "_sample_cloud_once", flaky)
    pts, nrm, spacing = tf.sample_cloud(v0, e1, e2, normals, areas, 1.0, 1_000_000)
    assert len(caps) == 3 and caps[0] > caps[1] > caps[2]
    assert len(pts) > 0 and len(pts) == len(nrm)


def test_sample_cloud_gives_up_at_minimum_cap(monkeypatch):
    v0, e1, e2, normals, areas = _plate()

    def always(*args, **kwargs):
        raise MemoryError("sem memória")

    monkeypatch.setattr(tf, "_sample_cloud_once", always)
    try:
        tf.sample_cloud(v0, e1, e2, normals, areas, 1.0, 10_000)
    except MemoryError:
        return
    raise AssertionError("deveria desistir quando nem o teto mínimo cabe")


def test_measure_segment_halves_blocks_on_memory_error(monkeypatch):
    seen = []

    def flaky(*args):
        seen.append((args[-2], args[-1]))
        if len(seen) < 3:
            raise MemoryError("Unable to allocate")
        return "ok"

    monkeypatch.setattr(ta, "_measure_segment_blocks", flaky)
    out = ta._measure_segment(None, None, None, None, None, None, 1.0, 0.5, None, None, 1_000_000, 24_000)
    assert out == "ok"
    assert seen[0] == (1_000_000, 24_000)
    assert seen[1] == (500_000, 12_000) and seen[2] == (250_000, 6_000)


def test_measure_segment_gives_up_at_floor(monkeypatch):
    def always(*args):
        raise MemoryError("x")

    monkeypatch.setattr(ta, "_measure_segment_blocks", always)
    try:
        ta._measure_segment(None, None, None, None, None, None, 1.0, 0.5, None, None, 1_000_000, 24_000)
    except MemoryError:
        return
    raise AssertionError("deveria desistir no piso")
