"""Fase 10 — cache persistente de pares, convites e integração com o nó/serviço."""

import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sharing.errors import ShareError  # noqa: E402
from sharing.identity import NodeIdentity  # noqa: E402
from sharing.node import Node, NodeConfig  # noqa: E402
from sharing.peercache import MAX_FAILS, PeerCache, make_invite, parse_invite  # noqa: E402
from sharing.topology import TopologyConfig  # noqa: E402
from tests.test_transfer import Recorder, wait_for  # noqa: E402

A = "a1" * 32
B = "b2" * 32
C = "c3" * 32


class PeerCacheTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "sub", "peers.json")

    def test_roundtrip_orders_by_recency(self):
        c = PeerCache(self.path)
        c.note_ok(A, "203.0.113.1", 5000)
        time.sleep(0.01)
        c.note_ok(B, "example.org", 5001)
        c.save(force=True)
        again = PeerCache(self.path)
        self.assertEqual(again.load(), [(B, "example.org", 5001), (A, "203.0.113.1", 5000)])

    def test_missing_corrupted_and_garbage_files_give_empty_or_clean_cache(self):
        self.assertEqual(PeerCache(self.path).load(), [])
        os.makedirs(os.path.dirname(self.path))
        for content in ("{{{ não é json", "[]", "null", json.dumps({"peers": "x"}),
                        json.dumps({"peers": {"curto": {"host": "a", "port": 1, "last_ok": 1}}})):
            with open(self.path, "w", encoding="utf-8") as fh:
                fh.write(content)
            self.assertEqual(PeerCache(self.path).load(), [], content)
        bad = {A: {"host": "bad host!", "port": 80, "last_ok": time.time(), "fails": 0},
               B: {"host": "ok.example", "port": 0, "last_ok": time.time(), "fails": 0},
               C: {"host": "ok.example", "port": 5000, "last_ok": time.time(), "fails": 0}}
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"peers": bad}, fh)
        self.assertEqual(PeerCache(self.path).load(), [(C, "ok.example", 5000)])

    def test_old_and_failing_entries_are_dropped(self):
        now = time.time()
        data = {A: {"host": "h1", "port": 1000, "last_ok": now - 40 * 86400, "fails": 0},
                B: {"host": "h2", "port": 1000, "last_ok": now, "fails": MAX_FAILS},
                C: {"host": "h3", "port": 1000, "last_ok": now, "fails": 1}}
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"peers": data}, fh)
        self.assertEqual(PeerCache(self.path).load(), [(C, "h3", 1000)])

    def test_failures_evict_and_success_resets(self):
        c = PeerCache(self.path)
        c.note_ok(A, "h", 1000)
        for _ in range(MAX_FAILS - 1):
            c.note_fail(A)
        c.note_ok(A, "h", 1000)                       # voltou a atender: zera
        for _ in range(MAX_FAILS - 1):
            c.note_fail(A)
        self.assertEqual(len(c), 1)
        c.note_fail(A)
        self.assertEqual(len(c), 0)
        c.note_fail("f" * 64)                          # desconhecido: nada acontece

    def test_rejects_invalid_input_and_trims(self):
        c = PeerCache(self.path, max_entries=3)
        c.note_ok("curto", "h", 1000)
        c.note_ok(A, "bad host", 1000)
        c.note_ok(A, "h", 70000)
        c.note_ok(A, "h", True)
        self.assertEqual(len(c), 0)
        for i in range(6):
            c.note_ok(f"{i:064x}", "h", 1000 + i)
        self.assertEqual(len(c), 3)

    def test_save_is_atomic_and_leaves_no_temp_files(self):
        c = PeerCache(self.path)
        c.note_ok(A, "h", 1000)
        c.save(force=True)
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.path))), ["peers.json"])
        with open(self.path, encoding="utf-8") as fh:
            self.assertIn(A, json.load(fh)["peers"])

    def test_unwritable_location_is_ignored(self):
        blocker = os.path.join(self.tmp.name, "file")
        open(blocker, "w").close()
        c = PeerCache(os.path.join(blocker, "peers.json"))   # "pasta" é um arquivo
        c.note_ok(A, "h", 1000)
        c.save(force=True)                                    # não levanta


