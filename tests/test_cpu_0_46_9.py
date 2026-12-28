"""0_46_9: uso intenso de CPU (processos auxiliares, blocos menores/adaptativos, todos os núcleos)."""

import numpy as np
import pytest

from engine import parallel
from texture_engine import memory as mem
from texture_engine.apply import _region_specs, classify_triangles
from test_texture_phase5 import OUTER, shell


def test_auto_workers_are_not_capped_at_six():
    assert parallel.MAX_WORKERS >= 64 and parallel.AUTO_WORKERS_CAP >= 64
    assert parallel.resolve_workers(48) == 48


def test_adaptive_rows_grow_with_free_ram_and_never_below_base(monkeypatch):
    from engine import resource_guard
    monkeypatch.setattr(resource_guard, "available_ram_bytes", lambda: 32 * 2 ** 30)
    assert mem.adaptive_rows(1) == mem.ADAPTIVE_MAX_ROWS
    # base = teto desde a 0_28_26; a divisão entre as threads só aparece com um piso menor e menos RAM
    monkeypatch.setattr(resource_guard, "available_ram_bytes", lambda: 2 * 2 ** 30)
    assert mem.adaptive_rows(16, 1000) < mem.adaptive_rows(2, 1000)
    assert mem.adaptive_rows(1000) == mem.BLOCK_ROWS                     # piso
    monkeypatch.setattr(resource_guard, "available_ram_bytes", lambda: 256 * 2 ** 20)
    assert mem.adaptive_rows(4) == mem.BLOCK_ROWS
    monkeypatch.setattr(resource_guard, "available_ram_bytes", lambda: None)
    assert mem.adaptive_rows(4, 123) == 123
    assert mem.block_ranges(10)[0] == (0, 10)


def test_specs_carry_a_recipe_for_worker_processes():
    specs = _region_specs(OUTER, None, {"walls_outer", "lip_outer"}, 0.8)
    assert all(s["recipe"] is specs[0]["recipe"] for s in specs)
    rebuilt = _region_specs(specs[0]["recipe"]["outer"], None, set(specs[0]["recipe"]["wanted"]), 0.8)
    assert [s["name"] for s in rebuilt] == [s["name"] for s in specs]
