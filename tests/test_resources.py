"""Testes da Fase 9: limites de recursos (configuração salva, limite de download, cota com limpeza)."""

import json
import os
import tempfile
import time
import unittest

from sharing import package as pkg
from sharing.errors import ShareError
from sharing.identity import NodeIdentity
from sharing.resources import (
    FIELDS, MAX_RATE_BPS, MIN_RATE_BPS, MIN_STORE_BYTES, ResourceSettings, clean_value,
)
from sharing.store import USAGE_FILENAME, USAGE_TOUCH_INTERVAL, ContentStore
from sharing.transfer import CHUNK_SIZE, TransferConfig
from tests.test_service import ServiceCase
from tests.test_transfer import (
    TransferTestCase, make_pkg, sample_project, tcfg, wait_for,
)


def make_pkg_by(identity, circles=1, title=None):
    """Pacote assinado por `identity` (para distinguir 'meu' de 'de outro autor')."""
    return pkg.serialize(pkg.build_package(sample_project(circles), identity, title=title))


class FakeClock:
    def __init__(self, start=1_000_000.0):
        self.t = start

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


# ----------------------------------------------------------------------------
class ResourceSettingsTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "resources.json")

    def test_clean_value_clamps_numbers(self):
        self.assertEqual(clean_value("upload_rate_bps", 0), 0)
        self.assertEqual(clean_value("upload_rate_bps", 500), MIN_RATE_BPS)     # >0 mas abaixo do mínimo
        self.assertEqual(clean_value("upload_rate_bps", -5), 0)                 # negativo -> "sem limite"
        self.assertEqual(clean_value("download_rate_bps", 10 ** 15), MAX_RATE_BPS)
        self.assertEqual(clean_value("max_store_bytes", 10), MIN_STORE_BYTES)
        self.assertEqual(clean_value("max_downloads", 99), 10)
        self.assertEqual(clean_value("max_downloads", 0), 1)
        self.assertEqual(clean_value("max_uploads", -3), 1)
        self.assertEqual(clean_value("max_uploads_per_peer", 100), 8)
        self.assertEqual(clean_value("max_uploads", 7.9), 7)                    # float vira int

    def test_clean_value_rejects_wrong_types(self):
        for name, bad in (("max_downloads", True), ("max_downloads", "3"), ("max_downloads", None),
                          ("upload_rate_bps", float("nan")), ("upload_rate_bps", float("inf")),
                          ("auto_evict", 1), ("auto_evict", "sim"), ("inexistente", 1)):
            with self.assertRaises(ShareError, msg=f"{name}={bad!r}"):
                clean_value(name, bad)

    def test_load_missing_corrupt_and_garbage(self):
        self.assertEqual(ResourceSettings.load(self.path).values, {})
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{não é json")
        self.assertEqual(ResourceSettings.load(self.path).values, {})
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump([1, 2], f)
        self.assertEqual(ResourceSettings.load(self.path).values, {})
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"max_downloads": 99, "auto_evict": "x", "upload_rate_bps": "rápido",
                       "max_uploads": 5, "campo_novo": 1}, f)
        loaded = ResourceSettings.load(self.path)
        self.assertEqual(loaded.values, {"max_downloads": 10, "max_uploads": 5})  # inválidos ignorados, faixa ajustada

    def test_save_load_roundtrip_only_explicit(self):
        s = ResourceSettings()
        s.update(upload_rate_bps=200_000, auto_evict=False)
        s.save(self.path)
        with open(self.path, "r", encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"auto_evict": False, "upload_rate_bps": 200_000})
        self.assertEqual(ResourceSettings.load(self.path).values, s.values)

    def test_update_is_atomic(self):
        s = ResourceSettings()
        s.update(max_downloads=4)
        with self.assertRaises(ShareError):
            s.update(max_uploads=9, auto_evict="não")
        self.assertEqual(s.values, {"max_downloads": 4})

    def test_apply_only_touches_explicit_fields(self):
        cfg = TransferConfig(max_downloads=7, max_uploads=9, upload_rate_bps=123456)
        s = ResourceSettings()
        s.update(download_rate_bps=64_000)
        s.apply_to(cfg)
        self.assertEqual(cfg.download_rate_bps, 64_000)
        self.assertEqual((cfg.max_downloads, cfg.max_uploads, cfg.upload_rate_bps), (7, 9, 123456))

    def test_per_peer_never_above_total_uploads(self):
        cfg = TransferConfig()
        s = ResourceSettings()
        s.update(max_uploads=1)
        s.apply_to(cfg)
        self.assertEqual((cfg.max_uploads, cfg.max_uploads_per_peer), (1, 1))

    def test_reset_and_effective(self):
        s = ResourceSettings()
        s.update(max_downloads=5, max_uploads=6)
        s.reset("max_downloads")
        self.assertEqual(s.values, {"max_uploads": 6})
        s.reset()
        self.assertEqual(s.values, {})
        self.assertEqual(set(ResourceSettings.effective(TransferConfig())), set(FIELDS))


