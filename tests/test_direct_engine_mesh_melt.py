"""Fase 2 da suavização na malha: ligação no render_box (placa de teste) e adensamento. Sem Qt."""

import numpy as np
import pytest

from engine.mesh_utils import edge_report, signed_volume
from texture_engine import box_param as bp
from texture_engine import direct_engine as de
from texture_engine import rtin
from texture_engine.test_model import Cancelled

MINI = bp.make_dims(36.0, 24.0, 5.0, 5.0, 1.0)
SLAB = bp.make_dims(160.0, 75.0, 9.0, 10.0, 1.5)
LEVELS = ("low", "medium", "high")


def _checker(n=128, cell=16, amp=0.3):
    y, x = np.mgrid[0:n, 0:n]
    return np.where((x // cell + y // cell) % 2 == 0, -amp, amp).astype(np.float32)


def _settings(smoothing):
    return {"tile_mm": 20.0, "quality": "dens_1", "smoothing": smoothing}


@pytest.fixture(scope="module")
def raw():
    return de.render_box(MINI, _checker(), _settings("off"), workers=1)


def test_decode_keys_inverts_vertex_keys():
    counts = (7, 5, 3)
    iu, iv = np.meshgrid(np.arange(8), np.arange(6))
    keys = bp.vertex_keys("top", iu.ravel(), iv.ravel(), counts)
    ix, iy, iz = bp.decode_keys(keys, counts)
    assert np.array_equal(ix, iu.ravel()) and np.array_equal(iy, iv.ravel()) and np.all(iz == counts[2])


def test_forced_vertex_exists_in_the_mesh():
    side = 16
    n1 = side + 1
    y, x = np.mgrid[0:n1, 0:n1]
    flat = np.stack([x, y, np.zeros_like(x)], axis=-1).reshape(1, n1 * n1, 3).astype(float)
    forced = np.zeros((1, n1 * n1), dtype=bool)
    target = 5 * n1 + 7
    forced[0, target] = True
    plain = rtin.extract(side, rtin.compute_errors(side, flat, 0.01))
    dense = rtin.extract(side, rtin.compute_errors(side, flat, 0.01, forced=forced))
    assert target not in np.concatenate(plain[1:])
    assert target in np.concatenate(dense[1:])
    assert not np.any(rtin.local_errors(side, flat[..., 2:], 0.01))        # plano: nada a marcar


@pytest.mark.parametrize("level", LEVELS)
def test_melted_mesh_is_closed_and_positive(level, raw):
    out = de.render_box(MINI, _checker(), _settings(level), workers=1)
    assert edge_report(out["tris"]) == (0, 0)
    assert signed_volume(out["verts"], out["tris"]) > 0 and out["note"] == ""
    assert out["info"]["suavizacao_malha"]["diffuse_passes"] > 0
    assert len(out["tris"]) >= len(raw["tris"])                             # adensa, nunca tira vértices do relevo
    assert not any("na imagem" in entry for entry in out["info"]["log"])
    assert np.abs(out["verts"].min(axis=0) - raw["verts"].min(axis=0)).max() < 0.31


def test_off_does_not_smooth(raw):
    assert raw["info"]["suavizacao_malha"] is None


def test_same_result_with_any_thread_count():
    a = de.render_box(SLAB, _checker(), _settings("medium"), workers=1, max_triangles=600_000)
    b = de.render_box(SLAB, _checker(), _settings("medium"), workers=4, max_triangles=600_000)
    assert np.array_equal(a["verts"], b["verts"]) and np.array_equal(a["tris"], b["tris"])


def test_cancel_during_melt():
    hit = {"melt": False}

    def progress(_percent, text):
        hit["melt"] = hit["melt"] or text.startswith("Suavizando")

    with pytest.raises(Cancelled):
        de.render_box(MINI, _checker(), _settings("high"), workers=1, progress=progress, cancel_check=lambda: hit["melt"])
