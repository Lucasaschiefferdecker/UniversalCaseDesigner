"""
Fase 10 — furo de NAT coordenado (sharing/punch.py).

Tudo roda em localhost: não existe NAT de verdade aqui. O que é provado é o protocolo (sondagem,
coordenação assinada pela malha, conexões simultâneas, papéis por node_id, handshake e admissão do link),
com sockets reais e o FILTRO do roteador simulado pelos ganchos `gate_out`/`gate_in` de `PunchConfig`.
"""

import asyncio
import os
import socket
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sharing import bans as bans_mod  # noqa: E402
from sharing.envelope import make_envelope  # noqa: E402
from sharing.errors import ShareError  # noqa: E402
from sharing.identity import NodeIdentity  # noqa: E402
from sharing.node import DialResult, Node  # noqa: E402
from sharing.punch import (  # noqa: E402
    HP_KIND, PREAMBLE_MAGIC, PunchConfig, PunchManager, PunchSocket, _Session, classify_nat,
    reuse_socket, validate_hp_data,
)
from sharing.catalog import CatalogConfig  # noqa: E402
from sharing.netsearch import SearchConfig  # noqa: E402
from sharing.store import ContentStore  # noqa: E402
from tests.test_netsearch import big_pkg, manual_topology  # noqa: E402
from tests.test_transfer import Recorder, fast_config, wait_for  # noqa: E402

NID = "ab" * 32
SID = "0123456789abcdef"


def req_data(**kw):
    d = {"op": "req", "to": NID, "sid": SID, "eps": [["203.0.113.5", 40000]], "nat": "cone"}
    d.update(kw)
    return d


# ----------------------------------------------------------------------------
class ValidationTests(unittest.TestCase):

    def test_valid_messages(self):
        validate_hp_data(req_data())
        validate_hp_data(req_data(op="ack", nat="open", eps=[["198.51.100.7", 1024], ["192.168.1.9", 50000]]))
        validate_hp_data({"op": "no", "to": NID, "sid": SID, "reason": "busy"})

    def test_rejects_bad_shapes(self):
        bad = [
            "texto", None, [], {},
            req_data(op="boom"),
            req_data(to="xyz"),
            req_data(to=NID.upper()),
            req_data(sid="short"),
            req_data(sid="G" * 16),
            req_data(eps=[]),
            req_data(eps=[["203.0.113.5", 40000]] * 4),
            req_data(eps="203.0.113.5:40000"),
            req_data(eps=[["203.0.113.5"]]),
            req_data(eps=[["example.com", 40000]]),
            req_data(eps=[["::1%lo", 40000]]),     # Fase 22: IPv6 literal agora vale; zona (%) nunca
            req_data(eps=[["203.0.113.5", 0]]),
            req_data(eps=[["203.0.113.5", 70000]]),
            req_data(eps=[["203.0.113.5", True]]),
            req_data(eps=[["203.0.113.5", "40000"]]),
            req_data(eps=[["999.1.1.1", 40000]]),
            req_data(nat="weird"),
            req_data(extra=1),
            req_data(reason="x"),
            {"op": "no", "to": NID, "sid": SID},
            {"op": "no", "to": NID, "sid": SID, "reason": ""},
            {"op": "no", "to": NID, "sid": SID, "reason": "x" * 25},
            {"op": "no", "to": NID, "sid": SID, "reason": "busy", "eps": [["203.0.113.5", 40000]]},
        ]
        for data in bad:
            with self.subTest(data=data):
                with self.assertRaises(ValueError):
                    validate_hp_data(data)

    def test_validator_is_registered_for_verifiable_bans(self):
        self.assertIs(bans_mod.CONTENT_VALIDATORS[HP_KIND], validate_hp_data)


class ClassifyTests(unittest.TestCase):

    def test_table(self):
        cases = [
            ([], None, "unknown"),
            ([("203.0.113.5", 40000)], "192.168.0.10", "unknown"),
            ([("203.0.113.5", 40000), ("203.0.113.5", 40000)], "192.168.0.10", "cone"),
            ([("203.0.113.5", 40000), ("203.0.113.5", 40001)], "192.168.0.10", "symmetric"),
            ([("192.168.0.10", 40000)], "192.168.0.10", "open"),
            ([("192.168.0.10", 40000), ("192.168.0.10", 40000)], "192.168.0.10", "open"),
            ([("203.0.113.5", 40000), ("198.51.100.9", 40000)], "192.168.0.10", "unknown"),
            # sem NAT, mas porta diferente por destino: algo no meio está reescrevendo -> simétrico
            ([("192.168.0.10", 40000), ("192.168.0.10", 40009)], "192.168.0.10", "symmetric"),
        ]
        for obs, lan, expected in cases:
            with self.subTest(obs=obs):
                self.assertEqual(classify_nat(obs, lan), expected)


