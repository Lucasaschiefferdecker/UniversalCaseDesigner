"""0_46_2: proteção do computador (núcleos livres, limites de threads, piso de RAM). Sem Qt."""

import os

from engine import parallel, resource_guard as rg


def test_reserved_cores_and_auto_workers(monkeypatch):
    monkeypatch.delenv("UCD_RESERVED_CORES", raising=False)
    # 0_46_9: o modo automático usa todos os núcleos (o trabalho roda com prioridade abaixo do normal)
    assert [rg.reserved_cores(n) for n in (1, 2, 3, 4, 5, 8, 16)] == [0] * 7
    assert rg.auto_workers(1) == 1 and rg.auto_workers(2) == 2
    assert rg.auto_workers(4) == 4 and rg.auto_workers(8) == 8
    assert rg.auto_workers(32) == 32
    assert rg.auto_workers(128) == 64                    # teto do modo automático
    assert rg.auto_workers(32, cap=6) == 6


def test_reserved_cores_can_be_set_by_environment(monkeypatch):
    monkeypatch.setenv("UCD_RESERVED_CORES", "2")
    assert rg.reserved_cores(8) == 2 and rg.auto_workers(8) == 6
    assert rg.reserved_cores(1) == 0 and rg.auto_workers(2) == 1       # nunca zera os núcleos usados
    monkeypatch.setenv("UCD_RESERVED_CORES", "abc")
    assert rg.reserved_cores(8) == 0


def test_parallel_auto_uses_all_cores():
    parallel.set_default_workers(0)
    n = parallel.cpu_count()
    assert parallel.resolve_workers(0) == rg.auto_workers(n, parallel.AUTO_WORKERS_CAP)
    assert parallel.resolve_workers(3) == 3              # pedido explícito continua valendo


def test_limited_env_sets_thread_vars_without_touching_os_environ():
    before = dict(os.environ)
    env = rg.limited_env(threads=2)
    assert all(env[name] == "2" for name in rg.THREAD_ENV_VARS)
    assert dict(os.environ) == before


def test_ensure_free_ram_raises_below_floor():
    old = rg.available_ram_bytes
    rg.available_ram_bytes = lambda: 100 * 2 ** 20
    try:
        try:
            rg.ensure_free_ram("o teste")
        except MemoryError as exc:
            assert "RAM livre" in str(exc)
        else:
            raise AssertionError("deveria levantar MemoryError")
    finally:
        rg.available_ram_bytes = old
    rg.available_ram_bytes = lambda: 64 * 2 ** 30
    try:
        rg.ensure_free_ram("o teste")                    # folgado: não levanta
    finally:
        rg.available_ram_bytes = old


def test_watchdog_calls_back_when_ram_is_low():
    import threading
    old = rg.available_ram_bytes
    rg.available_ram_bytes = lambda: 10 * 2 ** 20
    got = []
    done = threading.Event()
    try:
        thread = rg.start_memory_watchdog(lambda message: (got.append(message), done.set()), interval_s=0.01)
        assert thread is not None and done.wait(3)
    finally:
        rg.available_ram_bytes = old
    assert "RAM livre" in got[0]


def test_priority_helpers_never_raise():
    assert rg.lower_thread_priority() in (True, False)
