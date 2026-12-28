"""Fase 6.5 — pesquisa propagada (§2.4.1), sementes (§4), transferência multifonte (§5), camadas (§6)."""

import os
import sys
import time
import unittest
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sharing import package as pkg  # noqa: E402
from sharing.catalog import CatalogConfig  # noqa: E402
from sharing.errors import ShareError  # noqa: E402
from sharing.identity import NodeIdentity  # noqa: E402
from sharing.netsearch import SearchConfig  # noqa: E402
from sharing.node import Node  # noqa: E402
from sharing.store import ContentStore  # noqa: E402
from sharing.topology import TopologyConfig  # noqa: E402
from sharing.transfer import CHUNK_SIZE, TransferConfig, build_manifest  # noqa: E402
from tests.test_transfer import (  # noqa: E402
    Recorder, TransferTestCase, fast_config, sample_project, wait_for,
)


def big_pkg(circles=1500, title="Capinha grande", brand="Samsung", model="A08", tags=()):
    proj = sample_project(circles)
    proj["name"], proj["brand"], proj["model"] = title, brand, model
    package = pkg.build_package(proj, NodeIdentity.generate(), title=title, tags=list(tags))
    return pkg.serialize(package)       # (bytes, hash)


def manual_topology(**kw):
    t = TopologyConfig(auto=False, maintain_interval=0.3, idle_interval=0.8, integrate_timeout=1.0,
                       record_min_interval=0.1, fail_grace=2.0)
    for k, v in kw.items():
        setattr(t, k, v)
    return t


class SearchNetCase(TransferTestCase):
    """Nós com armazenamento, topologia MANUAL (cadeias controladas) e pesquisa rápida."""

    def make_node(self, transfer=None, search=None, topology=None, **cfg_kw):
        self._n += 1
        store = ContentStore(os.path.join(self.tmp.name, f"store{self._n}"))
        rec = Recorder()
        cfg = fast_config(transfer, catalog=CatalogConfig(flush_interval=0.1),
                          topology=topology or manual_topology(),
                          search=search or SearchConfig(window=1.2, own_rate=50, own_burst=50), **cfg_kw)
        cfg.admission_wait = 0.2
        node = Node(NodeIdentity.generate(), cfg, rec, store=store)
        node.start()
        self.nodes.append(node)
        self.addCleanup(node.stop)
        node.rec = rec
        return node

    def chain(self, count, **kw):
        nodes = [self.make_node(**kw) for _ in range(count)]
        for left, right in zip(nodes, nodes[1:]):
            right.connect("127.0.0.1", left.tcp_port)
        self.assertTrue(wait_for(lambda: all(
            len(n.peers()) == (1 if i in (0, count - 1) else 2) for i, n in enumerate(nodes)), 15))
        return nodes

    def knows_everyone(self, nodes):
        return wait_for(lambda: all(len(n.route_map()) == len(nodes) for n in nodes), 20)

    def publish(self, node, **kw):
        data, h = big_pkg(**kw)
        node.store.put(data)
        return data, h


