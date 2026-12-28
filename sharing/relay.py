"""
Fase 12 — relay de dados por nó público (último recurso quando não há conexão direta).

Problema: dois nós atrás de NAT que o furo da Fase 10 não consegue ligar (NAT simétrico, CGNAT, firewall)
e que não são vizinhos da malha um do outro não conseguiam transferir entre si. Um terceiro nó que seja
vizinho de AMBOS pode servir de ponte.

Como funciona (tudo sobre as conexões da malha que já existem, mensagens `{"type": "rly", ...}`):

  A -> R   open {ref, to=B}          pede uma sessão com B
  R -> B   inc  {rid, from=A}        R avisa B (só se B for vizinho de R)
  B -> R   acc  {rid}  | rej {rid, reason}
  R -> A   ok   {ref, rid} | no {ref, reason}
  A <-> R <-> B   d {rid, b=base64}  bytes opacos nos dois sentidos
  qualquer lado   x {rid}            encerra

Sobre esses bytes, A e B fazem o MESMO handshake Noise_XX da Fase 11 (`SecureChannel`), de ponta a ponta:
A exige a identidade de B (`expected_peer_id`) e B confere quem chegou. O relay só enxerga o handshake
(chaves efêmeras e blocos cifrados) e depois texto cifrado: NÃO consegue ler nem alterar o conteúdo sem derrubar
o canal (o contador/tag AEAD acusa). Ele pode, sim, derrubar a sessão, atrasar, ou ver quem fala com quem e
quanto (metadados) — esse é o custo honesto de usar um intermediário.

Quem oferece relay (`RelayConfig.serve`, desligado por padrão: gasta a banda de quem oferece) se protege com:
sessões simultâneas (total e por nó), limite de aberturas por minuto por origem, velocidade por sessão e
direção, teto de bytes e de ociosidade por sessão, fila limitada por direção (estourou = sessão encerrada).

Quem usa o relay (`RelayConfig.enabled`) só o faz DEPOIS de tentar conexão direta e furo de NAT, e escolhe entre
os vizinhos que se declararam relay (`rly` no `link_req`/`link_ok`), preferindo os que o mapa de rotas mostra
ligados ao destino.

Limites (honestos): o relay mede o tráfego na ponte (metadados visíveis); não há incentivo/contabilidade para
quem oferece; um relay malicioso pode negar serviço (o cliente tenta outro candidato e o resto da malha segue
funcionando); só IPv4/IPv6 já suportados pelo transporte da malha (o relay não depende de IP).
"""

import asyncio
import base64
import binascii
import json
import logging
import os
import time
from collections import deque
from dataclasses import dataclass

from sharing.ids import is_content_hash
from sharing.secure_channel import ChannelError, SecureChannel

log = logging.getLogger("ucd.sharing.relay")

RELAY_KINDS = frozenset({"rly"})
CHUNK = 16 * 1024                 # bytes crus por mensagem `d` (base64 + JSON cabe em qualquer max_frame >= 48 KiB)
MAX_B64 = (CHUNK * 4) // 3 + 16
MAX_STREAM_BUFFER = 1024 * 1024   # bytes recebidos e ainda não lidos por um lado; acima disso a sessão cai
OPS = frozenset({"open", "inc", "acc", "rej", "ok", "no", "d", "x"})
_REASONS = ("disabled", "busy", "unreachable", "banned", "self", "limit", "bad", "timeout", "refused")


@dataclass
class RelayConfig:
    enabled: bool = True              # usar relay como último recurso (depois de direto e furo de NAT)
    serve: bool = False               # OFERECER relay a outros nós
    max_sessions: int = 16            # sessões simultâneas servidas (total)
    max_sessions_per_node: int = 4    # ... e por nó de origem
    opens_per_minute: int = 12        # aberturas aceitas por minuto de uma mesma origem
    rate_bytes: int = 512 * 1024      # bytes/s por sessão e por direção
    max_session_bytes: int = 512 * 1024 * 1024
    queue_bytes: int = 2 * 1024 * 1024  # fila por direção; estourou = sessão encerrada
    idle_timeout: float = 120.0
    open_timeout: float = 8.0         # espera pelo `ok` do relay (que espera o `acc` do destino)
    handshake_timeout: float = 10.0   # handshake Noise de ponta a ponta, que atravessa a ponte
    max_candidates: int = 3           # relays tentados por conexão
    max_incoming: int = 8             # sessões relayadas em que SOMOS o destino, simultâneas


