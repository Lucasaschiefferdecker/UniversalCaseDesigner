"""Testes da Fase 3: troca de pacotes entre nós (inventário, pedido por hash, blocos)."""

import asyncio
import copy
import json
import os
import tempfile
import threading
import time
import unittest
import uuid

from project.migrations import CURRENT_FORMAT_VERSION
from sharing import package as pkg
from sharing.errors import ShareError
from sharing.identity import NodeIdentity
from sharing.ids import content_hash
from sharing.node import Node, NodeConfig
from sharing.secure_channel import ChannelError, SecureChannel
from sharing.store import ContentStore
from sharing.transfer import CHUNK_SIZE, TransferConfig


def sample_project(circles=1):
    return {
        "format_version": CURRENT_FORMAT_VERSION,
        "name": "Samsung A08", "brand": "Samsung", "model": "A08",
        "description": "teste", "unit": "pixel",
        "device": {"altura_mm": 162.0, "largura_mm": 77.3, "espessura_mm": 8.0, "raio_canto_mm": 9.3},
        "current_face": "Traseira", "image_transforms": {}, "images": {},
        # Distribui os círculos entre as faces: a validação limita objetos por face.
        "faces": {
            face: [
                {"id": str(uuid.uuid4()), "tipo": "circle", "x": i, "y": 2, "raio": 5}
                for i in range(circles) if min(i // 400, 4) == n
            ]
            for n, face in enumerate(("Traseira", "Inferior", "Superior", "Esquerda", "Direita"))
        },
    }


def make_pkg(circles=1, title=None):
    package = pkg.build_package(sample_project(circles), NodeIdentity.generate(), title=title)
    return pkg.serialize(package)  # (bytes, hash)


def fast_config(transfer=None, **kw):
    base = dict(
        listen_host="127.0.0.1", listen_port=0, discovery=False, allow_private_addresses=True,
        reconnect_min=0.1, reconnect_max=0.4, ping_interval=0.3, ping_timeout=3.0,
        handshake_timeout=2.0,
        transfer=transfer or TransferConfig(tick_interval=0.05),
    )
    base.update(kw)
    return NodeConfig(**base)


def tcfg(**kw):
    kw.setdefault("tick_interval", 0.05)
    return TransferConfig(**kw)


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


class TransferTestCase(unittest.TestCase):
    """Cria nós com armazenamento próprio em pastas temporárias."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.nodes = []
        self._n = 0

    def make_node(self, transfer=None, **cfg_kw):
        self._n += 1
        store = ContentStore(os.path.join(self.tmp.name, f"store{self._n}"))
        rec = Recorder()
        node = Node(NodeIdentity.generate(), fast_config(transfer, **cfg_kw), rec, store=store)
        node.start()
        self.nodes.append(node)
        self.addCleanup(node.stop)
        node.rec = rec
        return node

    @staticmethod
    def link(a, b):
        a.connect("127.0.0.1", b.tcp_port)
        assert wait_for(lambda: len(a.peers()) >= 1 and len(b.peers()) >= 1), "não conectou"

    def seed(self, node, circles=1):
        data, h = make_pkg(circles)
        node.store.put(data)
        return data, h


# ----------------------------------------------------------------------------
class StoreAdditionsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ContentStore(self.tmp.name)

    def test_hashes_size_total(self):
        d1, h1 = make_pkg(1)
        d2, h2 = make_pkg(5)
        self.store.put(d1)
        self.store.put(d2)
        with open(os.path.join(self.store.objects_dir, ".tmp_x.part"), "wb") as f:
            f.write(b"lixo")
        self.assertEqual(self.store.hashes(), {h1, h2})
        self.assertEqual(self.store.size_of(h1), len(d1))
        self.assertIsNone(self.store.size_of("0" * 64))
        self.assertEqual(self.store.total_bytes(), len(d1) + len(d2))

    def test_concurrent_puts_keep_catalog_complete(self):
        items = [make_pkg(1, title=f"t{i}") for i in range(12)]
        threads = [threading.Thread(target=self.store.put, args=(d,)) for d, _ in items]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual({e["content_hash"] for e in self.store.list_entries()},
                         {h for _, h in items})


# ----------------------------------------------------------------------------
class SyncTests(TransferTestCase):

    def test_inventory_announced_on_connect(self):
        a, b = self.make_node(), self.make_node()
        _, h = self.seed(a)
        self.link(b, a)
        self.assertTrue(wait_for(lambda: b.providers(h) == [a.node_id]))
        self.assertEqual(b.availability(h)["state"], "available")
        self.assertEqual(a.availability(h)["state"], "local")

    def test_fetch_roundtrip_is_byte_identical(self):
        a, b = self.make_node(), self.make_node()
        data, h = self.seed(a)
        self.link(b, a)
        self.assertTrue(wait_for(lambda: b.providers(h)))
        self.assertTrue(b.fetch(h, timeout=8))
        self.assertEqual(b.store.get_bytes(h), data)
        ev = b.rec.of("content_received")
        self.assertEqual(ev[-1]["hash"], h)
        self.assertEqual(ev[-1]["from"], a.node_id)

    def test_multi_chunk_package(self):
        a, b = self.make_node(), self.make_node()
        data, h = self.seed(a, circles=1400)
        self.assertGreater(len(data), 3 * CHUNK_SIZE)
        self.link(b, a)
        self.assertTrue(wait_for(lambda: b.providers(h)))
        self.assertTrue(b.fetch(h, timeout=10))
        self.assertEqual(b.store.get_bytes(h), data)

    def test_downloaded_content_is_reshared(self):
        a, b, c = self.make_node(), self.make_node(), self.make_node()
        _, h = self.seed(a)
        self.link(b, a)
        self.link(c, b)  # c só conhece b
        self.assertTrue(wait_for(lambda: b.providers(h)))
        b.fetch(h, timeout=8)
        self.assertTrue(wait_for(lambda: c.providers(h) == [b.node_id]))
        self.assertTrue(c.fetch(h, timeout=8))

    def test_fetch_without_provider_times_out_as_unavailable(self):
        a = self.make_node()
        _, h = make_pkg()
        self.assertEqual(a.availability(h)["state"], "unavailable")
        with self.assertRaises(ShareError) as ctx:
            a.fetch(h, timeout=0.4)
        self.assertIn("indispon", str(ctx.exception))
        self.assertEqual(a.transfer_status()["wanted"], 0)  # pedido temporário some

    def test_request_waits_for_provider_then_downloads(self):
        a, b = self.make_node(), self.make_node()
        data, h = self.seed(a)
        self.assertEqual(b.request(h), "queued")
        self.assertEqual(b.transfer_status()["wanted"], 1)
        self.link(b, a)
        self.assertTrue(wait_for(lambda: b.store.has(h)))
        self.assertTrue(wait_for(lambda: b.transfer_status()["wanted"] == 0))
        self.assertEqual(b.request(h), "local")

    def test_publish_announces_to_connected_peers(self):
        a, b = self.make_node(), self.make_node()
        self.link(a, b)
        data, h = make_pkg()
        self.assertEqual(a.publish(data), h)
        self.assertTrue(wait_for(lambda: b.providers(h) == [a.node_id]))
        self.assertTrue(b.fetch(h, timeout=8))

    def test_forget_withdraws_availability(self):
        a, b = self.make_node(), self.make_node()
        _, h = self.seed(a)
        self.link(b, a)
        self.assertTrue(wait_for(lambda: b.providers(h)))
        a.forget(h)
        self.assertFalse(a.store.has(h))
        self.assertTrue(wait_for(lambda: b.providers(h) == []))

    def test_provider_gone_after_disconnect(self):
        a, b = self.make_node(), self.make_node()
        _, h = self.seed(a)
        self.link(b, a)
        self.assertTrue(wait_for(lambda: b.providers(h)))
        a.stop()
        self.assertTrue(wait_for(lambda: b.providers(h) == []))
        self.assertEqual(b.availability(h)["state"], "unavailable")

    def test_cancel_request(self):
        a = self.make_node()
        _, h = make_pkg()
        a.request(h)
        self.assertTrue(a.cancel_request(h))
        self.assertEqual(a.transfer_status()["wanted"], 0)
        self.assertFalse(a.cancel_request(h))

    def test_node_without_store_rejects_transfer_api(self):
        n = Node(NodeIdentity.generate(), fast_config())
        n.start()
        self.addCleanup(n.stop)
        with self.assertRaises(ShareError):
            n.fetch("0" * 64)
        with self.assertRaises(ShareError):
            n.publish(b"x")

    def test_invalid_hash_and_small_frame(self):
        a = self.make_node()
        with self.assertRaises(ValueError):
            a.fetch("nao-e-hash")
        with self.assertRaises(ShareError):
            Node(NodeIdentity.generate(), fast_config(max_frame=4096),
                 store=ContentStore(os.path.join(self.tmp.name, "x")))


# ----------------------------------------------------------------------------
class SafetyTests(TransferTestCase):

    def test_tampered_content_is_rejected_and_not_stored(self):
        a, b = self.make_node(), self.make_node()
        data, h = self.seed(a)
        bad = bytearray(data)
        bad[len(bad) // 2] ^= 0x01
        a.store.get_bytes = lambda _h: bytes(bad)  # provedor malicioso
        self.link(b, a)
        self.assertTrue(wait_for(lambda: b.providers(h)))
        with self.assertRaises(ShareError):
            b.fetch(h, timeout=1.5)
        self.assertFalse(b.store.has(h))
        reasons = " ".join(e["reason"] for e in b.rec.of("transfer_failed"))
        self.assertIn("rejeitado", reasons)

    def test_provider_that_lost_the_file_is_forgotten(self):
        a, b = self.make_node(), self.make_node()
        _, h = self.seed(a)
        self.link(b, a)
        self.assertTrue(wait_for(lambda: b.providers(h)))
        a.store.remove(h)  # some do disco sem avisar ninguém
        with self.assertRaises(ShareError):
            b.fetch(h, timeout=1.0)
        self.assertEqual(b.providers(h), [])
        self.assertIn("não tem mais", " ".join(e["reason"] for e in b.rec.of("transfer_failed")))

    def test_serve_disabled_is_respected(self):
        a, b = self.make_node(), self.make_node()
        _, h = self.seed(a)
        self.link(b, a)
        self.assertTrue(wait_for(lambda: b.providers(h)))
        a.transfer_config.serve_enabled = False
        with self.assertRaises(ShareError):
            b.fetch(h, timeout=1.0)
        self.assertFalse(b.store.has(h))

    def test_serve_disabled_from_start_announces_nothing(self):
        a = self.make_node(tcfg(serve_enabled=False))
        b = self.make_node()
        _, h = self.seed(a)
        self.link(b, a)
        time.sleep(0.5)
        self.assertEqual(b.providers(h), [])

    def test_fetch_disabled(self):
        b = self.make_node(tcfg(fetch_enabled=False))
        with self.assertRaises(ShareError):
            b.fetch(make_pkg()[1], timeout=0.3)
        with self.assertRaises(ShareError):
            b.request(make_pkg()[1])

    def test_blocked_hash_never_announced_nor_requested(self):
        data, h = make_pkg()
        store_a = ContentStore(os.path.join(self.tmp.name, "A"))
        store_a.put(data)
        a = Node(NodeIdentity.generate(), fast_config(), store=store_a,
                 is_blocked=lambda x: x == h)
        a.start()
        self.addCleanup(a.stop)
        b = self.make_node()
        self.link(b, a)
        time.sleep(0.4)
        self.assertEqual(b.providers(h), [])
        store_c = ContentStore(os.path.join(self.tmp.name, "C"))
        c = Node(NodeIdentity.generate(), fast_config(), store=store_c, is_blocked=lambda x: x == h)
        c.start()
        self.addCleanup(c.stop)
        with self.assertRaises(ShareError):
            c.request(h)

    def test_storage_quota(self):
        a = self.make_node()
        b = self.make_node(tcfg(max_store_bytes=1000))
        data, h = self.seed(a, circles=50)
        self.assertGreater(len(data), 1000)
        self.link(b, a)
        self.assertTrue(wait_for(lambda: b.providers(h)))
        with self.assertRaises(ShareError) as ctx:
            b.fetch(h, timeout=3)
        self.assertIn("Cota", str(ctx.exception))
        self.assertFalse(b.store.has(h))


# ----------------------------------------------------------------------------
class LimitsTests(TransferTestCase):

    def test_upload_rate_limit_slows_transfer(self):
        a = self.make_node(tcfg(upload_rate_bps=50_000, compress_wire=False))   # limite medido em bytes crus
        b = self.make_node()
        data, h = self.seed(a, circles=900)
        self.assertGreater(len(data), 2 * CHUNK_SIZE)
        self.link(b, a)
        self.assertTrue(wait_for(lambda: b.providers(h)))
        t0 = time.monotonic()
        self.assertTrue(b.fetch(h, timeout=15))
        self.assertGreater(time.monotonic() - t0, 0.9)

    def test_busy_peer_is_retried_and_everything_arrives(self):
        a = self.make_node(tcfg(max_uploads_per_peer=1, upload_rate_bps=200_000))
        b = self.make_node(tcfg(busy_backoff=0.2))
        reasons = []
        original_nf = a._tm._nf

        async def spy(peer_id, h, reason):
            reasons.append(reason)
            await original_nf(peer_id, h, reason)

        a._tm._nf = spy
        items = [self.seed(a, circles=900) for _ in range(3)]
        self.link(b, a)
        for _, h in items:
            self.assertTrue(wait_for(lambda h=h: b.providers(h)))
        for _, h in items:
            b.request(h)
        self.assertTrue(wait_for(lambda: all(b.store.has(h) for _, h in items), timeout=20))
        self.assertIn("busy", reasons)  # o cenário realmente aconteceu
        self.assertEqual(b.rec.of("transfer_failed"), [])  # "ocupado" não é falha

    def test_max_downloads_respected(self):
        a = self.make_node(tcfg(upload_rate_bps=300_000, max_uploads_per_peer=4, max_uploads=8))
        b = self.make_node(tcfg(max_downloads=1))
        items = [self.seed(a, circles=900) for _ in range(3)]
        self.link(b, a)
        for _, h in items:
            self.assertTrue(wait_for(lambda h=h: b.providers(h)))
        peak = [0]
        stop = threading.Event()

        def watch():
            while not stop.is_set():
                peak[0] = max(peak[0], len(b.transfer_status()["downloads"]))
                time.sleep(0.01)

        t = threading.Thread(target=watch)
        t.start()
        try:
            for _, h in items:
                b.request(h)
            self.assertTrue(wait_for(lambda: all(b.store.has(h) for _, h in items), timeout=25))
        finally:
            stop.set()
            t.join()
        self.assertEqual(peak[0], 1)

    def test_failover_when_provider_disconnects_mid_transfer(self):
        slow = tcfg(upload_rate_bps=60_000)
        a, c = self.make_node(slow), self.make_node(slow)
        b = self.make_node()
        data, h = make_pkg(1000)
        a.store.put(data)
        c.store.put(data)
        self.link(b, a)
        self.link(b, c)
        self.assertTrue(wait_for(lambda: len(b.providers(h)) == 2))
        b.request(h)
        self.assertTrue(wait_for(lambda: b.rec.of("transfer_started")))
        first = b.rec.of("transfer_started")[0]["from"]
        victim = a if a.node_id == first else c
        victim.stop()
        self.assertTrue(wait_for(lambda: b.store.has(h), timeout=20))
        self.assertEqual(b.store.get_bytes(h), data)


# ----------------------------------------------------------------------------
class HostilePeerTests(TransferTestCase):
    """Um 'par' escrito à mão que se comporta mal."""

    def raw(self, node, scenario):
        ident = NodeIdentity.generate()

        async def run():
            r, w = await asyncio.open_connection("127.0.0.1", node.tcp_port)
            ch = await SecureChannel.initiate(r, w, ident)
            try:
                return await scenario(ch)
            finally:
                await ch.close()

        return asyncio.run(run())

    @staticmethod
    def send(ch, obj):
        return ch.send(json.dumps(obj).encode())

    def test_unsolicited_blocks_are_ignored_then_peer_dropped(self):
        b = self.make_node(tcfg(max_violations=5))
        h = "a" * 64

        async def scenario(ch):
            for i in range(20):
                try:
                    await self.send(ch, {"type": "blk", "hash": h, "i": i, "data": "AAAA"})
                except (ChannelError, OSError):
                    break
                await asyncio.sleep(0.01)
            with self.assertRaises((ChannelError, OSError)):
                for _ in range(200):
                    await asyncio.wait_for(ch.recv(), 3)  # pings até a conexão cair

        self.raw(b, scenario)
        self.assertFalse(b.store.has(h))
        self.assertTrue(wait_for(lambda: len(b.peers()) == 0))

    def test_inventory_validation_and_cap(self):
        b = self.make_node(tcfg(max_remote_inventory=3))
        valid = [f"{i:064x}" for i in range(1, 11)]

        async def scenario(ch):
            await self.send(ch, {"type": "inv", "hashes": ["xyz", 5, None, "../../etc/passwd"]})
            await self.send(ch, {"type": "inv", "hashes": "não-é-lista"})
            await self.send(ch, {"type": "inv", "hashes": valid})
            await asyncio.sleep(0.5)

        self.raw(b, scenario)
        # estado do par some quando ele cai; o nó segue vivo e sem lixo registrado
        self.assertEqual(b.transfer_status()["wanted"], 0)

    def test_inventory_cap_while_connected(self):
        b = self.make_node(tcfg(max_remote_inventory=3))
        valid = [f"{i:064x}" for i in range(1, 11)]
        seen = {}

        async def scenario(ch):
            await self.send(ch, {"type": "inv", "hashes": valid})
            for _ in range(100):
                await asyncio.sleep(0.05)
                st = await asyncio.get_running_loop().run_in_executor(None, b.transfer_status)
                if st["known_remote_hashes"]:
                    seen.update(st)
                    break

        self.raw(b, scenario)
        self.assertEqual(seen["known_remote_hashes"], 3)

    @staticmethod
    def b64digest(part):
        import base64 as _b64
        import hashlib as _h
        return _b64.b64encode(_h.sha256(part).digest()).decode()

    async def wait_msg(self, ch, kind, timeout=5):
        while True:
            msg = json.loads(await asyncio.wait_for(ch.recv(), timeout))
            if msg.get("type") == kind:
                return msg

    def hostile_download(self, h, manifest, after, tcfg_=None):
        """Nó que quer `h`; um par cru anuncia o hash, recebe `mf`, responde `manifest` e roda `after`."""
        b = self.make_node(tcfg_ or tcfg())
        b.request(h)

        async def scenario(ch):
            await self.send(ch, {"type": "inv", "hashes": [h]})
            await self.wait_msg(ch, "mf")
            await self.send(ch, dict(manifest, type="mfr", hash=h))
            await after(ch)
            for _ in range(100):
                if b.rec.of("transfer_failed"):
                    return
                await asyncio.sleep(0.05)

        self.raw(b, scenario)
        return b

    def test_invalid_manifests_are_rejected(self):
        ok_digest = self.b64digest(b"x")
        for bad in (
            {"size": 9_000_000, "bs": CHUNK_SIZE, "blocks": [ok_digest] * 276},       # > 8 MiB
            {"size": CHUNK_SIZE + 5, "bs": CHUNK_SIZE, "blocks": [ok_digest]},         # nº de blocos errado
            {"size": 100, "bs": 64, "blocks": [ok_digest, ok_digest]},                 # bs fora do limite
            {"size": 100, "bs": CHUNK_SIZE, "blocks": ["@@@@"]},                       # hash do bloco inválido
            {"size": 0, "bs": CHUNK_SIZE, "blocks": []},
        ):
            with self.subTest(bad=bad):
                async def after(ch):
                    return None
                h = "b" * 64
                b = self.hostile_download(h, bad, after)
                self.assertTrue(b.rec.of("transfer_failed"))
                self.assertFalse(b.store.has(h))

    def test_bad_blocks_are_discarded_and_source_dropped(self):
        h = "c" * 64
        data = bytes(range(200))
        manifest = {"size": len(data), "bs": CHUNK_SIZE, "blocks": [self.b64digest(data)]}

        async def after(ch):
            await self.wait_msg(ch, "getb")
            for payload in ("@@@@", "AAAA"):          # base64 inválido; bloco com hash/tamanho errados
                await self.send(ch, {"type": "blk", "hash": h, "i": 0, "data": payload})
                try:
                    await self.wait_msg(ch, "getb", timeout=0.5)   # o bloco volta para a fila e é repedido
                except (asyncio.TimeoutError, ChannelError, OSError):
                    break

        b = self.hostile_download(h, manifest, after)
        self.assertTrue(b.rec.of("transfer_failed"))
        self.assertFalse(b.store.has(h))

    def test_block_with_matching_manifest_but_wrong_package_is_rejected_at_the_end(self):
        h = "d" * 64                      # o hash pedido não bate com o conteúdo entregue
        data = b"conteudo que nao e um pacote"
        manifest = {"size": len(data), "bs": CHUNK_SIZE, "blocks": [self.b64digest(data)]}

        async def after(ch):
            import base64 as _b64
            await self.wait_msg(ch, "getb")
            await self.send(ch, {"type": "blk", "hash": h, "i": 0, "data": _b64.b64encode(data).decode()})

        b = self.hostile_download(h, manifest, after)
        self.assertIn("rejeitado", " ".join(e["reason"] for e in b.rec.of("transfer_failed")))
        self.assertFalse(b.store.has(h))

    def test_late_blocks_after_failure_do_not_count_as_violations(self):
        b = self.make_node(tcfg(max_violations=3))
        h = "e" * 64
        b.request(h)
        survived = []
        good = self.b64digest(b"x")

        async def scenario(ch):
            await self.send(ch, {"type": "inv", "hashes": [h]})
            await self.wait_msg(ch, "mf")
            await self.send(ch, {"type": "mfr", "hash": h, "size": 5 * CHUNK_SIZE, "bs": CHUNK_SIZE,
                                 "blocks": [good] * 5})
            await self.wait_msg(ch, "getb")
            await self.send(ch, {"type": "blk", "hash": h, "i": 0, "data": "AAAA"})  # ruim
            await self.send(ch, {"type": "blk", "hash": h, "i": 1, "data": "AAAA"})  # ruim -> fonte descartada
            for i in range(2, 15):          # blocos que "já estavam a caminho"
                await self.send(ch, {"type": "blk", "hash": h, "i": i % 5, "data": "AAAA"})
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.3)
            survived.append(len(b.peers()))

        self.raw(b, scenario)
        self.assertEqual(survived, [1])

    def test_manifest_flood_drops_connection(self):
        a = self.make_node(tcfg(requests_per_sec=1, request_burst=2, max_violations=10))
        _, h = self.seed(a)

        async def scenario(ch):
            try:
                for _ in range(200):
                    await self.send(ch, {"type": "mf", "hash": h})
            except (ChannelError, OSError):
                pass
            await asyncio.sleep(0.3)

        self.raw(a, scenario)
        self.assertTrue(wait_for(lambda: len(a.peers()) == 0))
        self.assertTrue(a.transfer_status()["uploads"] <= 2)


if __name__ == "__main__":
    unittest.main()
