"""0_28_9: SEM limite de memória/triângulos; faltou RAM = disco como memória secundária, mesma qualidade. Sem Qt/manifold3d."""

import numpy as np
import pytest

import engine.case_builder as cb
import texture_engine.apply as ap
import texture_engine.memory as mem
from engine.mesh_utils import edge_report
from texture_engine import quality as q
from texture_engine.precision import UNLIMITED_TRIANGLES
from test_texture_precision_0_28_9 import AMP, XX, YY


class FakeResult:
    def __init__(self):
        self.report = []


def _data(quality="maximo"):
    return {"texture": {"enabled": True, "settings": {"quality": quality, "detail_mm": 0.1, "max_triangles": 100_000}}}


def test_triangle_limit_is_gone_old_values_are_ignored():
    assert q.sanitize_quality({"quality": "maximo", "max_triangles": 200_000})["max_triangles"] == UNLIMITED_TRIANGLES
    assert q.sanitize_quality(None)["max_triangles"] == UNLIMITED_TRIANGLES
    assert q.resolve_quality({"quality": "limitado", "detail_mm": 0.5, "max_triangles": 200_000}) == (0.5, UNLIMITED_TRIANGLES)
    est = q.estimate_job(dict(width=75, height=160, z_min=-3, z_max=5), 20.0, 256, {"quality": "dens_5"})
    assert not est["limited"]
    assert mem.refine_fits(10 ** 9)


def test_low_ram_switches_to_disk_instead_of_failing(monkeypatch):
    from engine import resource_guard
    monkeypatch.setattr(resource_guard, "available_ram_bytes", lambda: 1)
    mem.set_force_disk(False)
    try:
        assert mem.spill_if_low("teste") is True and mem.force_disk()
        mem.set_force_disk(False)
        assert len(mem.block_ranges(10)) >= 1 and mem.force_disk()          # block_ranges não levanta mais MemoryError
        arr = mem.alloc((2_000_000,), np.float64)                              # 16 MB com o disco forçado
        assert mem.is_on_disk(arr)
    finally:
        mem.set_force_disk(False)
        mem.cleanup_scratch()


def test_case_builder_retries_with_disk_same_quality(monkeypatch):
    seen = []

    class Fake:
        def __init__(self, data, *a, **k):
            self.data = data

        def build(self):
            seen.append((dict(self.data["texture"]["settings"]), mem.force_disk()))
            if len(seen) < 3:
                raise MemoryError("std::bad_alloc")
            return FakeResult()

    monkeypatch.setattr(cb, "CaseBuilder", Fake)
    result = cb.build_case(_data("maximo"))
    assert [s[0]["quality"] for s in seen] == ["maximo"] * 3                    # a qualidade NUNCA é reduzida
    assert [s[1] for s in seen][1:] == [True, True] and not mem.force_disk()
    assert any("disco como memória secundária" in m for m in result.report)


def test_case_builder_gives_up_only_after_the_disk_retries(monkeypatch):
    calls = []

    class Fake:
        def __init__(self, *a, **k):
            pass

        def build(self):
            calls.append(1)
            raise MemoryError("std::bad_alloc")

    monkeypatch.setattr(cb, "CaseBuilder", Fake)
    with pytest.raises(MemoryError):
        cb.build_case(_data())
    assert len(calls) == cb.MEMORY_RETRIES + 1


def test_preview_job_retries_same_job_with_disk(monkeypatch):
    import geometry.preview_export as pe

    class Job:
        data = _data("dens_5")

    seen = []

    def fake_once(job, cancel_check=None, progress=None):
        seen.append((job.data["texture"]["settings"]["quality"], mem.force_disk()))
        if len(seen) == 1:
            raise pe.bgx.ExportError("MemoryError: std::bad_alloc")
        return b"stl"

    monkeypatch.setattr(pe, "_run_python_job_once", fake_once)
    assert pe.run_python_job(Job()) == b"stl"
    assert seen == [("dens_5", False), ("dens_5", True)] and not mem.force_disk()


def test_other_errors_are_not_swallowed(monkeypatch):
    import geometry.preview_export as pe

    class Job:
        data = _data()

    monkeypatch.setattr(pe, "_run_python_job_once", lambda *a, **k: (_ for _ in ()).throw(pe.bgx.ExportError("outro erro")))
    with pytest.raises(pe.bgx.ExportError):
        pe.run_python_job(Job())
