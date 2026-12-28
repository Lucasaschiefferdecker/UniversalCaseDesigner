"""Fase 12 — lista de sementes (sharing/seeds.py), integração com o nó e com o serviço."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sharing.errors import ShareError  # noqa: E402
from sharing.identity import NodeIdentity  # noqa: E402
from sharing.node import Node, NodeConfig  # noqa: E402
from sharing.peercache import make_invite  # noqa: E402
from sharing.seeds import MAX_SEEDS, SeedList, parse_seed_text  # noqa: E402
from tests.test_service import ServiceCase  # noqa: E402
from tests.test_transfer import fast_config, wait_for  # noqa: E402

A = "aa" * 32
B = "bb" * 32
C = "cc" * 32


def inv(nid, host="seed.example.org", port=47778):
    return make_invite(nid, host, port)


class ParseTests(unittest.TestCase):

    def test_comments_blank_lines_and_duplicates(self):
        text = f"# lista\n\n{inv(A)}\n  {inv(B, '203.0.113.9', 5000)}  # nó do João\n{inv(A)}\n"
        seeds, errors = parse_seed_text(text)
        self.assertEqual(seeds, [(A, "seed.example.org", 47778), (B, "203.0.113.9", 5000)])
        self.assertEqual(errors, [])

    def test_bad_lines_are_reported_not_fatal(self):
        seeds, errors = parse_seed_text(f"lixo\n{inv(A)}\nucd://x:99999/{B}\nhttp://x/{B}\n")
        self.assertEqual([s[0] for s in seeds], [A])
        self.assertEqual([n for n, _ in errors], [1, 3, 4])

    def test_rejects_non_text_and_huge_text(self):
        with self.assertRaises(ValueError):
            parse_seed_text(None)
        with self.assertRaises(ValueError):
            parse_seed_text("a" * (70 * 1024))


class SeedListTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "cfg", "seeds.json")

    def test_add_save_and_reload(self):
        s = SeedList(self.path)
        self.assertEqual(s.add(inv(A), note="Maria"), A)
        s.add(inv(B, "198.51.100.4", 4000))
        again = SeedList(self.path)
        again.load()
        self.assertEqual(sorted(again.entries()), sorted([(A, "seed.example.org", 47778), (B, "198.51.100.4", 4000)]))
        self.assertEqual({r["id"]: r["note"] for r in again.details()}[A], "Maria")
        self.assertIn(A, again)

    def test_adding_again_updates_the_address_and_keeps_the_note(self):
        s = SeedList(self.path)
        s.add(inv(A), note="Maria")
        s.add(inv(A, "new.example.org", 1111))
        self.assertEqual(s.entries(), [(A, "new.example.org", 1111)])
        self.assertEqual(s.details()[0]["note"], "Maria")

    def test_invalid_invite_is_rejected(self):
        with self.assertRaises(ValueError):
            SeedList(self.path).add("ucd://nada")

    def test_limit(self):
        s = SeedList(self.path, max_seeds=3)
        for i in range(3):
            s.add(inv(f"{i:02x}" * 32))
        with self.assertRaises(ValueError):
            s.add(inv(A))
        res = s.add_text(f"{inv(A)}\n{inv(B)}\n")
        self.assertEqual((res["added"], res["skipped"]), (0, 2))
        self.assertEqual(len(s), 3)

    def test_remove(self):
        s = SeedList(self.path)
        s.add(inv(A))
        self.assertTrue(s.remove(A))
        self.assertFalse(s.remove(A))
        self.assertEqual(SeedList(self.path).load(), [])

    def test_builtin_seeds_are_listed_but_cannot_be_removed_or_overridden(self):
        s = SeedList(self.path, builtin=(inv(A), "lixo"))
        s.add(inv(B))
        self.assertEqual([e[0] for e in s.entries()], [A, B])
        self.assertFalse(s.remove(A))
        s.add(inv(A, "evil.example.org", 1))                       # não troca o endereço embutido
        self.assertEqual(s.entries()[0], (A, "seed.example.org", 47778))
        self.assertTrue(s.details()[0]["builtin"])

    def test_import_text_summary_and_export_roundtrip(self):
        s = SeedList(self.path)
        res = s.add_text(f"{inv(A)}\nlixo\n{inv(B)}\n")
        self.assertEqual((res["added"], res["updated"], len(res["errors"])), (2, 0, 1))
        res = s.add_text(inv(A, "other.example.org", 9))
        self.assertEqual((res["added"], res["updated"]), (0, 1))
        other = SeedList(None)
        other.add_text(s.export_text())
        self.assertEqual(sorted(other.entries()), sorted(s.entries()))

    def test_corrupt_or_hostile_file_becomes_empty_list(self):
        os.makedirs(os.path.dirname(self.path))
        for content in ("{{{", "[]", json.dumps({"seeds": "x"}), json.dumps({"seeds": [1, None, {"id": "x"}]}),
                        json.dumps({"seeds": [{"id": A, "host": "a b", "port": 1}, {"id": A, "host": "ok.org", "port": 0}]})):
            with open(self.path, "w", encoding="utf-8") as fh:
                fh.write(content)
            self.assertEqual(SeedList(self.path).load(), [], content)

    def test_file_with_too_many_entries_is_truncated(self):
        os.makedirs(os.path.dirname(self.path))
        rows = [{"id": f"{i:04x}" * 16, "host": "h.org", "port": 1000 + i} for i in range(MAX_SEEDS + 20)]
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"v": 1, "seeds": rows}, fh)
        self.assertEqual(len(SeedList(self.path).load()), MAX_SEEDS)

    def test_save_is_atomic_and_leaves_no_temp_files(self):
        s = SeedList(self.path)
        s.add(inv(A))
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ["seeds.json"])


class NodeSeedTests(unittest.TestCase):
    """A semente entrega ao nó a identidade ESPERADA: ele conecta, e recusa quem responder com outra chave."""

    def make(self, **kw):
        node = Node(NodeIdentity.generate(), fast_config(**kw))
        node.start()
        self.addCleanup(node.stop)
        return node

    def test_node_dials_the_seed_and_connects(self):
        seed = self.make()
        client = self.make(seeds=[(seed.node_id, "127.0.0.1", seed.tcp_port)])
        self.assertTrue(wait_for(lambda: seed.node_id in {p["node_id"] for p in client.peers()}, 20))
        self.assertEqual(client.addr_book[seed.node_id]["src"] in ("seed", "dialed"), True)

    def test_seed_with_wrong_identity_is_refused(self):
        real = self.make()
        impostor_id = NodeIdentity.generate().node_id           # o convite promete outra identidade
        client = self.make(seeds=[(impostor_id, "127.0.0.1", real.tcp_port)])
        self.assertFalse(wait_for(lambda: len(client.peers()) > 0, 4))

    def test_bad_seed_entries_are_ignored(self):
        node = self.make(seeds=[("zz", "h", 1), (A, "", 5), (A, "h.org", 0), "lixo", None, (A,)])
        self.assertEqual(node.addr_book, {})

    def test_add_seed_at_runtime_from_another_thread(self):
        seed = self.make()
        client = self.make()
        client.add_seed(seed.node_id, "127.0.0.1", seed.tcp_port)
        self.assertIn(seed.node_id, client.addr_book)
        self.assertTrue(wait_for(lambda: len(client.peers()) == 1, 20))

    def test_own_id_is_not_added(self):
        node = self.make()
        node.add_seed(node.node_id, "127.0.0.1", 1234)
        self.assertEqual(node.addr_book, {})


class ServiceSeedTests(ServiceCase):

    def test_service_persists_seeds_and_hands_them_to_the_node(self):
        svc = self.service()
        res = svc.add_seeds(f"{inv(A, '203.0.113.1', 7000)}\nlixo\n")
        self.assertEqual((res["added"], len(res["errors"])), (1, 1))
        self.assertEqual(svc.seed_rows()[0]["id"], A)
        svc.start_network()
        self.assertIn(A, svc.node.addr_book)
        self.assertEqual(svc.node.addr_book[A]["src"], "seed")
        self.assertEqual((svc.node.addr_book[A]["host"], svc.node.addr_book[A]["port"]), ("203.0.113.1", 7000))
        # sobrevive a reiniciar o serviço
        again = ShareServiceFor(svc)
        self.assertEqual([r["id"] for r in again.seed_rows()], [A])

    def test_adding_seed_while_running_reaches_the_current_node(self):
        svc = self.service()
        svc.start_network()
        svc.add_seeds(inv(B, "203.0.113.2", 7001))
        self.assertTrue(wait_for(lambda: B in svc.node.addr_book, 5))

    def test_remove_and_export(self):
        svc = self.service()
        svc.add_seeds(f"{inv(A)}\n{inv(B)}\n")
        self.assertIn(inv(A), svc.export_seeds())
        self.assertTrue(svc.remove_seed(A))
        self.assertNotIn(inv(A), svc.export_seeds())
        self.assertFalse(svc.remove_seed(A))

    def test_invalid_text_raises_shareerror(self):
        with self.assertRaises(ShareError):
            self.service().add_seeds("a" * (70 * 1024))

    def test_relay_preferences(self):
        svc = self.service()
        self.assertEqual(svc.relay_info(), {"use": True, "offer": False, "status": None})
        svc.update_sharing_policy(use_relay=False, offer_relay=True)
        self.assertEqual(svc.relay_info()["use"], False)
        self.assertEqual(svc.node.config.relay.enabled, False)       # vale já
        again = ShareServiceFor(svc)
        self.assertEqual((again.settings.use_relay, again.settings.offer_relay), (False, True))

    def test_relay_status_when_running(self):
        svc = self.service()
        svc.start_network()
        info = svc.relay_info()
        self.assertEqual(info["status"]["sessions"], 0)
        self.assertFalse(info["status"]["serve"])


def ShareServiceFor(svc):
    from sharing.service import ShareService
    return ShareService(svc.config_dir, identity=svc.identity, node_config_factory=fast_config)


if __name__ == "__main__":
    unittest.main()