class EndpointRuleTests(unittest.TestCase):
    """`_pick_remote`: o que vale a pena tentar (e o que um nó malicioso não consegue nos fazer atacar)."""

    def mgr(self, **kw):
        return PunchManager(object(), PunchConfig(**kw))

    def test_public_only_by_default(self):
        m = self.mgr()
        raw = [("203.0.113.5", 40000), ("127.0.0.1", 40000), ("10.0.0.5", 40000), ("169.254.1.1", 40000)]
        # 203.0.113.0/24 é documentação (não "global"); usa um IP público de verdade
        raw = [("8.8.8.8", 40000)] + raw
        self.assertEqual(m._pick_remote(raw, "1.2.3.4"), [("8.8.8.8", 40000)])

    def test_low_ports_are_refused(self):
        m = self.mgr()
        self.assertEqual(m._pick_remote([("8.8.8.8", 22), ("8.8.4.4", 1023)], None), [])
        self.assertEqual(m._pick_remote([("8.8.8.8", 1024)], None), [("8.8.8.8", 1024)])

    def test_same_nat_uses_only_lan_addresses(self):
        m = self.mgr()
        raw = [("8.8.8.8", 40000), ("192.168.1.9", 50000), ("127.0.0.1", 50001), ("169.254.3.3", 50002),
               ("192.168.1.10", 80)]
        self.assertEqual(m._pick_remote(raw, "8.8.8.8"), [("192.168.1.9", 50000)])
        # outra NAT: o endereço da LAN do par é inútil (e perigoso de tentar)
        self.assertEqual(m._pick_remote(raw, "9.9.9.9"), [("8.8.8.8", 40000)])

    def test_allow_private_takes_everything_and_caps_at_two(self):
        m = self.mgr(allow_private=True)
        raw = [("127.0.0.1", 40000), ("127.0.0.1", 40000), ("10.0.0.2", 22), ("8.8.8.8", 40000)]
        got = m._pick_remote(raw, None)
        self.assertEqual(len(got), 2)
        self.assertEqual(got[0], ("8.8.8.8", 40000))             # públicos primeiro, sem duplicata


class SocketTests(unittest.TestCase):

    def run_async(self, coro):
        return asyncio.run(coro)

    def test_listener_and_connector_share_the_port(self):
        async def go():
            seen = []
            target = await asyncio.start_server(lambda r, w: seen.append(w.get_extra_info("peername")),
                                                "127.0.0.1", 0)
            tport = target.sockets[0].getsockname()[1]
            ps = PunchSocket("127.0.0.1")
            await ps.start(lambda r, w: None)
            reader, writer = await ps.connect("127.0.0.1", tport, 2.0)
            await asyncio.sleep(0.1)
            local = writer.get_extra_info("sockname")[1]
            writer.close()
            ps.close()
            target.close()
            return ps.port, local, seen

        port, local, seen = self.run_async(go())
        self.assertEqual(local, port)                      # a conexão saiu da MESMA porta que escuta
        self.assertEqual(seen[0][1], port)                 # e é assim que o outro lado a enxerga

    def test_refused_connect_fails_fast_and_socket_is_reusable(self):
        async def go():
            ps = PunchSocket("127.0.0.1")
            await ps.start(lambda r, w: None)
            free = socket.socket()
            free.bind(("127.0.0.1", 0))
            dead_port = free.getsockname()[1]
            free.close()
            t0 = time.monotonic()
            for _ in range(3):                             # várias tentativas na mesma porta P
                with self.assertRaises(OSError):
                    await ps.connect("127.0.0.1", dead_port, 2.0)
            elapsed = time.monotonic() - t0
            ps.close()
            return elapsed

        self.assertLess(self.run_async(go()), 1.5)

    def test_close_does_not_wait_for_accepted_connections(self):
        async def go():
            got = asyncio.get_running_loop().create_future()
            ps = PunchSocket("127.0.0.1")
            await ps.start(lambda r, w: got.set_result((r, w)))
            r, w = await asyncio.open_connection("127.0.0.1", ps.port)
            sr, sw = await asyncio.wait_for(got, 2.0)
            t0 = time.monotonic()
            ps.close()                                     # Python 3.12: wait_closed() esperaria sw fechar
            elapsed = time.monotonic() - t0
            sw.write(b"ok")
            await sw.drain()
            data = await asyncio.wait_for(r.readexactly(2), 2.0)
            w.close()
            sw.close()
            return elapsed, data

        elapsed, data = self.run_async(go())
        self.assertLess(elapsed, 0.2)
        self.assertEqual(data, b"ok")                      # a conexão aceita continua viva depois de fechar o listener

    def test_reuse_socket_binds_requested_port(self):
        s = reuse_socket(0, "127.0.0.1")
        port = s.getsockname()[1]
        s2 = reuse_socket(port, "127.0.0.1")               # mesma porta, os dois com REUSEADDR/REUSEPORT
        self.assertEqual(s2.getsockname()[1], port)
        s.close()
        s2.close()


