"""Fase 20 — vizinhança inteligente: tabela de quem tem o quê, sondagem no lugar do ping, prova de posse e
cache sem cópias repetidas na vizinhança."""

import os
import random
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sharing import neighborindex as N  # noqa: E402
from sharing import tempdb as T  # noqa: E402
from sharing.errors import ShareError  # noqa: E402
from sharing.transfer import TRANSFER_KINDS, build_manifest  # noqa: E402
from tests.test_tempdb import NOW, TempDbCase  # noqa: E402
from tests.test_transfer import TransferTestCase, make_pkg, tcfg, wait_for  # noqa: E402

H1 = "a" * 64


def ids(n):
    return [f"{i:064x}" for i in range(1, n + 1)]


# --------------------------------------------------------------------------
class RendezvousTests(unittest.TestCase):

    def test_score_is_deterministic_and_depends_on_every_input(self):
        a = N.rendezvous_score("n1", H1, 5)
        self.assertEqual(a, N.rendezvous_score("n1", H1, 5))
        self.assertNotEqual(a, N.rendezvous_score("n2", H1, 5))
        self.assertNotEqual(a, N.rendezvous_score("n1", "b" * 64, 5))
        self.assertNotEqual(a, N.rendezvous_score("n1", H1, 6))

    def test_day_salt_changes_once_a_day(self):
        self.assertEqual(N.day_salt(86400 * 10 + 5), N.day_salt(86400 * 10 + 86000))
        self.assertEqual(N.day_salt(86400 * 11), N.day_salt(86400 * 10) + 1)

    def test_replicas_zero_always_fetches(self):
        self.assertEqual(N.plan_fetch(H1, "me", ["x", "y", "z"], [], 0), (True, "desligado"))

    def test_enough_copies_nearby_means_do_not_fetch(self):
        self.assertEqual(N.plan_fetch(H1, "me", ["x", "y"], ["o"], 2), (False, "replicado"))
        self.assertEqual(N.plan_fetch(H1, "me", ["x", "y", "z"], [], 2), (False, "replicado"))

    def test_my_own_id_among_holders_is_ignored(self):
        fetch, why = N.plan_fetch(H1, "me", ["me"], [], 1)
        self.assertEqual((fetch, why), (True, "minha vez"))     # eu sozinho não conto como cópia "de um vizinho"

    def test_exactly_the_missing_number_of_nodes_fetch_without_talking(self):
        nodes = ids(8)
        for replicas, held in ((1, 0), (2, 0), (3, 1), (2, 1)):
            holders = nodes[:held]
            candidates = nodes[held:]
            for salt in (0, 1, 2, 3):
                chosen = [me for me in candidates
                          if N.plan_fetch(H1, me, holders, [c for c in candidates if c != me], replicas, salt)[0]]
                self.assertEqual(len(chosen), replicas - held, (replicas, held, salt, chosen))

    def test_every_node_computes_the_same_order(self):
        nodes = ids(6)
        winners = set()
        for me in nodes:
            others = [n for n in nodes if n != me]
            if N.plan_fetch(H1, me, [], others, 1, 7)[0]:
                winners.add(me)
        self.assertEqual(len(winners), 1)

    def test_load_spreads_over_files_and_over_days(self):
        nodes = ids(5)
        by_file = {}
        for k in range(200):
            h = f"{k:064x}"
            for me in nodes:
                if N.plan_fetch(h, me, [], [n for n in nodes if n != me], 1, 0)[0]:
                    by_file[me] = by_file.get(me, 0) + 1
        self.assertEqual(sum(by_file.values()), 200)
        self.assertEqual(len(by_file), 5)
        self.assertTrue(all(v >= 15 for v in by_file.values()), by_file)    # ninguém fica com tudo
        top = {N.plan_fetch(H1, me, [], [n for n in nodes if n != me], 1, d)[0] and me
               for me in nodes for d in range(30)} - {False}
        self.assertGreater(len(top), 1)                                       # o dia troca quem assume


