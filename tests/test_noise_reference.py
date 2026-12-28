"""
Fase 12 — conferência cruzada do handshake Noise_XX contra uma implementação de REFERÊNCIA independente.

Os vetores oficiais do Noise (cacophony/snow) não puderam ser baixados (sem rede no ambiente de desenvolvimento).
Este teste é o melhor substituto possível offline, e NÃO equivale a vetores oficiais: abaixo há uma segunda
implementação, escrita direto da especificação (Noise revisão 34, §5), que interpreta o padrão "XX" a partir dos
TOKENS (e, s, ee, es, se), tanto para escrever quanto para ler mensagens, em vez de ter o fluxo escrito à mão como em
`secure_channel.py`. Com as mesmas chaves fixas e as mesmas cargas, a referência e o `SecureChannel` têm de produzir
BYTES IDÊNTICOS nas três mensagens do handshake e as mesmas chaves de transporte. Isso pega erros de transcrição
(ordem de DH, o que entra no hash, nonce, HKDF), mas não erros que as duas implementações compartilhem por terem sido
escritas com o mesmo entendimento da especificação.
"""

import asyncio
import hashlib
import hmac
import os
import struct
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cryptography.exceptions import InvalidTag  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey  # noqa: E402
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305  # noqa: E402

from sharing import secure_channel as sc  # noqa: E402
from sharing.identity import NodeIdentity  # noqa: E402
from sharing.secure_channel import SecureChannel  # noqa: E402

HASHLEN = 32
DHLEN = 32


# ------------------------------------------------------------------ referência (Noise rev. 34, §3-5)
def pub(k):
    return k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def hmac_hash(key, data):
    return hmac.new(key, data, hashlib.sha256).digest()


def hkdf2(ck, ikm):
    temp = hmac_hash(ck, ikm)
    out1 = hmac_hash(temp, b"\x01")
    return out1, hmac_hash(temp, out1 + b"\x02")


def nonce(n):
    return bytes(4) + struct.pack("<Q", n)


class CipherState:
    def __init__(self, k=None):
        self.k, self.n = k, 0

    def encrypt_with_ad(self, ad, pt):
        if self.k is None:
            return pt
        out = ChaCha20Poly1305(self.k).encrypt(nonce(self.n), pt, ad)
        self.n += 1
        return out

    def decrypt_with_ad(self, ad, ct):
        if self.k is None:
            return ct
        out = ChaCha20Poly1305(self.k).decrypt(nonce(self.n), ct, ad)
        self.n += 1
        return out


class SymmetricState:
    def __init__(self, protocol_name):
        if len(protocol_name) <= HASHLEN:
            self.h = protocol_name + bytes(HASHLEN - len(protocol_name))
        else:
            self.h = hashlib.sha256(protocol_name).digest()
        self.ck = self.h
        self.cs = CipherState()

    def mix_key(self, ikm):
        self.ck, k = hkdf2(self.ck, ikm)
        self.cs = CipherState(k)

    def mix_hash(self, data):
        self.h = hashlib.sha256(self.h + data).digest()

    def encrypt_and_hash(self, pt):
        ct = self.cs.encrypt_with_ad(self.h, pt)
        self.mix_hash(ct)
        return ct

    def decrypt_and_hash(self, ct):
        pt = self.cs.decrypt_with_ad(self.h, ct)
        self.mix_hash(ct)
        return pt

    def split(self):
        k1, k2 = hkdf2(self.ck, b"")
        return CipherState(k1), CipherState(k2)


XX = [("->", ["e"]), ("<-", ["e", "ee", "s", "es"]), ("->", ["s", "se"])]


