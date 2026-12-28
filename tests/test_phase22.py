"""Fase 22: prioridade para IPv6 e correções da análise de segurança/disponibilidade da rede P2P.

O ambiente de desenvolvimento NÃO tem IPv6 (socket AF_INET6 dá "Address family not supported"): o que depende de rede
IPv6 de verdade é testado com sockets/funções simuladas; o resto (endereços, políticas, ordenação) é lógica pura.
"""
import asyncio
import socket
import time
import types
import unittest

from sharing import netaddr
from sharing.addrpolicy import is_safe_remote_address, is_safe_remote_host, network_key, source_key
from sharing.discovery import Discovery
from sharing.identity import NodeIdentity
from sharing.nat import is_public_ip
from sharing.node import Node, NodeConfig
from sharing.peercache import make_invite, parse_invite
from sharing.punch import PunchConfig, PunchManager, _valid_ip, validate_hp_data
from sharing.secure_channel import ChannelError, SecureChannel
from tests.test_node import fast_config, wait_for

NID = "a" * 64
SID = "0123456789abcdef"


class AddressTextTests(unittest.TestCase):
    def test_canonical_forms_collapse(self):
        self.assertEqual(netaddr.canonical_host("2606:4700:0:0:0:0:0:1111"), "2606:4700::1111")
        self.assertEqual(netaddr.canonical_host("[2606:4700::1111]"), "2606:4700::1111")
        self.assertEqual(netaddr.canonical_host("::FFFF:1.2.3.4"), "1.2.3.4")
        self.assertEqual(netaddr.canonical_host("Exemplo.COM"), "exemplo.com")

    def test_hostport_roundtrip_and_ambiguity(self):
        self.assertEqual(netaddr.format_hostport("2606:4700::1111", 47778), "[2606:4700::1111]:47778")
        self.assertEqual(netaddr.format_hostport("1.2.3.4", 5), "1.2.3.4:5")
        self.assertEqual(netaddr.split_hostport("[2606:4700::1111]:47778"), ("2606:4700::1111", 47778))
        self.assertEqual(netaddr.split_hostport("1.2.3.4:5"), ("1.2.3.4", 5))
        for bad in ("2606:4700::1111:47778", "[::1]", "[::1]:0", "host:99999", "", "[::1:80"):
            with self.assertRaises(ValueError, msg=bad):
                netaddr.split_hostport(bad)

    def test_ipv6_first_ordering_is_stable_and_deduplicated(self):
        hints = [("1.2.3.4", 1), ("2606:4700::1", 2), ("1.2.3.4", 1), ("2606:4700:0::1", 2), ("5.6.7.8", 3),
                 ("2606:4700::9", 4)]
        self.assertEqual(netaddr.sort_hints(hints),
                         [("2606:4700::1", 2), ("2606:4700::9", 4), ("1.2.3.4", 1), ("5.6.7.8", 3)])
        self.assertEqual(netaddr.sort_hints(hints, limit=2), [("2606:4700::1", 2), ("2606:4700::9", 4)])
        self.assertEqual(netaddr.sort_hints([("x", True), None, ("a",)]), [])

    def test_ipv6_source_limit_is_per_64_not_per_address(self):
        a, b = "2606:4700:1:2:aaaa::1", "2606:4700:1:2:bbbb::2"          # mesmo /64 (privacidade troca o sufixo)
        self.assertEqual(source_key(a), source_key(b))
        self.assertNotEqual(source_key(a), source_key("2606:4700:1:3::1"))
        self.assertEqual(source_key("::ffff:8.8.8.8"), "8.8.8.8")
        self.assertEqual(network_key("2606:4700:1:2::5"), network_key("2606:4700:1:ffff::5"))   # /48 igual

    def test_invites_and_peer_cache_accept_ipv6(self):
        text = make_invite(NID, "2606:4700::1111", 47778)
        self.assertEqual(text, f"ucd://[2606:4700::1111]:47778/{NID}")
        self.assertEqual(parse_invite(text), (NID, "2606:4700::1111", 47778))
        self.assertEqual(parse_invite(f"ucd://1.2.3.4:5/{NID}"), (NID, "1.2.3.4", 5))
        for bad in (f"ucd://2606:4700::1111:47778/{NID}", f"ucd://[2606:4700::1111%eth0]:5/{NID}",
                    f"ucd://[nao-ip]:5/{NID}"):
            with self.assertRaises(ValueError, msg=bad):
                parse_invite(bad)