def _b64(data):
    return base64.b64encode(data).decode("ascii")


def _unb64(text):
    if not isinstance(text, str) or len(text) > MAX_B64:
        raise ValueError("dados inválidos")
    try:
        return base64.b64decode(text.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
        raise ValueError("dados inválidos") from exc


def encode(obj):
    return json.dumps(obj, separators=(",", ":")).encode("utf-8")


def _valid_ref(v):
    return isinstance(v, str) and 1 <= len(v) <= 32 and v.isalnum()


def _valid_rid(v):
    return isinstance(v, str) and len(v) == 16 and all(c in "0123456789abcdef" for c in v)


def validate_message(msg):
    """Confere o FORMATO de uma mensagem `rly`. Levanta ValueError se for inválida."""
    if not isinstance(msg, dict) or msg.get("op") not in OPS:
        raise ValueError("operação desconhecida")
    op = msg["op"]
    if op == "open":
        if not _valid_ref(msg.get("ref")) or not is_content_hash(msg.get("to")):
            raise ValueError("pedido malformado")
    elif op == "inc":
        if not _valid_rid(msg.get("rid")) or not is_content_hash(msg.get("from")):
            raise ValueError("aviso malformado")
    elif op in ("acc", "x"):
        if not _valid_rid(msg.get("rid")):
            raise ValueError("sessão inválida")
    elif op == "rej":
        if not _valid_rid(msg.get("rid")) or not isinstance(msg.get("reason", ""), str):
            raise ValueError("recusa malformada")
    elif op == "ok":
        if not _valid_ref(msg.get("ref")) or not _valid_rid(msg.get("rid")):
            raise ValueError("resposta malformada")
    elif op == "no":
        if not _valid_ref(msg.get("ref")) or not isinstance(msg.get("reason", ""), str):
            raise ValueError("resposta malformada")
    elif op == "d":
        if not _valid_rid(msg.get("rid")) or not isinstance(msg.get("b"), str) or len(msg["b"]) > MAX_B64:
            raise ValueError("dados malformados")


def _reason(msg):
    r = msg.get("reason")
    return r if isinstance(r, str) and r in _REASONS else "refused"


class TokenBucket:
    """Velocidade média `rate` bytes/s com rajada de 1 s. `delay(n)` diz quanto esperar antes de enviar n bytes."""

    def __init__(self, rate, now=time.monotonic):
        self.rate = float(rate)
        self._now = now
        self._tokens = self.rate
        self._last = now()

    def delay(self, n):
        if self.rate <= 0:
            return 0.0
        t = self._now()
        self._tokens = min(self.rate, self._tokens + (t - self._last) * self.rate)
        self._last = t
        self._tokens -= n
        return 0.0 if self._tokens >= 0 else -self._tokens / self.rate


class RelayStream:
    """
    Fluxo de bytes sobre o relay, com a forma de (reader, writer) que o `SecureChannel` espera.
    `feed` recebe o que chegou; `write`+`drain` enviam em pedaços de até CHUNK bytes.
    """

    def __init__(self, send_chunk, on_close):
        self._send_chunk = send_chunk       # corrotina(bytes) -> bool
        self._on_close = on_close           # chamada UMA vez, ao fechar localmente
        self._buf = bytearray()
        self._wake = asyncio.Event()
        self._eof = False
        self._closed = False
        self._pending = bytearray()
        self._send_lock = asyncio.Lock()

    # ---- entrada
    def feed(self, data):
        if self._eof:
            return False
        if len(self._buf) + len(data) > MAX_STREAM_BUFFER:
            self.feed_eof()
            return False
        self._buf += data
        self._wake.set()
        return True

    def feed_eof(self):
        self._eof = True
        self._wake.set()

    async def readexactly(self, n):
        while len(self._buf) < n:
            if self._eof:
                partial = bytes(self._buf)
                self._buf.clear()
                raise asyncio.IncompleteReadError(partial, n)
            self._wake.clear()
            await self._wake.wait()
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    # ---- saída
    def write(self, data):
        if self._closed:
            raise ConnectionResetError("fluxo do relay fechado")
        self._pending += data

    async def drain(self):
        async with self._send_lock:
            while self._pending:
                if self._closed:
                    raise ConnectionResetError("fluxo do relay fechado")
                chunk = bytes(self._pending[:CHUNK])
                del self._pending[:CHUNK]
                if not await self._send_chunk(chunk):
                    self._pending.clear()
                    raise ConnectionResetError("o relay não entregou os dados")

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.feed_eof()
        try:
            self._on_close()
        except Exception:  # pragma: no cover
            log.debug("erro ao fechar fluxo do relay", exc_info=True)

    async def wait_closed(self):
        return None

    def get_extra_info(self, name, default=None):
        return default


class _Session:
    """Sessão SERVIDA por este nó entre `a` (quem abriu) e `b` (destino)."""

    def __init__(self, rid, a, b, cfg):
        self.rid = rid
        self.a = a
        self.b = b
        self.created = time.monotonic()
        self.last = self.created
        self.active = False
        self.closed = False
        self.accepted = asyncio.Event()
        self.reject_reason = None
        self.bytes = 0
        self.queues = {a: asyncio.Queue(), b: asyncio.Queue()}   # destino -> fila de chunks
        self.queued = {a: 0, b: 0}
        self.buckets = {a: TokenBucket(cfg.rate_bytes), b: TokenBucket(cfg.rate_bytes)}
        self.pumps = []

    def other(self, pid):
        return self.b if pid == self.a else self.a


class RelayManager:

    def __init__(self, node, cfg=None):
        self.node = node
        self.cfg = cfg or RelayConfig()
        self._sessions = {}        # rid -> _Session (SERVIDAS)
        self._opens = {}           # origem -> deque de instantes
        self._pending = {}         # ref -> (relay_id, Future)   (como CLIENTE)
        self._streams = {}         # (relay_id, rid) -> RelayStream   (cliente e destino)
        self._incoming = 0
        self._tasks = set()
        self._janitor = None
        self._closed = False
        self.stats = {"served": 0, "refused": 0, "bytes": 0, "opened": 0, "failed": 0, "accepted": 0}

    # ------------------------------------------------------------ ciclo de vida

    def start(self):
        self._janitor = asyncio.get_running_loop().create_task(self._janitor_loop())

    async def close(self):
        self._closed = True
        if self._janitor is not None:
            self._janitor.cancel()
        for s in list(self._sessions.values()):
            await self._end_session(s, notify=True)
        for st in list(self._streams.values()):
            st.feed_eof()
        for _, fut in list(self._pending.values()):
            if not fut.done():
                fut.cancel()
        tasks = list(self._tasks)
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _spawn(self, coro):
        t = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        return t

    @property
    def serving(self):
        return bool(self.cfg.serve)

    def status(self):
        return {"serve": bool(self.cfg.serve), "enabled": bool(self.cfg.enabled),
                "sessions": len(self._sessions), "incoming": self._incoming,
                "streams": len(self._streams), "stats": dict(self.stats)}

    # ------------------------------------------------------------ mensagens

    async def handle(self, from_id, msg):
        try:
            validate_message(msg)
        except ValueError:
            return
        op = msg["op"]
        if op == "open":
            await self._on_open(from_id, msg)
        elif op == "inc":
            await self._on_inc(from_id, msg)
        elif op in ("acc", "rej"):
            self._on_answer(from_id, msg)
        elif op in ("ok", "no"):
            self._on_reply(from_id, msg)
        elif op == "d":
            await self._on_data(from_id, msg)
        elif op == "x":
            await self._on_close(from_id, msg["rid"])

    def peer_disconnected(self, pid):
        """Um vizinho da malha caiu: as sessões que passavam por ele terminam."""
        for s in [s for s in self._sessions.values() if pid in (s.a, s.b)]:
            self._spawn(self._end_session(s, notify=True))
        for key, st in list(self._streams.items()):
            if key[0] == pid:
                st.feed_eof()
        for ref, (rid_relay, fut) in list(self._pending.items()):
            if rid_relay == pid and not fut.done():
                fut.set_result(("no", "unreachable"))

    # ------------------------------------------------------------ lado RELAY

    def _allow_open(self, origin):
        q = self._opens.setdefault(origin, deque())
        now = time.monotonic()
        while q and now - q[0] > 60.0:
            q.popleft()
        if len(q) >= self.cfg.opens_per_minute:
            return False
        q.append(now)
        if len(self._opens) > 512:
            for k in [k for k, v in self._opens.items() if not v or now - v[-1] > 60.0]:
                self._opens.pop(k, None)
        return True

    async def _no(self, to, ref, reason):
        self.stats["refused"] += 1
        await self.node._send_payload(to, encode({"type": "rly", "op": "no", "ref": ref, "reason": reason}))

    async def _on_open(self, a, msg):
        node, cfg = self.node, self.cfg
        ref, b = msg["ref"], msg["to"]
        if not cfg.serve or self._closed:
            return await self._no(a, ref, "disabled")
        if b == node.node_id or b == a:
            return await self._no(a, ref, "self")
        if node.bans.is_banned(a) or node.bans.is_banned(b):
            return await self._no(a, ref, "banned")
        if not self._allow_open(a):
            return await self._no(a, ref, "limit")
        if (len(self._sessions) >= cfg.max_sessions
                or sum(1 for s in self._sessions.values() if s.a == a) >= cfg.max_sessions_per_node):
            return await self._no(a, ref, "busy")
        if b not in node._peers:
            return await self._no(a, ref, "unreachable")
        rid = os.urandom(8).hex()
        s = _Session(rid, a, b, cfg)
        self._sessions[rid] = s
        self._spawn(self._run_open(s, ref))

    async def _run_open(self, s, ref):
        node, cfg = self.node, self.cfg
        sent = await node._send_payload(s.b, encode({"type": "rly", "op": "inc", "rid": s.rid, "from": s.a}))
        if sent:
            try:
                await asyncio.wait_for(s.accepted.wait(), cfg.open_timeout)
            except asyncio.TimeoutError:
                pass
        if s.closed:
            return
        if not s.accepted.is_set() or s.reject_reason:
            reason = s.reject_reason or ("timeout" if sent else "unreachable")
            self._sessions.pop(s.rid, None)
            s.closed = True
            await self._no(s.a, ref, reason if reason in _REASONS else "refused")
            return
        s.active = True
        s.last = time.monotonic()
        s.pumps = [self._spawn(self._pump(s, s.a)), self._spawn(self._pump(s, s.b))]
        self.stats["served"] += 1
        await node._send_payload(s.a, encode({"type": "rly", "op": "ok", "ref": ref, "rid": s.rid}))

    def _on_answer(self, b, msg):
        s = self._sessions.get(msg["rid"])
        if s is None or s.b != b or s.active:
            return
        if msg["op"] == "rej":
            s.reject_reason = _reason(msg)
        s.accepted.set()

    async def _pump(self, s, target):
        """Entrega à `target` o que chegou do outro lado, respeitando a velocidade da sessão."""
        q, bucket = s.queues[target], s.buckets[target]
        try:
            while not s.closed:
                chunk = await q.get()
                if chunk is None:
                    return
                s.queued[target] -= len(chunk)
                wait = bucket.delay(len(chunk))
                if wait > 0:
                    await asyncio.sleep(wait)
                ok = await self.node._send_payload(
                    target, encode({"type": "rly", "op": "d", "rid": s.rid, "b": _b64(chunk)}))
                if not ok:
                    break
                s.bytes += len(chunk)
                self.stats["bytes"] += len(chunk)
                if s.bytes > self.cfg.max_session_bytes:
                    break
        except asyncio.CancelledError:
            raise
        if not s.closed:
            await self._end_session(s, notify=True)

    async def _end_session(self, s, notify):
        if s.closed and s.rid not in self._sessions:
            return
        s.closed = True
        self._sessions.pop(s.rid, None)
        for q in s.queues.values():
            q.put_nowait(None)
        for t in s.pumps:
            if t is not asyncio.current_task():
                t.cancel()
        s.accepted.set()
        if notify:
            for pid in (s.a, s.b):
                if pid in self.node._peers:
                    try:
                        await self.node._send_payload(pid, encode({"type": "rly", "op": "x", "rid": s.rid}))
                    except Exception:  # pragma: no cover
                        pass

    async def _janitor_loop(self):
        try:
            while True:
                nap = max(0.2, min(5.0, self.cfg.idle_timeout / 4))
                gov = getattr(self.node, "governor", None)
                if gov is not None and not self._sessions:
                    await gov.sleep(nap)            # sem sessões de relay: nada a vigiar, dorme mais
                else:
                    await asyncio.sleep(nap)
                now = time.monotonic()
                for s in list(self._sessions.values()):
                    if now - s.last > self.cfg.idle_timeout:
                        await self._end_session(s, notify=True)
        except asyncio.CancelledError:
            pass

    # ------------------------------------------------------------ dados / fim

    async def _on_data(self, from_id, msg):
        rid = msg["rid"]
        st = self._streams.get((from_id, rid))
        if st is not None:                       # sou ponta (A ou B) e `from_id` é o meu relay
            try:
                data = _unb64(msg["b"])
            except ValueError:
                return st.feed_eof()
            if not st.feed(data):
                await self._send_close(from_id, rid)
            return
        s = self._sessions.get(rid)              # sou o relay
        if s is None or from_id not in (s.a, s.b) or not s.active:
            return
        try:
            data = _unb64(msg["b"])
        except ValueError:
            return await self._end_session(s, notify=True)
        target = s.other(from_id)
        if s.queued[target] + len(data) > self.cfg.queue_bytes:
            return await self._end_session(s, notify=True)      # remetente rápido demais para a velocidade da sessão
        s.queued[target] += len(data)
        s.last = time.monotonic()
        s.queues[target].put_nowait(data)

    async def _on_close(self, from_id, rid):
        st = self._streams.pop((from_id, rid), None)
        if st is not None:
            st.feed_eof()
            return
        s = self._sessions.get(rid)
        if s is not None and from_id in (s.a, s.b):
            await self._end_session(s, notify=True)

    async def _send_close(self, relay_id, rid):
        await self.node._send_payload(relay_id, encode({"type": "rly", "op": "x", "rid": rid}))

    # ------------------------------------------------------------ lado DESTINO (B)

    async def _on_inc(self, relay_id, msg):
        node, cfg = self.node, self.cfg
        rid, origin = msg["rid"], msg["from"]

        async def rej(reason):
            await node._send_payload(relay_id, encode({"type": "rly", "op": "rej", "rid": rid, "reason": reason}))

        if not cfg.enabled or self._closed or node._stopping:
            return await rej("disabled")
        if origin == node.node_id:
            return await rej("self")
        if node.bans.is_banned(origin):
            return await rej("banned")
        if self._incoming >= cfg.max_incoming or (relay_id, rid) in self._streams:
            return await rej("busy")
        stream = self._make_stream(relay_id, rid)
        self._streams[(relay_id, rid)] = stream
        self._incoming += 1
        await node._send_payload(relay_id, encode({"type": "rly", "op": "acc", "rid": rid}))
        self._spawn(self._serve_incoming(stream, relay_id, rid, origin))

    def _make_stream(self, relay_id, rid):
        node = self.node

        async def send_chunk(chunk):
            return await node._send_payload(
                relay_id, encode({"type": "rly", "op": "d", "rid": rid, "b": _b64(chunk)}))

        def on_close():
            if self._streams.pop((relay_id, rid), None) is not None and not self._closed:
                self._spawn(self._send_close(relay_id, rid))

        return RelayStream(send_chunk, on_close)

    async def _serve_incoming(self, stream, relay_id, rid, origin):
        node = self.node
        try:
            try:
                channel = await asyncio.wait_for(
                    SecureChannel.accept(stream, stream, node.identity, max_frame=node.config.max_frame),
                    self.cfg.handshake_timeout)
            except (ChannelError, asyncio.TimeoutError, OSError) as exc:
                log.debug("handshake relayado (entrada) falhou: %s", exc)
                stream.close()
                return
            pid = channel.peer_id
            if pid != origin or pid == node.node_id or node.bans.is_banned(pid):
                await channel.close()
                return
            self.stats["accepted"] += 1
            await self._adopt(channel, relay_id)
        finally:
            self._incoming = max(0, self._incoming - 1)

    async def _adopt(self, channel, relay_id):
        """Registra o canal e-a-e como conexão de transferência e a roda até o fim."""
        from sharing.node import _Conn
        node = self.node
        conn = _Conn(channel, kind="link")
        conn.relayed = True
        conn.relay_via = relay_id
        node._register_link(conn)
        await node._run_link(conn)

    # ------------------------------------------------------------ lado ORIGEM (A)

    def candidates(self, peer_id):
        """Vizinhos que declararam oferecer relay, com os ligados ao destino (segundo o mapa) primeiro."""
        node = self.node
        topo = node.topology
        scored = []
        for pid, conn in node._peers.items():
            if pid == peer_id or conn.closed or not getattr(conn, "relay_capable", False):
                continue
            if node.bans.is_banned(pid):
                continue
            linked = False
            if topo is not None:
                rec = topo.map.get(pid)
                if rec is not None:
                    linked = peer_id in rec["data"]["nbrs"]
            scored.append((0 if linked else 1, conn.since, pid))
        scored.sort()
        return [pid for _, _, pid in scored[:max(1, self.cfg.max_candidates)]]

    async def connect(self, peer_id):
        """Abre um link de transferência com `peer_id` por algum relay. True se abriu. Nunca levanta por falha de rede."""
        node, cfg = self.node, self.cfg
        if not cfg.enabled or self._closed or not is_content_hash(peer_id) or node.bans.is_banned(peer_id):
            return False
        for relay_id in self.candidates(peer_id):
            self.stats["opened"] += 1
            try:
                if await self._connect_via(relay_id, peer_id):
                    return True
            except (ChannelError, OSError, asyncio.TimeoutError):
                pass
            self.stats["failed"] += 1
        return False

    async def _connect_via(self, relay_id, peer_id):
        node, cfg = self.node, self.cfg
        ref = os.urandom(8).hex()
        fut = asyncio.get_running_loop().create_future()
        self._pending[ref] = (relay_id, fut)
        try:
            if not await node._send_payload(relay_id, encode({"type": "rly", "op": "open", "ref": ref, "to": peer_id})):
                return False
            try:
                answer = await asyncio.wait_for(fut, cfg.open_timeout + 2.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                return False
        finally:
            self._pending.pop(ref, None)
        if answer[0] != "ok":
            return False
        rid = answer[1]
        stream = self._make_stream(relay_id, rid)
        self._streams[(relay_id, rid)] = stream
        try:
            channel = await asyncio.wait_for(
                SecureChannel.initiate(stream, stream, node.identity, expected_peer_id=peer_id,
                                       max_frame=node.config.max_frame),
                cfg.handshake_timeout)
        except (ChannelError, asyncio.TimeoutError, OSError):
            stream.close()
            return False
        if node.bans.is_banned(channel.peer_id) or node._stopping:
            await channel.close()
            return False
        self._spawn(self._adopt(channel, relay_id))
        return True

    def _on_reply(self, from_id, msg):
        entry = self._pending.get(msg["ref"])
        if entry is None or entry[0] != from_id or entry[1].done():
            return
        if msg["op"] == "ok":
            entry[1].set_result(("ok", msg["rid"]))
        else:
            entry[1].set_result(("no", _reason(msg)))
