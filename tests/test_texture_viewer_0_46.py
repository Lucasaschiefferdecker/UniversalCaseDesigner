"""0_46_0: textura no visualizador 3D (assinatura, cache do STL pronto, progresso). Sem Qt."""

from geometry import background_export as bgx
from geometry import preview_export as pe


class _Tex:
    def __init__(self, enabled=True, regions=("back_outer",)):
        self.enabled = enabled
        self.settings = {"regions": list(regions)}

    def to_dict(self):
        return {"enabled": self.enabled, "settings": self.settings}

    def copy(self):
        return self


class _Proj:
    def __init__(self, tex):
        self._tex = tex

    def get_texture(self):
        return self._tex


def test_texture_ready_needs_enabled_and_regions():
    assert pe.texture_ready(_Proj(_Tex()))
    assert not pe.texture_ready(_Proj(None))
    assert not pe.texture_ready(_Proj(_Tex(enabled=False)))
    assert not pe.texture_ready(_Proj(_Tex(regions=())))
    assert not pe.texture_ready(object())          # projeto sem API de textura


def test_texture_changes_the_job_key():
    base = {"format": "ucd_cad_export_v2", "device": {"w": 1}}
    with_tex = pe._with_texture(dict(base), _Proj(_Tex()))
    other = pe._with_texture(dict(base), _Proj(_Tex(regions=("walls_outer",))))
    assert pe.data_key(base) != pe.data_key(with_tex) != pe.data_key(other)
    assert pe.data_key(with_tex) == pe.data_key(pe._with_texture(dict(base), _Proj(_Tex())))   # estável


def test_cache_hit_only_for_identical_data():
    pe.forget_cached_stl()
    data = {"format": "ucd_cad_export_v2", "device": {"w": 1}}
    assert bgx._cached_preview_stl(data) is None
    pe.remember_stl(pe.data_key(data), b"SOLID")
    assert bgx._cached_preview_stl(dict(data)) == b"SOLID"
    changed = dict(data, device={"w": 2})
    assert bgx._cached_preview_stl(changed) is None            # algo mudou: processa de novo
    pe.forget_cached_stl()
    assert bgx._cached_preview_stl(data) is None


def test_run_preview_job_remembers_stl_but_not_when_cancelled(monkeypatch=None):
    job = pe.PreviewJob("k1", {"a": 1})
    pe.forget_cached_stl()
    orig = pe.run_python_job
    try:
        pe.run_python_job = lambda j, c=None, p=None: (p(50, "meio") if p else None, b"STL")[1]
        seen = []
        assert pe.run_preview_job(job, lambda: False, lambda pct, txt: seen.append((pct, txt))) == b"STL"
        assert seen == [(50, "meio")] and pe.cached_stl("k1") == b"STL"
        pe.forget_cached_stl()
        pe.run_preview_job(job, lambda: True)                      # cancelado: não guarda
        assert pe.cached_stl("k1") is None
    finally:
        pe.run_python_job = orig
        pe.forget_cached_stl()


def test_builder_reports_progress_and_survives_bad_callback():
    from engine.case_builder import CaseBuilder
    seen = []
    b = CaseBuilder.__new__(CaseBuilder)
    b.progress = lambda pct, txt: seen.append((pct, txt))
    b._report_progress(10, "x")
    assert seen == [(10, "x")]
    b.progress = lambda pct, txt: 1 / 0
    b._report_progress(20, "y")                                     # não propaga
    b.progress = None
    b._report_progress(30, "z")
