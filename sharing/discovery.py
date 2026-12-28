"""
Descoberta de pares na rede local (LAN) por multicast UDP (IPv6 e IPv4).

Fase 22: o IPv6 é o canal preferido -- grupo link-local `ff02::77:7777`, ingressado em TODAS as interfaces e
anunciado em cada uma (o IPv4 continua em paralelo, no grupo 239.255.77.77). Um par visto pelos dois é discado
primeiro por IPv6 (quem chega por último só atualiza o endereço se ele for IPv6, veja `node._on_discovered`).

Cada nó anuncia periodicamente um datagrama JSON minúsculo:
  {"app":"ucd","v":1,"id":<node_id>,"pub":<chave pública hex>,"port":<porta TCP>}

O anúncio NÃO é confiável por si só (qualquer um pode forjá-lo): serve só
para saber ONDE tentar conectar. Quem prova a identidade é o handshake
do canal seguro. O endereço IP vem do remetente do datagrama, nunca do
conteúdo. Datagramas grandes, malformados ou muito frequentes são
descartados.

Limitações: o IPv4 usa só a interface de rede padrão do sistema; só funciona onde a rede permite multicast
(redes de convidados/Wi-Fi com isolamento de clientes costumam bloquear). O anúncio NÃO é assinado: quem está na
LAN pode forjá-lo (por isso o nó limita quantos alvos de descoberta mantém: `max_discovered_targets`).
Para esses casos use a conexão manual por IP:porta.
"""

import asyncio
import json
import logging
import socket
import struct
import sys
import time

from sharing import safejson
from sharing.envelope import BucketTable, RateBucket
from sharing.identity import NodeIdentity, node_id_from_public_bytes
from sharing.netaddr import canonical_host, ip_key, ipv6_available, parse_ip

log = logging.getLogger("ucd.sharing.discovery")

DEFAULT_GROUP = "239.255.77.77"
DEFAULT_GROUP6 = "ff02::77:7777"
DEFAULT_PORT = 47777
MAX_DATAGRAM = 512
MIN_SECONDS_BETWEEN_ANNOUNCES = 1.0


def build_announce(identity: NodeIdentity, tcp_port: int) -> bytes:
    return json.dumps(
        {"app": "ucd", "v": 1, "id": identity.node_id,
         "pub": identity.public_bytes.hex(), "port": int(tcp_port)},
        separators=(",", ":"),
    ).encode("utf-8")


def parse_announce(data: bytes, source_host: str):
    """Retorna (node_id, host, tcp_port) ou None se o datagrama for inválido."""
    if not isinstance(data, (bytes, bytearray)) or len(data) > MAX_DATAGRAM:
        return None
    try:
        msg = safejson.loads(data)
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(msg, dict) or msg.get("app") != "ucd" or msg.get("v") != 1:
        return None
    node_id, pub, port = msg.get("id"), msg.get("pub"), msg.get("port")
    if not isinstance(node_id, str) or not isinstance(pub, str):
        return None
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        return None
    try:
        pub_bytes = bytes.fromhex(pub)
    except ValueError:
        return None
    if len(pub_bytes) != 32 or node_id_from_public_bytes(pub_bytes) != node_id:
        return None
    return node_id, source_host, port


class _Protocol(asyncio.DatagramProtocol):
    def __init__(self, owner):
        self.owner = owner

    def datagram_received(self, data, addr):
        self.owner._on_datagram(data, addr)

    def error_received(self, exc):  # pragma: no cover
        log.debug("erro UDP: %s", exc)


