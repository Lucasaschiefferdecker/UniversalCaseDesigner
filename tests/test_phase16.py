"""Fase 16 — sementes (poda por velocidade), busca rápida/prioritária, economia em segundo plano, keepalive, persistência."""

import asyncio
import os
import socket
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sharing import background, power, winsetup  # noqa: E402
from sharing.identity import NodeIdentity  # noqa: E402
from sharing.netsearch import SearchConfig  # noqa: E402
from sharing.service import SETTINGS_FILENAME, ShareService, ShareSettings  # noqa: E402
from sharing.store import ContentStore  # noqa: E402
from sharing.transfer import TransferConfig, TransferManager, _Source  # noqa: E402
from tests.test_netsearch import SearchNetCase  # noqa: E402
from tests.test_transfer import wait_for  # noqa: E402


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class GovernorTests(unittest.TestCase):

    def test_idle_scales_intervals_and_touch_restores(self):
        gov = power.ActivityGovernor(idle_after=0.05, idle_factor=4)
        self.assertTrue(gov.active)
        self.assertEqual(gov.scale(2.0), 2.0)
        time.sleep(0.08)
        self.assertFalse(gov.active)
        self.assertEqual(gov.scale(2.0), 8.0)
        gov.touch()
        self.assertEqual(gov.scale(2.0), 2.0)

    def test_idle_sleep_wakes_up_on_activity(self):
        async def go():
            gov = power.ActivityGovernor(idle_after=0.01, idle_factor=1000)
            await asyncio.sleep(0.03)
            loop = asyncio.get_running_loop()
            loop.call_later(0.1, gov.touch)
            t0 = time.monotonic()
            await gov.sleep(1.0)                 # ocioso: dormiria 1000 s
            return time.monotonic() - t0
        self.assertLess(run(go()), 2.0)

    def test_disabled_governor_never_idles(self):
        gov = power.ActivityGovernor(idle_after=0.0, idle_factor=9, enabled=False)
        time.sleep(0.01)
        self.assertEqual(gov.scale(1.0), 1.0)

    def test_search_gate_delays_bulk_only_while_searching(self):
        async def go():
            gate = power.SearchPriority(max_wait=0.2, step=0.01)
            t0 = time.monotonic()
            await gate.bulk()
            free = time.monotonic() - t0
            gate.hold(0.05)
            t0 = time.monotonic()
            await gate.bulk()
            held = time.monotonic() - t0
            with gate.searching():
                t0 = time.monotonic()
                await gate.bulk()               # nunca espera mais que max_wait (sem fome)
                capped = time.monotonic() - t0
            return free, held, capped, gate.delayed
        free, held, capped, delayed = run(go())
        self.assertLess(free, 0.02)
        self.assertGreaterEqual(held, 0.04)
        self.assertLess(capped, 0.5)
        self.assertEqual(delayed, 2)

    def test_tune_socket_never_raises(self):
        s = socket.socket()
        try:
            self.assertTrue(power.tune_socket(s))
            self.assertTrue(s.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE))
        finally:
            s.close()
        self.assertFalse(power.tune_socket(None))