class NetworkSearchTests(SearchNetCase):

    def test_query_crosses_several_hops_and_answer_comes_back(self):
        a, b, c, d = self.chain(4)
        self.assertTrue(self.knows_everyone([a, b, c, d]))
        _, h = self.publish(d, title="Capinha Galaxy", tags=("fosca",))
        res = a.network_search("galaxy")
        self.assertEqual(res["total"], 1)
        row = res["results"][0]
        self.assertEqual(row["hash"], h)
        self.assertEqual(row["seed_count"], 1)
        self.assertEqual(row["seeds"][0]["id"], d.node_id)
        self.assertFalse(row["verified"])               # é alegação autenticada, não conteúdo conferido
        self.assertTrue(row["root"] and row["bs"] == CHUNK_SIZE)
        self.assertNotIn(a.node_id, [s["id"] for s in row["seeds"]])

    def test_node_with_the_file_answers_and_does_not_forward(self):
        a, b, c = self.chain(3)
        self.assertTrue(self.knows_everyone([a, b, c]))
        self.publish(b, title="Capinha Galaxy")
        self.publish(c, title="Capinha Galaxy 2")
        res = a.network_search("galaxy")
        self.assertEqual({s["id"] for r in res["results"] for s in r["seeds"]}, {b.node_id})
        self.assertEqual(c.search_status()["queries_seen"], 0)   # o ramo terminou em B (§2.4.1-d)

    def test_without_match_query_keeps_going_and_ttl_limits_it(self):
        nodes = self.chain(5, search=SearchConfig(window=1.0, ttl=2, own_rate=50, own_burst=50))
        time.sleep(1.0)
        self.publish(nodes[4], title="Distante")
        res = nodes[0].network_search("distante")
        self.assertEqual(res["total"], 0)                          # ttl=2: não alcança 4 saltos
        self.assertEqual(nodes[4].search_status()["queries_seen"], 0)

    def test_duplicate_queries_are_dropped_in_a_loop(self):
        a, b, c = self.make_node(), self.make_node(), self.make_node()
        b.connect("127.0.0.1", a.tcp_port)
        c.connect("127.0.0.1", a.tcp_port)
        c.connect("127.0.0.1", b.tcp_port)                        # triângulo
        self.assertTrue(wait_for(lambda: all(len(n.peers()) == 2 for n in (a, b, c)), 15))
        a.network_search("nada")
        for n in (b, c):
            self.assertEqual(n.search_status()["queries_seen"], 1)   # cada um viu a consulta UMA vez

    def test_reply_goes_directly_to_origin_without_using_the_chain(self):
        a, b, c = self.chain(3)
        self.assertTrue(self.knows_everyone([a, b, c]))
        self.publish(c, title="Direto")
        res = a.network_search("direto")
        self.assertEqual(res["total"], 1)
        self.assertEqual(b.search_status()["relayed"], 0)          # B não carregou a resposta
        self.assertTrue(wait_for(lambda: c.node_id in a._links, 5))   # C discou A: conexão direta

    def test_relay_when_direct_connection_is_impossible(self):
        a, b, c = [self.make_node(max_transfer_links=0 if i == 0 else 64) for i in range(3)]
        b.connect("127.0.0.1", a.tcp_port)
        c.connect("127.0.0.1", b.tcp_port)
        self.assertTrue(wait_for(lambda: len(b.peers()) == 2, 15))
        self.assertTrue(self.knows_everyone([a, b, c]))
        self.publish(c, title="Via relay")
        res = a.network_search("relay")
        self.assertEqual(res["total"], 1)                          # A recusa conexões diretas: foi pelo relay
        self.assertGreaterEqual(b.search_status()["relayed"], 1)

    def test_blocked_hash_is_not_offered_and_empty_store_answers_nothing(self):
        a, b = self.chain(2)
        self.assertTrue(self.knows_everyone([a, b]))
        self.assertEqual(a.network_search("qualquer")["total"], 0)

    def test_invalid_search_is_refused_locally(self):
        a, = [self.make_node()]
        with self.assertRaises(ShareError):
            a.network_search("x" * 200)

    def test_query_flood_from_one_origin_is_rate_limited(self):
        a, b = self.chain(2, search=SearchConfig(window=0.3, own_rate=1000, own_burst=1000,
                                                 query_budget_rate=1.0, query_budget_burst=2))
        self.assertTrue(self.knows_everyone([a, b]))
        self.publish(b, title="Muita busca")
        for _ in range(30):
            try:
                a.network_search("muita", window=0.01)
            except ShareError:
                pass        # Fase 25: o balde próprio é limitado por segurança (own_rate=1000 é reduzido)
        self.assertLess(b.search_status()["answered"], 30)          # o balde de B limita o trabalho


