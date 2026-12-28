"""0_29_10: opção "Calcular tempo para finalizar texturização 3D" (padrão DESLIGADO) e o contador "N/50 - etapa". Escritos e NÃO executados na sessão."""

import pytest

from settings_manager import AppSettings
from ui import task_progress as tp


@pytest.fixture(autouse=True)
def _restore():
    before = tp.eta_enabled()
    yield
    tp.configure(before)


def test_default_is_off_in_settings_and_module():
    assert AppSettings().texture_calc_eta is False
    tp.configure(False)
    assert tp.eta_enabled() is False


def test_configure_toggles():
    tp.configure(True)
    assert tp.eta_enabled() is True
    tp.configure(0)
    assert tp.eta_enabled() is False


def test_step_number_range_and_monotonic():
    assert tp.step_number(0) == 1
    assert tp.step_number(7) == 4            # 7 % de 50 passos de 2 % -> passo 4
    assert tp.step_number(98) == 50
    assert tp.step_number(100) == 50
    assert tp.step_number(250) == 50
    assert tp.step_number(-5) == 1
    assert tp.step_number("lixo") == 1
    steps = [tp.step_number(p) for p in range(0, 101)]
    assert steps == sorted(steps)


def test_step_text_format():
    assert tp.step_text(7, "Remalhando a parede...") == "4/50 - Remalhando a parede"
    assert tp.step_text(7, "") == "4/50"
    assert tp.step_text(100, None) == "50/50"
    assert tp.step_text(0, "Preparando…") == "1/50 - Preparando"


def test_settings_roundtrip_keeps_option(tmp_path):
    path = tmp_path / "settings.json"
    settings = AppSettings()
    settings.texture_calc_eta = True
    settings.save(str(path))
    assert AppSettings.load(str(path)).texture_calc_eta is True
    settings.texture_calc_eta = False
    settings.save(str(path))
    assert AppSettings.load(str(path)).texture_calc_eta is False
