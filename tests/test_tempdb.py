"""Fase 18 — banco de dados temporário: registro binário de buscas, tamanho pelo disco, ciclo diário, popularidade."""

import os
import shutil
import sys
import tempfile
import time
import unittest
from collections import namedtuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sharing import tempdb as T  # noqa: E402
from sharing.errors import ShareError  # noqa: E402
from sharing.store import ContentStore  # noqa: E402
from tests.test_catalog import make_meta_pkg  # noqa: E402

Usage = namedtuple("Usage", "total used free")
DAY = 86400.0
NOW = 1_800_000_000.0           # instante fixo dos testes


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


# --------------------------------------------------------------------------
class NormalizeTests(unittest.TestCase):

    def test_same_type_same_key(self):
        a = T.normalize_term("Samsung A06")
        self.assertEqual(a, "a06 samsung")
        self.assertEqual(T.normalize_term("a06   SAMSUNG"), a)
        self.assertEqual(T.normalize_term("", "Samsung", "A06"), a)
        self.assertEqual(T.normalize_term("Câmera Protegída"), "camera protegida")

    def test_nothing_useful(self):
        for args in (("",), ("  ",), ("!!",), ("a",), (None,)):
            self.assertIsNone(T.normalize_term(*args))
        self.assertIsNone(T.normalize_term("a b c d e f g h"))      # tokens demais

    def test_src_id(self):
        self.assertEqual(T.src_id(None), 0)
        self.assertNotEqual(T.src_id("abc"), 0)
        self.assertEqual(T.src_id("abc"), T.src_id("abc"))