class AddressPolicyTests(unittest.TestCase):
    def test_transition_prefixes_cannot_smuggle_local_ipv4(self):
        for evil in ("2002:7f00:1::1",            # 6to4 de 127.0.0.1
                     "2002:c0a8:101::1",          # 6to4 de 192.168.1.1
                     "64:ff9b::7f00:1",           # NAT64 de 127.0.0.1
                     "2001:0:4136:e378:8000:63bf:3fff:fdd2",   # Teredo
                     "3fff::1"):                  # documentação
            self.assertFalse(is_safe_remote_host(evil), evil)
            self.assertFalse(is_public_ip(evil), evil)

    def test_ipv6_rules_still_allow_real_addresses_and_block_local_ones(self):
        self.assertTrue(is_safe_remote_host("2606:4700::1111"))
        self.assertTrue(is_safe_remote_host("[2606:4700::1111]"))
        self.assertTrue(is_safe_remote_address("2606:4700::1111", 47778))
        for local in ("::1", "fe80::1", "fd00::1", "fc00::1", "::", "ff02::1", "2001:db8::1", "::ffff:127.0.0.1",
                      "::ffff:192.168.0.1"):
            self.assertFalse(is_safe_remote_host(local), local)

    def test_zone_id_never_comes_from_another_node(self):
        self.assertFalse(is_safe_remote_host("2606:4700::1111%eth0"))
        self.assertFalse(is_safe_remote_host("fe80::1%eth0"))
        self.assertTrue(is_safe_remote_host("fe80::1%eth0", allow_private=True))       # escolha local da LAN
        self.assertIsNotNone(network_key("fe80::1%eth0"))                              # não levanta exceção


class ListenAndConnectTests(unittest.IsolatedAsyncioTestCase):
    def test_listen_socket_families(self):
        s4 = netaddr.make_listen_socket("0.0.0.0", 0)
        self.addCleanup(s4.close)
        self.assertEqual(s4.family, socket.AF_INET)
        sd = netaddr.make_listen_socket(None, 0)
        self.addCleanup(sd.close)
        if netaddr.ipv6_available():
            self.assertEqual(sd.family, socket.AF_INET6)
            self.assertEqual(sd.getsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY), 0)     # pilha dupla
        else:
            self.assertEqual(sd.family, socket.AF_INET)         # sem IPv6 no sistema: cai para IPv4

    async def test_literal_connection_and_hostname_fallback_to_ipv4(self):
        async def serve(r, w):
            w.write(b"ok")
            await w.drain()
            w.close()
        srv = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        try:
            r, w = await netaddr.open_connection_ipv6_first("127.0.0.1", port, 2.0)
            self.assertEqual(await r.readexactly(2), b"ok")
            w.close()
            r, w = await netaddr.open_connection_ipv6_first("localhost", port, 2.0)    # v6 falha -> v4 vence
            self.assertEqual(await r.readexactly(2), b"ok")
            w.close()
        finally:
            srv.close()

    async def _race(self, v6_delay, v4_delay, v6_ok=True):
        """Corrida simulada: IPv6 e IPv4 do mesmo nome, com atrasos controlados. Devolve (quem venceu, fechados)."""
        closed = []

        class W:
            def __init__(self, tag):
                self.tag = tag

            def close(self):
                closed.append(self.tag)

        async def fake_open(host, port, **_kw):
            tag = "v6" if ":" in host else "v4"
            await asyncio.sleep(v6_delay if tag == "v6" else v4_delay)
            if tag == "v6" and not v6_ok:
                raise OSError("rede inalcançável")
            return tag, W(tag)

        async def fake_gai(host, port, **_kw):
            return [(socket.AF_INET, 1, 6, "", ("192.0.2.1", port)),
                    (socket.AF_INET6, 1, 6, "", ("2001:db8::1", port, 0, 0))]

        loop = asyncio.get_running_loop()
        orig_open, orig_gai = netaddr.asyncio.open_connection, loop.getaddrinfo
        netaddr.asyncio.open_connection, loop.getaddrinfo = fake_open, fake_gai
        try:
            tag, _w = await netaddr.open_connection_ipv6_first("exemplo.test", 80, 3.0, he_delay=0.2)
        finally:
            netaddr.asyncio.open_connection, loop.getaddrinfo = orig_open, orig_gai
        await asyncio.sleep(0.05)
        return tag, closed

    async def test_ipv6_wins_when_it_answers_within_the_head_start(self):
        tag, closed = await self._race(v6_delay=0.05, v4_delay=0.0)
        self.assertEqual(tag, "v6")                 # o IPv4 nem chegou a começar
        self.assertEqual(closed, [])

    async def test_ipv4_takes_over_when_ipv6_is_slow_or_down(self):
        tag, closed = await self._race(v6_delay=1.0, v4_delay=0.0)
        self.assertEqual(tag, "v4")
        tag, _ = await self._race(v6_delay=0.0, v4_delay=0.0, v6_ok=False)       # IPv6 falha na hora: IPv4 já entra
        self.assertEqual(tag, "v4")