# --------------------------------------------------------------------------
class ProbeBookTests(unittest.TestCase):

    def book(self, **kw):
        return N.ProbeBook(interval=20.0, timeout=10.0, max_misses=3, rng=random.Random(1), **kw)

    def test_peers_start_spread_inside_the_interval(self):
        b = self.book()
        b.due(0.0, ids(10))
        starts = sorted(b._peers[p]["next"] for p in ids(10))
        self.assertTrue(all(0.0 <= t <= 20.0 for t in starts))
        self.assertGreater(starts[-1] - starts[0], 2.0)        # não saem todos juntos

    def test_one_probe_at_a_time_and_next_one_after_interval(self):
        b = self.book()
        b.due(0.0, ["p"])
        b._peers["p"]["next"] = 0.0
        self.assertEqual(b.due(1.0, ["p"]), ["p"])
        b.sent("p", "n1", H1, 1.0)
        self.assertEqual(b.due(50.0, ["p"]), [])               # ainda há uma no ar
        self.assertEqual(b.answered("p", "n1", 2.0), H1)
        self.assertEqual(b.due(10.0, ["p"]), [])               # só daqui a `interval`
        self.assertEqual(b.due(21.1, ["p"]), ["p"])

    def test_unknown_or_repeated_nonce_is_not_an_answer(self):
        b = self.book()
        b.sent("p", "n1", H1, 0.0)
        self.assertIsNone(b.answered("p", "outro", 1.0))
        self.assertIsNone(b.answered("q", "n1", 1.0))
        self.assertEqual(b.answered("p", "n1", 1.0), H1)
        self.assertIsNone(b.answered("p", "n1", 1.0))

    def test_misses_accumulate_until_silent_and_an_answer_clears_them(self):
        b = self.book()
        for k in range(3):
            b.sent("p", f"n{k}", H1, k * 100.0)
            self.assertEqual(b.expired(k * 100.0 + 11.0), [("p", H1)])
            self.assertEqual(b.is_silent("p"), k == 2)
        b.reset("p", 400.0)
        self.assertEqual(b.misses("p"), 0)
        b.sent("p", "z", H1, 500.0)
        self.assertEqual(b.expired(505.0), [])                 # ainda dentro do prazo
        b.expired(511.0)
        b.sent("p", "y", H1, 600.0)
        b.answered("p", "y", 601.0)
        self.assertEqual(b.misses("p"), 0)
        self.assertEqual(b.last_ok("p"), 601.0)

    def test_pick_walks_the_whole_table_round_robin(self):
        b = self.book()
        b.due(0.0, ["p"])
        inv = {"c" * 64, "a" * 64, "b" * 64}
        seen = [b.pick("p", inv) for _ in range(6)]
        self.assertEqual(seen[:3], sorted(inv))
        self.assertEqual(seen[3:], sorted(inv))
        self.assertIsNone(b.pick("p", set()))


