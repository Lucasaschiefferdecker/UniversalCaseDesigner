import asyncio
import json
import os
import socket
import struct
import tempfile
import threading
import time
import unittest

from sharing.discovery import build_announce, parse_announce
from sharing.errors import ShareError
from sharing.identity import (
    KEY_FILENAME, NodeIdentity, author_uuid_from_public_bytes, verify_signature,
)
from sharing.ids import is_uuid
from sharing.node import Node, NodeConfig
from sharing.secure_channel import ChannelError, SecureChannel


def fast_config(**kw):
    base = dict(
        listen_host="127.0.0.1", listen_port=0, discovery=False, allow_private_addresses=True,
        reconnect_min=0.1, reconnect_max=0.4, ping_interval=0.2, ping_timeout=1.0,
        handshake_timeout=2.0,
    )
    base.update(kw)
    return NodeConfig(**base)


def wait_for(predicate, timeout=8.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class Recorder:
    def __init__(self):
        self.events = []
        self.lock = threading.Lock()

    def __call__(self, event):
        with self.lock:
            self.events.append(event)

    def of(self, kind):
        with self.lock:
            return [e for e in self.events if e["type"] == kind]


class IdentityTests(unittest.TestCase):
    def test_persistent_and_stable(self):
        with tempfile.TemporaryDirectory() as d:
            a = NodeIdentity.load_or_create(d)
            b = NodeIdentity.load_or_create(d)
            self.assertEqual(a.node_id, b.node_id)
            self.assertEqual(len(a.node_id), 64)
            self.assertTrue(is_uuid(a.author_uuid))
            self.assertEqual(a.author_uuid, author_uuid_from_public_bytes(a.public_bytes))
            if os.name == "posix":
                mode = os.stat(os.path.join(d, KEY_FILENAME)).st_mode & 0o777
                self.assertEqual(mode, 0o600)

    def test_corrupted_key_is_not_silently_replaced(self):
        with tempfile.TemporaryDirectory() as d:
            NodeIdentity.load_or_create(d)
            with open(os.path.join(d, KEY_FILENAME), "wb") as f:
                f.write(b"lixo")
            with self.assertRaises(ShareError):
                NodeIdentity.load_or_create(d)

    def test_sign_verify(self):
        ident = NodeIdentity.generate()
        sig = ident.sign(b"abc")
        self.assertTrue(verify_signature(ident.public_bytes, sig, b"abc"))
        self.assertFalse(verify_signature(ident.public_bytes, sig, b"abd"))
        self.assertFalse(verify_signature(b"curta", sig, b"abc"))


class ChannelTests(unittest.IsolatedAsyncioTestCase):
    async def _pair(self, id_a=None, id_b=None, expected=None):
        id_a = id_a or NodeIdentity.generate()
        id_b = id_b or NodeIdentity.generate()
        accepted = asyncio.get_running_loop().create_future()
        accepted.add_done_callback(lambda f: f.cancelled() or f.exception())

        async def on_conn(r, w):
            try:
                accepted.set_result(await SecureChannel.accept(r, w, id_b))
            except Exception as exc:
                accepted.set_exception(exc)
                w.close()

        server = await asyncio.start_server(on_conn, "127.0.0.1", 0)
        self.addAsyncCleanup(self._close_server, server)
        port = server.sockets[0].getsockname()[1]
        r, w = await asyncio.open_connection("127.0.0.1", port)
        try:
            a = await SecureChannel.initiate(r, w, id_a, expected_peer_id=expected)
        except BaseException:
            w.close()
            raise
        b = await accepted
        self.addAsyncCleanup(a.close)
        self.addAsyncCleanup(b.close)
        return id_a, id_b, a, b

    @staticmethod
    async def _close_server(server):
        server.close()
        await server.wait_closed()

    async def test_handshake_and_messages(self):
        id_a, id_b, a, b = await self._pair()
        self.assertEqual(a.peer_id, id_b.node_id)
        self.assertEqual(b.peer_id, id_a.node_id)
        self.assertEqual(b.initiator_id, id_a.node_id)
        await a.send(b"ola")
        self.assertEqual(await b.recv(), b"ola")
        await b.send(b"volta")
        self.assertEqual(await a.recv(), b"volta")

    async def test_unexpected_identity_rejected(self):
        outsider = NodeIdentity.generate()
        with self.assertRaises(ChannelError):
            await self._pair(expected=outsider.node_id)

    async def test_garbage_frame_kills_channel(self):
        _, _, a, b = await self._pair()
        a._writer.write(struct.pack(">I", 20) + os.urandom(20))
        with self.assertRaises(ChannelError):
            await b.recv()

    async def test_replayed_frame_rejected(self):
        _, _, a, b = await self._pair()
        sent = []
        original = a._writer.write
        a._writer.write = lambda d: (sent.append(d), original(d))[1]
        await a.send(b"uma vez")
        self.assertEqual(await b.recv(), b"uma vez")
        a._writer.write = original
        a._writer.write(sent[-1])  # repete o mesmo quadro cifrado
        with self.assertRaises(ChannelError):
            await b.recv()

    async def test_oversized_frame_rejected(self):
        _, _, a, b = await self._pair()
        with self.assertRaises(ChannelError):
            await a.send(b"x" * (a.max_frame + 1))
        a._writer.write(struct.pack(">I", b.max_frame + 10_000))
        with self.assertRaises(ChannelError):
            await b.recv()

    async def test_non_ucd_peer_rejected(self):
        ident = NodeIdentity.generate()
        done = asyncio.get_running_loop().create_future()

        async def on_conn(r, w):
            try:
                await SecureChannel.accept(r, w, ident)
                done.set_result(None)
            except ChannelError as exc:
                done.set_exception(exc)
            w.close()

        server = await asyncio.start_server(on_conn, "127.0.0.1", 0)
        self.addAsyncCleanup(self._close_server, server)
        port = server.sockets[0].getsockname()[1]
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write(struct.pack(">I", 52) + b"GET / HTTP/1.1\r\n" + b"x" * 36)
        await w.drain()
        with self.assertRaises(ChannelError):
            await done
        w.close()


class DiscoveryParseTests(unittest.TestCase):
    def test_roundtrip(self):
        ident = NodeIdentity.generate()
        parsed = parse_announce(build_announce(ident, 4000), "10.0.0.5")
        self.assertEqual(parsed, (ident.node_id, "10.0.0.5", 4000))

    def test_rejects_bad_input(self):
        ident = NodeIdentity.generate()
        good = json.loads(build_announce(ident, 4000))
        bad_cases = [
            b"nao json", b"[]", b"x" * 600,
            json.dumps(dict(good, port=0)).encode(),
            json.dumps(dict(good, port=70000)).encode(),
            json.dumps(dict(good, port=True)).encode(),
            json.dumps(dict(good, id="0" * 64)).encode(),     # id não bate com a chave
            json.dumps(dict(good, pub="zz")).encode(),
            json.dumps(dict(good, app="outro")).encode(),
            json.dumps(dict(good, v=2)).encode(),
        ]
        for case in bad_cases:
            self.assertIsNone(parse_announce(case, "10.0.0.5"), case[:40])


class NodeTests(unittest.TestCase):
    def setUp(self):
        self.nodes = []
        self.addCleanup(self._stop_all)

    def _stop_all(self):
        for n in self.nodes:
            n.stop()

    def make(self, identity=None, port=0, **cfg):
        rec = Recorder()
        node = Node(identity or NodeIdentity.generate(), fast_config(listen_port=port, **cfg), rec)
        node.start()
        self.nodes.append(node)
        return node, rec

    def test_connect_and_exchange_messages(self):
        a, ra = self.make()
        b, rb = self.make()
        a.connect("127.0.0.1", b.tcp_port, expected_id=b.node_id)
        self.assertTrue(wait_for(lambda: a.peers() and b.peers()))
        self.assertEqual(a.peers()[0]["node_id"], b.node_id)
        self.assertEqual(b.peers()[0]["node_id"], a.node_id)
        self.assertTrue(a.send(b.node_id, "oi do A"))
        self.assertTrue(b.send(a.node_id, "oi do B"))
        self.assertTrue(wait_for(lambda: rb.of("message") and ra.of("message")))
        self.assertEqual(rb.of("message")[0]["text"], "oi do A")
        self.assertEqual(ra.of("message")[0]["from"], b.node_id)
        self.assertEqual(a.broadcast("para todos"), 1)

    def test_wrong_expected_identity_never_connects(self):
        a, _ = self.make()
        b, _ = self.make()
        impostor = NodeIdentity.generate().node_id
        a.connect("127.0.0.1", b.tcp_port, expected_id=impostor)
        time.sleep(1.0)
        self.assertEqual(a.peers(), [])
        self.assertEqual(b.peers(), [])

    def test_reconnects_after_peer_restart(self):
        id_b = NodeIdentity.generate()
        a, ra = self.make()
        b, _ = self.make(identity=id_b)
        port_b = b.tcp_port
        a.connect("127.0.0.1", port_b)
        self.assertTrue(wait_for(lambda: a.peers()))
        b.stop()
        self.assertTrue(wait_for(lambda: not a.peers()))
        self.assertTrue(wait_for(lambda: ra.of("peer_disconnected")))
        b2, rb2 = self.make(identity=id_b, port=port_b)  # volta, mesma identidade e porta
        self.assertTrue(wait_for(lambda: a.peers() and b2.peers(), timeout=10))
        self.assertTrue(a.send(id_b.node_id, "voltei?"))
        self.assertTrue(wait_for(lambda: rb2.of("message")))

    def test_simultaneous_dial_keeps_single_connection(self):
        a, _ = self.make()
        b, rb = self.make()
        a.connect("127.0.0.1", b.tcp_port)
        b.connect("127.0.0.1", a.tcp_port)
        self.assertTrue(wait_for(lambda: a.peers() and b.peers()))
        time.sleep(1.0)  # deixa a duplicata ser resolvida
        self.assertEqual(len(a.peers()), 1)
        self.assertEqual(len(b.peers()), 1)
        self.assertTrue(a.send(b.node_id, "ainda funciona"))
        self.assertTrue(wait_for(lambda: rb.of("message")))

    def test_dead_peer_detected_by_ping_timeout(self):
        a, ra = self.make(ping_interval=0.2, ping_timeout=0.8)
        ident = NodeIdentity.generate()
        ready = threading.Event()
        stop = threading.Event()
        info = {}

        def mute_server():
            async def main():
                async def on_conn(r, w):
                    ch = await SecureChannel.accept(r, w, ident)
                    ready.set()
                    while not stop.is_set():   # aceita mas nunca responde
                        await asyncio.sleep(0.05)
                    await ch.close()
                srv = await asyncio.start_server(on_conn, "127.0.0.1", 0)
                info["port"] = srv.sockets[0].getsockname()[1]
                info["up"] = True
                while not stop.is_set():
                    await asyncio.sleep(0.05)
                srv.close()
            asyncio.run(main())

        t = threading.Thread(target=mute_server, daemon=True)
        t.start()
        self.assertTrue(wait_for(lambda: info.get("up")))
        a.connect("127.0.0.1", info["port"])
        self.assertTrue(ready.wait(5))
        self.assertTrue(wait_for(lambda: ra.of("peer_connected")))
        self.assertTrue(wait_for(lambda: ra.of("peer_disconnected"), timeout=6))
        stop.set()
        t.join(3)

    def test_max_peers_enforced(self):
        hub, _ = self.make(max_peers=1)
        c1, _ = self.make()
        c2, _ = self.make()
        c1.connect("127.0.0.1", hub.tcp_port)
        self.assertTrue(wait_for(lambda: len(hub.peers()) == 1))
        c2.connect("127.0.0.1", hub.tcp_port)
        time.sleep(1.0)
        self.assertEqual(len(hub.peers()), 1)
        self.assertEqual(c2.peers(), [])

    def test_send_validation_and_unknown_peer(self):
        a, _ = self.make()
        with self.assertRaises(ValueError):
            a.send("x", "")
        with self.assertRaises(ValueError):
            a.send("x", "a" * 5000)
        self.assertFalse(a.send("0" * 64, "ninguém aqui"))

    def test_junk_connection_does_not_break_node(self):
        a, _ = self.make()
        s = socket.create_connection(("127.0.0.1", a.tcp_port), timeout=2)
        s.sendall(b"GET / HTTP/1.1\r\n\r\n")
        s.close()
        b, _ = self.make()
        b.connect("127.0.0.1", a.tcp_port)
        self.assertTrue(wait_for(lambda: a.peers() and b.peers()))

    def test_lan_discovery_connects_two_nodes(self):
        # Porta/grupo próprios para não interferir com um app real rodando.
        kw = dict(listen_host="0.0.0.0", discovery=True, discovery_group="239.255.77.78", discovery_port=47790,
                  announce_interval=0.3, higher_id_dial_delay=0.5)
        a, ra = self.make(**kw)
        b, rb = self.make(**kw)
        if ra.of("discovery_unavailable") or rb.of("discovery_unavailable"):
            self.skipTest("multicast indisponível neste ambiente")
        if not wait_for(lambda: a.peers() and b.peers(), timeout=10):
            self.skipTest("multicast não entregou anúncios neste ambiente")
        self.assertTrue(ra.of("discovered"))
        self.assertTrue(a.send(b.node_id, "achei você"))
        self.assertTrue(wait_for(lambda: rb.of("message")))


if __name__ == "__main__":
    unittest.main()