class Discovery:
    """Anuncia este nó e avisa (`on_peer`) quando enxerga outros."""

    def __init__(self, identity, tcp_port, on_peer, *, group=DEFAULT_GROUP,
                 port=DEFAULT_PORT, interval=5.0, pace=None, group6=DEFAULT_GROUP6, ipv6=True):
        self.identity = identity
        self.tcp_port = tcp_port
        self.on_peer = on_peer  # callable(node_id, host, tcp_port), chamado no loop
        self.group = group
        self.port = port
        self.interval = interval
        self._pace = pace            # `async pace(segundos)`: dorme mais com a rede ociosa (ActivityGovernor)
        self._transport = None
        self._transport6 = None
        self.group6 = group6
        self.use_ipv6 = bool(ipv6) and bool(group6)
        self._budget = RateBucket(100.0, 200.0)   # teto GLOBAL de datagramas/s (JSON parse custa CPU)
        # Fase 24: balde por origem (IPv4 = IP, IPv6 = /64), checado ANTES do global: um vizinho barulhento
        # esgota só o próprio balde e não consome o teto global que os demais usam.
        self._per_source = BucketTable(5.0, 10.0, max_keys=512)
        self._task = None
        self._last_seen = {}

    def _make_socket(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):  # Linux/macOS; Windows não tem
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        sock.bind(("", self.port))
        mreq = struct.pack("4sl", socket.inet_aton(self.group), socket.INADDR_ANY)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
        sock.setblocking(False)
        return sock

    def _interfaces(self):
        try:
            return [idx for idx, _name in socket.if_nameindex()]
        except (OSError, AttributeError):  # pragma: no cover - sistema sem if_nameindex
            return [0]

    def _make_socket6(self):
        sock = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            if sys.platform != "win32":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            sock.bind(("::", self.port))
            join = getattr(socket, "IPV6_JOIN_GROUP", getattr(socket, "IPV6_ADD_MEMBERSHIP", 20))
            addr = socket.inet_pton(socket.AF_INET6, self.group6)
            joined = 0
            for idx in self._interfaces():
                try:
                    sock.setsockopt(socket.IPPROTO_IPV6, join, struct.pack("16sI", addr, idx))
                    joined += 1
                except OSError:
                    continue            # interface sem multicast (loopback, túnel...)
            if not joined:
                raise OSError("nenhuma interface aceitou o grupo multicast IPv6")
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_HOPS, 1)
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_LOOP, 1)
            sock.setblocking(False)
            return sock
        except OSError:
            sock.close()
            raise

    async def start(self):
        loop = asyncio.get_running_loop()
        last_exc = None
        try:
            sock = self._make_socket()
            self._transport, _ = await loop.create_datagram_endpoint(lambda: _Protocol(self), sock=sock)
        except OSError as exc:
            last_exc = exc
        if self.use_ipv6 and ipv6_available():
            try:
                sock6 = self._make_socket6()
                self._transport6, _ = await loop.create_datagram_endpoint(lambda: _Protocol(self), sock=sock6)
            except OSError as exc:
                log.debug("descoberta IPv6 indisponível: %s", exc)
                last_exc = last_exc or exc
        if self._transport is None and self._transport6 is None:
            raise last_exc or OSError("descoberta indisponível")
        self._task = loop.create_task(self._announce_loop())

    async def stop(self):
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        for name in ("_transport", "_transport6"):
            tr = getattr(self, name)
            if tr:
                tr.close()
                setattr(self, name, None)

    async def _announce_loop(self):
        payload = build_announce(self.identity, self.tcp_port)
        while True:
            if self._transport6 is not None:        # IPv6 primeiro, em cada interface
                sock6 = self._transport6.get_extra_info("socket")
                for idx in self._interfaces():
                    try:
                        sock6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF, idx)
                        self._transport6.sendto(payload, (self.group6, self.port))
                    except (OSError, AttributeError) as exc:
                        log.debug("falha ao anunciar em IPv6 (if %s): %s", idx, exc)
            if self._transport is not None:
                try:
                    self._transport.sendto(payload, (self.group, self.port))
                except OSError as exc:
                    log.debug("falha ao anunciar: %s", exc)
            if self._pace is not None:
                await self._pace(self.interval)
            else:
                await asyncio.sleep(self.interval)

    def _source_host(self, addr):
        """Host do remetente em forma discável: IPv6 link-local precisa do `%interface` (a zona)."""
        host = addr[0]
        ip = parse_ip(host)
        if ip is not None and ip.version == 6 and "%" not in host and len(addr) >= 4 and addr[3]:
            if ip.is_link_local:
                try:
                    host = f"{host}%{socket.if_indextoname(addr[3])}"
                except (OSError, ValueError):
                    host = f"{host}%{addr[3]}"
        return canonical_host(host)

    def _on_datagram(self, data, addr):
        if len(data) > MAX_DATAGRAM:
            return
        source = self._source_host(addr)
        if not self._per_source.take(ip_key(source) or source) or not self._budget.take():
            return
        parsed = parse_announce(data, source)
        if parsed is None:
            return
        node_id, host, tcp_port = parsed
        if node_id == self.identity.node_id:
            return  # eco do próprio anúncio
        now = time.monotonic()
        if now - self._last_seen.get(node_id, -1e9) < MIN_SECONDS_BETWEEN_ANNOUNCES:
            return
        self._last_seen[node_id] = now
        if len(self._last_seen) > 1024:  # limite de memória contra inundação
            oldest = sorted(self._last_seen, key=self._last_seen.get)[:512]
            for key in oldest:
                self._last_seen.pop(key, None)
        try:
            self.on_peer(node_id, host, tcp_port)
        except Exception:  # pragma: no cover
            log.exception("erro no callback de descoberta")
