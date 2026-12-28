import numpy as np

from texture_engine import out_of_core, ram_guard
from texture_engine import memory as mem


def test_weld_por_faixas_igual_ao_np_unique():
    rng = np.random.default_rng(1)
    keys = rng.integers(0, 4000, 30_000)
    verts = rng.random((len(keys), 3))
    tris = rng.integers(0, len(keys), (20_000, 3))
    uniq, first, inverse = np.unique(keys, return_index=True, return_inverse=True)
    expected = inverse[tris]
    keep = (expected[:, 0] != expected[:, 1]) & (expected[:, 1] != expected[:, 2]) & (expected[:, 0] != expected[:, 2])
    k, v, t, dropped = out_of_core.weld(verts, keys, tris, rows=1000)
    assert np.array_equal(k, uniq)
    assert np.array_equal(v, verts[first])
    assert np.array_equal(t, expected[keep])
    assert dropped == int((~keep).sum())


def test_com_disco_a_ram_no_fim_nao_interrompe(monkeypatch):
    monkeypatch.setattr(mem, "use_disk", lambda: True)
    monkeypatch.setattr(ram_guard, "commit_available_bytes", lambda: 0)
    was = mem.force_disk()
    try:
        ram_guard.RamGuard().check()
        assert mem.force_disk()
    finally:
        mem.set_force_disk(was)