# ----------------------------------------------------------------------------
class StoreUsageTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ContentStore(self.tmp.name)
        self.clock = FakeClock()
        self.store._now = self.clock
        self.me = NodeIdentity.generate()
        self.other = NodeIdentity.generate()

    def put(self, circles=1, identity=None, title=None):
        data, h = make_pkg_by(identity or self.other, circles, title or f"p{circles}-{self.clock.t}")
        self.store.put(data)
        self.clock.advance(100)
        return data, h

    def test_put_records_usage_and_get_touches(self):
        _, h1 = self.put(1)
        _, h2 = self.put(2)
        self.assertLess(self.store.last_used(h1), self.store.last_used(h2))
        self.clock.advance(1000)
        self.store.get_bytes(h1)                     # usar o mais antigo o torna o mais recente
        self.assertGreater(self.store.last_used(h1), self.store.last_used(h2))

    def test_touch_false_and_reindex_do_not_count_as_use(self):
        _, h1 = self.put(1)
        before = self.store.last_used(h1)
        self.clock.advance(5000)
        self.store.get_bytes(h1, touch=False)
        self.store.get_package(h1, touch=False)
        self.store.reindex()
        self.assertEqual(self.store.last_used(h1), before)

    def test_touch_is_throttled(self):
        _, h = self.put(1)
        first = self.store.last_used(h)
        self.clock.t = first + USAGE_TOUCH_INTERVAL / 2
        self.store.touch(h)
        self.assertEqual(self.store.last_used(h), first)       # recente demais: não regrava
        self.clock.t = first + USAGE_TOUCH_INTERVAL * 2
        self.store.touch(h)
        self.assertGreater(self.store.last_used(h), first)

    def test_evictable_order_and_exclusions(self):
        d1, h1 = self.put(1)
        d2, h2 = self.put(2)
        d3, h3 = self.put(3)
        _, hm = self.put(4, identity=self.me)
        self.store.pin(h2)
        got = [e["hash"] for e in self.store.evictable(keep_author=self.me.author_uuid)]
        self.assertEqual(got, [h1, h3])                       # o meu e o fixado ficam de fora; mais antigo primeiro
        got = [e["hash"] for e in self.store.evictable(keep_author=self.me.author_uuid, exclude=(h1,))]
        self.assertEqual(got, [h3])
        self.assertIn(hm, [e["hash"] for e in self.store.evictable()])   # sem keep_author, o meu também seria removível

    def test_evict_for_removes_oldest_first_and_only_enough(self):
        d1, h1 = self.put(1)
        d2, h2 = self.put(2)
        d3, h3 = self.put(3)
        removed = self.store.evict_for(len(d1) + 1, keep_author=self.me.author_uuid)
        self.assertEqual([r["hash"] for r in removed], [h1, h2])    # h1 sozinho não bastava
        self.assertFalse(self.store.has(h1))
        self.assertFalse(self.store.has(h2))
        self.assertTrue(self.store.has(h3))
        self.assertEqual({e["content_hash"] for e in self.store.list_entries()}, {h3})

    def test_evict_for_is_all_or_nothing_unless_partial(self):
        d1, h1 = self.put(1)
        d2, h2 = self.put(2)
        _, hm = self.put(30, identity=self.me)
        need = len(d1) + len(d2) + 1                         # mais do que o removível
        self.assertEqual(self.store.evict_for(need, keep_author=self.me.author_uuid), [])
        self.assertTrue(self.store.has(h1) and self.store.has(h2))
        removed = self.store.evict_for(need, keep_author=self.me.author_uuid, partial=True)
        self.assertEqual({r["hash"] for r in removed}, {h1, h2})
        self.assertTrue(self.store.has(hm))
        self.assertEqual(self.store.evict_for(0), [])
        self.assertEqual(self.store.evict_for(-5), [])

    def test_pin_and_unpin(self):
        _, h = self.put(1)
        self.assertFalse(self.store.is_pinned(h))
        self.store.pin(h)
        self.assertTrue(self.store.is_pinned(h))
        self.assertEqual(self.store.evict_for(1), [])
        self.store.pin(h, False)
        self.assertFalse(self.store.is_pinned(h))
        with self.assertRaises(ShareError):
            self.store.pin("a" * 64)
        with self.assertRaises(ShareError):
            self.store.pin("xyz")

    def test_remove_drops_usage_entry(self):
        _, h = self.put(1)
        self.store.pin(h)
        self.store.remove(h)
        with open(self.store.usage_path, "r", encoding="utf-8") as f:
            self.assertNotIn(h, json.load(f))

    def test_corrupt_usage_file_is_ignored(self):
        d, h = self.put(1)
        with open(os.path.join(self.tmp.name, USAGE_FILENAME), "w", encoding="utf-8") as f:
            f.write("lixo{")
        self.assertTrue(self.store.last_used(h) > 0)         # cai para a data do arquivo
        self.assertEqual([e["hash"] for e in self.store.evictable()], [h])
        self.store.get_bytes(h)                               # e se recupera ao gravar de novo
        self.store.touch(h)

    def test_bytes_by_ownership(self):
        d1, h1 = self.put(1)
        d2, h2 = self.put(2)
        dm, hm = self.put(3, identity=self.me)
        self.store.pin(h2)
        own, pinned, evictable = self.store.bytes_by_ownership(self.me.author_uuid)
        self.assertEqual((own, pinned, evictable), (len(dm), len(d2), len(d1)))
        self.assertEqual(own + pinned + evictable, self.store.total_bytes())


