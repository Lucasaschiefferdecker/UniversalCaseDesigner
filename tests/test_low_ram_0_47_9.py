"""0_47_9: com pouca RAM a geração em blocos tem de dar a MESMA malha da geração normal."""
import numpy as np
import pytest

from engine import par_mesh
from texture_engine import box_param, direct_engine, mesh_melt, ram_guard
from texture_engine import memory as mem


@pytest.fixture(autouse=True)
def _calibration_in_tmp(tmp_path, monkeypatch):
    monkeypatch.setenv(ram_guard.CALIBRATION_ENV, str(tmp_path / "calibracao.json"))


def _sheet(n=70, seed=3):
    """Placa ondulada e irregular com relevo ruidoso, para exercitar as quatro etapas."""
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:n, 0:n].astype(float) * 0.1
    x += rng.uniform(-0.02, 0.02, x.shape)
    base = np.stack([x, y, 0.3 * np.sin(x)], axis=-1).reshape(-1, 3)
    i = np.arange(n * n).reshape(n, n)
    a, b, c, d = i[:-1, :-1].ravel(), i[:-1, 1:].ravel(), i[1:, 1:].ravel(), i[1:, :-1].ravel()
    tris = np.concatenate([np.stack([a, b, c], 1), np.stack([a, c, d], 1)])
    h = ((np.sin(3 * x) * np.sin(2 * y) > 0) * 0.3 + rng.uniform(-0.02, 0.02, x.shape)).ravel()
    active = (x > 0.5).ravel()
    return base, tris, h, active


@pytest.mark.parametrize("level", ["low", "medium", "high"])
@pytest.mark.parametrize("low_memory", [True, False])
def test_melt_by_blocks_is_bit_identical(level, low_memory):
    base, tris, h, active = _sheet()
    whole, info = mesh_melt.melt_mesh(base, tris, h, active, level, 0.1, low_memory=low_memory, block_triangles=0)
    parts, info_b = mesh_melt.melt_mesh(base, tris, h, active, level, 0.1, low_memory=low_memory, block_triangles=1200)
    assert info_b.pop("blocks") >= 8
    assert np.array_equal(whole, parts)
    assert info == info_b


def test_block_size_follows_free_ram(monkeypatch):
    monkeypatch.setattr(mem, "available_ram_bytes", lambda: 512 * 2 ** 20)
    assert mesh_melt.block_triangles_for(5_000_000) == mesh_melt.MIN_BLOCK_TRIANGLES
    monkeypatch.setattr(mem, "available_ram_bytes", lambda: 64 * 2 ** 30)
    assert mesh_melt.block_triangles_for(5_000_000) == 0                  # com folga: malha inteira (mais rápido)
    assert mesh_melt.block_triangles_for(200_000_000) == mesh_melt.MAX_BLOCK_TRIANGLES
    assert mesh_melt.block_triangles_for(100_000) == 0


@pytest.mark.parametrize("directed", [False, True])
def test_edge_check_by_blocks_matches(directed):
    _base, tris, _h, _active = _sheet(40)
    broken = np.concatenate([tris[5:], tris[100:103], tris[200:201][:, ::-1]])
    for mesh in (tris, broken):
        assert par_mesh.edge_counts_blocks(mesh, directed, edges_per_block=700) == par_mesh.edge_counts(mesh, directed)


def test_low_ram_generation_equals_normal(monkeypatch):
    y, x = np.mgrid[0:64, 0:64]
    depth = (((x // 8 + y // 8) % 2) * 0.3).astype(float)
    dims = box_param.make_dims(36.0, 24.0, 5.0, 5.0, 1.0)
    settings = {"tile_mm": 10.0, "quality": "dens_1", "smoothing": "high"}
    monkeypatch.setenv("UCD_TEX_USE_DISK", "1")
    normal = direct_engine.render_box(dims, depth, settings, max_triangles=200_000, workers=4)

    monkeypatch.setattr(mesh_melt, "block_triangles_for", lambda count: 20_000)
    monkeypatch.setattr(direct_engine, "BLOCK_CHECK_TRIANGLES", 1000)
    monkeypatch.setattr(direct_engine, "_in_flight", lambda workers: 1)
    previous = mem.force_disk()
    mem.set_force_disk(True)
    try:
        low = direct_engine.render_box(dims, depth, settings, max_triangles=200_000, workers=4)
    finally:
        mem.set_force_disk(previous)
    assert low["info"]["suavizacao_malha"]["blocks"] > 1
    assert np.array_equal(normal["verts"], low["verts"])
    assert np.array_equal(normal["tris"], low["tris"])
    assert normal["note"] == low["note"]


def test_in_flight_shrinks_and_recovers(monkeypatch):
    monkeypatch.setattr(mem, "available_ram_bytes", lambda: 100 * 2 ** 20)
    assert direct_engine._in_flight(8) == 1
    monkeypatch.setattr(mem, "available_ram_bytes", lambda: 16 * 2 ** 30)
    assert direct_engine._in_flight(8) == 16


def test_disk_only_when_ram_is_short(monkeypatch):
    monkeypatch.setenv("UCD_TEX_USE_DISK", "1")
    monkeypatch.setattr(mem, "available_ram_bytes", lambda: 8 * 2 ** 30)
    guard = ram_guard.RamGuard()
    assert guard.forecast(1_000_000)["disco"] is False
    big = guard.forecast(40_000_000)
    assert big["disco"] and big["disco_bytes"] > 0 and "disco" in big["texto"]


def test_calibration_is_learned_and_reused():
    guard = ram_guard.RamGuard()
    guard.start, guard.peak, guard.spilled = 0, 300 * 3_000_000, False
    guard.sample = lambda: None
    guard.set_profile(True)
    guard.learn(3_000_000)
    other = ram_guard.RamGuard()
    other.set_profile(True)
    assert other.per_triangle == int(300 * ram_guard.CALIBRATION_MARGIN)


@pytest.mark.parametrize("external, expected", [(False, ram_guard.BYTES_PER_TRIANGLE), (True, mem.BYTES_PER_TRIANGLE)])
def test_case_relief_reserves_ram_for_the_boolean(monkeypatch, external, expected):
    """0_47_10: o teto da capinha conta o Boolean que vem depois; o da placa de teste não."""
    seen = []
    original = ram_guard.RamGuard.max_triangles
    monkeypatch.setattr(ram_guard.RamGuard, "max_triangles", lambda self: seen.append(self.per_triangle) or original(self))
    dims = box_param.make_dims(36.0, 24.0, 5.0, 5.0, 1.0)
    factory = (lambda depth, tile, step: (lambda p, n: np.zeros(len(p)))) if external else None
    direct_engine.render_box(dims, np.zeros((64, 64)), {"tile_mm": 10.0, "quality": "dens_1", "smoothing": "off"},
                             height_factory=factory)
    assert seen == [expected]