# --------------------------------------------------------------------------
class SettingsTests(unittest.TestCase):

    def test_percent_never_below_five(self):
        s = T.TempDbSettings(disk_percent=1.0).normalize()
        self.assertEqual(s.disk_percent, 5.0)
        self.assertEqual(T.TempDbSettings(disk_percent=-3).normalize().disk_percent, 5.0)
        self.assertEqual(T.TempDbSettings(disk_percent=12.5).normalize().disk_percent, 12.5)
        self.assertEqual(T.TempDbSettings(disk_percent=999).normalize().disk_percent, T.MAX_PERCENT)

    def test_bad_types_fall_back_to_defaults(self):
        s = T.TempDbSettings(disk_percent="muito", max_log_bytes=True, top_per_search=None,
                             half_life_days=float("nan")).normalize()
        self.assertEqual((s.disk_percent, s.max_log_bytes, s.top_per_search, s.half_life_days),
                         (5.0, 50 * T.MIB, 3, 14.0))

    def test_log_limit_is_variable_but_bounded(self):
        self.assertEqual(T.TempDbSettings(max_log_bytes=10 * T.MIB).normalize().max_log_bytes, 10 * T.MIB)
        self.assertEqual(T.TempDbSettings(max_log_bytes=5).normalize().max_log_bytes, T.MIN_LOG_BYTES)

    def test_save_load_and_unknown_field(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.json")
            s = T.TempDbSettings()
            s.update(disk_percent=8, max_log_bytes=20 * T.MIB)
            s.save(path)
            back = T.TempDbSettings.load(path)
            self.assertEqual((back.disk_percent, back.max_log_bytes), (8.0, 20 * T.MIB))
            with self.assertRaises(ShareError):
                back.update(nao_existe=1)
            self.assertEqual(back.disk_percent, 8.0)
            with open(path, "w") as f:
                f.write("{lixo")
            self.assertEqual(T.TempDbSettings.load(path).disk_percent, 5.0)


# --------------------------------------------------------------------------
class SearchLogTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "log.bin")
        self.clock = Clock()

    def open(self, max_bytes=T.DEFAULT_LOG_BYTES):
        return T.SearchLog(self.path, max_bytes, now=self.clock)

    def test_persists_in_binary_and_reloads(self):
        log = self.open()
        self.assertTrue(log.record("a06 samsung", src=1))
        self.assertTrue(log.record("a06 samsung", src=2))
        self.assertTrue(log.record("iphone 13", src=1))
        log.flush()
        with open(self.path, "rb") as f:
            self.assertTrue(f.read().startswith(b"UCDSLOG1"))
        back = self.open()
        self.assertEqual(back.term_count(), 2)
        self.assertEqual(back.event_count(), 3)
        scores = back.scores(NOW, 14)
        self.assertTrue(1.9 < scores["a06 samsung"] <= 2.0)

    def test_same_origin_counts_once_per_day_per_type(self):
        log = self.open()
        self.assertTrue(log.record("a06 samsung", src=7))
        self.assertFalse(log.record("a06 samsung", src=7))
        self.clock.t += DAY
        self.assertTrue(log.record("a06 samsung", src=7))      # outro dia conta de novo
        log.flush()
        self.assertEqual(self.open().event_count(), 2)

    def test_origin_cannot_flood_distinct_types(self):
        log = self.open()
        ok = sum(log.record(f"tipo{n} modelo", src=9) for n in range(100))
        self.assertEqual(ok, T.MAX_TERMS_PER_SRC_DAY)
        self.assertTrue(log.record("tipo0 modelo", src=10))     # outra origem segue livre

    def test_rejects_absurd_timestamps(self):
        log = self.open()
        self.assertFalse(log.record("a06 samsung", src=1, ts=NOW + 10 * DAY))
        self.assertFalse(log.record("a06 samsung", src=1, ts=NOW - 400 * DAY))
        self.assertFalse(log.record("", src=1))

    def test_truncated_tail_is_healed(self):
        log = self.open()
        for n in range(5):
            log.record("a06 samsung", src=n + 1)
        log.flush()
        size = os.path.getsize(self.path)
        with open(self.path, "ab") as f:
            f.write(b"E\x01\x02")                                # registro incompleto (queda de luz)
        back = self.open()
        self.assertEqual(back.event_count(), 5)
        self.assertEqual(os.path.getsize(self.path), size)       # a ponta ruim foi cortada
        back.record("a06 samsung", src=99)
        back.flush()
        self.assertEqual(self.open().event_count(), 6)

    def test_corrupted_record_stops_reading_but_keeps_what_came_before(self):
        log = self.open()
        for n in range(4):
            log.record("a06 samsung", src=n + 1)
        log.flush()
        with open(self.path, "rb") as f:
            data = bytearray(f.read())
        data[-3] ^= 0xFF                                          # estraga o CRC do último registro
        with open(self.path, "wb") as f:
            f.write(bytes(data))
        self.assertEqual(self.open().event_count(), 3)

    def test_garbage_file_starts_over(self):
        with open(self.path, "wb") as f:
            f.write(b"isto nao e um registro")
        log = self.open()
        self.assertEqual(log.term_count(), 0)
        log.record("a06 samsung", src=1)
        log.flush()
        self.assertEqual(self.open().event_count(), 1)

    def test_popularity_decays_with_time(self):
        log = self.open()
        log.record("velho modelo", src=1, ts=NOW - 60 * DAY)
        log.record("novo modelo", src=1)
        s = log.scores(NOW, 14)
        self.assertGreater(s["novo modelo"], 0.9)
        self.assertLess(s["velho modelo"], 0.1)

    def test_many_old_requests_lose_to_few_recent(self):
        log = self.open()
        for n in range(20):
            log.record("antigo modelo", src=n + 1, ts=NOW - 70 * DAY)
        for n in range(3):
            log.record("atual modelo", src=n + 1)
        s = log.scores(NOW, 14)
        self.assertGreater(s["atual modelo"], s["antigo modelo"])

    def test_compaction_forgets_unpopular_and_old_and_keeps_popular(self):
        log = self.open()
        for n in range(10):
            log.record("popular modelo", src=n + 1)
        log.record("esquecido modelo", src=1, ts=NOW - 80 * DAY)
        log.flush()
        forgotten = log.compact(NOW, min_score=0.3, half_life_days=14)
        self.assertEqual(forgotten, 1)
        back = self.open()
        self.assertEqual(back.term_count(), 1)
        self.assertIn("popular modelo", back.scores(NOW, 14))
        self.assertGreater(back.scores(NOW, 14)["popular modelo"], 9)

    def test_compaction_turns_old_days_into_counts_and_shrinks(self):
        log = self.open()
        for d in range(1, 20):
            for n in range(40):
                log.record("popular modelo", src=n + 1, ts=NOW - d * DAY)
        log.flush()
        before = os.path.getsize(self.path)
        before_score = log.scores(NOW, 14)["popular modelo"]
        log.compact(NOW, min_score=0.01, half_life_days=14)
        self.assertLess(os.path.getsize(self.path), before / 5)
        back = self.open()
        self.assertAlmostEqual(back.scores(NOW, 14)["popular modelo"], before_score, places=3)

    def test_size_limit_is_enforced_by_dropping_least_popular(self):
        log = self.open(max_bytes=4096)
        for t in range(150):
            for n in range(t % 5 + 1):
                log.record(f"tipo{t:03d} modelo", src=1000 * t + n + 1)
        log.flush()
        self.assertTrue(log.needs_compaction() or log.size_bytes() <= 4096)
        log.compact(NOW, min_score=0.01, half_life_days=14)
        self.assertLessEqual(os.path.getsize(self.path), 4096)
        self.assertGreater(self.open().term_count(), 0)

    def test_hostile_term_list_is_bounded(self):
        log = self.open()
        old = T.MAX_TERMS
        T.MAX_TERMS = 10
        try:
            ok = sum(log.record(f"x{n} yy", src=n + 1) for n in range(50))
        finally:
            T.MAX_TERMS = old
        self.assertEqual(ok, 10)


