"""
0_28_13 - qualidade AUTOMÁTICA em três níveis (Essencial, Básico, Qualidade).

  1. a interface/projeto só trabalham com os três níveis; ids antigos (faces/pixel, Máximo, Limitado, predefinições
     antigas) viram o nível equivalente, sempre arredondando PARA CIMA (nunca piora um projeto salvo);
  2. os três níveis são nomes de modos que o motor já tinha: a tolerância cresce de Qualidade para Essencial;
  3. o texto de cada nível vem das tabelas (não fica desatualizado);
  4. o projeto novo já nasce em Essencial e sanitize_settings é idempotente.
"""

import numpy as np
import pytest

from texture_engine import precision as prec
from texture_engine.depth import DEFAULT_SETTINGS, sanitize_settings
from texture_engine.quality import IMAGE_AWARE_MODES, estimate_job, sanitize_quality


def test_three_presets_and_labels():
    assert prec.PRESETS == (prec.ESSENTIAL, prec.BASIC, prec.QUALITY)
    assert [prec.PRESET_LABELS[k] for k in prec.PRESETS] == ["Essencial", "Básico", "Qualidade"]
    assert set(prec.PRESETS) <= set(prec.MODES) and set(prec.PRESETS) <= set(IMAGE_AWARE_MODES)   # todos automáticos
    assert prec.LABELS[prec.ESSENTIAL] == "Essencial" and prec.LABELS[prec.QUALITY] == "Qualidade"
    assert prec.LABELS["dens_5"].startswith("Ultra")                  # os outros rótulos seguem como estavam
    assert set(prec.MODES) == set(prec.LABELS)


def test_tolerance_gets_tighter_from_essential_to_quality():
    tol = [prec.TOLERANCE_FRACTION[k] for k in prec.PRESETS]
    step = [prec.STEP_FRACTION[k] for k in prec.PRESETS]
    assert tol[0] > tol[1] > tol[2] and step[0] > step[1] > step[2]


@pytest.mark.parametrize("saved,expected", [
    ("dens_1", prec.ESSENTIAL), ("dens_2", prec.BASIC), ("dens_3", prec.BASIC),
    ("dens_4", prec.QUALITY), ("dens_5", prec.QUALITY), ("maximo", prec.QUALITY),
    ("low", prec.ESSENTIAL), ("medium", prec.ESSENTIAL), ("custom", prec.ESSENTIAL),
    ("high", prec.BASIC), ("ultra", prec.BASIC),
    ("auto_quality", prec.QUALITY), ("auto_needed", prec.BASIC),
    ("limitado", prec.ESSENTIAL), ("lixo", prec.ESSENTIAL), (None, prec.ESSENTIAL),
])
def test_old_ids_become_the_equivalent_level(saved, expected):
    assert prec.preset_for(saved) == expected
    assert sanitize_settings({"quality": saved})["quality"] == expected


def test_limited_detail_maps_by_size_rounding_up():
    assert prec.preset_for("limitado", 0.30) == prec.ESSENTIAL
    assert prec.preset_for("limitado", 0.12) == prec.ESSENTIAL
    assert prec.preset_for("limitado", 0.09) == prec.BASIC
    assert prec.preset_for("limitado", 0.06) == prec.BASIC
    assert prec.preset_for("limitado", 0.03) == prec.QUALITY
    assert sanitize_settings({"quality": "limitado", "detail_mm": 0.05})["quality"] == prec.QUALITY


def test_never_lowers_quality_of_a_saved_project():
    """A tolerância do nível escolhido é no máximo a do modo antigo (nunca mais frouxa)."""
    for old in ("dens_2", "dens_3", "dens_4", "dens_5", "maximo"):
        new = prec.preset_for(old)
        assert prec.TOLERANCE_FRACTION[new] <= prec.TOLERANCE_FRACTION[old] + 1e-12, (old, new)


def test_new_projects_start_in_essential_and_sanitize_is_idempotent():
    assert DEFAULT_SETTINGS["quality"] == prec.DEFAULT_PRESET == prec.ESSENTIAL
    assert sanitize_settings(None)["quality"] == prec.ESSENTIAL
    once = sanitize_settings({"quality": "dens_4", "depth_mm": 0.4})
    assert sanitize_settings(once) == once


def test_engine_still_accepts_every_mode():
    """Só o projeto é restrito aos três níveis; o motor continua lendo qualquer modo (testes e chamadas internas)."""
    for mode in prec.MODES:
        assert sanitize_quality({"quality": mode})["quality"] == mode


def test_hints_come_from_the_tables():
    assert "10 %" in prec.preset_hint(prec.ESSENTIAL)
    assert "4 %" in prec.preset_hint(prec.BASIC)
    assert "0,8 %" in prec.preset_hint(prec.QUALITY)


def test_estimate_is_ordered_by_level():
    outer = dict(width=70.0, height=150.0, z_min=0.0, z_max=8.0, corner_r=10.0, edge_r=1.5)
    n = [estimate_job(outer, 20.0, 512, {"quality": k})["upper_bound"] for k in prec.PRESETS]
    assert n[0] < n[1] < n[2]