# --------------------------------------------------------------------------
class ProbeNetworkTests(TransferTestCase):
    """Dois nós de verdade (sockets em 127.0.0.1)."""

    def pair(self, a_cfg=None, b_cfg=None):
        a = self.make_node(a_cfg or tcfg())
        b = self.make_node(b_cfg or tcfg(probe_interval=0.2, probe_timeout=0.6, probe_max_misses=2))
        data, h = self.seed(a)
        self.link(a, b)
        self.assertTrue(wait_for(lambda: b.providers(h) == [a.node_id]), "B não soube que A tem o arquivo")
        return a, b, data, h

    def test_new_message_kinds_are_registered(self):
        self.assertTrue({"has", "hasr"} <= TRANSFER_KINDS)

    def test_probe_confirms_the_table_and_counts_as_liveness(self):
        a, b, _data, h = self.pair()
        self.assertTrue(wait_for(lambda: b.transfer_status()["probes"]["answered"] >= 2), "sem respostas")
        self.assertEqual(b.providers(h), [a.node_id])
        st = b.transfer_status()
        self.assertEqual(st["probes"]["silent"], 0)
        self.assertEqual(st["neighbors"], 1)
        self.assertEqual(len(b.peers()), 1)

    def test_probe_corrects_the_table_when_gone_was_lost(self):
        a, b, _data, h = self.pair()
        a.store.remove(h)                                  # apagou SEM avisar (o `gone` "se perdeu")
        self.assertTrue(wait_for(lambda: b.providers(h) == []), "a tabela não foi corrigida")
        self.assertTrue(b.rec.of("inventory_corrected"))
        self.assertEqual(b.rec.of("inventory_corrected")[0]["hash"], h)
        self.assertGreaterEqual(b.transfer_status()["probes"]["corrected"], 1)
        self.assertEqual(len(b.peers()), 1)                # o vizinho continua conectado e vivo

    def test_silent_neighbor_is_forgotten_and_dropped_much_before_the_ping_timeout(self):
        a, b, _data, h = self.pair()
        a._tm._on_has = lambda *args, **kw: _never()       # A para de responder às sondagens

        async def _never():
            return None
        t0 = time.monotonic()
        self.assertTrue(wait_for(lambda: bool(b.rec.of("neighbor_silent")), 6.0), "não detectou o vizinho calado")
        took = time.monotonic() - t0
        self.assertLess(took, 2.5)                         # ping_timeout dos testes é 3 s (e 150 s de fábrica)
        self.assertEqual(b.rec.of("neighbor_silent")[0]["peer"], a.node_id)
        self.assertGreaterEqual(b.transfer_status()["probes"]["silent"], 1)

    def test_probe_disabled_leaves_ping_as_the_only_liveness(self):
        a, b, _data, h = self.pair(b_cfg=tcfg(probe_enabled=False, probe_interval=0.1))
        time.sleep(0.8)
        self.assertEqual(b.transfer_status()["probes"]["sent"], 0)
        self.assertEqual(b.providers(h), [a.node_id])

    def test_has_is_answered_truthfully_and_does_not_leak_blocked_or_unserved(self):
        a, b, _data, h = self.pair(a_cfg=tcfg())
        self.assertIs(b.verify_holders(h, [a.node_id])[a.node_id], True)         # sem raiz: sondagem simples
        a._tm.cfg.serve_enabled = False
        self.assertIs(b.verify_holders(h, [a.node_id])[a.node_id], False)        # quem não serve não é provedor
        self.assertEqual(b.providers(h), [])

    def test_malformed_has_is_a_violation_not_a_crash(self):
        a, b, _data, h = self.pair()
        tm = b._tm
        state = tm._peers[a.node_id]
        before = state.violations
        b._call(tm.handle(a.node_id, {"type": "has", "hash": "xx", "n": "1"}))
        b._call(tm.handle(a.node_id, {"type": "has", "hash": h, "n": 5}))
        b._call(tm.handle(a.node_id, {"type": "hasr", "hash": h, "n": "1", "ok": "sim"}))
        self.assertEqual(state.violations, before + 3)