# --------------------------------------------------------------------------
class FakeNet:
    """Rede de mentira: {tipo: [(hash, bytes), ...]} do melhor ao pior. Grava no store ao 'baixar'."""

    def __init__(self, store):
        self.store = store
        self.catalog = {}          # tipo -> [(hash, data, title)]
        self.fetched = []
        self.searched = []
        self.up = True
        self.fail_search = False
        self.blocked = set()
        self.evicted = []
        self.data = {}
        self.seeds = 99            # nós online servindo cada arquivo (a busca real informa isto em `seeds`)

    def add(self, term, title, brand="Samsung", model="A06"):
        data, h, _package = make_meta_pkg(title=title, brand=brand, model=model)
        self.catalog.setdefault(term, []).append((h, data, title))
        self.data[h] = (data, title, brand, model)
        return h

    # --- host
    def running(self):
        return self.up

    def search_top(self, term, n):
        self.searched.append(term)
        if self.fail_search:
            raise ShareError("sem rede")
        return [{"hash": h, "size": len(d), "title": t, "seeds": self.seeds} for h, d, t in self.catalog.get(term, [])][:n]

    def fetch(self, h, timeout):
        self.fetched.append(h)
        self.store.put(self.data[h][0])
        return True

    def after_evict(self, entries):
        self.evicted.extend(e["hash"] for e in entries)

    def describe(self, h):
        if h in self.data:
            _d, title, brand, model = self.data[h]
            return {"title": title, "brand": brand, "model": model}
        return None

    def is_blocked(self, h):
        return h in self.blocked


class TempDbCase(unittest.TestCase):
    FREE = 100 * T.GIB

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = Clock()
        self.store = ContentStore(os.path.join(self.tmp.name, "store"))
        self.net = FakeNet(self.store)
        self.free = self.FREE
        self.db = self.make()

    def make(self, **settings):
        host = T.TempDbHost(network_running=self.net.running, search_top=self.net.search_top,
                            fetch=self.net.fetch, after_evict=self.net.after_evict,
                            describe=self.net.describe, is_blocked=self.net.is_blocked)
        db = T.TempDb(self.tmp.name, self.store, host=host, now=self.clock,
                      disk_usage=lambda _p: Usage(self.free * 4, self.free * 3, self.free),
                      startup_delay=0.0, tick=0.05, pace=0.0,
                      settings=T.TempDbSettings(reserve_free_bytes=0, **settings).normalize())
        return db

    def popular(self, term, requesters):
        for n in range(requesters):
            self.db.log.record(term, src=hash((term, n)) & 0xFFFFFF or 1)