class SeedPruningTests(unittest.TestCase):
    """Várias sementes até o limite; acima dele sobram só as mais rápidas."""

    def make(self, **cfg):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        events = []
        cfg.setdefault("probe_min_time", 0.0)
        cfg.setdefault("rebalance_interval", 0.0)
        async def send(_pid, _payload):
            return True
        tm = TransferManager(ContentStore(tmp.name), send, events.append, TransferConfig(**cfg))
        return tm

    def setup_download(self, tm, rates, limit):
        h = "ab" * 32
        tm.cfg.max_sources = limit
        from sharing.transfer import _Download, _Want
        want = tm._wanted[h] = _Want(h, True)
        dl = tm._downloads[h] = _Download(h)
        dl.n, dl.size, dl.bs, dl.digests, dl.root = 40, 40 * 4096, 4096, [b"x" * 32] * 40, "r"
        dl.state = bytearray(40)
        now = time.monotonic()
        for i, rate in enumerate(rates):
            pid = f"{i:064x}"
            src = _Source(pid)
            src.ready = True
            src.ready_at = src.win_start = now - 10
            src.win_bytes = int(rate * 10)
            dl.sources[pid] = src
        return h, want, dl

    def test_slowest_sources_are_dropped_above_the_limit(self):
        async def go():
            tm = self.make()
            _, want, dl = self.setup_download(tm, [900, 100, 500, 50, 700], limit=3)
            tm._rebalance(dl, time.monotonic())
            kept = sorted(round(s.rate) for s in dl.sources.values())
            return kept, want
        kept, want = run(go())
        self.assertEqual(kept, [500, 700, 900])         # ficaram as 3 mais rápidas
        self.assertEqual(len(want.penalized), 2)         # as podadas só voltam depois de `slow_penalty`

    def test_under_the_limit_nothing_is_dropped(self):
        async def go():
            tm = self.make()
            _, _, dl = self.setup_download(tm, [10, 20], limit=4)
            tm._rebalance(dl, time.monotonic())
            return len(dl.sources)
        self.assertEqual(run(go()), 2)

    def test_default_allows_many_sources_and_speed_is_remembered(self):
        self.assertGreaterEqual(TransferConfig().max_sources, 8)
        tm = self.make()
        tm._remember_speed("a" * 64, 100.0)
        tm._remember_speed("b" * 64, 900.0)
        from sharing.transfer import _Want
        want = _Want("cd" * 32, True)
        for pid in ("a" * 64, "b" * 64, "c" * 64):
            want.seeds[pid] = {"hints": [], "until": time.monotonic() + 100}
        order = [c[0] for c in tm._ranked_candidates(want, None, time.monotonic())]
        self.assertEqual(order[0], "b" * 64)             # a mais rápida conhecida primeiro
        self.assertEqual(order[-1], "a" * 64)            # a conhecidamente lenta por último
        tm._remember_speed("z" * 64, 0)                  # medida inválida é ignorada
        self.assertNotIn("z" * 64, tm._speeds)

    def test_tick_sleeps_without_work(self):
        async def go():
            tm = self.make()
            task = asyncio.ensure_future(tm._tick_wait())
            await asyncio.sleep(0.1)
            idle = not task.done()                      # sem pedidos nem downloads: dorme até alguém pedir
            tm._poke()
            await asyncio.wait_for(task, 1)
            return idle
        self.assertTrue(run(go()))


class FastSearchTests(SearchNetCase):

    def test_search_finishes_before_the_window_when_replies_stop(self):
        cfg = SearchConfig(window=5.0, own_rate=50, own_burst=50, min_wait=0.2, quiet_gap=0.3)
        a, b = self.chain(2, search=cfg)
        self.assertTrue(self.knows_everyone([a, b]))
        _, h = self.publish(b, title="Rapida")
        t0 = time.monotonic()
        res = a.network_search("rapida")
        self.assertEqual(res["total"], 1)
        self.assertLess(time.monotonic() - t0, 3.0)       # janela de 5 s não foi gasta inteira

    def test_empty_search_still_uses_the_window(self):
        cfg = SearchConfig(window=0.8, own_rate=50, own_burst=50)
        a, b = self.chain(2, search=cfg)
        t0 = time.monotonic()
        res = a.network_search("nada-disso")
        self.assertEqual(res["total"], 0)
        self.assertGreaterEqual(time.monotonic() - t0, 0.7)

    def test_seed_sets_count_holders_not_downloads(self):
        a, b, c = self.chain(3)
        self.assertTrue(self.knows_everyone([a, b, c]))
        data, h = self.publish(c, title="Contada")
        b.store.put(data)                                 # B também tem o arquivo
        a.refresh_seeds([h], window=1.5)
        ids = a.seed_sets([h])[h]
        self.assertEqual(ids, {b.node_id, c.node_id})     # consulta por hash: quem tem responde E repassa
        self.assertEqual(b.seed_sets([h])[h] & {b.node_id}, {b.node_id})   # B é semente de si mesmo

    def test_wanted_download_gets_first_seed_during_search(self):
        a, b, c = self.chain(3)
        self.assertTrue(self.knows_everyone([a, b, c]))
        data, h = self.publish(c, title="Baixavel")
        self.assertEqual(a.request(h), "queued")
        self.assertTrue(wait_for(lambda: a.store.has(h), 15))