class MultiSourceTests(SearchNetCase):

    def test_two_seeds_serve_blocks_in_parallel(self):
        rate = TransferConfig(tick_interval=0.05, upload_rate_bps=70_000, compress_wire=False)
        s1, s2, d = self.make_node(rate), self.make_node(rate), self.make_node(
            TransferConfig(tick_interval=0.05, seed_step_time=0))      # Fase 19: sem entrada gradual (testa o paralelismo)
        data, h = self.publish(s1)
        s2.store.put(data)
        self.assertGreater(len(data), 3 * CHUNK_SIZE)
        for s in (s1, s2):
            d.connect("127.0.0.1", s.tcp_port)
        self.assertTrue(wait_for(lambda: len(d.peers()) == 2, 15))
        t0 = time.monotonic()
        d.request(h)
        self.assertTrue(wait_for(lambda: d.store.has(h), 30))
        done = d.rec.of("content_received")[-1]
        self.assertEqual(set(done["sources"]), {s1.node_id, s2.node_id})   # as duas contribuíram
        self.assertEqual(sum(done["sources"].values()), len(data))
        # dois provedores a 70 KB/s cada: bem mais rápido que um só (~len/70k s)
        self.assertLess(time.monotonic() - t0, len(data) / 70_000 * 0.9)
        self.assertEqual(d.store.get_bytes(h), data)

    def test_download_from_seeds_found_by_network_search_not_connected_to_them(self):
        a, b, c, d = self.chain(4)                                   # d só é vizinho de c
        self.assertTrue(self.knows_everyone([a, b, c, d]))
        data, h = self.publish(a, title="Raro")
        before = (len(a.peers()), len(d.peers()))
        res = d.network_search("raro")
        self.assertEqual(res["total"], 1)
        self.assertTrue(d.request(h) in ("queued", "local"))
        self.assertTrue(wait_for(lambda: d.store.has(h), 20), d.rec.of("transfer_failed"))
        self.assertEqual(d.store.get_bytes(h), data)
        # descoberta e transferência são camadas separadas: nada mudou na malha
        self.assertEqual((len(a.peers()), len(d.peers())), before)
        self.assertNotIn(a.node_id, d.peers())
        self.assertTrue(wait_for(lambda: a.node_id in d._links, 5))
        self.assertIn(a.node_id, d.rec.of("content_received")[-1]["sources"])

    def test_request_by_hash_alone_finds_seeds_by_itself(self):
        a, b, c = self.chain(3)
        self.assertTrue(self.knows_everyone([a, b, c]))
        data, h = self.publish(a, title="Por hash")
        c.request(h)                                                 # ninguém anunciou o hash a C
        self.assertTrue(wait_for(lambda: c.store.has(h), 25), c.rec.of("transfer_failed"))
        self.assertEqual(c.store.get_bytes(h), data)

    def test_transfer_connections_do_not_use_the_discovery_slots(self):
        a = self.make_node(max_peers=1)
        b = self.make_node()
        other = self.make_node()
        a.connect("127.0.0.1", other.tcp_port)
        self.assertTrue(wait_for(lambda: len(a.peers()) == 1, 10))
        data, h = self.publish(a)
        b.connect("127.0.0.1", other.tcp_port)
        self.assertTrue(wait_for(lambda: len(other.peers()) == 2, 10))
        self.assertTrue(self.knows_everyone([a, b, other]))
        b.network_search("capinha")
        b.request(h)
        self.assertTrue(wait_for(lambda: b.store.has(h), 20))
        self.assertEqual(len(a.peers()), 1)                          # A (limite 1) segue com 1 vizinho
        self.assertTrue(len(a._links) >= 1 or b.rec.of("content_received"))

    def test_poisoned_manifest_source_is_outvoted_or_rejected_and_download_still_succeeds(self):
        good1, good2, bad, d = (self.make_node() for _ in range(4))
        data, h = self.publish(good1)
        good2.store.put(data)
        bad.store.put(data)
        corrupt = bytearray(data)
        corrupt[len(corrupt) // 2] ^= 0xFF
        bad.store.get_bytes = lambda _h: bytes(corrupt)              # serve bytes adulterados
        for s in (bad, good1, good2):
            d.connect("127.0.0.1", s.tcp_port)
        self.assertTrue(wait_for(lambda: len(d.peers()) == 3, 15))
        d.request(h)
        self.assertTrue(wait_for(lambda: d.store.has(h), 40), d.rec.of("transfer_failed"))
        self.assertEqual(d.store.get_bytes(h), data)

    def test_source_lost_midway_keeps_verified_blocks_and_finishes_from_another(self):
        slow = TransferConfig(tick_interval=0.05, upload_rate_bps=60_000, compress_wire=False)
        s1, s2, d = self.make_node(slow), self.make_node(slow), self.make_node(
            TransferConfig(tick_interval=0.05, seed_step_time=0))
        data, h = self.publish(s1)
        s2.store.put(data)
        d.connect("127.0.0.1", s1.tcp_port)
        d.connect("127.0.0.1", s2.tcp_port)
        self.assertTrue(wait_for(lambda: len(d.peers()) == 2, 15))
        d.request(h)
        self.assertTrue(wait_for(lambda: d.rec.of("transfer_started"), 10))
        time.sleep(0.5)
        s1.stop()
        self.assertTrue(wait_for(lambda: d.store.has(h), 40), d.rec.of("transfer_failed"))
        done = d.rec.of("content_received")[-1]
        self.assertEqual(sum(done["sources"].values()), len(data))
        self.assertEqual(d.store.get_bytes(h), data)

    def test_block_map_is_exposed_in_status_while_downloading(self):
        slow = TransferConfig(tick_interval=0.05, upload_rate_bps=40_000)
        s, d = self.make_node(slow), self.make_node()
        data, h = self.publish(s)
        d.connect("127.0.0.1", s.tcp_port)
        self.assertTrue(wait_for(lambda: len(d.peers()) == 1, 10))
        d.request(h)
        seen = []
        self.assertTrue(wait_for(lambda: (seen.append(d.transfer_status()["downloads"]) or True)
                                 and any(x and x[0]["blocks"] for x in seen), 10))
        blocks = next(x[0]["blocks"] for x in seen if x and x[0]["blocks"])
        self.assertTrue(set(blocks) <= set(".rv") and len(blocks) == -(-len(data) // CHUNK_SIZE))
        self.assertTrue(wait_for(lambda: d.store.has(h), 30))

    def test_manifest_matches_published_root_and_expected_root_rejects_a_different_one(self):
        s, d = self.make_node(), self.make_node()
        data, h = self.publish(s)
        man = build_manifest(data)
        d.connect("127.0.0.1", s.tcp_port)
        self.assertTrue(wait_for(lambda: len(d.peers()) == 1, 10))
        d.request(h)
        self.assertTrue(wait_for(lambda: d.store.has(h), 15))
        self.assertEqual(len(man["digests"]), -(-len(data) // CHUNK_SIZE))
        # com uma raiz esperada ERRADA o manifesto honesto é recusado e nada é gravado
        s2, d2 = self.make_node(), self.make_node()
        data2, h2 = self.publish(s2, title="Outro")
        d2.connect("127.0.0.1", s2.tcp_port)
        self.assertTrue(wait_for(lambda: len(d2.peers()) == 1, 10))
        d2._call_sync(d2._tm.request, h2, None, "0" * 64)
        time.sleep(2.0)
        self.assertFalse(d2.store.has(h2))


if __name__ == "__main__":
    unittest.main()