# --------------------------------------------------------------------------
class CapacityTests(TempDbCase):

    def test_capacity_is_percent_of_free_space(self):
        self.assertEqual(self.db.compute_capacity(), int(self.FREE * 0.05))
        self.db.update_settings(disk_percent=10)
        self.assertEqual(self.db.compute_capacity(), int(self.FREE * 0.10))

    def test_percent_below_five_is_raised_to_five(self):
        self.db.update_settings(disk_percent=1)
        self.assertEqual(self.db.settings.disk_percent, 5.0)
        self.assertEqual(self.db.compute_capacity(), int(self.FREE * 0.05))

    def test_current_cache_size_is_discounted_so_capacity_is_stable(self):
        before = self.db.compute_capacity()     # banco vazio
        h = self.net.add("a06 samsung", "A")
        self.net.fetch(h, 1)
        self.db.items[h] = {"terms": {"a06 samsung": 0}, "size": 1, "added": NOW}
        self.free -= self.store.size_of(h)      # o disco perdeu justamente o que o banco ocupa
        self.assertAlmostEqual(self.db.compute_capacity(), before, delta=2)

    def test_reserve_keeps_disk_from_filling(self):
        self.db.update_settings(reserve_free_bytes=int(self.FREE * 0.99))
        self.assertEqual(self.db.compute_capacity(), int(self.FREE * 0.01))
        self.db.update_settings(reserve_free_bytes=self.FREE * 2)
        self.assertEqual(self.db.compute_capacity(), 0)

    def test_resize_runs_and_is_recorded(self):
        cap = self.db.resize()
        self.assertEqual(cap, int(self.FREE * 0.05))
        self.assertEqual(self.db.status()["capacity_bytes"], cap)
        self.assertEqual(self.db.status()["capacity_at"], NOW)

    def test_shrinking_capacity_evicts_least_popular_first(self):
        self.free = 10_000
        ha, hb = self.net.add("pop modelo", "A"), self.net.add("raro modelo", "B")
        self.popular("pop modelo", 10)
        self.popular("raro modelo", 1)
        self.db.resize()
        for h, t in ((ha, "pop modelo"), (hb, "raro modelo")):
            self.net.fetch(h, 1)
            self.db.items[h] = {"terms": {t: 0}, "size": self.store.size_of(h), "added": NOW}
        self.free = 0 + self.store.size_of(ha) * 20 // 1          # capacidade nova = 5% -> cabe só 1
        need = max(self.store.size_of(ha), self.store.size_of(hb))
        self.free = need * 20 + need * 2                         # 5% de (free + usado) ~ 1,1 arquivo
        self.db.resize()
        self.assertTrue(self.store.has(ha))
        self.assertFalse(self.store.has(hb))
        self.assertIn(hb, self.net.evicted)


