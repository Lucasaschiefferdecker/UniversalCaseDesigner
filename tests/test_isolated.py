"""Processo isolado: resultado normal, erro do Python, queda nativa e cancelamento (sem Qt)."""

import sys

import pytest
from PIL import Image

from engine import isolated
from texture_engine.depth import sanitize_settings


def test_test_render_in_other_process():
    from texture_engine import test_model as tm
    steps = []
    gray = Image.linear_gradient("L").resize((64, 64))
    settings = sanitize_settings({"quality": "low", "tile_mm": 20, "depth_mm": 0.3})
    result = isolated.run_isolated("test_render", (tm.MODEL_MINI, gray, settings, None),
                                   progress=lambda p, t: steps.append((p, t)))
    assert len(result["tris"]) > 0


def test_python_error_is_reported():
    with pytest.raises(isolated.WorkerFailed) as info:
        isolated.run_isolated("tarefa_que_nao_existe", ())
    assert info.value.kind == "KeyError"


@pytest.mark.parametrize("code", ["import os; os._exit(3)", "import faulthandler; faulthandler._sigsegv()",
                                  "import os; os.abort()"])
def test_crash_does_not_take_the_caller_down(monkeypatch, code):
    monkeypatch.setattr(isolated, "_command", lambda: [sys.executable, "-c", "import faulthandler; faulthandler.enable(); " + code])
    with pytest.raises(isolated.WorkerCrashed) as info:
        isolated.run_isolated("case_stl", ({},))
    assert str(info.value).startswith(isolated.CRASH_MARKER)


def test_cancel(monkeypatch):
    monkeypatch.setattr(isolated, "_command", lambda: [sys.executable, "-c", "import time; time.sleep(60)"])
    with pytest.raises(isolated.WorkerCancelled):
        isolated.run_isolated("case_stl", ({},), cancel_check=lambda: True)


def test_windows_codes():
    assert "violação de acesso" in isolated.describe_exit(3221225477)
