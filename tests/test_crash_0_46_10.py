"""0_46_10: queda c0000409 (QThread destruída rodando / memória da malha gigante)."""

import gc
import time

import numpy as np
import pytest

from geometry import preview_mesh as pm


def _soup(n=2000, seed=1):
    rng = np.random.default_rng(seed)
    base = rng.random((n, 1, 3)) * 40
    return (base + rng.random((n, 3, 3)) * 2).astype(np.float32)


def test_flat_normals_are_unit_and_match_face():
    t = _soup()
    m = pm.build_preview_mesh(t)
    assert m.positions.shape == (len(t) * 3, 3) and m.normals.shape == m.positions.shape
    assert np.allclose(np.linalg.norm(m.normals, axis=1), 1.0, atol=1e-5)
    assert m.interleaved().shape == (len(t) * 3, 6)
    assert np.allclose(m.interleaved()[:, 3:], m.normals)


def test_smoothing_keeps_unit_normals_and_limit():
    t = _soup(3000)
    m = pm.build_preview_mesh(t, crease_deg=30.0)
    assert np.allclose(np.linalg.norm(m.normals, axis=1), 1.0, atol=1e-4)


def test_huge_meshes_fall_back_to_flat(monkeypatch):
    monkeypatch.setattr(pm, "SMOOTH_MAX_TRIANGLES", 10)
    t = _soup(500)
    smooth = pm.build_preview_mesh(t, crease_deg=30.0)
    flat = pm.build_preview_mesh(t)
    assert np.array_equal(smooth.normals, flat.normals)


def test_degenerate_and_nan_triangles_are_dropped():
    t = _soup(100)
    t[3] = t[3][0]                                   # degenerado
    t[5, 1, 1] = np.nan
    assert pm.build_preview_mesh(t).triangle_count == 98


def test_thread_guard_keeps_running_thread_alive():
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QCoreApplication, QThread
    from ui import thread_guard

    app = QCoreApplication.instance() or QCoreApplication([])
    thread_guard.install(app)

    class Slow(QThread):
        def run(self):
            time.sleep(0.4)

    th = Slow()
    th.start()
    del th                                           # antes: o Qt abortava aqui (destruída rodando)
    gc.collect()
    assert len(thread_guard.live_threads()) == 1
    deadline = time.time() + 5
    while thread_guard.live_threads() and time.time() < deadline:
        app.processEvents()
        thread_guard._reap()
        time.sleep(0.05)
    assert not thread_guard.live_threads()
