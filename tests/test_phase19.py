"""Fase 19 — compactação (rede e disco) e entrada gradual de sementes (1 + 1 a cada 10 s, até 15)."""

import asyncio
import os
import struct
import sys
import tempfile
import time
import unittest
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sharing import squash  # noqa: E402
from sharing.errors import ShareError  # noqa: E402
from sharing.store import ContentStore  # noqa: E402
from sharing.transfer import CHUNK_SIZE, TransferConfig, TransferManager, _Download, _Want  # noqa: E402
from tests.test_netsearch import SearchNetCase  # noqa: E402
from tests.test_service import ServiceCase, sample_project  # noqa: E402
from tests.test_transfer import make_pkg, wait_for  # noqa: E402


def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def read_file(path):
    with open(path, "rb") as f:
        return f.read()


def write_file(path, data):
    with open(path, "wb") as f:
        f.write(data)


# ----------------------------------------------------------------------------
class SquashTests(unittest.TestCase):

    TEXT = (b'{"tipo":"circle","x":12,"y":2,"raio":5}' * 800)

    def test_block_roundtrip_and_it_really_shrinks_text(self):
        z = squash.compress_block(self.TEXT)
        self.assertLess(len(z), len(self.TEXT) // 5)
        self.assertEqual(squash.decompress_block(z, len(self.TEXT)), self.TEXT)

    def test_block_with_wrong_length_is_rejected(self):
        z = squash.compress_block(self.TEXT)
        for wrong in (len(self.TEXT) - 1, len(self.TEXT) + 1):
            with self.assertRaises(ShareError):
                squash.decompress_block(z, wrong)

    def test_decompression_bomb_is_stopped_at_the_limit(self):
        bomb = zlib.compress(b"\0" * (50 * 1024 * 1024), 9)       # ~50 KB que expandem para 50 MB
        self.assertLess(len(bomb), 100 * 1024)
        with self.assertRaises(ShareError):
            squash.decompress_block(bomb, CHUNK_SIZE)
        with self.assertRaises(ShareError):
            squash.inflate(bomb, 1024)

    def test_truncated_corrupt_and_trailing_garbage_are_rejected(self):
        z = squash.compress_block(self.TEXT)
        for bad in (z[:len(z) // 2], b"isto nao e zlib", z + b"lixo", b""):
            with self.assertRaises(ShareError, msg=repr(bad[:10])):
                squash.decompress_block(bad, len(self.TEXT))

    def test_file_format_roundtrip_header_and_size_without_decompressing(self):
        blob = squash.pack_file(self.TEXT)
        self.assertTrue(squash.is_packed(blob))
        self.assertEqual(squash.packed_raw_size(blob[:squash.HEADER_SIZE]), len(self.TEXT))
        self.assertEqual(squash.unpack_file(blob, 1 << 20), self.TEXT)
        self.assertFalse(squash.is_packed(self.TEXT))

    def test_file_format_validates_header_and_limits(self):
        blob = squash.pack_file(self.TEXT)
        with self.assertRaises(ShareError):
            squash.unpack_file(b"XXXX" + blob[4:], 1 << 20)                  # magia errada
        with self.assertRaises(ShareError):
            squash.unpack_file(blob[:5], 1 << 20)                            # cabeçalho truncado
        with self.assertRaises(ShareError):
            squash.unpack_file(blob, len(self.TEXT) - 1)                     # declara mais que o aceito
        lie = struct.pack(">4sBI", squash.DISK_MAGIC, squash.METHOD_ZLIB, 10) + blob[squash.HEADER_SIZE:]
        with self.assertRaises(ShareError):
            squash.unpack_file(lie, 1 << 20)                                 # cabeçalho mente sobre o tamanho
        with self.assertRaises(ShareError):
            squash.unpack_file(blob[:-6], 1 << 20)                           # fluxo truncado

    def test_worth_it(self):
        self.assertTrue(squash.worth_it(10_000, 3_000))
        self.assertFalse(squash.worth_it(100, 95))
        self.assertFalse(squash.worth_it(1000, 1000))


# ----------------------------------------------------------------------------
class StoreCompressionTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ContentStore(self.tmp.name)

    def packed_path(self, h):
        return os.path.join(self.store.objects_dir, h + ".json.z")

    def raw_path(self, h):
        return os.path.join(self.store.objects_dir, h + ".json")

    def test_compressed_put_saves_disk_and_reads_back_identical(self):
        data, h = make_pkg(circles=300)
        self.assertEqual(self.store.put(data, compress=True), h)
        self.assertTrue(os.path.isfile(self.packed_path(h)))
        self.assertFalse(os.path.isfile(self.raw_path(h)))
        self.assertTrue(self.store.has(h))
        self.assertTrue(self.store.is_packed(h))
        self.assertIn(h, self.store.hashes())
        self.assertEqual(self.store.get_bytes(h), data)
        self.assertEqual(self.store.get_package(h)["title"], "Samsung A08")
        self.assertEqual([e["content_hash"] for e in self.store.list_entries()], [h])

    def test_logical_size_vs_disk_size(self):
        data, h = make_pkg(circles=300)
        self.store.put(data, compress=True)
        self.assertEqual(self.store.size_of(h), len(data))                 # o que a rede/catálogo veem
        self.assertLess(self.store.disk_size_of(h), len(data) // 2)        # o que ocupa de verdade
        self.assertEqual(self.store.total_bytes(), self.store.disk_size_of(h))
        self.assertEqual(self.store.user_bytes(), self.store.disk_size_of(h))
        self.assertIsNone(self.store.size_of("0" * 64))
        self.assertIsNone(self.store.disk_size_of("0" * 64))

    def test_raw_put_is_unchanged_default(self):
        data, h = make_pkg(circles=50)
        self.store.put(data)
        self.assertTrue(os.path.isfile(self.raw_path(h)))
        self.assertFalse(self.store.is_packed(h))
        self.assertEqual(self.store.size_of(h), len(data))
        self.assertEqual(self.store.disk_size_of(h), len(data))

    def test_both_formats_coexist_for_different_files(self):
        d1, h1 = make_pkg(circles=40, title="Um")
        d2, h2 = make_pkg(circles=40, title="Dois")
        self.store.put(d1)
        self.store.put(d2, compress=True)
        self.assertEqual(self.store.hashes(), {h1, h2})
        self.assertEqual(self.store.get_bytes(h1), d1)
        self.assertEqual(self.store.get_bytes(h2), d2)
        self.assertEqual({e["content_hash"] for e in self.store.list_entries()}, {h1, h2})

    def test_existing_file_is_not_rewritten_in_other_format(self):
        data, h = make_pkg(circles=40)
        self.store.put(data)                         # já descompactado (ex.: o usuário já abriu)
        self.store.put(data, compress=True)          # chegou de novo pela rede
        self.assertFalse(self.store.is_packed(h))    # continua descompactado

    def test_materialize_unpacks_once_and_keeps_it_forever(self):
        data, h = make_pkg(circles=300)
        self.store.put(data, compress=True)
        before = self.store.disk_size_of(h)
        self.assertTrue(self.store.materialize(h))
        self.assertFalse(os.path.isfile(self.packed_path(h)))
        self.assertEqual(read_file(self.raw_path(h)), data)
        self.assertFalse(self.store.is_packed(h))
        self.assertGreater(self.store.disk_size_of(h), before)
        self.assertFalse(self.store.materialize(h))               # já aberto: nada a fazer
        self.assertFalse(self.store.materialize("0" * 64))        # inexistente: nada a fazer
        self.assertEqual(self.store.get_bytes(h), data)

    def test_materialize_refuses_corrupt_packed_file_and_changes_nothing(self):
        data, h = make_pkg(circles=300)
        self.store.put(data, compress=True)
        path = self.packed_path(h)
        blob = bytearray(read_file(path))
        blob[len(blob) // 2] ^= 0xFF
        write_file(path, bytes(blob))
        with self.assertRaises(ShareError):
            self.store.materialize(h)
        self.assertTrue(os.path.isfile(path))
        self.assertFalse(os.path.isfile(self.raw_path(h)))
        with self.assertRaises(ShareError):
            self.store.get_bytes(h)

    def test_tiny_or_incompressible_content_stays_raw(self):
        data, h = make_pkg(circles=1)
        self.store.put(data, compress=True)
        if not squash.worth_it(len(data), len(squash.pack_file(data))):
            self.assertFalse(self.store.is_packed(h))

    def test_remove_deletes_whichever_format(self):
        data, h = make_pkg(circles=300)
        self.store.put(data, compress=True)
        self.store.remove(h)
        self.assertFalse(self.store.has(h))
        self.assertEqual(os.listdir(self.store.objects_dir), [])

    def test_leftover_of_both_formats_is_cleaned_and_raw_wins(self):
        data, h = make_pkg(circles=300)
        self.store.put(data, compress=True)
        write_file(self.raw_path(h), data)                        # queda de luz no meio de `materialize`
        self.assertFalse(self.store.is_packed(h))
        self.assertEqual(self.store.get_bytes(h), data)
        self.store.reindex()
        self.assertFalse(os.path.isfile(self.packed_path(h)))
        self.assertEqual(self.store.get_bytes(h), data)

    def test_reindex_reads_packed_files_and_pin_evict_work(self):
        data, h = make_pkg(circles=300)
        self.store.put(data, compress=True)
        os.remove(self.store.catalog_path)
        self.assertEqual(self.store.reindex(), 1)
        self.assertEqual(self.store.list_entries()[0]["content_hash"], h)
        self.store.pin(h)
        self.assertTrue(self.store.is_pinned(h))
        self.store.pin(h, False)
        disk = self.store.disk_size_of(h)
        freed = self.store.evict_for(1)
        self.assertEqual([e["hash"] for e in freed], [h])
        self.assertEqual(freed[0]["size"], disk)                    # a cota conta o que ocupa no disco
        self.assertFalse(self.store.has(h))

    def test_corrupt_content_that_decompresses_but_hash_differs_is_detected(self):
        data, h = make_pkg(circles=300)
        self.store.put(data, compress=True)
        evil = data[:-1] + b" "
        write_file(self.packed_path(h), squash.pack_file(evil))
        with self.assertRaises(ShareError):
            self.store.get_bytes(h)


# ----------------------------------------------------------------------------
class ServiceOpenTests(ServiceCase):

    def test_opening_a_downloaded_package_unpacks_it_permanently(self):
        svc = self.service()
        data, h = make_pkg(circles=300)
        svc.store.put(data, compress=True)                     # como se tivesse vindo da rede
        self.assertTrue(svc.store.is_packed(h))
        packed_disk = svc.store.disk_size_of(h)
        imported = svc.import_package(h)
        self.assertEqual(imported["package"]["title"], "Samsung A08")
        self.assertFalse(svc.store.is_packed(h))               # abriu: descompactou
        self.assertGreater(svc.store.disk_size_of(h), packed_disk)
        again = svc.import_package(h)                          # e segue funcionando
        self.assertEqual(again["package"]["version_id"], imported["package"]["version_id"])
        self.assertEqual(svc.store.get_bytes(h), data)

    def test_reading_without_opening_keeps_it_compressed(self):
        svc = self.service()
        data, h = make_pkg(circles=300)
        svc.store.put(data, compress=True)
        svc.store.get_package(h)                               # ex.: pré-visualização na Comunidade
        svc.store.get_bytes(h, touch=False)
        self.assertTrue(svc.store.is_packed(h))

    def test_own_published_package_stays_plain(self):
        svc = self.service()
        res = svc.publish(sample_project(3), title="Meu")
        self.assertFalse(svc.store.is_packed(res["hash"]))


# ----------------------------------------------------------------------------
class SeedRampTests(unittest.TestCase):
    """Começa com 1 semente (a que respondeu primeiro); +1 a cada `seed_step_time` s sem terminar; até o máximo."""

    H = "ab" * 32

    def make(self, **cfg):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        added = []

        async def send(_pid, _payload):
            return True
        tm = TransferManager(ContentStore(tmp.name), send, lambda e: None, TransferConfig(**cfg))
        real_add = tm._add_source

        def spy(dl, pid, hints, probe=False):
            added.append(pid)
            from sharing.transfer import _Source
            src = _Source(pid, hints)
            src.ready = True                     # sem rede: só interessa QUEM entra e QUANDO
            src.mf_sent = True
            dl.sources[pid] = src
        tm._add_source = spy
        tm._real_add = real_add
        return tm, added

    @staticmethod
    def seed(i):
        return {"id": f"{i + 1:064x}", "hints": [("127.0.0.1", 9000 + i)]}

    def want(self, tm, n):
        want = tm.request(self.H, seeds=[self.seed(i) for i in range(n)]) and tm._wanted[self.H]
        return want

    def test_defaults(self):
        cfg = TransferConfig()
        self.assertEqual(cfg.max_sources, 15)
        self.assertEqual(cfg.seed_step_time, 10.0)
        self.assertTrue(cfg.compress_wire)
        self.assertTrue(cfg.store_compressed)

    def test_starts_with_only_the_first_responder(self):
        async def go():
            tm, added = self.make()
            self.want(tm, 6)
            return list(tm._downloads[self.H].sources), added
        sources, added = run(go())
        self.assertEqual(sources, [self.seed(0)["id"]])           # só a 1ª que respondeu
        self.assertEqual(added, [self.seed(0)["id"]])

    def test_one_more_every_10_seconds_until_the_maximum(self):
        async def go():
            tm, added = self.make(max_sources=4)
            self.want(tm, 8)
            dl = tm._downloads[self.H]
            counts = [len(dl.sources)]
            for _ in range(5):
                dl.started -= 10.1                                  # passaram mais 10 s sem terminar
                tm._pump()
                counts.append(len(dl.sources))
            return counts
        self.assertEqual(run(go()), [1, 2, 3, 4, 4, 4])             # nunca passa do máximo

    def test_does_not_add_before_the_step(self):
        async def go():
            tm, _ = self.make()
            self.want(tm, 5)
            dl = tm._downloads[self.H]
            dl.started -= 9.0
            tm._pump()
            n9 = len(dl.sources)
            dl.started -= 2.0
            tm._pump()
            return n9, len(dl.sources)
        self.assertEqual(run(go()), (1, 2))

    def test_only_as_many_as_there_are_seeds(self):
        async def go():
            tm, _ = self.make()
            self.want(tm, 2)
            dl = tm._downloads[self.H]
            dl.started -= 100
            tm._pump()
            return len(dl.sources)
        self.assertEqual(run(go()), 2)

    def test_default_maximum_is_15(self):
        async def go():
            tm, _ = self.make()
            self.want(tm, 20)
            dl = tm._downloads[self.H]
            dl.n = 100                                              # arquivo grande: o limite por tamanho não corta
            dl.started -= 10_000
            tm._pump()
            return len(dl.sources)
        self.assertEqual(run(go()), 15)

    def test_step_zero_connects_everything_at_once_like_before(self):
        async def go():
            tm, _ = self.make(seed_step_time=0, max_sources=5)
            self.want(tm, 9)
            return len(tm._downloads[self.H].sources)
        self.assertEqual(run(go()), 5)

    def test_next_seeds_follow_known_speed(self):
        async def go():
            tm, added = self.make(max_sources=3)
            tm._remember_speed(self.seed(3)["id"], 9_000_000.0)    # a 4ª é conhecidamente a mais rápida
            tm._remember_speed(self.seed(1)["id"], 10.0)
            self.want(tm, 5)
            dl = tm._downloads[self.H]
            dl.started -= 10.1
            tm._pump()
            return added
        added = run(go())
        self.assertEqual(added[0], self.seed(0)["id"])             # a 1ª é SEMPRE quem respondeu primeiro
        self.assertEqual(added[1], self.seed(3)["id"])             # a 2ª já segue a velocidade

    def test_first_seed_failing_moves_to_the_next_responder_at_once(self):
        async def go():
            tm, added = self.make()
            self.want(tm, 4)
            dl = tm._downloads[self.H]
            tm._drop_source(dl, self.seed(0)["id"], "caiu", penalize=False, notify=False, soft=True)
            return list(tm._downloads[self.H].sources)
        self.assertEqual(run(go()), [self.seed(1)["id"]])          # a 2ª que respondeu assume

    def test_lost_seed_is_replaced_keeping_the_current_allowance(self):
        async def go():
            tm, _ = self.make()
            self.want(tm, 6)
            dl = tm._downloads[self.H]
            dl.started -= 20.5                                      # 3 vagas liberadas
            tm._pump()
            before = len(dl.sources)
            gone = next(iter(dl.sources))
            tm._drop_source(dl, gone, "caiu", penalize=False, notify=False)
            tm._pump()                                              # o agendador repõe a vaga (a cada 0,5 s)
            return before, len(tm._downloads[self.H].sources)
        self.assertEqual(run(go()), (3, 3))

    def test_announcing_neighbor_counts_in_order_of_arrival(self):
        async def go():
            tm, _ = self.make()
            vizinho = "cd" * 32
            tm.peer_connected(vizinho)
            want = _Want(self.H, True)
            tm._wanted[self.H] = want
            tm._on_inv(vizinho, tm._peers[vizinho], {"hashes": [self.H]})       # 1º a avisar
            tm.request(self.H, seeds=[self.seed(0)])                              # depois, a pesquisa
            return list(tm._downloads[self.H].sources)
        self.assertEqual(run(go()), ["cd" * 32])

    def test_status_reports_the_current_seed_allowance(self):
        async def go():
            tm, _ = self.make()
            self.want(tm, 5)
            dl = tm._downloads[self.H]
            first = tm.status()["downloads"][0]["seed_limit"]
            dl.started -= 25
            return first, tm.status()["downloads"][0]["seed_limit"]
        self.assertEqual(run(go()), (1, 3))


# ----------------------------------------------------------------------------
class WireCompressionTests(SearchNetCase):
    """Transferência de verdade entre nós: blocos compactados na rede, arquivo compactado no disco."""

    def pair(self, sender_cfg=None, receiver_cfg=None, packed_sender=False):
        s = self.make_node(sender_cfg or TransferConfig(tick_interval=0.05))
        d = self.make_node(receiver_cfg or TransferConfig(tick_interval=0.05))
        data, h = self.publish(s)
        if packed_sender:
            s.store.remove(h)
            s.store.put(data, compress=True)
            self.assertTrue(s.store.is_packed(h))
        self.assertGreater(len(data), 3 * CHUNK_SIZE)
        d.connect("127.0.0.1", s.tcp_port)
        self.assertTrue(wait_for(lambda: len(d.peers()) == 1, 10))
        self.assertTrue(wait_for(lambda: d.transfer_status()["known_remote_hashes"] >= 1, 10))
        return s, d, data, h

    @staticmethod
    def received(node):
        """Último `content_received` (o evento sai um instante depois de o arquivo aparecer no disco)."""
        assert wait_for(lambda: node.rec.of("content_received"), 10)
        return node.rec.of("content_received")[-1]

    def test_blocks_travel_compressed_and_arrive_identical(self):
        s, d, data, h = self.pair()
        d.request(h)
        self.assertTrue(wait_for(lambda: d.store.has(h), 30), d.rec.of("transfer_failed"))
        self.assertEqual(d.store.get_bytes(h), data)
        done = self.received(d)
        self.assertLess(done["wire_bytes"], len(data) // 2)        # a rede levou bem menos que o arquivo
        self.assertEqual(done["size"], len(data))

    def test_download_is_stored_compressed_on_disk(self):
        s, d, data, h = self.pair()
        d.request(h)
        self.assertTrue(wait_for(lambda: d.store.has(h), 30))
        self.assertTrue(d.store.is_packed(h))
        self.assertEqual(d.store.size_of(h), len(data))
        self.assertLess(d.store.disk_size_of(h), len(data) // 2)
        self.assertFalse(s.store.is_packed(h))                     # quem publicou guarda como sempre

    def test_serving_from_a_compressed_file_works(self):
        s, d, data, h = self.pair(packed_sender=True)
        d.request(h)
        self.assertTrue(wait_for(lambda: d.store.has(h), 30), d.rec.of("transfer_failed"))
        self.assertEqual(d.store.get_bytes(h), data)

    def test_old_peer_without_compression_still_interoperates(self):
        # quem serve não conhece compactação: manda blocos crus; o recebimento continua válido
        s, d, data, h = self.pair(sender_cfg=TransferConfig(tick_interval=0.05, compress_wire=False))
        d.request(h)
        self.assertTrue(wait_for(lambda: d.store.has(h), 30), d.rec.of("transfer_failed"))
        self.assertEqual(d.store.get_bytes(h), data)
        self.assertEqual(self.received(d)["wire_bytes"], len(data))

    def test_receiver_that_does_not_ask_gets_raw_blocks(self):
        s, d, data, h = self.pair(receiver_cfg=TransferConfig(tick_interval=0.05, compress_wire=False))
        d.request(h)
        self.assertTrue(wait_for(lambda: d.store.has(h), 30))
        self.assertEqual(self.received(d)["wire_bytes"], len(data))
        self.assertEqual(d.store.get_bytes(h), data)

    def test_storing_compressed_can_be_turned_off(self):
        s, d, data, h = self.pair(receiver_cfg=TransferConfig(tick_interval=0.05, store_compressed=False))
        d.request(h)
        self.assertTrue(wait_for(lambda: d.store.has(h), 30))
        self.assertFalse(d.store.is_packed(h))
        self.assertEqual(d.store.disk_size_of(h), len(data))

    def test_quick_download_finishes_with_the_first_seed_alone(self):
        # 2 sementes na malha, arquivo rápido de baixar: termina com a 1ª e a outra nem chega a ser ligada
        s1, s2, d = self.make_node(), self.make_node(), self.make_node()
        data, h = self.publish(s1)
        s2.store.put(data)
        for s in (s1, s2):
            d.connect("127.0.0.1", s.tcp_port)
        self.assertTrue(wait_for(lambda: len(d.peers()) == 2, 15))
        self.assertTrue(wait_for(lambda: d.transfer_status()["known_remote_hashes"] >= 2, 10))
        d.request(h)
        self.assertTrue(wait_for(lambda: d.store.has(h), 30), d.rec.of("transfer_failed"))
        contributors = self.received(d)["sources"]
        self.assertEqual(len(contributors), 1)                      # só 1 semente deu conta do arquivo

    def test_second_seed_joins_after_the_step_and_both_contribute(self):
        slow = TransferConfig(tick_interval=0.05, upload_rate_bps=60_000, compress_wire=False)
        s1, s2 = self.make_node(slow), self.make_node(slow)
        d = self.make_node(TransferConfig(tick_interval=0.05, seed_step_time=1.0))     # 1 s em vez de 10 s
        data, h = self.publish(s1)
        s2.store.put(data)
        for s in (s1, s2):
            d.connect("127.0.0.1", s.tcp_port)
        self.assertTrue(wait_for(lambda: len(d.peers()) == 2, 15))
        self.assertTrue(wait_for(lambda: d.transfer_status()["known_remote_hashes"] >= 2, 10))
        d.request(h)
        self.assertTrue(wait_for(lambda: d.transfer_status()["downloads"], 10))
        self.assertEqual(len(d.transfer_status()["downloads"][0]["sources"]), 1)      # no começo, só 1
        self.assertTrue(wait_for(lambda: d.store.has(h), 40), d.rec.of("transfer_failed"))
        done = self.received(d)
        self.assertEqual(len(done["sources"]), 2)                                      # a 2ª entrou e ajudou
        self.assertEqual(sum(done["sources"].values()), len(data))
        self.assertEqual(d.store.get_bytes(h), data)


if __name__ == "__main__":
    unittest.main()