class RefHandshake:
    """HandshakeState do padrão XX, dirigido pelos tokens; chaves e ordem vêm de fora (determinístico)."""

    def __init__(self, initiator, prologue, s, e):
        self.initiator = initiator
        self.ss = SymmetricState(sc.NOISE_NAME)
        self.ss.mix_hash(prologue)
        self.s, self.e = s, e
        self.rs = self.re = None          # públicas (bytes) do outro lado
        self.step = 0

    def _dh(self, mine, theirs):
        return mine.exchange(X25519PublicKey.from_public_bytes(theirs))

    def _dh_token(self, token):
        i = self.initiator
        # §7.3: "es" = DH(e_i, s_r); "se" = DH(s_i, e_r) — do ponto de vista de cada papel
        if token == "ee":
            return self._dh(self.e, self.re)
        if token == "es":
            return self._dh(self.e, self.rs) if i else self._dh(self.s, self.re)
        if token == "se":
            return self._dh(self.s, self.re) if i else self._dh(self.e, self.rs)
        raise AssertionError(token)

    def _my_turn(self):
        direction = XX[self.step][0]
        return (direction == "->") == self.initiator

    def write_message(self, payload_fn):
        assert self._my_turn()
        out = b""
        for t in XX[self.step][1]:
            if t == "e":
                out += pub(self.e)
                self.ss.mix_hash(pub(self.e))
            elif t == "s":
                out += self.ss.encrypt_and_hash(pub(self.s))
            else:
                self.ss.mix_key(self._dh_token(t))
        out += self.ss.encrypt_and_hash(payload_fn(self.ss.h))
        self.step += 1
        return out

    def read_message(self, msg):
        assert not self._my_turn()
        pos = 0
        for t in XX[self.step][1]:
            if t == "e":
                self.re = msg[pos:pos + DHLEN]
                pos += DHLEN
                self.ss.mix_hash(self.re)
            elif t == "s":
                n = DHLEN + 16 if self.ss.cs.k is not None else DHLEN
                self.rs = self.ss.decrypt_and_hash(msg[pos:pos + n])
                pos += n
            else:
                self.ss.mix_key(self._dh_token(t))
        h_before_payload = self.ss.h
        payload = self.ss.decrypt_and_hash(msg[pos:])
        self.step += 1
        return payload, h_before_payload


# ------------------------------------------------------------------ cano em memória
class MemEnd:
    """Ponta de um cano em memória com a forma (reader, writer) do SecureChannel; registra o que se escreve."""

    def __init__(self):
        self.buf = bytearray()
        self.wake = asyncio.Event()
        self.other = None
        self.written = bytearray()

    async def readexactly(self, n):
        while len(self.buf) < n:
            self.wake.clear()
            await self.wake.wait()
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def write(self, data):
        self.written += data
        self.other.buf += data
        self.other.wake.set()

    async def drain(self):
        return None

    def close(self):
        pass

    async def wait_closed(self):
        return None

    def get_extra_info(self, *a, **k):
        return None


def frames(raw):
    out, i = [], 0
    while i < len(raw):
        (n,) = struct.unpack(">I", raw[i:i + 4])
        out.append(bytes(raw[i + 4:i + 4 + n]))
        i += 4 + n
    return out


def aead_key(channel, which):
    aead = channel._send_aead if which == "send" else channel._recv_aead
    return aead._key if hasattr(aead, "_key") else None


