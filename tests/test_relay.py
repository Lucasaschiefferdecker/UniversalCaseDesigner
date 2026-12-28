"""
Fase 12 — relay de dados por nó público (sharing/relay.py).

Tudo em localhost: A e B só são vizinhos de R; as discagens diretas de transferência entre A e B são
BLOQUEADAS (como num NAT sem porta aberta) e o furo de NAT fica desligado, então só o relay liga os dois.
"""

import asyncio
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sharing.errors import ShareError  # noqa: E402
from sharing.node import DialResult  # noqa: E402
from sharing.punch import PunchConfig  # noqa: E402
from sharing.transfer import TransferConfig  # noqa: E402
from sharing.relay import (  # noqa: E402
    CHUNK, RelayConfig, RelayManager, RelayStream, TokenBucket, validate_message,
)
from tests.test_netsearch import SearchNetCase  # noqa: E402
from tests.test_transfer import wait_for  # noqa: E402

RID = "0123456789abcdef"
NID = "ab" * 32


# ----------------------------------------------------------------------------
class ValidationTests(unittest.TestCase):

    def test_valid_messages(self):
        for m in ({"op": "open", "ref": "abc123", "to": NID},
                  {"op": "inc", "rid": RID, "from": NID},
                  {"op": "acc", "rid": RID}, {"op": "rej", "rid": RID, "reason": "busy"},
                  {"op": "ok", "ref": "abc123", "rid": RID}, {"op": "no", "ref": "abc123", "reason": "limit"},
                  {"op": "d", "rid": RID, "b": "AAAA"}, {"op": "x", "rid": RID}):
            validate_message(m)

    def test_rejects_bad_shapes(self):
        bad = ["x", None, {}, {"op": "boom"}, {"op": "open", "ref": "", "to": NID},
               {"op": "open", "ref": "a b", "to": NID}, {"op": "open", "ref": "abc", "to": "zz"},
               {"op": "inc", "rid": "short", "from": NID}, {"op": "acc", "rid": RID.upper()},
               {"op": "d", "rid": RID, "b": 5}, {"op": "d", "rid": RID, "b": "A" * 40000},
               {"op": "ok", "ref": "abc", "rid": "nope"}]
        for m in bad:
            with self.assertRaises(ValueError, msg=repr(m)):
                validate_message(m)


class TokenBucketTests(unittest.TestCase):

    def test_burst_then_throttle(self):
        t = [0.0]
        b = TokenBucket(1000, now=lambda: t[0])
        self.assertEqual(b.delay(1000), 0.0)             # a rajada de 1 s sai de graça
        self.assertAlmostEqual(b.delay(500), 0.5)        # depois, espera proporcional
        t[0] += 10.0
        self.assertEqual(b.delay(100), 0.0)              # o balde enche de novo (no máximo 1 s)

    def test_zero_rate_means_unlimited(self):
        self.assertEqual(TokenBucket(0).delay(10 ** 9), 0.0)


class StreamTests(unittest.IsolatedAsyncioTestCase):

    async def test_read_write_and_chunking(self):
        sent = []

        async def send(chunk):
            sent.append(chunk)
            return True
        closed = []
        st = RelayStream(send, lambda: closed.append(1))
        st.write(b"x" * (CHUNK * 2 + 5))
        await st.drain()
        self.assertEqual([len(c) for c in sent], [CHUNK, CHUNK, 5])
        st.feed(b"abc")
        st.feed(b"defg")
        self.assertEqual(await st.readexactly(5), b"abcde")
        self.assertEqual(await st.readexactly(2), b"fg")
        st.close()
        st.close()
        self.assertEqual(closed, [1])                      # on_close só uma vez
        with self.assertRaises(ConnectionResetError):
            st.write(b"y")

    async def test_eof_raises_incomplete_read(self):
        st = RelayStream(lambda c: asyncio.sleep(0, True), lambda: None)
        st.feed(b"ab")
        st.feed_eof()
        with self.assertRaises(asyncio.IncompleteReadError) as cm:
            await st.readexactly(5)
        self.assertEqual(cm.exception.partial, b"ab")

    async def test_waiting_reader_wakes_on_data(self):
        st = RelayStream(lambda c: asyncio.sleep(0, True), lambda: None)
        task = asyncio.ensure_future(st.readexactly(4))
        await asyncio.sleep(0.01)
        self.assertFalse(task.done())
        st.feed(b"12")
        st.feed(b"34")
        self.assertEqual(await asyncio.wait_for(task, 1), b"1234")

    async def test_buffer_overflow_closes_the_stream(self):
        st = RelayStream(lambda c: asyncio.sleep(0, True), lambda: None)
        self.assertTrue(st.feed(b"x" * 1000))
        self.assertFalse(st.feed(b"x" * (2 * 1024 * 1024)))
        with self.assertRaises(asyncio.IncompleteReadError):
            await st.readexactly(2000)

    async def test_failed_delivery_raises(self):
        async def send(chunk):
            return False
        st = RelayStream(send, lambda: None)
        st.write(b"abc")
        with self.assertRaises(ConnectionResetError):
            await st.drain()