class ManagerUnitTests(unittest.TestCase):

    def test_reply_only_counts_from_the_expected_peer(self):
        async def go():
            m = PunchManager(object(), PunchConfig())
            peer = NodeIdentity.generate()
            other = NodeIdentity.generate()
            sess = _Session(SID, peer.node_id, "initiator")
            m._sessions[SID] = sess
            data = {"op": "ack", "to": NID, "sid": SID, "eps": [["8.8.8.8", 40000]], "nat": "cone"}
            forged = make_envelope(other, HP_KIND, data)
            m._on_reply(forged)
            self.assertFalse(sess.ack.done())              # outra chave não responde pelo par
            m._on_reply(make_envelope(peer, HP_KIND, data))
            self.assertTrue(sess.ack.done())
            second = make_envelope(peer, HP_KIND, {"op": "no", "to": NID, "sid": SID, "reason": "busy"})
            m._on_reply(second)                            # a segunda resposta não sobrescreve a primeira
            self.assertEqual(sess.ack.result()["op"], "ack")
            # sessão desconhecida ou de papel errado: ignorada
            m._on_reply(make_envelope(peer, HP_KIND, dict(data, sid="f" * 16)))
            resp = _Session("e" * 16, peer.node_id, "responder")
            m._sessions[resp.sid] = resp
            m._on_reply(make_envelope(peer, HP_KIND, dict(data, sid=resp.sid)))
            self.assertFalse(resp.ack.done())

        asyncio.run(go())

    def test_probe_service_is_rate_limited_and_capped(self):
        m = PunchManager(object(), PunchConfig(enabled=True, probe_burst=3, probe_rate=0.0001, max_probes=2))
        self.assertTrue(all(m.can_serve_probe("p1") for _ in range(3)))
        self.assertFalse(m.can_serve_probe("p1"))          # estourou o balde deste par
        self.assertTrue(m.can_serve_probe("p2"))           # outro par tem o seu
        m._probes_open = 2
        self.assertFalse(m.can_serve_probe("p3"))          # teto global de conexões de sondagem
        self.assertFalse(PunchManager(object(), PunchConfig()).can_serve_probe("x"))   # desligado