class ReferenceCrossCheck(unittest.IsolatedAsyncioTestCase):

    async def run_real(self, keys, ident_i, ident_r):
        """Handshake REAL com chaves X25519 fixas (ordem de `generate()`: e_i, e_r, s_r, s_i)."""
        it = iter(keys)
        a, b = MemEnd(), MemEnd()
        a.other, b.other = b, a
        with mock.patch.object(sc.X25519PrivateKey, "generate", side_effect=lambda: next(it)):
            acc = asyncio.ensure_future(SecureChannel.accept(b, b, ident_r))
            ini = await SecureChannel.initiate(a, a, ident_i)
            resp = await acc
        return ini, resp, frames(a.written), frames(b.written)

    def reference(self, ident_i, ident_r, e_i, e_r, s_r, s_i):
        """Roda a referência (dois lados) e devolve (m1, m2, m3, cs_i2r, cs_r2i, cs_i2r_resp, cs_r2i_resp)."""
        prologue = sc.MAGIC + sc.PROTO
        ri = RefHandshake(True, prologue, s_i, e_i)
        rr = RefHandshake(False, prologue, s_r, e_r)
        m1 = ri.write_message(lambda h: b"")
        rr.read_message(m1)
        m2 = rr.write_message(lambda h: ident_r.public_bytes + ident_r.sign(sc._SIG_LABEL_R + pub(s_r) + h))
        payload2, h2 = ri.read_message(m2)
        self.assertEqual(payload2[:32], ident_r.public_bytes)
        m3 = ri.write_message(lambda h: ident_i.public_bytes + ident_i.sign(sc._SIG_LABEL_I + pub(s_i) + h))
        payload3, h3 = rr.read_message(m3)
        self.assertEqual(payload3[:32], ident_i.public_bytes)
        return m1, m2, m3, ri.ss.split(), rr.ss.split()

    async def test_handshake_bytes_match_independent_reference(self):
        ident_i, ident_r = NodeIdentity.generate(), NodeIdentity.generate()
        e_i, e_r, s_r, s_i = (X25519PrivateKey.generate() for _ in range(4))
        ini, resp, from_i, from_r = await self.run_real([e_i, e_r, s_r, s_i], ident_i, ident_r)
        m1, m2, m3, (ci_i2r, ci_r2i), (cr_i2r, cr_r2i) = self.reference(ident_i, ident_r, e_i, e_r, s_r, s_i)

        self.assertEqual(from_i[0], sc.MAGIC + m1)          # a real põe o byte-mágico antes de `e` (e carga vazia)
        self.assertEqual(from_r[0], m2)
        self.assertEqual(from_i[1], m3)
        self.assertEqual((len(from_i[0]), len(m2), len(m3)), (sc._M1_LEN, sc._M2_LEN, sc._M3_LEN))

        # as duas pontas da referência chegam às mesmas chaves, e são as do canal real
        self.assertEqual((ci_i2r.k, ci_r2i.k), (cr_i2r.k, cr_r2i.k))
        key_i2r, key_r2i = aead_key(ini, "send"), aead_key(ini, "recv")
        if key_i2r is not None:                            # algumas versões da biblioteca não expõem a chave
            self.assertEqual((key_i2r, key_r2i), (ci_i2r.k, ci_r2i.k))

    async def test_transport_frames_match_reference_ciphertext(self):
        ident_i, ident_r = NodeIdentity.generate(), NodeIdentity.generate()
        e_i, e_r, s_r, s_i = (X25519PrivateKey.generate() for _ in range(4))
        a, b = MemEnd(), MemEnd()
        a.other, b.other = b, a
        it = iter([e_i, e_r, s_r, s_i])
        with mock.patch.object(sc.X25519PrivateKey, "generate", side_effect=lambda: next(it)):
            acc = asyncio.ensure_future(SecureChannel.accept(b, b, ident_r))
            ini = await SecureChannel.initiate(a, a, ident_i)
            resp = await acc
        *_, (ci_i2r, ci_r2i), _ = self.reference(ident_i, ident_r, e_i, e_r, s_r, s_i)
        mark = len(a.written)
        await ini.send(b"primeiro")
        await ini.send(b"segundo")
        got = frames(a.written[mark:])
        self.assertEqual(got[0], ci_i2r.encrypt_with_ad(b"", b"primeiro"))     # contador 0, sem dado associado
        self.assertEqual(got[1], ci_i2r.encrypt_with_ad(b"", b"segundo"))      # contador 1
        self.assertEqual(await resp.recv(), b"primeiro")
        mark = len(b.written)
        await resp.send(b"resposta")
        self.assertEqual(frames(b.written[mark:])[0], ci_r2i.encrypt_with_ad(b"", b"resposta"))

    async def test_reference_detects_a_wrong_dh_order(self):
        """A conferência não é vazia: trocar `es` por `se` na referência muda os bytes e a prova de identidade falha."""
        ident_i, ident_r = NodeIdentity.generate(), NodeIdentity.generate()
        e_i, e_r, s_r, s_i = (X25519PrivateKey.generate() for _ in range(4))
        _, _, from_i, from_r = await self.run_real([e_i, e_r, s_r, s_i], ident_i, ident_r)
        original = RefHandshake._dh_token

        def swapped(self_, token):
            return original(self_, {"es": "se", "se": "es"}.get(token, token))

        with mock.patch.object(RefHandshake, "_dh_token", swapped):
            try:
                _, m2, m3, _, _ = self.reference(ident_i, ident_r, e_i, e_r, s_r, s_i)
            except (InvalidTag, AssertionError, TypeError):
                return                                       # a própria referência já não fecha: ótimo
        self.assertNotEqual(m2, from_r[0])


if __name__ == "__main__":
    unittest.main()
