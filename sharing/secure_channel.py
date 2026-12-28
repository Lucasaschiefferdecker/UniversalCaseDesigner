"""
Canal seguro ponto a ponto sobre um par (reader, writer) do asyncio.

Fase 11: o handshake próprio das fases 1-10 (estilo SIGMA) foi trocado por
**Noise_XX_25519_ChaChaPoly_SHA256** (https://noiseprotocol.org, revisão 34):

  -> e
  <- e, ee, s, es   + carga {id_R, Sig_R}
  -> s, se          + carga {id_I, Sig_I}

Chaves estáticas X25519 do Noise são EFÊMERAS (novas a cada conexão). A
identidade de longo prazo continua sendo a chave Ed25519 do nó: cada lado
prova que é dono da chave estática da sessão assinando, com a Ed25519,
`rótulo | estática | h` (h = hash do handshake até aquele ponto), o que
amarra a identidade a ESTA sessão (sem repetição entre sessões).

Propriedades: autenticação mútua, sigilo perfeito de encaminhamento,
identidades cifradas (as duas só aparecem dentro de mensagens já cifradas
sob chaves derivadas por DH; a do iniciador só vai depois de o respondedor
se provar), quadros de transporte com contador implícito de 64 bits por
direção (repetição/reordenação/remoção derruba o canal).

Compatibilidade: o byte-mágico mudou (UCD1 -> UCD2). Nós das fases 1-10
NÃO conversam com nós desta versão (falha limpa: "não é um par ...").

Limite honesto: a máquina de estados é uma implementação própria do padrão
Noise sobre as primitivas da biblioteca `cryptography` (não usa uma
biblioteca Noise). Não foi conferida contra vetores de teste oficiais
(sem rede no ambiente de desenvolvimento) nem revisada por terceiros; os
testes provam o comportamento (autenticação, adulteração, repetição,
amarra de identidade), não a interoperabilidade com outras implementações.
A interface pública de `SecureChannel` é a mesma das fases anteriores.
"""

import asyncio
import hashlib
import hmac
import struct

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from sharing.identity import NodeIdentity, node_id_from_public_bytes, verify_signature
from sharing.netaddr import canonical_host

MAGIC = b"UCD2"
PROTO = b"ucd-p2p-v2"
NOISE_NAME = b"Noise_XX_25519_ChaChaPoly_SHA256"
TAG_LEN = 16
DH_LEN = 32
_PAYLOAD_LEN = 32 + 64                       # id Ed25519 + assinatura
_M1_LEN = len(MAGIC) + DH_LEN                # MAGIC | e
_M2_LEN = DH_LEN + (DH_LEN + TAG_LEN) + (_PAYLOAD_LEN + TAG_LEN)
_M3_LEN = (DH_LEN + TAG_LEN) + (_PAYLOAD_LEN + TAG_LEN)
DEFAULT_MAX_FRAME = 64 * 1024
# Fase 22 (disponibilidade): sem estes limites, um par que para de LER (janela TCP zerada) travava `send()`
# para sempre -- com o `_send_lock` preso e, no `broadcast`, todos os outros vizinhos esperando junto -- e um
# `close()` num socket assim nunca terminava.
DEFAULT_SEND_TIMEOUT = 30.0
CLOSE_TIMEOUT = 3.0
_SIG_LABEL_R = b"ucd-noise-id-v2 resp"
_SIG_LABEL_I = b"ucd-noise-id-v2 init"


class ChannelError(Exception):
    """Falha de handshake, de autenticação ou de protocolo no canal."""


def _nonce(counter: int) -> bytes:
    """Nonce do ChaChaPoly no Noise: 4 bytes zero + contador de 64 bits em little-endian."""
    return b"\x00\x00\x00\x00" + counter.to_bytes(8, "little")


def _raw_pub(key) -> bytes:
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def _hkdf2(chaining_key: bytes, ikm: bytes):
    """HKDF do Noise (HMAC-SHA256) com 2 saídas."""
    temp = hmac.new(chaining_key, ikm, hashlib.sha256).digest()
    out1 = hmac.new(temp, b"\x01", hashlib.sha256).digest()
    out2 = hmac.new(temp, out1 + b"\x02", hashlib.sha256).digest()
    return out1, out2


def _dh(private, public_bytes: bytes) -> bytes:
    try:
        return private.exchange(X25519PublicKey.from_public_bytes(public_bytes))
    except ValueError as exc:          # ponto de ordem baixa / tamanho inválido
        raise ChannelError("Chave pública inválida no handshake.") from exc