# --------------------------------------------------------------------------
class ProofOfPossessionTests(TransferTestCase):

    def setUp(self):
        super().setUp()
        self.a = self.make_node(tcfg())
        self.b = self.make_node(tcfg(probe_enabled=False))
        self.data, self.h = self.seed(self.a, circles=900)       # vários blocos (> 32 KiB)
        self.root = build_manifest(self.data)["root"]
        self.link(self.a, self.b)
        self.assertTrue(wait_for(lambda: self.b.providers(self.h) == [self.a.node_id]))

    def test_real_holder_passes_with_the_authenticated_root(self):
        res = self.b.verify_holders(self.h, [self.a.node_id], self.root)
        self.assertIs(res[self.a.node_id], True)
        self.assertEqual(self.b.transfer_status()["probes"]["proofs_ok"], 1)
        self.assertEqual(self.b.providers(self.h), [self.a.node_id])
        self.assertFalse(self.b._tm._proofs)                     # nada fica pendurado

    def test_wrong_root_fails_and_the_claim_is_removed_from_the_table(self):
        res = self.b.verify_holders(self.h, [self.a.node_id], "0" * 64)
        self.assertIs(res[self.a.node_id], False)
        self.assertEqual(self.b.providers(self.h), [])
        self.assertTrue(self.b.rec.of("holder_proof_failed"))

    def test_peer_that_claims_but_does_not_have_fails(self):
        self.a.store.remove(self.h)                              # alegação velha: o arquivo sumiu
        res = self.b.verify_holders(self.h, [self.a.node_id], self.root)
        self.assertIs(res[self.a.node_id], False)
        self.assertEqual(self.b.providers(self.h), [])

    def test_peer_that_serves_a_corrupt_block_fails(self):
        tm = self.a._tm
        original = tm._get_blob

        async def bad(h):
            data, man = await original(h)
            return bytes(len(data)), man                         # manifesto certo, bytes errados
        tm._get_blob = bad
        res = self.b.verify_holders(self.h, [self.a.node_id], self.root)
        self.assertIs(res[self.a.node_id], False)
        self.assertEqual(self.b.transfer_status()["probes"]["proofs_failed"], 1)

    def test_unreachable_or_unknown_peer_is_unknown_not_a_lie(self):
        res = self.b.verify_holders(self.h, ["f" * 64], self.root)
        self.assertIsNone(res["f" * 64])

    def test_slow_peer_times_out_as_unknown(self):
        tm = self.a._tm

        async def never(*args, **kw):
            return None
        tm._on_mf = never                                        # recebe e não responde
        res = self.b.verify_holders(self.h, [self.a.node_id], self.root, timeout=0.5)
        self.assertIsNone(res[self.a.node_id])
        self.assertEqual(self.b.providers(self.h), [self.a.node_id])   # sem prova contrária, a tabela fica

    def test_proof_does_not_disturb_a_normal_download_afterwards(self):
        self.b.verify_holders(self.h, [self.a.node_id], self.root)
        self.assertTrue(self.b.fetch(self.h, 10.0))
        self.assertTrue(self.b.store.has(self.h))

    def test_neighbor_view_splits_holders_from_the_rest(self):
        c = self.make_node(tcfg(probe_enabled=False))
        self.link(self.b, c)
        wait_for(lambda: len(self.b.peers()) == 2)
        view = self.b.neighbor_view(self.h)
        self.assertEqual(view["me"], self.b.node_id)
        self.assertEqual(view["holders"], [self.a.node_id])
        self.assertEqual(view["others"], [c.node_id])