# --------------------------------------------------------------------------
class CycleTests(TempDbCase):

    def test_downloads_top3_of_each_type_most_popular_first(self):
        hs = [self.net.add("a06 samsung", f"S{n}") for n in range(5)]
        ix = self.net.add("iphone 13", "I", brand="Apple", model="13")
        self.popular("a06 samsung", 5)
        self.popular("iphone 13", 2)
        report = self.db.run_cycle(NOW)
        self.assertEqual(self.net.searched, ["a06 samsung", "iphone 13"])
        self.assertEqual(self.net.fetched, hs[:3] + [ix])
        self.assertEqual(report["downloaded"], 4)
        for h in hs[:3] + [ix]:
            self.assertTrue(self.db.is_cached(h))
        self.assertFalse(self.store.has(hs[3]))

    def test_does_not_download_what_the_user_already_has(self):
        hs = [self.net.add("a06 samsung", f"S{n}") for n in range(3)]
        self.store.put(self.net.data[hs[0]][0])                  # o usuário já baixou o melhor
        self.popular("a06 samsung", 3)
        self.db.run_cycle(NOW)
        self.assertEqual(self.net.fetched, hs[1:])
        self.assertFalse(self.db.is_cached(hs[0]))               # continua sendo do usuário, não do banco

    def test_user_files_count_as_one_of_the_top_slots(self):
        hs = [self.net.add("a06 samsung", f"S{n}") for n in range(4)]
        self.store.put(self.net.data[hs[1]][0])
        self.popular("a06 samsung", 3)
        self.db.run_cycle(NOW)
        self.assertEqual(self.net.fetched, [hs[0], hs[2]])       # o 4º não entra: só os 3 melhores

    def test_second_cycle_downloads_nothing_new(self):
        [self.net.add("a06 samsung", f"S{n}") for n in range(3)]
        self.popular("a06 samsung", 3)
        self.db.run_cycle(NOW)
        n = len(self.net.fetched)
        again = self.db.run_cycle(NOW + DAY)
        self.assertEqual(len(self.net.fetched), n)
        self.assertEqual(again["downloaded"], 0)

    def test_cache_is_not_counted_in_user_quota(self):
        h = self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        self.db.run_cycle(NOW)
        self.assertTrue(self.store.has(h))
        self.assertEqual(self.store.user_bytes(), 0)
        self.assertGreater(self.store.total_bytes(), 0)
        self.assertEqual(self.store.evictable(), [])             # a limpeza da cota do usuário não toca no banco
        self.assertEqual(self.store.bytes_by_ownership(), (0, 0, 0))

    def test_adopt_makes_it_the_users(self):
        h = self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        self.db.run_cycle(NOW)
        self.assertTrue(self.db.adopt(h))
        self.assertFalse(self.db.is_cached(h))
        self.assertGreater(self.store.user_bytes(), 0)
        self.assertFalse(self.db.adopt(h))
        # o próximo ciclo não baixa de novo (já é do usuário) nem apaga
        self.db.run_cycle(NOW + DAY)
        self.assertTrue(self.store.has(h))
        self.assertEqual(self.net.fetched.count(h), 1)

    def test_stops_when_quota_is_exhausted_and_never_evicts_more_popular(self):
        hs = [self.net.add("a06 samsung", f"S{n}") for n in range(3)]
        self.popular("a06 samsung", 5)
        size = len(self.net.data[hs[0]][0])
        self.free = size * 20 * 2 + size * 10                    # 5% ~ 2,5 arquivos
        self.db.run_cycle(NOW)
        cached = [h for h in hs if self.db.is_cached(h)]
        self.assertEqual(len(cached), 2)                         # esgotou a cota
        self.assertEqual(cached, hs[:2])                         # os melhores ficaram
        self.assertLessEqual(self.db.cache_bytes(), self.db.state["capacity"])

    def test_more_popular_type_displaces_less_popular_when_full(self):
        old = self.net.add("raro modelo", "R")
        self.popular("raro modelo", 1)
        size = len(self.net.data[old][0])
        self.free = size * 20 * 1 + size * 4                     # cabe ~1 arquivo
        self.db.run_cycle(NOW)
        self.assertTrue(self.db.is_cached(old))
        new = self.net.add("hit modelo", "H")
        self.popular("hit modelo", 20)
        self.db.run_cycle(NOW + 60)
        self.assertTrue(self.db.is_cached(new))
        self.assertFalse(self.store.has(old))
        self.assertIn(old, self.net.evicted)

    def test_less_popular_does_not_displace_more_popular(self):
        top = self.net.add("hit modelo", "H")
        self.popular("hit modelo", 20)
        size = len(self.net.data[top][0])
        self.free = size * 20 + size * 4
        self.db.run_cycle(NOW)
        low = self.net.add("raro modelo", "R")
        self.popular("raro modelo", 1)
        self.db.run_cycle(NOW + 60)
        self.assertTrue(self.db.is_cached(top))
        self.assertFalse(self.store.has(low))

    def test_formerly_popular_is_discarded(self):
        h = self.net.add("antigo modelo", "A")
        for n in range(30):
            self.db.log.record("antigo modelo", src=n + 1, ts=NOW - 1 * DAY)
        self.db.run_cycle(NOW)
        self.assertTrue(self.db.is_cached(h))
        # 120 dias depois ninguém mais procura: a popularidade decaiu abaixo do mínimo
        self.db.run_cycle(NOW + 120 * DAY)
        self.assertFalse(self.store.has(h))
        self.assertFalse(self.db.is_cached(h))
        self.assertIn(h, self.net.evicted)

    def test_item_replaced_when_a_better_file_appears(self):
        h1 = self.net.add("a06 samsung", "ruim")
        self.popular("a06 samsung", 3)
        self.db.update_settings(top_per_search=1)
        self.db.run_cycle(NOW)
        self.assertTrue(self.db.is_cached(h1))
        better = self.net.add("a06 samsung", "melhor")
        self.net.catalog["a06 samsung"].reverse()                # agora o melhor vem primeiro
        self.db.run_cycle(NOW + DAY)
        self.assertTrue(self.db.is_cached(better))
        self.assertFalse(self.store.has(h1))

    def test_failed_search_keeps_what_was_there(self):
        h = self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        self.db.run_cycle(NOW)
        self.net.fail_search = True
        report = self.db.run_cycle(NOW + DAY)
        self.assertTrue(self.store.has(h))
        self.assertTrue(self.db.is_cached(h))
        self.assertTrue(report["error"])

    def test_empty_search_keeps_what_was_there(self):
        h = self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        self.db.run_cycle(NOW)
        self.net.catalog["a06 samsung"] = []
        self.db.run_cycle(NOW + DAY)
        self.assertTrue(self.store.has(h))

    def test_network_down_does_nothing(self):
        self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        self.net.up = False
        report = self.db.run_cycle(NOW)
        self.assertEqual(report["skipped"], "rede desligada")
        self.assertEqual(self.net.searched, [])

    def test_disabled_does_nothing(self):
        self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        self.db.update_settings(enabled=False)
        self.assertEqual(self.db.run_cycle(NOW)["skipped"], "desligado")
        self.assertEqual(self.net.fetched, [])

    def test_blocked_files_are_skipped(self):
        bad = self.net.add("a06 samsung", "bad")
        good = self.net.add("a06 samsung", "good")
        self.net.blocked.add(bad)
        self.popular("a06 samsung", 3)
        self.db.run_cycle(NOW)
        self.assertEqual(self.net.fetched, [good])

    def test_oversized_or_invalid_rows_are_skipped(self):
        self.net.catalog["a06 samsung"] = []
        orig = self.net.search_top
        self.net.search_top = lambda t, n: [{"hash": "zz", "size": 10}, {"hash": "a" * 64, "size": -5},
                                            {"hash": "b" * 64, "size": 10 ** 12}, "lixo"]
        self.popular("a06 samsung", 3)
        report = self.db.run_cycle(NOW)
        self.assertEqual(report["downloaded"], 0)
        self.net.search_top = orig

    def test_unpopular_types_are_not_searched(self):
        self.net.add("raro modelo", "R")
        self.db.log.record("raro modelo", src=1, ts=NOW - 100 * DAY)
        self.db.run_cycle(NOW)
        self.assertEqual(self.net.searched, [])

    def test_max_terms_per_cycle(self):
        for n in range(10):
            self.net.add(f"tipo{n} modelo", f"T{n}")
            self.popular(f"tipo{n} modelo", 10 - n)
        self.db.update_settings(max_terms_per_cycle=3)
        self.db.run_cycle(NOW)
        self.assertEqual(self.net.searched, ["tipo0 modelo", "tipo1 modelo", "tipo2 modelo"])

    def test_index_survives_restart(self):
        h = self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        self.db.run_cycle(NOW)
        self.db.log.flush()
        again = self.make()
        self.assertTrue(again.is_cached(h))
        self.assertEqual(again.state["last_cycle"], NOW)
        self.assertEqual(again.log.term_count(), 1)

    def test_reconcile_forgets_files_removed_from_disk(self):
        h = self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        self.db.run_cycle(NOW)
        self.store.remove(h)
        self.assertEqual(self.db.reconcile(), 1)
        self.assertFalse(self.db.is_cached(h))

    def test_clear_removes_only_cache(self):
        mine = self.net.add("meu modelo", "M")
        self.store.put(self.net.data[mine][0])
        h = self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        self.db.run_cycle(NOW)
        self.assertEqual(len(self.db.clear()), 1)
        self.assertFalse(self.store.has(h))
        self.assertTrue(self.store.has(mine))

    def test_pending_download_is_not_charged_to_user_quota(self):
        seen = {}
        orig = self.net.fetch

        def spy(h, timeout):
            seen["cache"] = self.store.is_cache(h)
            return orig(h, timeout)
        self.net.fetch = spy
        self.db.host.fetch = spy
        self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        self.db.run_cycle(NOW)
        self.assertTrue(seen["cache"])