class _SymmetricState:
    """SymmetricState + CipherState do Noise (só o que o padrão XX precisa)."""

    def __init__(self):
        self.h = hashlib.sha256(NOISE_NAME).digest() if len(NOISE_NAME) > 32 else NOISE_NAME.ljust(32, b"\0")
        self.ck = self.h
        self._k = None
        self._n = 0
        self.mix_hash(MAGIC + PROTO)             # prólogo: ambos precisam concordar

    def mix_hash(self, data: bytes):
        self.h = hashlib.sha256(self.h + data).digest()

    def mix_key(self, ikm: bytes):
        self.ck, k = _hkdf2(self.ck, ikm)
        self._k, self._n = k, 0

    def encrypt_and_hash(self, plain: bytes) -> bytes:
        if self._k is None:
            out = plain
        else:
            out = ChaCha20Poly1305(self._k).encrypt(_nonce(self._n), plain, self.h)
            self._n += 1
        self.mix_hash(out)
        return out

    def decrypt_and_hash(self, data: bytes) -> bytes:
        if self._k is None:
            plain = data
        else:
            try:
                plain = ChaCha20Poly1305(self._k).decrypt(_nonce(self._n), data, self.h)
            except InvalidTag as exc:
                raise ChannelError("Handshake não autenticado.") from exc
            self._n += 1
        self.mix_hash(data)
        return plain

    def split(self):
        return _hkdf2(self.ck, b"")              # (k_iniciador->respondedor, k_respondedor->iniciador)


def _identity_proof(identity: NodeIdentity, label: bytes, static_pub: bytes, h: bytes) -> bytes:
    return identity.public_bytes + identity.sign(label + static_pub + h)


def _check_identity_proof(payload: bytes, label: bytes, static_pub: bytes, h: bytes):
    if len(payload) != _PAYLOAD_LEN:
        raise ChannelError("Prova de identidade malformada.")
    pub, sig = payload[:32], payload[32:]
    if not verify_signature(pub, sig, label + static_pub + h):
        raise ChannelError("Assinatura do par inválida.")
    return pub


async def _write_frame(writer, data: bytes):
    writer.write(struct.pack(">I", len(data)) + data)
    await writer.drain()


async def _read_frame(reader, max_len: int) -> bytes:
    try:
        header = await reader.readexactly(4)
        (size,) = struct.unpack(">I", header)
        if size > max_len:
            raise ChannelError("Quadro maior que o permitido.")
        return await reader.readexactly(size)
    except asyncio.IncompleteReadError as exc:
        raise ChannelError("Conexão encerrada.") from exc
    except (ConnectionError, OSError) as exc:
        raise ChannelError(f"Erro de rede: {exc}") from exc