# ----------------------------------------------------------------------------
class DownloadRateTests(TransferTestCase):

    def test_download_rate_limit_slows_transfer(self):
        a = self.make_node()
        b = self.make_node(tcfg(download_rate_bps=60_000))
        data, h = self.seed(a, circles=900)
        blocks = -(-len(data) // CHUNK_SIZE)
        self.assertGreaterEqual(blocks, 3)
        self.link(b, a)
        self.assertTrue(wait_for(lambda: b.providers(h)))
        t0 = time.monotonic()
        self.assertTrue(b.fetch(h, timeout=20))
        elapsed = time.monotonic() - t0
        self.assertGreater(elapsed, (blocks - 1) * CHUNK_SIZE / 60_000 * 0.8)   # média respeitada
        self.assertEqual(b.store.get_bytes(h), data)

    def test_unlimited_is_faster_than_limited(self):
        a = self.make_node()
        data, h = self.seed(a, circles=900)
        fast, slow = self.make_node(), self.make_node(tcfg(download_rate_bps=40_000))
        for node in (fast, slow):
            self.link(node, a)
            self.assertTrue(wait_for(lambda: node.providers(h)))
        t0 = time.monotonic()
        self.assertTrue(fast.fetch(h, timeout=20))
        t_fast = time.monotonic() - t0
        t0 = time.monotonic()
        self.assertTrue(slow.fetch(h, timeout=20))
        self.assertGreater(time.monotonic() - t0, t_fast + 0.5)

    def test_wait_caused_by_our_own_limit_is_not_a_timeout(self):
        # intervalo entre blocos (~1,6 s) maior que o "tempo esgotado" (1 s): a espera é nossa, não do par
        a = self.make_node()
        b = self.make_node(tcfg(download_rate_bps=20_000, transfer_timeout=1.0))
        data, h = self.seed(a, circles=900)
        self.link(b, a)
        self.assertTrue(wait_for(lambda: b.providers(h)))
        self.assertTrue(b.fetch(h, timeout=25))
        self.assertEqual(b.store.get_bytes(h), data)
        self.assertEqual(b.rec.of("transfer_failed"), [])

    def test_rate_can_be_lifted_at_runtime(self):
        a = self.make_node()
        b = self.make_node(tcfg(download_rate_bps=MIN_RATE_BPS))   # 1 KiB/s: praticamente parado
        data, h = self.seed(a, circles=900)
        self.link(b, a)
        self.assertTrue(wait_for(lambda: b.providers(h)))
        b.request(h)
        time.sleep(0.5)
        self.assertFalse(b.store.has(h))
        b.transfer_config.download_rate_bps = 0
        # o temporizador atual ainda pode demorar até ~32 s; sem limite o resto sai assim que ele disparar
        # ou no próximo ciclo do agendador (os pedidos novos não esperam mais)
        self.assertTrue(wait_for(lambda: b.store.has(h), timeout=40))
        self.assertEqual(b.store.get_bytes(h), data)


# ----------------------------------------------------------------------------
class QuotaEvictionTests(TransferTestCase):

    def setUp(self):
        super().setUp()
        self.clock = FakeClock()

    def holder(self, transfer):
        node = self.make_node(transfer)
        node.store._now = self.clock
        return node

    def test_quota_evicts_least_recently_used_of_others(self):
        a = self.make_node()
        new_data, new_h = self.seed(a, circles=60)
        b = self.holder(tcfg())
        old1, h1 = make_pkg(40, title="velho 1")
        old2, h2 = make_pkg(40, title="velho 2")
        b.store.put(old1)
        self.clock.advance(100)
        b.store.put(old2)
        self.clock.advance(100)
        b.store.get_bytes(h1)                                  # h1 foi usado depois: h2 é o menos usado
        quota = len(new_data) + len(old1) + 10                 # cabe o novo + UM dos antigos
        b.transfer_config.max_store_bytes = quota
        self.link(b, a)
        self.assertTrue(wait_for(lambda: b.providers(new_h)))
        self.assertTrue(b.fetch(new_h, timeout=8))
        self.assertTrue(b.store.has(new_h))
        self.assertTrue(b.store.has(h1))
        self.assertFalse(b.store.has(h2))
        self.assertLessEqual(b.store.total_bytes(), quota)
        ev = b.rec.of("store_evicted")
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["hashes"], [h2])
        self.assertEqual(ev[0]["freed"], len(old2))

    def test_evicted_package_is_unannounced_to_peers(self):
        a = self.make_node()
        new_data, new_h = self.seed(a, circles=60)
        b = self.holder(tcfg())
        old, h_old = make_pkg(40)
        b.store.put(old)
        b.transfer_config.max_store_bytes = len(new_data) + 10
        self.link(b, a)
        self.assertTrue(wait_for(lambda: a.providers(h_old) == [b.node_id]))   # a sabe que b tem o velho
        self.assertTrue(wait_for(lambda: b.providers(new_h)))
        self.assertTrue(b.fetch(new_h, timeout=8))
        self.assertTrue(wait_for(lambda: a.providers(h_old) == []))            # b avisou "gone"

    def test_own_packages_are_never_evicted(self):
        a = self.make_node()
        new_data, new_h = self.seed(a, circles=60)
        b = self.holder(tcfg())
        mine, h_mine = make_pkg_by(b.identity, 40, "meu")
        b.store.put(mine)
        b.transfer_config.max_store_bytes = len(mine) + 10      # só o meu cabe
        self.link(b, a)
        self.assertTrue(wait_for(lambda: b.providers(new_h)))
        with self.assertRaises(ShareError) as ctx:
            b.fetch(new_h, timeout=4)
        self.assertIn("Cota", str(ctx.exception))
        self.assertTrue(b.store.has(h_mine))
        self.assertFalse(b.store.has(new_h))
        self.assertEqual(b.rec.of("store_evicted"), [])

    def test_pinned_packages_are_never_evicted(self):
        a = self.make_node()
        new_data, new_h = self.seed(a, circles=60)
        b = self.holder(tcfg())
        old, h_old = make_pkg(40)
        b.store.put(old)
        b.store.pin(h_old)
        b.transfer_config.max_store_bytes = len(old) + 10
        self.link(b, a)
        self.assertTrue(wait_for(lambda: b.providers(new_h)))
        with self.assertRaises(ShareError):
            b.fetch(new_h, timeout=4)
        self.assertTrue(b.store.has(h_old))

    def test_auto_evict_off_keeps_old_behavior(self):
        a = self.make_node()
        new_data, new_h = self.seed(a, circles=60)
        b = self.holder(tcfg(auto_evict=False))
        old, h_old = make_pkg(40)
        b.store.put(old)
        b.transfer_config.max_store_bytes = len(old) + 10
        self.link(b, a)
        self.assertTrue(wait_for(lambda: b.providers(new_h)))
        with self.assertRaises(ShareError) as ctx:
            b.fetch(new_h, timeout=4)
        self.assertIn("Cota", str(ctx.exception))
        self.assertTrue(b.store.has(h_old))

    def test_nothing_is_evicted_if_it_still_would_not_fit(self):
        a = self.make_node()
        new_data, new_h = self.seed(a, circles=200)
        b = self.holder(tcfg())
        small, h_small = make_pkg(2)
        b.store.put(small)
        b.transfer_config.max_store_bytes = len(new_data) - 100   # nem vazio o novo caberia
        self.link(b, a)
        self.assertTrue(wait_for(lambda: b.providers(new_h)))
        with self.assertRaises(ShareError):
            b.fetch(new_h, timeout=4)
        self.assertTrue(b.store.has(h_small))                    # não apagou à toa

    def test_enforce_quota_after_lowering_it(self):
        b = self.holder(tcfg())
        datas = []
        for i in range(4):
            d, h = make_pkg(10 + i, title=f"p{i}")
            b.store.put(d)
            datas.append((d, h))
            self.clock.advance(100)
        mine, h_mine = make_pkg_by(b.identity, 10, "meu")
        b.store.put(mine)
        total = b.store.total_bytes()
        self.assertEqual(b.enforce_quota(), [])                   # sem cota: nada a fazer
        b.transfer_config.max_store_bytes = total - len(datas[0][0]) - 1
        removed = b.enforce_quota()
        self.assertEqual([r["hash"] for r in removed], [datas[0][1], datas[1][1]])   # os mais antigos
        self.assertTrue(b.store.has(h_mine))
        self.assertLessEqual(b.store.total_bytes(), b.transfer_config.max_store_bytes)

    def test_enforce_quota_stops_when_only_own_is_left(self):
        b = self.holder(tcfg())
        d, h = make_pkg(10)
        b.store.put(d)
        mine, h_mine = make_pkg_by(b.identity, 30, "meu")
        b.store.put(mine)
        b.transfer_config.max_store_bytes = MIN_STORE_BYTES        # cota maior que tudo -> nada a fazer
        self.assertEqual(b.enforce_quota(), [])
        b.transfer_config.max_store_bytes = 10                     # cota absurda, abaixo do que é meu
        removed = b.enforce_quota()
        self.assertEqual([r["hash"] for r in removed], [h])
        self.assertTrue(b.store.has(h_mine))                       # o meu continua, mesmo acima da cota