# --------------------------------------------------------------------------
class ObserveTests(TempDbCase):

    def test_text_brand_model_queries_become_types(self):
        self.assertTrue(self.db.observe({"text": "Samsung A06"}, "nodeA", "q1"))
        self.assertTrue(self.db.observe({"text": "", "brand": "Samsung", "model": "A06"}, "nodeB", "q2"))
        self.assertEqual(self.db.log.term_count(), 1)
        self.assertEqual(self.db.log.event_count(), 2)

    def test_same_origin_repeats_count_once_and_same_qid_ignored(self):
        self.assertTrue(self.db.observe({"text": "a06 samsung"}, "nodeA", "q1"))
        self.assertFalse(self.db.observe({"text": "a06 samsung"}, "nodeA", "q1"))
        self.assertFalse(self.db.observe({"text": "samsung a06"}, "nodeA", "q2"))
        self.assertEqual(self.db.log.event_count(), 1)

    def test_empty_and_hash_from_others_are_not_recorded(self):
        self.assertFalse(self.db.observe({"text": ""}, "nodeA", "q1"))
        h = self.net.add("a06 samsung", "S")
        self.assertFalse(self.db.observe({"text": "", "hash": h}, "nodeA", "q2"))
        self.assertEqual(self.db.log.event_count(), 0)

    def test_own_download_request_is_recorded_by_its_type(self):
        h = self.net.add("a06 samsung", "S", brand="Samsung", model="A06")
        self.assertTrue(self.db.observe({"text": "", "hash": h}, None, "q1"))
        self.assertIn("a06 samsung", self.db.log.scores(NOW, 14))

    def test_served_download_is_recorded_by_its_type(self):
        h = self.net.add("a06 samsung", "S", brand="Samsung", model="A06")
        self.assertTrue(self.db.record_hash(h, "peerX"))
        self.assertFalse(self.db.record_hash("f" * 64, "peerX"))     # tipo desconhecido: ignorado
        self.assertFalse(self.db.record_hash("lixo", "peerX"))

    def test_disabled_records_nothing(self):
        self.db.update_settings(enabled=False)
        self.assertFalse(self.db.observe({"text": "a06 samsung"}, "nodeA", "q1"))

    def test_never_raises_on_garbage(self):
        for bad in (None, 5, "x", {"text": 5}, {"hash": 5}):
            self.db.observe(bad, "n", None)


