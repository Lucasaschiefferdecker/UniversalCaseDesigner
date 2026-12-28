"""Fase 11 — handshake Noise_XX do SecureChannel: autenticação, adulteração, amarra de identidade, repetição."""

import asyncio
import os
import struct
import unittest

from sharing import secure_channel as sc
from sharing.identity import NodeIdentity
from sharing.secure_channel import ChannelError, SecureChannel


class _Wire:
    """Servidor TCP local que roda `accept` e guarda o resultado; permite um 'homem no meio' simples."""

    def __init__(self, test, identity, *, tamper=None):
        self.test, self.identity, self.tamper = test, identity, tamper
        self.result = asyncio.get_running_loop().create_future()
        self.result.add_done_callback(lambda f: f.cancelled() or f.exception())
        self.server = None
        self.port = None

    async def start(self):
        async def on_conn(r, w):
            try:
                self.result.set_result(await SecureChannel.accept(r, w, self.identity))
            except Exception as exc:
                if not self.result.done():
                    self.result.set_exception(exc)
                w.close()

        self.server = await asyncio.start_server(on_conn, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.test.addAsyncCleanup(self._stop)
        return self

    async def _stop(self):
        self.server.close()
        if self.result.done() and not self.result.cancelled() and self.result.exception() is None:
            await self.result.result().close()          # canal aceito que o teste não fechou
        try:
            await asyncio.wait_for(self.server.wait_closed(), 5)
        except asyncio.TimeoutError:
            pass


def _frame(b):
    return struct.pack(">I", len(b)) + b


async def _read(r):
    (n,) = struct.unpack(">I", await r.readexactly(4))
    return await r.readexactly(n)


class NoiseHandshakeTests(unittest.IsolatedAsyncioTestCase):
    async def _server(self, ident=None):
        return await _Wire(self, ident or NodeIdentity.generate()).start()

    async def _manual(self, server):
        r, w = await asyncio.open_connection("127.0.0.1", server.port)
        self.addCleanup(w.close)
        return r, w

    async def test_sizes_and_roles(self):
        self.assertEqual((sc._M1_LEN, sc._M2_LEN, sc._M3_LEN), (36, 192, 160))
        ia, ib = NodeIdentity.generate(), NodeIdentity.generate()
        srv = await self._server(ib)
        r, w = await self._manual(srv)
        a = await SecureChannel.initiate(r, w, ia, expected_peer_id=ib.node_id)
        b = await srv.result
        self.assertTrue(a.outbound and not b.outbound)
        self.assertEqual(b.initiator_id, ia.node_id)
        self.assertEqual(a.peer_public, ib.public_bytes)
        self.assertEqual(b.peer_public, ia.public_bytes)
        await a.send(b"x" * 1000)
        self.assertEqual(await b.recv(), b"x" * 1000)
        await b.send(b"")
        self.assertEqual(await a.recv(), b"")
        await a.close()
        await b.close()

    async def test_session_keys_differ_per_connection(self):
        ia, ib = NodeIdentity.generate(), NodeIdentity.generate()
        keys = []
        for _ in range(2):
            srv = await self._server(ib)
            r, w = await self._manual(srv)
            a = await SecureChannel.initiate(r, w, ia)
            await srv.result
            sent = []
            orig = w.write
            w.write = lambda d, orig=orig: (sent.append(d), orig(d))[1]
            await a.send(b"mesma mensagem")
            keys.append(sent[-1])
            await a.close()
        self.assertNotEqual(keys[0], keys[1])        # efêmeras: nada se repete entre sessões

    async def test_old_v1_magic_rejected_cleanly(self):
        srv = await self._server()
        r, w = await self._manual(srv)
        w.write(_frame(b"UCD1" + os.urandom(32)))
        await w.drain()
        with self.assertRaises(ChannelError):
            await srv.result

    async def test_wrong_length_messages_rejected(self):
        for n in (0, 35, 37, 100):
            srv = await self._server()
            r, w = await self._manual(srv)
            w.write(_frame(sc.MAGIC + os.urandom(max(0, n - 4))))
            await w.drain()
            with self.assertRaises(ChannelError):
                await srv.result

    async def test_low_order_ephemeral_rejected(self):
        srv = await self._server()
        r, w = await self._manual(srv)
        w.write(_frame(sc.MAGIC + b"\x00" * 32))          # ponto de ordem baixa: DH = tudo zero
        await w.drain()
        with self.assertRaises(ChannelError):
            await srv.result

    async def test_initiator_rejects_tampered_message2_every_byte_region(self):
        """Um 'respondedor' que adultera um byte da mensagem 2 (em cada região) nunca autentica."""
        real = NodeIdentity.generate()
        for pos in (0, 31, 32, 60, 80, 120, 191):
            done = asyncio.get_running_loop().create_future()

            async def mitm(r, w, pos=pos):
                try:
                    m1 = await _read(r)
                    # respondedor de verdade em um par de sockets internos
                    ir, iw = r, w
                    # reaproveita a lógica real do accept, mas intercepta a escrita da mensagem 2
                    orig = w.write

                    def patched(d, orig=orig):
                        body = bytearray(d[4:])
                        body[pos] ^= 0x01
                        orig(d[:4] + bytes(body))
                    w.write = patched
                    # devolve m1 ao accept via leitor sintético
                    rd = asyncio.StreamReader()
                    rd.feed_data(_frame(m1))
                    rd.feed_eof()
                    try:
                        await SecureChannel.accept(rd, w, real)
                    except ChannelError:
                        pass
                    await asyncio.sleep(0.05)
                finally:
                    w.close()
                    done.set_result(None)

            server = await asyncio.start_server(mitm, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            r, w = await asyncio.open_connection("127.0.0.1", port)
            with self.assertRaises(ChannelError, msg=f"byte {pos}"):
                await SecureChannel.initiate(r, w, NodeIdentity.generate())
            w.close()
            await done
            server.close()
            try:
                await asyncio.wait_for(server.wait_closed(), 5)
            except asyncio.TimeoutError:
                pass

    async def test_responder_rejects_tampered_message3_every_byte_region(self):
        ia, ib = NodeIdentity.generate(), NodeIdentity.generate()
        for pos in (0, 31, 32, 47, 48, 100, 159):
            srv = await self._server(ib)
            r, w = await self._manual(srv)
            orig = w.write
            count = {"n": 0}

            def patched(d, orig=orig, count=count, pos=pos):
                count["n"] += 1
                if count["n"] == 2:                       # mensagem 3
                    body = bytearray(d[4:])
                    body[pos] ^= 0x80
                    d = d[:4] + bytes(body)
                orig(d)
            w.write = patched
            await SecureChannel.initiate(r, w, ia)        # o iniciador não percebe (só o respondedor confere)
            with self.assertRaises(ChannelError, msg=f"byte {pos}"):
                await srv.result

    async def test_message3_replay_from_another_session_rejected(self):
        """Mensagem 3 gravada de uma sessão não vale em outra (amarra ao hash do handshake)."""
        ia, ib = NodeIdentity.generate(), NodeIdentity.generate()
        srv1 = await self._server(ib)
        r, w = await self._manual(srv1)
        captured = []
        orig = w.write
        w.write = lambda d: (captured.append(d), orig(d))[1]
        await SecureChannel.initiate(r, w, ia)
        await srv1.result
        m3 = captured[1]
        srv2 = await self._server(ib)
        r2, w2 = await self._manual(srv2)
        w2.write(captured[0])                              # outra sessão: m1 reaproveitada...
        await w2.drain()
        await _read(r2)                                    # ...m2 nova (efêmeras novas)
        w2.write(m3)                                       # m3 velha
        await w2.drain()
        with self.assertRaises(ChannelError):
            await srv2.result

    async def test_identity_not_bound_to_other_static_key(self):
        """Quem copia a prova de identidade de A mas usa a PRÓPRIA chave estática não passa (amarra de sessão)."""
        victim, attacker, server_id = NodeIdentity.generate(), NodeIdentity.generate(), NodeIdentity.generate()
        srv = await self._server(server_id)
        r, w = await self._manual(srv)
        ss = sc._SymmetricState()
        e = sc.X25519PrivateKey.generate()
        e_pub = sc._raw_pub(e)
        ss.mix_hash(e_pub)
        ss.encrypt_and_hash(b"")
        w.write(_frame(sc.MAGIC + e_pub))
        m2 = await _read(r)
        re_pub = m2[:32]
        ss.mix_hash(re_pub)
        ss.mix_key(sc._dh(e, re_pub))
        rs_pub = ss.decrypt_and_hash(m2[32:32 + 48])
        ss.mix_key(sc._dh(e, rs_pub))
        ss.decrypt_and_hash(m2[32 + 48:])
        s = sc.X25519PrivateKey.generate()
        s_pub = sc._raw_pub(s)
        part_s = ss.encrypt_and_hash(s_pub)
        ss.mix_key(sc._dh(s, re_pub))
        # prova com a chave do ATACANTE mas fingindo ser a vítima (pub da vítima + assinatura do atacante)
        forged = victim.public_bytes + attacker.sign(sc._SIG_LABEL_I + s_pub + ss.h)
        w.write(_frame(part_s + ss.encrypt_and_hash(forged)))
        await w.drain()
        with self.assertRaises(ChannelError):
            await srv.result

    async def test_signature_over_wrong_label_rejected(self):
        """Assinatura de papel trocado (rótulo do respondedor usada como iniciador) é recusada."""
        ia, server_id = NodeIdentity.generate(), NodeIdentity.generate()
        srv = await self._server(server_id)
        r, w = await self._manual(srv)
        ss = sc._SymmetricState()
        e = sc.X25519PrivateKey.generate()
        e_pub = sc._raw_pub(e)
        ss.mix_hash(e_pub)
        ss.encrypt_and_hash(b"")
        w.write(_frame(sc.MAGIC + e_pub))
        m2 = await _read(r)
        re_pub = m2[:32]
        ss.mix_hash(re_pub)
        ss.mix_key(sc._dh(e, re_pub))
        rs_pub = ss.decrypt_and_hash(m2[32:80])
        ss.mix_key(sc._dh(e, rs_pub))
        ss.decrypt_and_hash(m2[80:])
        s = sc.X25519PrivateKey.generate()
        s_pub = sc._raw_pub(s)
        part_s = ss.encrypt_and_hash(s_pub)
        ss.mix_key(sc._dh(s, re_pub))
        wrong = ia.public_bytes + ia.sign(sc._SIG_LABEL_R + s_pub + ss.h)
        w.write(_frame(part_s + ss.encrypt_and_hash(wrong)))
        await w.drain()
        with self.assertRaises(ChannelError):
            await srv.result

    async def test_expected_identity_checked_before_revealing_ours(self):
        """Identidade inesperada: o iniciador aborta SEM enviar a mensagem 3 (não revela quem é)."""
        ia, ib, other = NodeIdentity.generate(), NodeIdentity.generate(), NodeIdentity.generate()
        srv = await self._server(ib)
        r, w = await self._manual(srv)
        sent = []
        orig = w.write
        w.write = lambda d: (sent.append(d), orig(d))[1]
        with self.assertRaises(ChannelError):
            await SecureChannel.initiate(r, w, ia, expected_peer_id=other.node_id)
        self.assertEqual(len(sent), 1)                      # só a mensagem 1
        self.assertNotIn(ia.public_bytes, b"".join(sent))

    async def test_identities_not_visible_on_the_wire(self):
        ia, ib = NodeIdentity.generate(), NodeIdentity.generate()
        srv = await self._server(ib)
        r, w = await self._manual(srv)
        seen = []
        orig = w.write
        w.write = lambda d: (seen.append(d), orig(d))[1]
        raw = bytearray()
        rd_orig = r.readexactly

        async def spy(n):
            data = await rd_orig(n)
            raw.extend(data)
            return data
        r.readexactly = spy
        await SecureChannel.initiate(r, w, ia)
        await srv.result
        wire = b"".join(seen) + bytes(raw)
        self.assertNotIn(ia.public_bytes, wire)
        self.assertNotIn(ib.public_bytes, wire)

    async def test_transport_counter_starts_at_zero_and_tamper_kills(self):
        ia, ib = NodeIdentity.generate(), NodeIdentity.generate()
        srv = await self._server(ib)
        r, w = await self._manual(srv)
        a = await SecureChannel.initiate(r, w, ia)
        b = await srv.result
        self.assertEqual((a._send_ctr, b._recv_ctr), (0, 0))
        await a.send(b"1")
        await a.send(b"2")
        self.assertEqual(await b.recv(), b"1")
        self.assertEqual(await b.recv(), b"2")
        self.assertEqual((a._send_ctr, b._recv_ctr), (2, 2))
        # reordenação: quadro com contador futuro é recusado
        a._send_ctr += 5
        await a.send(b"3")
        with self.assertRaises(ChannelError):
            await b.recv()

    async def test_truncated_handshake_is_clean_error(self):
        srv = await self._server()
        r, w = await self._manual(srv)
        w.write(struct.pack(">I", 36) + sc.MAGIC)          # promete 36 bytes, entrega 4 e fecha
        await w.drain()
        w.close()
        with self.assertRaises(ChannelError):
            await srv.result


class NoisePrimitivesTests(unittest.TestCase):
    def test_hkdf_matches_rfc5869_expand_semantics(self):
        """O HKDF do Noise (HMAC encadeado) é o Extract+Expand do RFC 5869 com info vazio."""
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        ck, ikm = os.urandom(32), os.urandom(32)
        a, b = sc._hkdf2(ck, ikm)
        okm = HKDF(algorithm=hashes.SHA256(), length=64, salt=ck, info=b"").derive(ikm)
        self.assertEqual((a, b), (okm[:32], okm[32:]))

    def test_nonce_is_little_endian(self):
        self.assertEqual(sc._nonce(1), b"\x00\x00\x00\x00" + b"\x01" + b"\x00" * 7)

    def test_symmetric_state_deterministic_and_order_sensitive(self):
        a, b, c = sc._SymmetricState(), sc._SymmetricState(), sc._SymmetricState()
        for s in (a, b):
            s.mix_hash(b"um")
            s.mix_hash(b"dois")
        c.mix_hash(b"dois")
        c.mix_hash(b"um")
        self.assertEqual(a.h, b.h)
        self.assertNotEqual(a.h, c.h)

    def test_decrypt_failure_does_not_advance_state(self):
        k, ss = os.urandom(32), sc._SymmetricState()
        ss.mix_key(k)
        enc = sc._SymmetricState()
        enc.mix_key(k)
        ct = enc.encrypt_and_hash(b"segredo")
        bad = bytearray(ct)
        bad[0] ^= 1
        with self.assertRaises(ChannelError):
            ss.decrypt_and_hash(bytes(bad))
        self.assertEqual(ss.decrypt_and_hash(ct), b"segredo")   # contador/hash intactos após a falha


if __name__ == "__main__":
    unittest.main()