# --------------------------------------------------------------------------
class TempDbDedupTests(TempDbCase):
    """O banco temporário só baixa o que a vizinhança ainda não guarda."""

    ME = "0" * 63 + "1"

    def setUp(self):
        super().setUp()
        self.view = {"me": self.ME, "holders": [], "others": []}
        self.verdict = {}
        self.asked = []

    def make(self, **settings):
        db = super().make(**settings)
        db.host.neighbors = lambda h: dict(self.view)

        def verify(h, peers, root):
            self.asked.append((h, list(peers), root))
            return {p: self.verdict.get(p) for p in peers}
        db.host.verify_holders = verify
        return db

    def run_one(self, replicas=2, term="a06 samsung"):
        self.db = self.make(neighbor_replicas=replicas)
        h = self.net.add(term, "S")
        self.popular(term, 3)
        return h, self.db.run_cycle(NOW)

    def test_default_is_two_copies_and_zero_turns_it_off(self):
        self.assertEqual(T.TempDbSettings().neighbor_replicas, 2)
        self.assertEqual(T.TempDbSettings(neighbor_replicas=0).normalize().neighbor_replicas, 0)
        self.assertEqual(T.TempDbSettings(neighbor_replicas=99).normalize().neighbor_replicas, N.MAX_REPLICAS)
        self.assertEqual(T.TempDbSettings(neighbor_replicas=-4).normalize().neighbor_replicas, 0)
        self.assertEqual(T.TempDbSettings(neighbor_replicas="muitas").normalize().neighbor_replicas, 2)

    def test_skips_when_verified_neighbors_already_hold_enough_copies(self):
        self.view["holders"] = ["a" * 64, "b" * 64]
        self.verdict = {"a" * 64: True, "b" * 64: True}
        h, report = self.run_one(replicas=2)
        self.assertEqual(self.net.fetched, [])
        self.assertEqual((report["deduped"], report["downloaded"]), (1, 0))
        self.assertFalse(self.db.is_cached(h))
        self.assertEqual(self.asked[0][0], h)

    def test_neighbors_that_fail_the_proof_do_not_count_so_it_downloads(self):
        self.view["holders"] = ["a" * 64, "b" * 64]
        self.verdict = {"a" * 64: False, "b" * 64: None}
        h, report = self.run_one(replicas=2)
        self.assertEqual(self.net.fetched, [h])
        self.assertEqual((report["deduped"], report["downloaded"]), (0, 1))

    def test_one_verified_copy_and_two_wanted_decides_by_rendezvous(self):
        holder = "a" * 64
        self.view["holders"] = [holder]
        self.verdict = {holder: True}
        self.view["others"] = ids(4)
        self.db = self.make(neighbor_replicas=2)
        # acha um arquivo em que EU ganho e um em que EU perco (o resultado é o mesmo em todos os nós)
        wins, loses = None, None
        salt = N.day_salt(NOW)
        for k in range(200):
            h = f"{k:064x}"
            fetch, _ = N.plan_fetch(h, self.ME, [holder], ids(4), 2, salt)
            if fetch and wins is None:
                wins = h
            if not fetch and loses is None:
                loses = h
        self.assertTrue(wins and loses)
        row = {"hash": wins, "size": 100, "root": "r" * 64}
        self.assertFalse(self.db._covered_by_neighbors(wins, row))
        self.assertTrue(self.db._covered_by_neighbors(loses, dict(row, hash=loses)))

    def test_no_neighbor_data_or_turned_off_means_normal_behavior(self):
        self.view["holders"] = ["a" * 64, "b" * 64]
        self.verdict = {"a" * 64: True, "b" * 64: True}
        h, report = self.run_one(replicas=0)
        self.assertEqual(self.net.fetched, [h])
        self.assertEqual(report["deduped"], 0)

    def test_without_host_support_or_on_errors_it_downloads(self):
        self.db = self.make(neighbor_replicas=2)
        h = self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        self.db.host.neighbors = None
        report = self.db.run_cycle(NOW)
        self.assertEqual(self.net.fetched, [h])

    def test_error_from_the_network_layer_is_not_fatal(self):
        self.db = self.make(neighbor_replicas=2)
        h = self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)

        def boom(_h):
            raise ShareError("rede parada")
        self.db.host.neighbors = boom
        report = self.db.run_cycle(NOW)
        self.assertEqual(self.net.fetched, [h])
        self.assertEqual(report["deduped"], 0)

    def test_proof_failure_of_the_whole_batch_downloads(self):
        self.view["holders"] = ["a" * 64]

        def boom(h, peers, root):
            raise ShareError("sem rede")
        self.db = self.make(neighbor_replicas=1)
        self.db.host.verify_holders = boom
        h = self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        self.db.run_cycle(NOW)
        self.assertEqual(self.net.fetched, [h])

    def test_what_is_already_here_is_never_deduped(self):
        self.view["holders"] = ["a" * 64, "b" * 64]
        self.verdict = {"a" * 64: True, "b" * 64: True}
        self.db = self.make(neighbor_replicas=2)
        h = self.net.add("a06 samsung", "S")
        self.store.put(self.net.data[h][0])
        self.popular("a06 samsung", 3)
        report = self.db.run_cycle(NOW)
        self.assertEqual(report["deduped"], 0)
        self.assertEqual(self.asked, [])                       # nem gastou prova de posse