# --------------------------------------------------------------------------
class WorkerTests(TempDbCase):

    def test_start_checks_disk_and_runs_due_cycle_then_stops(self):
        h = self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        self.db.start()
        end = time.monotonic() + 5
        while time.monotonic() < end and not self.db.is_cached(h):
            time.sleep(0.02)
        self.assertTrue(self.db.is_cached(h))
        self.assertGreater(self.db.state["capacity"], 0)
        self.assertEqual(self.db.state["capacity_at"], NOW)
        self.db.stop()
        self.assertFalse(self.db._thread)

    def test_not_due_cycle_does_not_run_again(self):
        self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        self.db.state["last_cycle"] = NOW - 3600
        self.db.start()
        time.sleep(0.3)
        self.db.stop()
        self.assertEqual(self.net.searched, [])

    def test_cycle_runs_again_after_a_day(self):
        self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        self.db.state["last_cycle"] = NOW - 1000
        self.db.start()
        time.sleep(0.2)
        self.assertEqual(self.net.searched, [])
        self.clock.t += DAY
        end = time.monotonic() + 5
        while time.monotonic() < end and not self.net.searched:
            time.sleep(0.02)
        self.db.stop()
        self.assertTrue(self.net.searched)

    def test_restart_after_stop_works(self):
        self.db.start()
        self.db.stop()
        self.db.start()
        self.assertTrue(self.db._thread.is_alive())
        self.db.stop()

    def test_stop_interrupts_a_running_cycle(self):
        for n in range(30):
            self.net.add(f"tipo{n} modelo", f"T{n}")
            self.popular(f"tipo{n} modelo", 3)
        self.db.pace = 0.05
        self.db.start()
        time.sleep(0.25)
        t0 = time.monotonic()
        self.db.stop()
        self.assertLess(time.monotonic() - t0, 3.0)
        self.assertLess(len(self.net.searched), 30)


# --------------------------------------------------------------------------
class ServiceIntegrationTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def service(self):
        from tests.test_service import make_service
        svc = make_service(self.tmp.name)
        self.addCleanup(svc.shutdown)
        return svc

    def test_service_exposes_defaults_and_clamps_percent(self):
        svc = self.service()
        st = svc.tempdb_status()
        self.assertTrue(st["enabled"])
        self.assertEqual(st["disk_percent"], 5.0)
        svc.update_tempdb(disk_percent=2)
        self.assertEqual(svc.tempdb_settings()["disk_percent"], 5.0)
        svc.update_tempdb(disk_percent=15, max_log_bytes=10 * T.MIB)
        self.assertEqual(svc.tempdb_settings()["disk_percent"], 15.0)
        self.assertEqual(svc.tempdb_settings()["max_log_bytes"], 10 * T.MIB)
        with self.assertRaises(ShareError):
            svc.update_tempdb(banana=1)
        from tests.test_service import make_service
        other = make_service(self.tmp.name, "outra")                              # outra pasta: padrões
        self.addCleanup(other.shutdown)
        self.assertEqual(other.tempdb_settings()["disk_percent"], 5.0)

    def test_settings_persist(self):
        from tests.test_service import make_service
        a = make_service(self.tmp.name, "p")
        a.update_tempdb(disk_percent=9, top_per_search=4)
        a.shutdown()
        b = make_service(self.tmp.name, "p")
        self.addCleanup(b.shutdown)
        self.assertEqual((b.tempdb_settings()["disk_percent"], b.tempdb_settings()["top_per_search"]), (9.0, 4))

    def test_cached_file_is_remote_until_user_downloads_it(self):
        svc = self.service()
        data, h, package = make_meta_pkg(title="Capa A06", brand="Samsung", model="A06")
        svc.store.put(data)
        svc.tempdb.items[h] = {"terms": {"a06 samsung": 0}, "size": len(data), "added": NOW}
        self.assertEqual(svc.origin_of(h, package["author_id"]), "remote")
        usage = svc.resource_usage()
        self.assertEqual(usage["storage_bytes"], 0)
        self.assertEqual(usage["cache_bytes"], len(data))
        self.assertEqual(svc.request(h), "local")                 # entrega imediata...
        self.assertFalse(svc.tempdb.is_cached(h))                 # ...e adoção
        self.assertEqual(svc.origin_of(h, package["author_id"]), "downloaded")
        self.assertEqual(svc.resource_usage()["storage_bytes"], len(data))

    def test_import_and_pin_adopt(self):
        svc = self.service()
        for how in ("import", "pin"):
            data, h, _p = make_meta_pkg(title=f"Capa {how}", brand="Samsung", model="A06")
            svc.store.put(data)
            svc.tempdb.items[h] = {"terms": {"a06 samsung": 0}, "size": len(data), "added": NOW}
            if how == "import":
                svc.import_package(h)
            else:
                svc.pin(h)
            self.assertFalse(svc.tempdb.is_cached(h), how)

    def test_network_start_checks_disk_and_stop_flushes_log(self):
        svc = self.service()
        svc.tempdb.startup_delay = 60
        svc.start_network()
        end = time.monotonic() + 5
        while time.monotonic() < end and not svc.tempdb.state["capacity_at"]:
            time.sleep(0.02)
        self.assertGreater(svc.tempdb.state["capacity_at"], 0)
        svc.tempdb.observe({"text": "Samsung A06"}, "peer", "q")
        svc.stop_network()
        self.assertTrue(os.path.getsize(svc.tempdb.log.path) > 0)
        self.assertEqual(svc.tempdb_status()["terms"], 1)

    def test_run_now_requires_network(self):
        with self.assertRaises(ShareError):
            self.service().tempdb_run_now()


