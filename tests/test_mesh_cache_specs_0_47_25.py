"""0_47_25: a chave da cache precisa existir para as regiões REAIS da capinha (antes era None e nada era reaproveitado)."""
from texture_engine import apply as ap
from texture_engine import mesh_cache


def _specs(width):
    outer = {"width": width, "height": 164.7, "z_min": -5.9, "z_max": 5.2, "corner_r": 11.6, "edge_r": 3.0}
    return ap._region_specs(outer, None, {"edge_back_outer", "edge_lip_outer"}, 1.8)


def test_key_exists_and_follows_case_size(tmp_path, monkeypatch):
    monkeypatch.setenv("UCD_MESH_CACHE", str(tmp_path))
    assert _specs(80.2)
    first = mesh_cache.make_key(factory={"specs": _specs(80.2)})
    assert first is not None
    assert first == mesh_cache.make_key(factory={"specs": _specs(80.2)})
    assert first != mesh_cache.make_key(factory={"specs": _specs(81.0)})


def test_smoothed_mesh_of_case_is_saved_and_reused(tmp_path, monkeypatch):
    """Com os ganchos da capinha, a 2ª geração suavizada tem de vir da cache (antes a gravação falhava calada)."""
    import numpy as np
    from texture_engine import case_direct as cd

    monkeypatch.setenv("UCD_MESH_CACHE", str(tmp_path))
    outer = {"width": 30.0, "height": 40.0, "z_min": -4.0, "z_max": 4.0, "corner_r": 6.0, "edge_r": 2.0}
    depth = np.tile(np.linspace(-0.2, 0.2, 64), (64, 1))
    settings = {"tile_mm": 10.0, "smoothing": "low", "regions": [n for n in ap._NZ_RANGE if not n.startswith("inner")]}
    saved = []
    original = mesh_cache.save
    monkeypatch.setattr(mesh_cache, "save", lambda *a: (saved.append(a[0]), original(*a)))
    cd.build_textured_envelope(depth, outer, settings, lip_thickness_mm=1.8)
    assert len(saved) == 2 and len(list(tmp_path.glob("*.npz"))) == 2
    cd.build_textured_envelope(depth, outer, settings, lip_thickness_mm=1.8)
    assert len(saved) == 2