class AvailabilityFloorTests(TempDbDedupTests):
    """Fase 21: com poucos nós online servindo o arquivo, a regra de vizinhança é suspensa e o banco baixa."""

    def full_neighborhood(self):
        self.view["holders"] = ["a" * 64, "b" * 64]
        self.verdict = {"a" * 64: True, "b" * 64: True}     # a vizinhança já teria cópias de sobra

    def test_default_floor_is_five_and_is_clamped(self):
        self.assertEqual(T.TempDbSettings().min_online_copies, 5)
        self.assertEqual(T.TempDbSettings(min_online_copies=0).normalize().min_online_copies, 0)
        self.assertEqual(T.TempDbSettings(min_online_copies=999).normalize().min_online_copies, N.MAX_ONLINE)
        self.assertEqual(T.TempDbSettings(min_online_copies=-3).normalize().min_online_copies, 0)
        self.assertEqual(T.TempDbSettings(min_online_copies="muitos").normalize().min_online_copies, 5)

    def test_is_scarce_boundaries(self):
        self.assertTrue(N.is_scarce(1, 5))
        self.assertTrue(N.is_scarce(4, 5))
        self.assertFalse(N.is_scarce(5, 5))                  # "pelo menos 5": já não é escasso
        self.assertFalse(N.is_scarce(40, 5))
        self.assertFalse(N.is_scarce(1, 0))                  # piso desligado
        for unknown in (None, "7", -1, True, 2.5):
            self.assertTrue(N.is_scarce(unknown, 5), unknown)

    def test_few_online_downloads_even_if_neighbors_already_hold_it(self):
        self.full_neighborhood()
        self.db = self.make(neighbor_replicas=2, min_online_copies=5)
        self.net.seeds = 3
        h = self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        report = self.db.run_cycle(NOW)
        self.assertEqual(self.net.fetched, [h])
        self.assertEqual((report["downloaded"], report["deduped"], report["scarce"]), (1, 0, 1))
        self.assertEqual(self.asked, [])                       # nem gastou prova de posse

    def test_single_copy_in_the_whole_network_is_always_downloaded(self):
        self.full_neighborhood()
        self.db = self.make(neighbor_replicas=2, min_online_copies=5)
        self.net.seeds = 1
        h = self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        self.assertEqual(self.db.run_cycle(NOW)["downloaded"], 1)
        self.assertTrue(self.db.is_cached(h))

    def test_enough_online_falls_back_to_the_neighborhood_rule(self):
        self.full_neighborhood()
        self.db = self.make(neighbor_replicas=2, min_online_copies=5)
        self.net.seeds = 5
        self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        report = self.db.run_cycle(NOW)
        self.assertEqual(self.net.fetched, [])
        self.assertEqual((report["downloaded"], report["deduped"], report["scarce"]), (0, 1, 0))

    def test_enough_online_but_neighbors_missing_still_uses_rendezvous(self):
        self.db = self.make(neighbor_replicas=2, min_online_copies=5)
        self.net.seeds = 8                                     # espalhado na rede, mas ninguém por perto tem
        self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        report = self.db.run_cycle(NOW)
        self.assertEqual(report["scarce"], 0)
        self.assertEqual(report["downloaded"], 1)              # sozinho na fila, é a vez dele

    def test_floor_zero_means_only_the_neighborhood_rule_decides(self):
        self.full_neighborhood()
        self.db = self.make(neighbor_replicas=2, min_online_copies=0)
        self.net.seeds = 1
        self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        report = self.db.run_cycle(NOW)
        self.assertEqual((report["downloaded"], report["deduped"], report["scarce"]), (0, 1, 0))

    def test_unknown_online_count_downloads(self):
        self.full_neighborhood()
        self.db = self.make(neighbor_replicas=2, min_online_copies=5)
        real = self.net.search_top
        self.db.host.search_top = lambda term, n: [{k: v for k, v in r.items() if k != "seeds"} for r in real(term, n)]
        self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        self.assertEqual(self.db.run_cycle(NOW)["downloaded"], 1)

    def test_replicas_off_does_not_count_as_scarce(self):
        self.db = self.make(neighbor_replicas=0, min_online_copies=5)
        self.net.seeds = 1
        self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        report = self.db.run_cycle(NOW)
        self.assertEqual((report["downloaded"], report["scarce"]), (1, 0))

    def test_floor_still_respects_disk_quota(self):
        self.full_neighborhood()
        self.db = self.make(neighbor_replicas=2, min_online_copies=5, disk_percent=5.0)
        self.free = 1                                          # disco sem espaço
        self.net.seeds = 1
        self.net.add("a06 samsung", "S")
        self.popular("a06 samsung", 3)
        report = self.db.run_cycle(NOW)
        self.assertEqual(report["downloaded"], 0)


if __name__ == "__main__":
    unittest.main()