# --------------------------------------------------------------------------
class EndToEndTests(unittest.TestCase):
    """Dois nós de verdade: a busca de Alice passa pelo nó de Bob, que a registra e, no ciclo, deixa baixado."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_search_passing_through_becomes_cached_download(self):
        from tests.test_service import Recorder, make_service, sample_project, wait_for
        alice = make_service(self.tmp.name, "alice")
        bob = make_service(self.tmp.name, "bob", on_event=Recorder())
        self.addCleanup(alice.shutdown)
        self.addCleanup(bob.shutdown)
        hashes = [alice.publish(sample_project(n + 1), title=f"Galaxy A06 capa {n}")["hash"] for n in range(5)]

        bob.tempdb.startup_delay = 999            # o ciclo é disparado à mão
        bob.tempdb.pace = 0
        bob.update_tempdb(reserve_free_bytes=0)
        alice.start_network()
        bob.start_network()
        alice.node.connect("127.0.0.1", bob.node.tcp_port)
        self.assertTrue(wait_for(lambda: alice.peers() and bob.peers()), "não conectou")

        # Alice procura: a consulta passa pelo nó de Bob, que registra o TIPO (não o arquivo).
        alice.network_search("Galaxy A06")
        self.assertTrue(wait_for(lambda: bob.tempdb.log.event_count() >= 1), "Bob não registrou a busca")
        self.assertIn("a06 galaxy", bob.tempdb.log.scores(time.time(), 14))
        self.assertEqual(alice.tempdb.log.event_count(), 1)          # a própria busca de Alice também conta

        # Ciclo diário de Bob: baixa os 3 melhores do tipo; nada além disso.
        report = bob.tempdb_run_now()
        self.assertEqual(report["downloaded"], 3, report)
        cached = [h for h in hashes if bob.tempdb.is_cached(h)]
        self.assertEqual(len(cached), 3)
        self.assertEqual(bob.store.user_bytes(), 0)                   # fora da cota do usuário
        self.assertEqual(bob.resource_usage()["cache_bytes"], bob.tempdb.cache_bytes())

        # Segundo ciclo: nada novo para baixar.
        again = bob.tempdb_run_now()
        self.assertEqual(again["downloaded"], 0, again)

        # O usuário pede um deles: entrega imediata e adoção.
        h = cached[0]
        self.assertEqual(bob.request(h), "local")
        self.assertFalse(bob.tempdb.is_cached(h))
        self.assertGreater(bob.store.user_bytes(), 0)

        # Limpar o banco não toca no que o usuário adotou.
        bob.tempdb_clear()
        self.assertTrue(bob.store.has(h))
        self.assertEqual(sum(1 for x in hashes if bob.store.has(x)), 1)


if __name__ == "__main__":
    unittest.main()