class SecureChannelAvailabilityTests(unittest.IsolatedAsyncioTestCase):
    async def _stalled_pair(self):
        """Par autenticado em que o servidor NUNCA lê depois do handshake (janela TCP zerada)."""
        ida, idb = NodeIdentity.generate(), NodeIdentity.generate()
        ready = asyncio.get_running_loop().create_future()
        done = asyncio.Event()

        async def handler(r, w):
            ch = await SecureChannel.accept(r, w, idb)
            ready.set_result(ch)
            await done.wait()

        lsock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        lsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        lsock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        lsock.bind(("127.0.0.1", 0))
        lsock.listen(4)
        srv = await asyncio.start_server(handler, sock=lsock)
        port = lsock.getsockname()[1]
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        client = await SecureChannel.initiate(r, w, ida)
        server_side = await ready
        self.addCleanup(lambda: (done.set(), srv.close()))
        return client, server_side

    async def test_send_to_a_peer_that_stopped_reading_times_out_instead_of_hanging(self):
        client, _server = await self._stalled_pair()
        client.send_timeout = 0.5
        chunk = b"x" * 60000
        started = time.monotonic()
        with self.assertRaises(ChannelError):
            for _ in range(5000):                       # ~300 MB: bem além dos buffers do kernel
                await client.send(chunk)
        self.assertLess(time.monotonic() - started, 10.0)

    async def test_close_on_a_stalled_peer_returns(self):
        client, _server = await self._stalled_pair()
        client.send_timeout = 0.3
        with self.assertRaises(ChannelError):
            for _ in range(5000):
                await client.send(b"y" * 60000)
        t0 = time.monotonic()
        await client.close()
        self.assertLess(time.monotonic() - t0, 5.0)

    async def test_remote_address_is_canonical_pair(self):
        client, server = await self._stalled_pair()
        host, port = server.remote_address()
        self.assertEqual(host, "127.0.0.1")
        self.assertIsInstance(port, int)


class NodeHardeningTests(unittest.TestCase):
    def _node(self, **kw):
        node = Node(NodeIdentity.generate(), fast_config(**kw))
        node.start()
        self.addCleanup(node.stop)
        return node

    def test_seed_hints_from_other_nodes_are_never_dialed_unfiltered(self):
        node = self._node(allow_private_addresses=False)
        dialed = []

        async def fake_dial(host, port, **kw):
            dialed.append((host, port))
            return types.SimpleNamespace(ok=False, reason="unreachable")

        node.dial = fake_dial
        hints = [("127.0.0.1", 22), ("10.0.0.5", 5000), ("192.168.1.9", 4444), ("2002:7f00:1::1", 5000),
                 ("fe80::1%eth0", 5000), ("203.0.113.9", 80), ("2606:4700::1111", 5000), ("8.8.8.8", 5000)]
        node._call(node._open_link("b" * 64, hints), 10.0)
        self.assertEqual(dialed, [("2606:4700::1111", 5000), ("8.8.8.8", 5000)])     # IPv6 antes de IPv4

    def test_discovery_announces_are_capped(self):
        node = self._node(max_discovered_targets=3)
        for i in range(40):
            node._call_sync(node._on_discovered, f"{i:064x}", "127.0.0.1", 1)
        self.assertLessEqual(len(node._discovered_targets), 3)
        self.assertLessEqual(len(node.addr_book), 3)        # nem o livro de endereços é inundado

    def test_ipv6_discovery_sighting_beats_ipv4_one(self):
        node = self._node()
        nid = "c" * 64
        node._call_sync(node._on_discovered, nid, "fe80::1%lo", 5000)
        node._call_sync(node._on_discovered, nid, "127.0.0.1", 5000)
        self.assertEqual(node._discovered_targets[nid].host, "fe80::1%lo")

    def test_own_address_needs_witnesses_from_different_subnets(self):
        node = self._node(allow_private_addresses=False, obs_quorum=2)
        victim = "203.0.113.77"
        for i in range(10):                                  # um atacante reconectando 10x, sempre da mesma sub-rede
            node._call_sync(node._note_observed, victim, "198.51.100.5", f"{i:064x}")
        self.assertEqual(node.own_addresses(), [])
        node._call_sync(node._note_observed, victim, "192.0.2.50", "e" * 64)       # segunda sub-rede concorda
        self.assertEqual([h for h, _ in node.own_addresses()], [victim])

    def test_own_addresses_lists_ipv6_before_ipv4(self):
        node = self._node(allow_private_addresses=False, obs_quorum=2)
        for host in ("203.0.113.77", "2606:4700::1111"):
            for witness in ("198.51.100.5", "192.0.2.50"):
                node._call_sync(node._note_observed, host, witness, "f" * 64)
        self.assertEqual([h for h, _ in node.own_addresses()], ["2606:4700::1111", "203.0.113.77"])

    def test_ping_and_msg_floods_are_rate_limited_then_cut(self):
        node = self._node(light_rate=1.0, light_burst=3)
        conn = types.SimpleNamespace(light=None, light_drops=0)
        accepted = sum(1 for _ in range(10) if node._light_ok(conn))
        self.assertEqual(accepted, 3)
        with self.assertRaises(ChannelError):
            for _ in range(500):
                node._light_ok(conn)

    def test_transfer_links_are_limited_per_subnet(self):
        node = self._node(allow_private_addresses=False, max_links_per_subnet=2)

        def fake(host):
            ch = types.SimpleNamespace(remote_address=lambda: (host, 1))
            return types.SimpleNamespace(channel=ch, closed=False)

        self.addCleanup(lambda: setattr(node, "_links", {}))      # os falsos não sabem fechar; o stop() fecharia
        node._links = {"1" * 64: fake("203.0.113.1"), "2" * 64: fake("203.0.113.2")}
        self.assertFalse(node._link_subnet_has_room("203.0.113.3"))           # mesma /24
        self.assertTrue(node._link_subnet_has_room("198.51.100.3"))
        node._links = {"3" * 64: fake("2606:4700:1:1::1"), "4" * 64: fake("2606:4700:1:2::1")}
        self.assertFalse(node._link_subnet_has_room("2606:4700:1:9::7"))      # mesmo /48

    def test_broadcast_does_not_wait_for_a_stalled_peer(self):
        node = self._node()
        self.addCleanup(lambda: setattr(node, "_peers", {}))
        node._peers = {f"{i:064x}": object() for i in range(4)}

        async def fake_send(pid, payload):
            if pid.endswith("0"):
                await asyncio.sleep(1.5)                      # o vizinho que não lê
            return not pid.endswith("1")

        node._send_payload = fake_send
        t0 = time.monotonic()
        count = node._call(node._broadcast_payload(b"x"), 5.0)
        self.assertEqual(count, 3)
        self.assertLess(time.monotonic() - t0, 2.5)           # ~1,5 s no total, não a soma

    def test_connect_to_ipv6_literal_is_canonicalized(self):
        node = self._node()
        node.connect("[2606:4700:0:0:0:0:0:1111]", 5000)
        self.assertTrue(wait_for(lambda: ("2606:4700::1111", 5000) in node._static_targets))
        for t in list(node._static_targets.values()):
            self.assertEqual(t.host, "2606:4700::1111")