# ----------------------------------------------------------------------------
class PunchNetCase(unittest.TestCase):
    """Nós reais em localhost, topologia MANUAL (cadeias controladas), sem recuo para a malha."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.nodes = []
        self._n = 0
        self.fake_nat = None

    def punch_cfg(self, **kw):
        base = dict(enabled=True, allow_private=True, punch_window=3.0, coord_timeout=3.0,
                    probe_timeout=2.0, attempt_timeout=0.8, retry_interval=0.1, link_timeout=3.0,
                    fail_cooldown=60.0)
        base.update(kw)
        return PunchConfig(**base)

    def make_node(self, punch=None, store=False, mesh_fallback=False, **kw):
        self._n += 1
        cfg = fast_config(topology=manual_topology(), allow_mesh_fallback=mesh_fallback,
                          punch=punch if punch is not None else self.punch_cfg(), **kw)
        cfg.admission_wait = 0.2
        if store:
            cfg.search = SearchConfig(window=1.2, own_rate=50, own_burst=50)
            cfg.catalog = CatalogConfig(flush_interval=0.1)
        rec = Recorder()
        node = Node(NodeIdentity.generate(), cfg, rec,
                    store=ContentStore(os.path.join(self.tmp.name, f"s{self._n}")) if store else None)
        node.start()
        node.rec = rec
        self.nodes.append(node)
        self.addCleanup(node.stop)
        return node

    def hide_direct_dials(self, node):
        """Simula 'o endereço do par não é discável' (NAT sem porta aberta): discagens xfer diretas falham."""
        real = node.dial

        async def dial(host, port, expected_id=None, purpose="mesh", *a, **kw):
            if purpose == "xfer":
                return DialResult(False, "unreachable")
            return await real(host, port, expected_id, purpose, *a, **kw)

        node.dial = dial

    def chain(self, count, **kw):
        nodes = [self.make_node(**kw) for _ in range(count)]
        for left, right in zip(nodes, nodes[1:]):
            right.connect("127.0.0.1", left.tcp_port)
        self.assertTrue(wait_for(lambda: all(
            len(n.peers()) == (1 if i in (0, count - 1) else 2) for i, n in enumerate(nodes)), 15))
        self.assertTrue(wait_for(lambda: all(len(n.route_map()) == count for n in nodes), 20))
        return nodes

    def last_state(self, node, state):
        return [e for e in node.rec.events if e.get("type") == "punch" and e.get("state") == state]


class PunchFlowTests(PunchNetCase):

    def test_two_nodes_that_only_share_a_neighbor_get_a_direct_link(self):
        a, n, b = self.chain(3)
        t0 = time.monotonic()
        self.assertTrue(a.punch(b.node_id, timeout=20))
        self.assertLess(time.monotonic() - t0, 5.0)
        self.assertIn(b.node_id, a.links())
        self.assertTrue(wait_for(lambda: a.node_id in b.links(), 5))
        # a malha continua com 15 vagas intactas: nenhum vizinho novo
        self.assertEqual(len(a.peers()), 1)
        self.assertEqual(len(b.peers()), 1)
        self.assertEqual(a.punch_status()["stats"]["ok"], 1)
        self.assertEqual(a.punch_status()["last"]["role"], "initiator")
        self.assertTrue(wait_for(lambda: b.punch_status()["last"] is not None, 5))
        self.assertTrue(b.punch_status()["last"]["ok"])
        self.assertEqual(b.punch_status()["last"]["role"], "responder")
        # o vizinho do meio só repassou e serviu sondagens
        st = n.punch_status()["stats"]
        self.assertGreaterEqual(st["relayed"], 2)                    # pedido e resposta
        self.assertGreaterEqual(st["probes_served"], 2)
        self.assertTrue(wait_for(lambda: a.punch_status()["active"] == 0 and b.punch_status()["active"] == 0, 5))
        self.assertEqual(len(self.last_state(a, "ok")), 1)

    def test_the_direct_link_carries_data_when_mesh_fallback_is_off(self):
        a, n, b = self.chain(3, store=True)
        self.hide_direct_dials(a)                                    # sem porta aberta nos dois: só o furo resolve
        self.hide_direct_dials(b)
        data, h = big_pkg(title="Capinha via furo")
        b.store.put(data)
        res = a.network_search("furo")
        self.assertEqual(res["total"], 1)
        self.assertTrue(a.fetch(h, timeout=25))
        self.assertTrue(a.store.has(h))
        self.assertIn(b.node_id, a.links())                          # a transferência passou pelo link furado
        # quem iniciou pode ter sido B (a resposta da pesquisa já abre o link direto até A)
        self.assertTrue(wait_for(lambda: a.punch_status()["stats"]["ok"] + b.punch_status()["stats"]["ok"] >= 1, 5))
        self.assertEqual(len(a.links()), 1)

    def test_background_punch_upgrades_a_mesh_fallback(self):
        a = self.make_node(mesh_fallback=True)
        b = self.make_node(mesh_fallback=True)
        self.hide_direct_dials(a)
        b.connect("127.0.0.1", a.tcp_port)
        self.assertTrue(wait_for(lambda: len(a.peers()) == 1 and len(b.peers()) == 1, 10))

        async def go():
            t0 = time.monotonic()
            how = await a.ensure_link(b.node_id, ())
            return how, time.monotonic() - t0

        how, elapsed = a._call(go(), 15)
        self.assertEqual(how, "mesh")                                # não esperou pelo furo
        self.assertLess(elapsed, 2.0)
        self.assertTrue(wait_for(lambda: b.node_id in a.links(), 10))    # e o link direto apareceu depois
        self.assertTrue(wait_for(lambda: a.node_id in b.links(), 5))

    def test_simulated_port_restricted_nat_needs_both_sides_to_try(self):
        """O roteador só deixa entrar quem recebeu uma saída antes: exige as duas pontas ao mesmo tempo."""
        sent = set()                                                 # (porta local, endpoint destino) já "enviados"

        def gate_out(sess, ep):
            sent.add((sess.psock.port, ep))
            # só passa se o par já mandou algo para a NOSSA porta externa
            return any(dst == ("127.0.0.1", sess.psock.port) and port != sess.psock.port
                       for port, dst in sent) or False

        a, n, b = self.chain(3, punch=self.punch_cfg(gate_out=gate_out, punch_window=6.0))
        self.assertTrue(a.punch(b.node_id, timeout=25))
        self.assertIn(b.node_id, a.links())
        sent_from = {p for p, _ in sent}
        self.assertEqual(len(sent_from), 2)                          # os DOIS lados tentaram

    def test_inbound_filter_alone_does_not_block_when_outbound_opens_the_path(self):
        seen_in = []

        def gate_in(sess, peer):
            seen_in.append((sess.psock.port, peer))
            return len(seen_in) > 1                                  # a primeira conexão "se perde"; a seguinte passa

        a, n, b = self.chain(3, punch=self.punch_cfg(gate_in=gate_in, punch_window=6.0))
        self.assertTrue(a.punch(b.node_id, timeout=25))
        self.assertGreaterEqual(len(seen_in), 2)

    def test_crossed_requests_end_with_exactly_one_link(self):
        a, n, b = self.chain(3)
        results = {}

        def run(name, node, peer):
            try:
                results[name] = node.punch(peer, timeout=25)
            except Exception as exc:                                 # pragma: no cover
                results[name] = exc

        import threading
        threads = [threading.Thread(target=run, args=("a", a, b.node_id)),
                   threading.Thread(target=run, args=("b", b, a.node_id))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(40)
        self.assertTrue(wait_for(lambda: b.node_id in a.links() and a.node_id in b.links(), 10), results)
        self.assertEqual(len(a.links()), 1)
        self.assertEqual(len(b.links()), 1)
        self.assertTrue(wait_for(lambda: a.punch_status()["active"] == 0 and b.punch_status()["active"] == 0, 10))

    def test_second_call_with_an_existing_link_is_instant(self):
        a, n, b = self.chain(3)
        self.assertTrue(a.punch(b.node_id, timeout=20))
        t0 = time.monotonic()
        self.assertTrue(a.punch(b.node_id, timeout=20))
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual(a.punch_status()["stats"]["started"], 1)


class PunchFailureTests(PunchNetCase):

    def test_no_one_on_the_other_side_times_out_and_cools_down(self):
        a, n, b = self.chain(3, punch=self.punch_cfg(gate_out=lambda s, ep: False, punch_window=1.0))
        t0 = time.monotonic()
        self.assertFalse(a.punch(b.node_id, timeout=20))
        self.assertLess(time.monotonic() - t0, 8.0)
        last = a.punch_status()["last"]
        self.assertFalse(last["ok"])
        self.assertEqual(last["reason"], "timeout")
        self.assertEqual(a.links(), [])
        # nova tentativa imediata: é barrada pelo cooldown (não martela o par)
        t0 = time.monotonic()
        self.assertFalse(a.punch(b.node_id, timeout=20))
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual(a.punch_status()["stats"]["started"], 1)
        self.assertTrue(wait_for(lambda: a.punch_status()["active"] == 0 and b.punch_status()["active"] == 0, 5))

    def test_symmetric_nat_stops_before_bothering_the_peer(self):
        a = self.make_node(punch=self.punch_cfg(obs_hook=lambda i, port: port + i))   # 2ª sondagem vê outra porta
        n1, n2, b = self.make_node(), self.make_node(), self.make_node()
        a.connect("127.0.0.1", n1.tcp_port)
        a.connect("127.0.0.1", n2.tcp_port)
        b.connect("127.0.0.1", n1.tcp_port)
        self.assertTrue(wait_for(lambda: len(a.peers()) == 2 and len(n1.peers()) == 2, 10))
        self.assertTrue(wait_for(lambda: len(a.route_map()) == 4 and len(b.route_map()) == 4, 20))
        self.assertFalse(a.punch(b.node_id, timeout=20))
        self.assertEqual(a.punch_status()["nat_type"], "symmetric")
        self.assertEqual(a.punch_status()["last"]["reason"], "symmetric")
        self.assertEqual(b.punch_status()["stats"]["started"], 0)    # B nem ficou sabendo
        # lembra por um tempo: não repete a sondagem à toa
        started = a.punch_status()["stats"]["started"]
        self.assertFalse(a.punch(b.node_id, timeout=5))
        self.assertEqual(a.punch_status()["stats"]["started"], started)

    def test_symmetric_peer_refuses(self):
        n1, n2 = self.make_node(), self.make_node()
        a = self.make_node()
        b = self.make_node(punch=self.punch_cfg(obs_hook=lambda i, port: port + i))
        a.connect("127.0.0.1", n1.tcp_port)
        b.connect("127.0.0.1", n1.tcp_port)
        b.connect("127.0.0.1", n2.tcp_port)
        self.assertTrue(wait_for(lambda: len(b.peers()) == 2 and len(n1.peers()) == 2, 10))
        self.assertTrue(wait_for(lambda: len(a.route_map()) == 4 and len(b.route_map()) == 4, 20))
        self.assertFalse(a.punch(b.node_id, timeout=20))
        self.assertEqual(a.punch_status()["last"]["reason"], "refused:symmetric")
        self.assertEqual(b.punch_status()["nat_type"], "symmetric")

    def test_peer_with_punch_disabled_says_no(self):
        a, n, b = self.chain(3)
        b._punch.cfg.enabled = False
        self.assertFalse(a.punch(b.node_id, timeout=20))
        self.assertEqual(a.punch_status()["last"]["reason"], "refused:disabled")

    def test_relay_that_does_not_forward_makes_the_request_unanswered(self):
        a, n, b = self.chain(3)
        n._punch.cfg.relay = False
        self.assertFalse(a.punch(b.node_id, timeout=20))
        self.assertEqual(a.punch_status()["last"]["reason"], "no_answer")

    def test_neighbors_that_do_not_serve_probes_make_the_probe_fail(self):
        a, n, b = self.chain(3)
        n._punch.cfg.enabled = False                                 # só repassa; não responde "de onde você vem?"
        self.assertFalse(a.punch(b.node_id, timeout=20))
        self.assertEqual(a.punch_status()["last"]["reason"], "probe_failed")

    def test_unknown_destination_is_not_attempted(self):
        a, n, b = self.chain(3)
        stranger = NodeIdentity.generate().node_id
        self.assertFalse(a.punch(stranger, timeout=5))
        self.assertEqual(a.punch_status()["stats"]["started"], 0)

    def test_argument_and_state_errors(self):
        a, n, b = self.chain(3)
        with self.assertRaises(ShareError):
            a.punch("não é um id")
        off = self.make_node(punch=PunchConfig())
        with self.assertRaises(ShareError):
            off.punch(b.node_id)
        self.assertFalse(off.punch_status()["enabled"])

    def test_banned_peer_is_never_punched(self):
        a, n, b = self.chain(3)
        a.block_peer(b.node_id)
        self.assertFalse(a.punch(b.node_id, timeout=5))
        self.assertEqual(a.punch_status()["stats"]["started"], 0)


class PunchAbuseTests(PunchNetCase):
    """Um nó hostil tentando usar o furo contra a vítima ou contra o respondente."""

    def inject(self, target, sender, data):
        """Entrega um `hp` assinado por `sender` direto a `target` (como se viesse pelo vizinho do meio)."""
        env = make_envelope(sender, HP_KIND, data)

        async def go():
            await target._punch.handle_envelope(target.node_id, env, True)

        target._call(go(), 10)
        return env

    def test_request_burst_from_one_origin_is_limited(self):
        a, n, b = self.chain(3, punch=self.punch_cfg(gate_out=lambda s, ep: False))
        evil = NodeIdentity.generate()
        for i in range(8):
            self.inject(b, evil, req_data(to=b.node_id, sid=f"{i:016x}", eps=[["8.8.8.8", 40000]], nat="cone"))
        st = b.punch_status()["stats"]
        self.assertLessEqual(st["started"], b._punch.cfg.origin_burst)
        self.assertGreaterEqual(st["limited"], 8 - b._punch.cfg.origin_burst)

    def test_repeated_sid_is_processed_once(self):
        a, n, b = self.chain(3, punch=self.punch_cfg(gate_out=lambda s, ep: False))
        evil = NodeIdentity.generate()
        for _ in range(3):
            self.inject(b, evil, req_data(to=b.node_id, eps=[["8.8.8.8", 40000]], nat="cone"))
        self.assertEqual(b.punch_status()["stats"]["started"], 1)

    def test_private_and_low_port_targets_are_not_attacked(self):
        """Pedido que aponta para IP privado/porta baixa não gera SYN nenhum (sem `allow_private`)."""
        a, n, b = self.chain(3, punch=self.punch_cfg(allow_private=False, punch_window=1.0))
        attempts = []
        b._punch.cfg.gate_out = lambda s, ep: attempts.append(ep) or False
        evil = NodeIdentity.generate()
        self.inject(b, evil, req_data(to=b.node_id, eps=[["10.1.2.3", 40000], ["8.8.8.8", 22]], nat="cone"))
        time.sleep(1.0)
        self.assertEqual(attempts, [])
        self.assertEqual(b.punch_status()["stats"]["started"], 1)    # a sessão existiu, mas morreu sem tentar nada
        self.assertTrue(wait_for(lambda: b.punch_status()["active"] == 0, 8))
        self.assertEqual(b.punch_status()["last"]["reason"], "bad_endpoints")

    def test_envelope_for_someone_else_is_relayed_not_acted_on(self):
        a, n, b = self.chain(3, punch=self.punch_cfg(gate_out=lambda s, ep: False))
        evil = NodeIdentity.generate()
        before = n.punch_status()["stats"]
        self.inject(n, evil, req_data(to=b.node_id, sid="aa" * 8, eps=[["8.8.8.8", 40000]], nat="cone"))
        self.assertTrue(wait_for(lambda: n.punch_status()["stats"]["relayed"] == before["relayed"] + 1, 5))
        self.assertEqual(n.punch_status()["stats"]["started"], before["started"])

    def test_wrong_identity_cannot_take_over_the_link(self):
        """Quem conhece o sid e a porta (um nó do caminho) chega ao listener, mas o handshake exige o par certo."""
        a, n, b = self.chain(3, punch=self.punch_cfg(gate_out=lambda s, ep: False, punch_window=2.5))
        import threading
        out = {}
        threading.Thread(target=lambda: out.setdefault("r", a.punch(b.node_id, timeout=20))).start()
        self.assertTrue(wait_for(lambda: any(s.psock for s in list(a._punch._sessions.values())), 5))
        sess = list(a._punch._sessions.values())[0]
        sid_raw = bytes.fromhex(sess.sid)

        async def intruder():
            reader, writer = await asyncio.open_connection("127.0.0.1", sess.psock.port)
            writer.write(PREAMBLE_MAGIC + sid_raw)
            await writer.drain()
            await reader.readexactly(len(PREAMBLE_MAGIC) + 8)         # o preâmbulo passa...
            from sharing.secure_channel import ChannelError, SecureChannel
            try:                                                      # ...mas o handshake é de outra identidade
                channel = await SecureChannel.initiate(reader, writer, NodeIdentity.generate())
                await channel.close()
            except (ChannelError, OSError):
                pass

        # o intruso só vence a corrida do preâmbulo se o par de verdade ainda não chegou: aqui B nunca chega
        asyncio.run(intruder())
        self.assertTrue(wait_for(lambda: "r" in out, 20))
        self.assertFalse(out["r"])
        self.assertEqual(a.links(), [])


if __name__ == "__main__":
    unittest.main()