# ----------------------------------------------------------------------------
class RelayNetCase(SearchNetCase):

    def make_node(self, relay=None, **kw):
        kw.setdefault("punch", PunchConfig(enabled=False))
        node = super().make_node(relay=relay or RelayConfig(), **kw)
        real = node.dial

        async def dial(host, port, expected_id=None, purpose="mesh", *a, **kw2):
            if purpose == "xfer":
                return DialResult(False, "unreachable")       # sem porta aberta / NAT
            return await real(host, port, expected_id, purpose, *a, **kw2)
        node.dial = dial
        return node

    def trio(self, relay_cfg=None, a_cfg=None, b_cfg=None, transfer=None):
        r = self.make_node(relay=relay_cfg or RelayConfig(serve=True))
        a = self.make_node(relay=a_cfg, transfer=transfer)
        b = self.make_node(relay=b_cfg, transfer=transfer)
        a.connect("127.0.0.1", r.tcp_port)
        b.connect("127.0.0.1", r.tcp_port)
        self.assertTrue(wait_for(lambda: len(r.peers()) == 2, 15))
        self.assertTrue(wait_for(lambda: all(len(n.route_map()) == 3 for n in (a, b, r)), 20))
        return r, a, b


class RelayTransferTests(RelayNetCase):

    def test_neighbors_declare_relay_capability(self):
        r, a, b = self.trio()
        self.assertEqual(a.relay_candidates(b.node_id), [r.node_id])
        self.assertEqual(b.relay_candidates(a.node_id), [r.node_id])
        self.assertEqual(r.relay_candidates(a.node_id), [])        # A e B não oferecem relay

    def test_link_opens_through_relay_and_is_end_to_end_authenticated(self):
        r, a, b = self.trio()
        self.assertTrue(a.relay_connect(b.node_id))
        self.assertIn(b.node_id, a.links())
        self.assertTrue(wait_for(lambda: a.node_id in b.links(), 5))
        self.assertEqual(r.relay_status()["sessions"], 1)
        self.assertEqual(a._links[b.node_id].channel.peer_id, b.node_id)   # identidade provada pelo Noise de A<->B
        self.assertTrue(a._links[b.node_id].relayed)
        self.assertTrue(b._links[a.node_id].relayed)

    def test_download_by_hash_goes_through_relay(self):
        # bytes da ponte = bytes crus: o teste mede a ponte, não a compactação (Fase 19 tem testes próprios)
        r, a, b = self.trio(transfer=TransferConfig(tick_interval=0.05, compress_wire=False))
        data, h = self.publish(b, title="Pela ponte")
        a.request(h)
        self.assertTrue(wait_for(lambda: a.store.has(h), 30), a.rec.of("transfer_failed"))
        self.assertEqual(a.store.get_bytes(h), data)
        self.assertGreater(r.relay_status()["stats"]["bytes"], len(data) // 2)
        self.assertGreaterEqual(r.relay_status()["stats"]["served"], 1)
        self.assertNotIn(b.node_id, a.peers())                     # A e B nunca viraram vizinhos

    def test_relay_cannot_read_the_content(self):
        r, a, b = self.trio()
        data, h = self.publish(b, title="Segredo da ponte")
        seen = []
        orig = RelayManager._on_data

        async def spy(self_, from_id, msg):
            seen.append(msg["b"])
            return await orig(self_, from_id, msg)
        RelayManager._on_data = spy
        self.addCleanup(setattr, RelayManager, "_on_data", orig)
        a.request(h)
        self.assertTrue(wait_for(lambda: a.store.has(h), 30))
        import base64
        raw = b"".join(base64.b64decode(x) for x in seen)
        self.assertGreater(len(raw), 1000)
        self.assertNotIn(b"Segredo da ponte", raw)                # só texto cifrado atravessa o relay

    def test_without_a_relay_the_link_fails(self):
        a = self.make_node()
        b = self.make_node()
        c = self.make_node(relay=RelayConfig(serve=False))        # vizinho em comum que NÃO oferece relay
        a.connect("127.0.0.1", c.tcp_port)
        b.connect("127.0.0.1", c.tcp_port)
        self.assertTrue(wait_for(lambda: len(c.peers()) == 2, 15))
        self.assertEqual(a.relay_candidates(b.node_id), [])
        self.assertFalse(a.relay_connect(b.node_id))
        _, h = self.publish(b, title="Sem ponte")
        a.request(h)
        time.sleep(2.0)
        self.assertFalse(a.store.has(h))

    def test_relay_disabled_on_destination_refuses(self):
        r, a, b = self.trio(b_cfg=RelayConfig(enabled=False))
        self.assertFalse(a.relay_connect(b.node_id))
        self.assertEqual(r.relay_status()["sessions"], 0)
        self.assertNotIn(b.node_id, a.links())

    def test_client_with_relay_disabled_raises(self):
        r, a, b = self.trio(a_cfg=RelayConfig(enabled=False))
        with self.assertRaises(ShareError):
            a.relay_connect(b.node_id)

    def test_wrong_identity_at_destination_is_detected(self):
        """O relay não consegue trocar o destino: A exige a identidade de B no Noise."""
        r, a, b = self.trio()
        c = self.make_node()
        c.connect("127.0.0.1", r.tcp_port)
        self.assertTrue(wait_for(lambda: len(r.peers()) == 3, 15))
        real = r._relay._on_open

        async def evil(a_id, msg):                                # R desvia o pedido de B para C
            msg = dict(msg, to=c.node_id)
            return await real(a_id, msg)
        r._relay._on_open = evil
        self.assertFalse(a.relay_connect(b.node_id))
        self.assertNotIn(b.node_id, a.links())
        self.assertNotIn(c.node_id, a.links())

    def test_session_ends_when_one_side_drops(self):
        r, a, b = self.trio()
        self.assertTrue(a.relay_connect(b.node_id))
        self.assertTrue(wait_for(lambda: a.node_id in b.links(), 5))
        b.stop()
        self.assertTrue(wait_for(lambda: r.relay_status()["sessions"] == 0, 8))
        self.assertTrue(wait_for(lambda: b.node_id not in a.links(), 8))

    def test_closing_the_link_frees_the_session(self):
        r, a, b = self.trio()
        self.assertTrue(a.relay_connect(b.node_id))
        self.assertTrue(wait_for(lambda: a.node_id in b.links(), 5))
        a._call(a._close_link(a._links[b.node_id]))
        self.assertTrue(wait_for(lambda: r.relay_status()["sessions"] == 0, 8))
        self.assertTrue(wait_for(lambda: a.node_id not in b.links(), 8))


class RelayLimitTests(RelayNetCase):

    def test_relay_off_by_default_refuses(self):
        r, a, b = self.trio(relay_cfg=RelayConfig(serve=False))
        self.assertEqual(a.relay_candidates(b.node_id), [])        # nem se declarou relay
        # mesmo ignorando a declaração, o relay recusa
        a._relay.candidates = lambda pid: [r.node_id]
        self.assertFalse(a.relay_connect(b.node_id))
        self.assertGreaterEqual(r.relay_status()["stats"]["refused"], 1)

    def test_session_limit(self):
        r, a, b = self.trio(relay_cfg=RelayConfig(serve=True, max_sessions=1))
        self.assertTrue(a.relay_connect(b.node_id))
        self.assertTrue(wait_for(lambda: r.relay_status()["sessions"] == 1, 5))
        c = self.make_node()
        c.connect("127.0.0.1", r.tcp_port)
        self.assertTrue(wait_for(lambda: len(r.peers()) == 3, 15))
        self.assertTrue(wait_for(lambda: c.relay_candidates(b.node_id) == [r.node_id], 5))
        self.assertFalse(c.relay_connect(b.node_id))               # sem vaga
        self.assertEqual(r.relay_status()["sessions"], 1)

    def test_opens_per_minute_limit(self):
        r, a, b = self.trio(relay_cfg=RelayConfig(serve=True, opens_per_minute=2, max_sessions_per_node=10))
        for _ in range(2):
            self.assertTrue(a.relay_connect(b.node_id))            # cada uma substitui o link anterior
        self.assertFalse(a.relay_connect(b.node_id))               # a 3ª em menos de 1 min é recusada
        self.assertGreaterEqual(r.relay_status()["stats"]["refused"], 1)

    def test_unreachable_target(self):
        r, a, b = self.trio()
        b.stop()
        self.assertTrue(wait_for(lambda: len(r.peers()) == 1, 8))
        self.assertFalse(a.relay_connect(b.node_id))

    def test_idle_sessions_are_closed(self):
        r, a, b = self.trio(relay_cfg=RelayConfig(serve=True, idle_timeout=1.0))
        for n in (a, b):
            n.config.link_idle_timeout = 600.0
            n.config.ping_interval = 600.0                          # sem ping: a sessão fica realmente ociosa
        self.assertTrue(a.relay_connect(b.node_id))
        self.assertTrue(wait_for(lambda: r.relay_status()["sessions"] == 0, 8))

    def test_session_byte_cap(self):
        r, a, b = self.trio(relay_cfg=RelayConfig(serve=True, max_session_bytes=2000, rate_bytes=0))
        data, h = self.publish(b, title="Passa do teto")
        a.request(h)
        time.sleep(3.0)
        self.assertFalse(a.store.has(h))                            # o teto derrubou a sessão no meio
        self.assertEqual(r.relay_status()["sessions"], 0)

    def test_rate_limit_slows_the_session(self):
        r, a, b = self.trio(relay_cfg=RelayConfig(serve=True, rate_bytes=40_000),
                            transfer=TransferConfig(tick_interval=0.05, compress_wire=False))
        data, h = self.publish(b, title="Devagar")
        t0 = time.monotonic()
        a.request(h)
        self.assertTrue(wait_for(lambda: a.store.has(h), 60))
        self.assertGreater(time.monotonic() - t0, len(data) / 40_000 * 0.5)


if __name__ == "__main__":
    unittest.main()