class KeepaliveTests(SearchNetCase):

    def test_defaults_are_one_minute(self):
        from sharing.node import NodeConfig
        cfg = NodeConfig()
        self.assertEqual(cfg.ping_interval, 60.0)
        self.assertGreater(cfg.ping_timeout, 2 * cfg.ping_interval)

    def test_idle_connections_are_pinged_and_stay_alive(self):
        a, b = self.chain(2, ping_interval=0.3, ping_timeout=3.0)
        time.sleep(1.5)
        self.assertEqual(len(a.peers()), 1)
        self.assertEqual(len(b.peers()), 1)

    def test_silent_connection_is_dropped(self):
        a, b = self.chain(2, ping_interval=0.2, ping_timeout=0.7)
        # `b` deixa de responder: o laço de keepalive dele para; `a` precisa derrubar a conexão sozinho
        b._loop.call_soon_threadsafe(b._keepalive_task.cancel)
        orig = b._handle_frame

        async def mute(conn, data):
            if b"ping" in data:
                return
            return await orig(conn, data)
        b._handle_frame = mute
        a._handle_frame_orig = a._handle_frame
        self.assertTrue(wait_for(lambda: len(a.peers()) == 0, 10))


class PersistenceTests(unittest.TestCase):

    def service(self, d):
        return ShareService(os.path.join(d, "p"), identity=NodeIdentity.generate(), use_instance_lock=True)

    def test_background_handover_does_not_require_autostart(self):
        with tempfile.TemporaryDirectory() as d:
            svc = self.service(d)
            svc.settings.consent_given = svc.settings.network_enabled = True
            svc.settings.autostart_registered = False        # registro do Windows recusado/indisponível
            spawned = []
            original = winsetup.spawn_background_module
            winsetup.spawn_background_module = lambda: spawned.append(1) or True
            try:
                self.assertTrue(svc.spawn_background_module())
                svc.settings.network_enabled = False
                self.assertFalse(svc.spawn_background_module())
            finally:
                winsetup.spawn_background_module = original
            self.assertEqual(len(spawned), 1)

    def test_settings_watch_rereads_only_when_file_changes(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, SETTINGS_FILENAME)
            watch = background._SettingsWatch(d)
            self.assertFalse(watch.should_run())
            ShareSettings(consent_given=True, network_enabled=True).save(path)
            self.assertTrue(watch.should_run())
            calls = []
            original = background.should_run
            background.should_run = lambda cd: calls.append(1) or original(cd)
            try:
                for _ in range(5):
                    watch.should_run()
            finally:
                background.should_run = original
            self.assertEqual(calls, [])                      # arquivo não mudou: nada relido
            time.sleep(0.01)
            ShareSettings(consent_given=True, network_enabled=False).save(path)
            self.assertFalse(watch.should_run())

    def test_background_retries_when_network_fails_to_start(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = os.path.join(d, "p")
            os.makedirs(cfg)
            ShareSettings(consent_given=True, network_enabled=True).save(os.path.join(cfg, SETTINGS_FILENAME))
            attempts = []
            from sharing.errors import ShareError

            class Boom:
                def __init__(self, *_a, **_k):
                    attempts.append(1)

                def start_network(self):
                    raise ShareError("porta ocupada")

                def shutdown(self):
                    pass
            original, orig_retry = background.ShareService, background.RETRY_MIN_SECONDS
            background.ShareService = Boom
            clock = [0.0]
            real_monotonic = time.monotonic
            background.time.monotonic = lambda: clock[0]

            def fake_sleep(_s):
                clock[0] += 20.0
            try:
                code = background.run_background(cfg, max_seconds=100, sleep=fake_sleep)
            finally:
                background.time.monotonic = real_monotonic
                background.ShareService = original
            self.assertEqual(code, 0)
            self.assertGreaterEqual(len(attempts), 2)        # não desistiu na primeira falha


if __name__ == "__main__":
    unittest.main()