class InviteTests(unittest.TestCase):

    def test_roundtrip(self):
        text = make_invite(A, "203.0.113.9", 4455)
        self.assertEqual(text, f"ucd://203.0.113.9:4455/{A}")
        self.assertEqual(parse_invite(f"  {text}\n"), (A, "203.0.113.9", 4455))

    def test_invalid_invites(self):
        for bad in ("", None, "http://1.2.3.4:5/" + A, f"ucd://1.2.3.4/{A}", f"ucd://1.2.3.4:0/{A}",
                    f"ucd://1.2.3.4:70000/{A}", f"ucd://1.2.3.4:5/{A.upper()}", "ucd://1.2.3.4:5/abc",
                    f"ucd://bad host:5/{A}", f"ucd://1.2.3.4:5/{A}/extra", f"ucd://-x:5/{A}"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    parse_invite(bad)
        with self.assertRaises(ValueError):
            make_invite("curto", "h", 1)
        with self.assertRaises(ValueError):
            make_invite(A, "h", 0)


def ids(node):
    return {p["node_id"] for p in node.peers()}


def auto_config(path):
    t = TopologyConfig(maintain_interval=0.3, idle_interval=0.8, integrate_timeout=1.0,
                       record_min_interval=0.15, fail_grace=2.0, dial_cooldown=0.5, dial_cooldown_max=2.0)
    return NodeConfig(listen_host="127.0.0.1", listen_port=0, discovery=False, allow_private_addresses=True, ping_interval=0.5,
                      ping_timeout=3.0, handshake_timeout=3.0, admission_wait=0.2, topology=t,
                      peer_cache_path=path)


class NodeCacheTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "peers.json")

    def make(self, path=None, identity=None):
        n = Node(identity or NodeIdentity.generate(), auto_config(path), Recorder())
        n.start()
        self.addCleanup(n.stop)
        return n

    def test_restart_reaches_the_network_again_without_typing_an_address(self):
        server = self.make()
        first = self.make(self.path)
        ident_first = first.identity
        first.connect("127.0.0.1", server.tcp_port, expected_id=server.node_id)
        self.assertTrue(wait_for(lambda: server.node_id in ids(first), 10))
        first.stop()                                              # grava o cache
        with open(self.path, encoding="utf-8") as fh:
            saved = json.load(fh)["peers"]
        self.assertEqual(saved[server.node_id]["port"], server.tcp_port)
        second = self.make(self.path, identity=ident_first)       # nenhum connect(): só o cache
        self.assertTrue(wait_for(lambda: server.node_id in ids(second), 15))

    def test_unreachable_cached_peer_is_forgotten_after_repeated_failures(self):
        ghost = self.make()
        port, gid = ghost.tcp_port, ghost.node_id
        cache = PeerCache(self.path)
        cache.note_ok(gid, "127.0.0.1", port)
        cache.save(force=True)
        ghost.stop()                                              # o endereço agora recusa conexão
        node = self.make(self.path)
        self.assertTrue(wait_for(lambda: gid not in (node._peer_cache._items), 30))

    def test_node_without_cache_path_does_not_create_files(self):
        n = self.make(None)
        self.assertIsNone(n._peer_cache)

    def test_invite_and_join(self):
        a, b = self.make(), self.make()
        self.assertIsNone(a.invite())                              # só tem endereço de loopback: sem convite útil
        text = make_invite(a.node_id, "127.0.0.1", a.tcp_port)
        self.assertEqual(b.join_invite(text), a.node_id)
        self.assertTrue(wait_for(lambda: a.node_id in ids(b), 10))
        with self.assertRaises(ShareError):
            b.join_invite("lixo")
        with self.assertRaises(ShareError):
            a.join_invite(make_invite(a.node_id, "127.0.0.1", a.tcp_port))
        # identidade errada no convite: a conexão não vale
        c = self.make()
        c.join_invite(make_invite("9" * 64, "127.0.0.1", a.tcp_port))
        time.sleep(1.5)
        self.assertNotIn("9" * 64, ids(c))


if __name__ == "__main__":
    unittest.main()


class ServiceIntegrationTests(unittest.TestCase):
    """O serviço liga as opções da Fase 10 ao nó que cria (config padrão) e as persiste."""

    def test_defaults_persistence_and_node_wiring(self):
        from sharing.service import ShareService
        with tempfile.TemporaryDirectory() as tmp:
            svc = ShareService(tmp)
            self.assertTrue(svc.settings.auto_hole_punch)
            self.assertTrue(svc._node.config.punch.enabled)
            self.assertEqual(svc._node.config.peer_cache_path, os.path.join(tmp, "peers.json"))
            self.assertIsNone(svc.invite_text())                      # rede desligada
            with self.assertRaises(ShareError):
                svc.join_invite(make_invite(A, "127.0.0.1", 1234))
            svc.update_sharing_policy(auto_hole_punch=False)
            again = ShareService(tmp)
            self.assertFalse(again.settings.auto_hole_punch)
            self.assertFalse(again._node.config.punch.enabled)
            # `Node.punch` recusa quando desligado, em vez de tentar à toa
            with self.assertRaises(ShareError):
                again._node.punch(A)