# ----------------------------------------------------------------------------
class ServiceResourcesTests(ServiceCase):

    def test_update_applies_live_and_persists(self):
        svc = self.service()
        limits = svc.update_resources(upload_rate_bps=200_000, max_downloads=5, auto_evict=False)
        self.assertEqual(limits["upload_rate_bps"], 200_000)
        self.assertEqual(svc.node.transfer_config.max_downloads, 5)
        self.assertFalse(svc.node.transfer_config.auto_evict)
        with open(svc.resources_path, "r", encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"auto_evict": False, "max_downloads": 5, "upload_rate_bps": 200_000})
        svc2 = self.service()                                      # mesma pasta, outro serviço
        self.assertEqual(svc2.resource_limits()["max_downloads"], 5)
        self.assertEqual(svc2.node.transfer_config.upload_rate_bps, 200_000)

    def test_update_with_network_running_changes_running_node(self):
        svc = self.service()
        svc.start_network()
        self.assertTrue(svc.network_running)
        svc.update_resources(download_rate_bps=80_000, max_uploads=2)
        self.assertEqual(svc.node.transfer_config.download_rate_bps, 80_000)
        self.assertEqual(svc.node.transfer_config.max_uploads, 2)
        svc.stop_network()                                         # o nó novo nasce com os mesmos limites
        self.assertEqual(svc.node.transfer_config.download_rate_bps, 80_000)

    def test_invalid_values_change_nothing(self):
        svc = self.service()
        with self.assertRaises(ShareError):
            svc.update_resources(max_downloads=4, auto_evict="talvez")
        self.assertFalse(os.path.exists(svc.resources_path))
        self.assertNotEqual(svc.node.transfer_config.max_downloads, 4)

    def test_out_of_range_values_are_clamped(self):
        svc = self.service()
        limits = svc.update_resources(max_downloads=500, upload_rate_bps=10, max_store_bytes=5)
        self.assertEqual(limits["max_downloads"], 10)
        self.assertEqual(limits["upload_rate_bps"], MIN_RATE_BPS)
        self.assertEqual(limits["max_store_bytes"], MIN_STORE_BYTES)

    def test_untouched_fields_keep_factory_config(self):
        from sharing.node import NodeConfig

        def factory():
            return NodeConfig(listen_host="127.0.0.1", listen_port=0, discovery=False, allow_private_addresses=True,
                              transfer=TransferConfig(max_downloads=7, upload_rate_bps=12345))

        svc = self.service(node_config_factory=factory)
        svc.update_resources(max_uploads=3)
        self.assertEqual(svc.node.transfer_config.max_downloads, 7)
        self.assertEqual(svc.node.transfer_config.upload_rate_bps, 12345)
        self.assertEqual(svc.node.transfer_config.max_uploads, 3)

    def test_reset_resources(self):
        svc = self.service()
        default = svc.resource_limits()
        svc.update_resources(max_downloads=2, upload_rate_bps=50_000)
        limits = svc.reset_resources()
        self.assertEqual(limits, default)                           # o nó atual já volta ao padrão
        self.assertEqual(svc.node.transfer_config.max_downloads, default["max_downloads"])
        self.assertEqual(svc.resources.values, {})
        self.assertEqual(self.service().resources.values, {})       # e o arquivo não guarda mais nada
        self.assertEqual(self.service().resource_limits(), default)

    def test_usage_breakdown(self):
        svc = self.service()
        mine = svc.publish(sample_project(), title="Meu projeto")
        other, h_other = make_pkg(5)
        svc.store.put(other)
        pinned, h_pin = make_pkg(7)
        svc.store.put(pinned)
        svc.pin(h_pin)
        usage = svc.resource_usage()
        self.assertEqual(usage["own_bytes"], mine["size"])
        self.assertEqual(usage["pinned_bytes"], len(pinned))
        self.assertEqual(usage["evictable_bytes"], len(other))
        self.assertEqual(usage["storage_bytes"], mine["size"] + len(pinned) + len(other))
        self.assertEqual(usage["quota_bytes"], 0)
        self.assertFalse(usage["over_quota"])
        self.assertEqual((usage["downloads"], usage["uploads"]), (0, 0))
        self.assertTrue(svc.is_pinned(h_pin))
        svc.pin(h_pin, False)
        self.assertFalse(svc.is_pinned(h_pin))
        with self.assertRaises(ShareError):
            svc.pin("curto")

    def test_enforce_quota_through_service(self):
        svc = self.service()
        mine = svc.publish(sample_project(), title="Meu projeto")
        hashes = []
        for i in range(3):
            d, h = make_pkg(5 + i, title=f"alheio {i}")
            svc.store.put(d)
            hashes.append(h)
            time.sleep(0.01)
        svc.update_resources(max_store_bytes=MIN_STORE_BYTES)
        self.assertEqual(svc.enforce_quota(), [])                 # cabe tudo
        self.assertFalse(svc.resource_usage()["over_quota"])
        svc.node.transfer_config.max_store_bytes = mine["size"] + 1   # só o meu cabe
        self.assertTrue(svc.resource_usage()["over_quota"])
        removed = svc.enforce_quota()
        self.assertEqual({r["hash"] for r in removed}, set(hashes))
        self.assertTrue(svc.store.has(mine["hash"]))
        self.assertFalse(svc.resource_usage()["over_quota"])


if __name__ == "__main__":
    unittest.main()