class SecureChannel:
    """Canal já autenticado e cifrado. Crie via `initiate()` ou `accept()`."""

    def __init__(self, reader, writer, send_key, recv_key, peer_public, peer_id,
                 initiator_id, outbound, max_frame):
        self._reader = reader
        self._writer = writer
        self._send_aead = ChaCha20Poly1305(send_key)
        self._recv_aead = ChaCha20Poly1305(recv_key)
        self._send_ctr = 0   # Noise: o transporte começa no contador 0 (o handshake tem seus próprios)
        self._recv_ctr = 0
        self._send_lock = asyncio.Lock()
        self.peer_public = peer_public
        self.peer_id = peer_id
        self.initiator_id = initiator_id
        self.outbound = outbound
        self.max_frame = max_frame
        self.send_timeout = DEFAULT_SEND_TIMEOUT

    # ---- handshake (Noise_XX) -------------------------------------------

    @classmethod
    async def initiate(cls, reader, writer, identity: NodeIdentity, *,
                       expected_peer_id=None, max_frame=DEFAULT_MAX_FRAME):
        ss = _SymmetricState()
        e = X25519PrivateKey.generate()
        e_pub = _raw_pub(e)

        # -> e
        ss.mix_hash(e_pub)
        ss.encrypt_and_hash(b"")                  # carga vazia, sem chave ainda
        await _write_frame(writer, MAGIC + e_pub)

        # <- e, ee, s, es, carga
        m2 = await _read_frame(reader, _M2_LEN)
        if len(m2) != _M2_LEN:
            raise ChannelError("Resposta de handshake inválida.")
        re_pub = m2[:DH_LEN]
        ss.mix_hash(re_pub)
        ss.mix_key(_dh(e, re_pub))                                    # ee
        rs_pub = ss.decrypt_and_hash(m2[DH_LEN:DH_LEN + DH_LEN + TAG_LEN])
        ss.mix_key(_dh(e, rs_pub))                                    # es
        h_before = ss.h
        payload = ss.decrypt_and_hash(m2[DH_LEN + DH_LEN + TAG_LEN:])
        id_r = _check_identity_proof(payload, _SIG_LABEL_R, rs_pub, h_before)
        peer_id = node_id_from_public_bytes(id_r)
        if expected_peer_id and peer_id != expected_peer_id:
            raise ChannelError("O par não é quem era esperado (identidade diferente).")

        # -> s, se, carga
        s = X25519PrivateKey.generate()
        s_pub = _raw_pub(s)
        part_s = ss.encrypt_and_hash(s_pub)
        ss.mix_key(_dh(s, re_pub))                                    # se
        proof = _identity_proof(identity, _SIG_LABEL_I, s_pub, ss.h)
        part_p = ss.encrypt_and_hash(proof)
        await _write_frame(writer, part_s + part_p)

        k_i2r, k_r2i = ss.split()
        return cls(reader, writer, k_i2r, k_r2i, id_r, peer_id,
                   initiator_id=identity.node_id, outbound=True, max_frame=max_frame)

    @classmethod
    async def accept(cls, reader, writer, identity: NodeIdentity, *,
                     max_frame=DEFAULT_MAX_FRAME):
        m1 = await _read_frame(reader, _M1_LEN)
        if len(m1) != _M1_LEN or m1[:len(MAGIC)] != MAGIC:
            raise ChannelError("Não é um par do Universal Case Designer.")
        ss = _SymmetricState()
        ie_pub = m1[len(MAGIC):]

        # -> e
        ss.mix_hash(ie_pub)
        ss.encrypt_and_hash(b"")

        # <- e, ee, s, es, carga
        e = X25519PrivateKey.generate()
        e_pub = _raw_pub(e)
        ss.mix_hash(e_pub)
        ss.mix_key(_dh(e, ie_pub))                                    # ee
        s = X25519PrivateKey.generate()
        s_pub = _raw_pub(s)
        part_s = ss.encrypt_and_hash(s_pub)
        ss.mix_key(_dh(s, ie_pub))                                    # es
        proof = _identity_proof(identity, _SIG_LABEL_R, s_pub, ss.h)
        part_p = ss.encrypt_and_hash(proof)
        await _write_frame(writer, e_pub + part_s + part_p)

        # -> s, se, carga
        m3 = await _read_frame(reader, _M3_LEN)
        if len(m3) != _M3_LEN:
            raise ChannelError("Handshake final inválido.")
        is_pub = ss.decrypt_and_hash(m3[:DH_LEN + TAG_LEN])
        ss.mix_key(_dh(e, is_pub))                                    # se
        h_before = ss.h
        payload = ss.decrypt_and_hash(m3[DH_LEN + TAG_LEN:])
        id_i = _check_identity_proof(payload, _SIG_LABEL_I, is_pub, h_before)
        peer_id = node_id_from_public_bytes(id_i)

        k_i2r, k_r2i = ss.split()
        return cls(reader, writer, k_r2i, k_i2r, id_i, peer_id,
                   initiator_id=peer_id, outbound=False, max_frame=max_frame)

    # ---- transporte ------------------------------------------------------

    async def send(self, data: bytes):
        if len(data) > self.max_frame:
            raise ChannelError("Mensagem maior que o permitido.")
        async with self._send_lock:
            if self._send_ctr >= 2 ** 63:
                raise ChannelError("Canal esgotado; reconecte.")
            ct = self._send_aead.encrypt(_nonce(self._send_ctr), data, None)
            self._send_ctr += 1
            try:
                await asyncio.wait_for(_write_frame(self._writer, ct), self.send_timeout)
            except asyncio.TimeoutError:
                self.abort()                      # o par não lê: derruba, em vez de prender quem envia
                raise ChannelError("O par parou de ler (envio expirou).") from None
            except (ConnectionError, OSError) as exc:
                raise ChannelError(f"Erro de rede: {exc}") from exc

    async def recv(self) -> bytes:
        ct = await _read_frame(self._reader, self.max_frame + TAG_LEN)
        try:
            data = self._recv_aead.decrypt(_nonce(self._recv_ctr), ct, None)
        except InvalidTag as exc:
            raise ChannelError("Quadro corrompido, repetido ou adulterado.") from exc
        self._recv_ctr += 1
        return data

    def remote_address(self):
        """(host canônico, porta) do par. IPv4-mapeado (pilha dupla) volta como IPv4; IPv6 sem colchetes/zona."""
        try:
            peer = self._writer.get_extra_info("peername")
        except Exception:  # pragma: no cover
            return None
        if not peer or len(peer) < 2:
            return peer
        return (canonical_host(peer[0]), peer[1])

    def abort(self):
        """Fecha na hora, sem esperar o buffer de saída esvaziar (par travado)."""
        try:
            transport = self._writer.transport
            if transport is not None:
                transport.abort()
        except Exception:  # pragma: no cover
            pass

    async def close(self):
        try:
            self._writer.close()
            await asyncio.wait_for(self._writer.wait_closed(), CLOSE_TIMEOUT)
        except asyncio.TimeoutError:
            self.abort()                          # par que não confirma o fechamento não pode prender o chamador
        except (ConnectionError, OSError):
            pass
        except Exception:  # pragma: no cover
            pass