class PunchIpv6Tests(unittest.TestCase):
    def test_hp_envelope_accepts_ipv6_endpoints(self):
        data = {"op": "req", "to": NID, "sid": SID, "eps": [["2606:4700::1111", 40000], ["203.0.113.5", 40000]],
                "nat": "open"}
        validate_hp_data(data)
        for bad in ("fe80::1%eth0", "[::1]", "2606:4700::1111/64", "x" * 60, ""):
            self.assertFalse(_valid_ip(bad), bad)
            data = {"op": "req", "to": NID, "sid": SID, "eps": [[bad, 40000]], "nat": "open"}
            with self.assertRaises(ValueError):
                validate_hp_data(data)

    def test_remote_endpoint_choice_puts_ipv6_first_and_drops_smuggled_ones(self):
        fake = types.SimpleNamespace(cfg=PunchConfig())
        raw = [("8.8.8.8", 40000), ("2606:4700::1111", 40001), ("2002:7f00:1::1", 40002),
               ("64:ff9b::7f00:1", 40003), ("::1", 40004)]
        picked = PunchManager._pick_remote(fake, raw, None)
        self.assertEqual(picked, [("2606:4700::1111", 40001), ("8.8.8.8", 40000)])


class DiscoveryIpv6Tests(unittest.TestCase):
    def test_link_local_sender_keeps_its_zone_for_dialing(self):
        d = Discovery(types.SimpleNamespace(node_id="x" * 64, public_bytes=b""), 5000, lambda *a: None)
        host = d._source_host(("fe80::1234", 47777, 0, 1))
        self.assertTrue(host.startswith("fe80::1234%"))
        self.assertEqual(d._source_host(("::ffff:192.168.1.5", 47777, 0, 0)), "192.168.1.5")
        self.assertEqual(d._source_host(("2606:4700::1111", 47777, 0, 0)), "2606:4700::1111")

    def test_datagram_flood_is_budgeted(self):
        seen = []
        d = Discovery(types.SimpleNamespace(node_id="x" * 64, public_bytes=b""), 5000,
                      lambda *a: seen.append(a))
        for _ in range(2000):
            d._on_datagram(b"x" * 600, ("192.168.1.5", 1))          # grande demais: nem entra no JSON
        d._budget.tokens = 0.0
        d._budget.stamp = time.monotonic()
        d._on_datagram(b"{}", ("192.168.1.5", 1))                    # sem fichas: descartado antes do parse
        self.assertEqual(seen, [])


if __name__ == "__main__":
    unittest.main()
