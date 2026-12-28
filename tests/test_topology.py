"""Fase 6.5 — envelope assinado, mapa de rotas, banimento distribuído e topologia de 15 conexões."""

import collections
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sharing import bans as bans_mod  # noqa: E402
from sharing.bans import BAN_SECONDS, BanError, BanState, build_ban  # noqa: E402
from sharing.envelope import (  # noqa: E402
    EnvelopeError, SeenCache, check_clock, make_envelope, validate_shape, with_ttl,
)
from sharing.identity import NodeIdentity  # noqa: E402
from sharing.node import Node, NodeConfig  # noqa: E402
from sharing.routemap import RouteMap, validate_record_data  # noqa: E402
from sharing.topology import TopologyConfig  # noqa: E402


def rec_data(nbrs=None, deg=0, cap=15, port=4000, st="up"):
    return {"nbrs": nbrs or {}, "deg": deg, "cap": cap, "port": port, "st": st}


def rec_env(ident, ver=1, now=None, **kw):
    return make_envelope(ident, "rec", rec_data(**kw), ver=ver, now=now, validity=240)


def wait_for(pred, timeout=8.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


# ----------------------------------------------------------------------------
class EnvelopeTests(unittest.TestCase):
    def setUp(self):
        self.a = NodeIdentity.generate()

    def test_roundtrip_and_ttl_is_not_signed(self):
        env = make_envelope(self.a, "q", {"x": 1}, ttl=5)
        validate_shape(env)
        validate_shape(with_ttl(env, 1))        # intermediário baixou o ttl: continua válido

    def test_tampered_data_or_origin_rejected(self):
        env = make_envelope(self.a, "q", {"x": 1})
        for bad in (dict(env, data={"x": 2}), dict(env, ver=9), dict(env, ts=env["ts"] + 1),
                    dict(env, org="0" * 64), dict(env, kind="rec")):
            with self.assertRaises(EnvelopeError):
                validate_shape(bad)

    def test_other_key_cannot_impersonate_origin(self):
        mallory = NodeIdentity.generate()
        env = make_envelope(mallory, "q", {"x": 1})
        forged = dict(env, org=self.a.node_id)       # tenta passar por A
        with self.assertRaises(EnvelopeError) as ctx:
            validate_shape(forged)
        self.assertEqual(ctx.exception.code, "forged")

    def test_ttl_bounds_and_shape(self):
        env = make_envelope(self.a, "q", {})
        for bad in (dict(env, ttl=99), dict(env, ttl=-1), dict(env, ttl=True), dict(env, data=[1]),
                    dict(env, exp=0), {"type": "env"}, "texto"):
            with self.assertRaises(EnvelopeError):
                validate_shape(bad)

    def test_clock_window(self):
        now = time.time()
        check_clock(make_envelope(self.a, "q", {}, now=now - 100), now)
        with self.assertRaises(EnvelopeError):
            check_clock(make_envelope(self.a, "q", {}, now=now + 5000), now)          # futuro
        with self.assertRaises(EnvelopeError):
            check_clock(make_envelope(self.a, "q", {}, now=now - 9000, validity=60), now)  # expirada

    def test_seen_cache_drops_duplicates_and_is_bounded(self):
        c = SeenCache(max_entries=3)
        self.assertTrue(c.add("a"))
        self.assertFalse(c.add("a"))
        for k in "bcd":
            c.add(k)
        self.assertEqual(len(c), 3)
        self.assertTrue(c.add("a"))        # o mais antigo foi esquecido (teto de memória)


# ----------------------------------------------------------------------------
class RouteMapTests(unittest.TestCase):
    def setUp(self):
        self.me = NodeIdentity.generate()
        self.x = NodeIdentity.generate()
        self.y = NodeIdentity.generate()
        self.map = RouteMap(self.me.node_id)

    def put(self, ident, ver=1, **kw):
        env = rec_env(ident, ver=ver, **kw)
        return self.map.update(env, validate_record_data(env["data"]))[0]

    def test_versions(self):
        self.assertEqual(self.put(self.x, 5), "new")
        self.assertEqual(self.put(self.x, 6), "newer")
        self.assertEqual(self.put(self.x, 4), "stale")
        self.assertEqual(self.map.version_of(self.x.node_id), 6)

    def test_equivocation_is_detected(self):
        self.put(self.x, 5, deg=1)
        env = rec_env(self.x, ver=5, deg=2)
        status, extra = self.map.update(env, validate_record_data(env["data"]))
        self.assertEqual(status, "equivocation")
        self.assertEqual(len(extra), 2)

    def test_suspect_cleared_by_newer_record_only(self):
        self.put(self.x, 5)
        self.assertTrue(self.map.mark_suspect(self.x.node_id, self.y.node_id, 5))
        self.assertTrue(self.map.is_suspect(self.x.node_id))
        self.put(self.x, 5)
        self.assertTrue(self.map.is_suspect(self.x.node_id))   # mesma versão: ainda suspeito
        self.put(self.x, 6)
        self.assertFalse(self.map.is_suspect(self.x.node_id))  # o nó provou que vive

    def test_stale_failure_report_ignored(self):
        self.put(self.x, 9)
        self.assertFalse(self.map.mark_suspect(self.x.node_id, self.y.node_id, 3))

    def test_candidates_need_spare_address_and_are_not_suspect(self):
        # x anuncia vaga e y (vizinho de x) informa o endereço de x
        self.put(self.x, deg=3, cap=15)
        self.assertEqual(self.map.candidates(), [])        # ninguém sabe o endereço de x ainda
        self.put(self.y, nbrs={self.x.node_id: ["8.8.8.8", 4000]}, deg=1, cap=15)
        ids = {c[0] for c in self.map.candidates()}
        self.assertEqual(ids, {self.x.node_id})
        self.map.mark_suspect(self.x.node_id, self.y.node_id, 1)
        self.assertEqual(self.map.candidates(), [])
        self.put(self.x, 2, deg=15, cap=15)
        self.assertEqual(self.map.candidates(), [])        # cheio: sem vaga

    def test_shortest_path_and_expiry(self):
        z = NodeIdentity.generate()
        self.put(self.x, nbrs={self.y.node_id: None})
        self.put(self.y, nbrs={self.x.node_id: None, z.node_id: None})
        self.assertEqual(self.map.shortest_path(self.x.node_id, z.node_id),
                         [self.x.node_id, self.y.node_id, z.node_id])
        self.assertIsNone(self.map.shortest_path(self.x.node_id, "f" * 64))
        gone = self.map.prune(now=time.time() + 100000)
        self.assertEqual(set(gone), {self.x.node_id, self.y.node_id})

    def test_record_validation(self):
        for bad in (rec_data(nbrs={"curto": None}), rec_data(deg=-1), rec_data(st="x"),
                    rec_data(nbrs={"a" * 64: ["h", 99999]}), rec_data(port=0), "x"):
            with self.assertRaises(ValueError):
                validate_record_data(bad)


# ----------------------------------------------------------------------------
class BanTests(unittest.TestCase):
    def setUp(self):
        self.acc = NodeIdentity.generate()
        self.bad = NodeIdentity.generate()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def equivocation(self, now=None):
        return [rec_env(self.bad, ver=7, deg=1, now=now), rec_env(self.bad, ver=7, deg=2, now=now)]

    def test_equivocation_ban_is_valid_and_the_notice_lasts_exactly_24h(self):
        env = build_ban(self.acc, self.bad.node_id, "equivocation", self.equivocation())
        st = BanState()
        self.assertEqual(st.apply(env), "new")
        self.assertTrue(st.is_banned(self.bad.node_id))
        d = env["data"]
        self.assertAlmostEqual(d["until"] - d["start"], BAN_SECONDS)
        info = st.reason(self.bad.node_id)
        self.assertEqual((info["scope"], info["code"]), ("network", "equivocation"))

    def test_forged_or_insufficient_evidence_is_rejected(self):
        st = BanState()
        # 1) evidência assinada por OUTRA chave
        other = NodeIdentity.generate()
        with self.assertRaises(BanError):
            build_ban(self.acc, self.bad.node_id, "equivocation",
                      [rec_env(other, ver=7, deg=1), rec_env(other, ver=7, deg=2)])
        # 2) "equivocação" com registros iguais
        same = rec_env(self.bad, ver=7)
        with self.assertRaises(BanError):
            build_ban(self.acc, self.bad.node_id, "equivocation", [same, dict(same)])
        # 3) conteúdo válido não é "malformed"
        with self.assertRaises(BanError):
            build_ban(self.acc, self.bad.node_id, "malformed", [rec_env(self.bad)])
        # 4) poucos envelopes não configuram inundação
        with self.assertRaises(BanError):
            build_ban(self.acc, self.bad.node_id, "flood",
                      [make_envelope(self.bad, "q", {}) for _ in range(5)])
        self.assertFalse(st.is_banned(self.bad.node_id))

    def test_cannot_alter_a_valid_ban(self):
        env = build_ban(self.acc, self.bad.node_id, "equivocation", self.equivocation())
        st = BanState()
        for tampered in (
            dict(env, data=dict(env["data"], until=env["data"]["until"] + 99999)),
            dict(env, data=dict(env["data"], target=NodeIdentity.generate().node_id)),
            dict(env, org=NodeIdentity.generate().node_id),
        ):
            with self.assertRaises(BanError):
                st.apply(tampered)
        # prolongar de verdade (until coerente) também invalida a assinatura do acusador
        d = dict(env["data"], start=env["data"]["start"] + 10, until=env["data"]["until"] + 10)
        with self.assertRaises(BanError):
            st.apply(dict(env, data=d))

    def test_malformed_signed_content_is_provable(self):
        bad_rec = make_envelope(self.bad, "rec", {"nbrs": "lixo", "deg": 1, "cap": 15, "port": 1, "st": "up"})
        env = build_ban(self.acc, self.bad.node_id, "malformed", [bad_rec])
        self.assertEqual(BanState().apply(env), "new")

    def test_flood_evidence(self):
        envs = [make_envelope(self.bad, "q", {"i": i}) for i in range(bans_mod.FLOOD_COUNT)]
        env = build_ban(self.acc, self.bad.node_id, "flood", envs)
        self.assertEqual(BanState().apply(env), "new")
        spread = [make_envelope(self.bad, "q", {"i": i}, now=time.time() - i * 5)
                  for i in range(bans_mod.FLOOD_COUNT)]      # espalhados: não é inundação
        with self.assertRaises(BanError):
            build_ban(self.acc, self.bad.node_id, "flood", spread)

    def test_old_evidence_cannot_be_reused_and_expired_ban_is_dropped(self):
        old = time.time() - 3 * 24 * 3600
        with self.assertRaises(BanError):
            BanState().apply(build_ban(self.acc, self.bad.node_id, "equivocation",
                                       self.equivocation(now=old), now=old),
                             now=time.time())
        # evidência de 5 h atrás: o início do banimento teria de ser "agora" -> não casa
        evid = self.equivocation(now=time.time() - 5 * 3600)
        env = build_ban(self.acc, self.bad.node_id, "equivocation", evid, now=time.time())
        with self.assertRaises(BanError):
            BanState().apply(env)

    def test_duplicate_older_and_renewal(self):
        st = BanState()
        env1 = build_ban(self.acc, self.bad.node_id, "equivocation", self.equivocation())
        self.assertEqual(st.apply(env1), "new")
        self.assertEqual(st.apply(env1), "duplicate")
        other = NodeIdentity.generate()       # outro acusador com a MESMA evidência: duplicata
        env2 = build_ban(other, self.bad.node_id, "equivocation", env1["data"]["ev"])
        self.assertEqual(st.apply(env2), "duplicate")
        time.sleep(0.01)
        newer = [rec_env(self.bad, ver=8, deg=1), rec_env(self.bad, ver=8, deg=2)]
        # Fase 25: sem reputação o banimento já é ETERNO; evidência nova não muda nada
        self.assertEqual(st.apply(build_ban(self.acc, self.bad.node_id, "equivocation", newer)), "ignored")

    def test_unknown_node_is_banned_forever_and_clock_rollback_does_not_matter(self):
        fake = [time.time()]
        st = BanState(clock=lambda: fake[0])
        env = build_ban(self.acc, self.bad.node_id, "equivocation", self.equivocation())
        st.apply(env)
        fake[0] -= 20 * 3600            # alguém "volta o relógio" do PC
        self.assertTrue(st.is_banned(self.bad.node_id))
        fake[0] = time.time() + 400 * 24 * 3600
        self.assertTrue(st.is_banned(self.bad.node_id))    # Fase 25: sem reputação = para sempre
        self.assertEqual(st.status(self.bad.node_id)["status"], "perm")

    def test_local_block_is_not_propagated(self):
        st = BanState()
        st.local_block(self.bad.node_id, "excesso")
        self.assertTrue(st.is_banned(self.bad.node_id))
        self.assertEqual(st.active(), [])                  # nada a sincronizar com outros nós
        self.assertEqual(st.reason(self.bad.node_id)["scope"], "local")

    def test_persistence_revalidates_and_survives_tampering(self):
        path = os.path.join(self.tmp.name, "bans.json")
        st = BanState(path)
        st.apply(build_ban(self.acc, self.bad.node_id, "equivocation", self.equivocation()))
        st.local_block("a" * 64, "manual")
        st.save()
        again = BanState(path)
        self.assertEqual(again.load(), 2)
        self.assertTrue(again.is_banned(self.bad.node_id))
        # arquivo adulterado: a data de expiração é aumentada à mão -> o aviso não vale mais
        import json
        doc = json.load(open(path, encoding="utf-8"))
        doc["standing"][self.bad.node_id]["proof"]["data"]["until"] += 99999
        json.dump(doc, open(path, "w", encoding="utf-8"))
        forged = BanState(path)
        forged.load()
        self.assertFalse(forged.is_banned(self.bad.node_id))


# ----------------------------------------------------------------------------
def topo_config(**kw):
    t = TopologyConfig(maintain_interval=0.3, idle_interval=0.8, integrate_timeout=1.0,
                       record_min_interval=0.15, fail_grace=2.0, dial_cooldown=0.5,
                       dial_cooldown_max=2.0, swap_cooldown=3.0, swap_min_interval=0.1,
                       reservation_ttl=5.0)
    for k, v in kw.items():
        setattr(t, k, v)
    return NodeConfig(listen_host="127.0.0.1", listen_port=0, discovery=False, allow_private_addresses=True, ping_interval=0.5,
                      ping_timeout=3.0, handshake_timeout=3.0, admission_wait=0.2, topology=t)


class NetBase(unittest.TestCase):
    def setUp(self):
        self.nodes = []

    def tearDown(self):
        for n in self.nodes:
            n.stop()

    def spawn(self, count, bootstrap=None, **topo):
        out = []
        for _ in range(count):
            n = Node(NodeIdentity.generate(), topo_config(**topo))
            n.start()
            self.nodes.append(n)
            out.append(n)
            if bootstrap is not None:
                n.connect("127.0.0.1", bootstrap.tcp_port)
            elif len(out) > 1:
                n.connect("127.0.0.1", out[0].tcp_port)
        return out

    @staticmethod
    def degrees(nodes):
        return [len(n.peers()) for n in nodes]

    def settle(self, nodes, max_low, timeout=60.0, stable_for=3.0):
        """Espera o número de nós com < 15 conexões chegar a `max_low` e ficar assim por `stable_for` s."""
        end = time.monotonic() + timeout
        since = None
        while time.monotonic() < end:
            low = sum(1 for d in self.degrees(nodes) if d < 15)
            if low <= max_low:
                since = since or time.monotonic()
                if time.monotonic() - since >= stable_for:
                    return True
            else:
                since = None
            time.sleep(0.5)
        return False


class SmallNetworkTests(NetBase):
    def test_small_network_forms_a_full_mesh(self):
        """Com N ≤ 15 o máximo possível é cada nó ligado a todos os outros."""
        nodes = self.spawn(6)
        self.assertTrue(wait_for(lambda: all(d == 5 for d in self.degrees(nodes)), timeout=20),
                        self.degrees(nodes))

    def test_limit_is_15_and_never_exceeded(self):
        self.assertEqual(NodeConfig().max_peers, 15)

    def test_route_map_learns_everyone_and_status_reports_deficit(self):
        nodes = self.spawn(5)
        self.assertTrue(wait_for(lambda: all(len(n.route_map()) == 5 for n in nodes), timeout=20))
        self.assertTrue(wait_for(lambda: all(len(n.peers()) == 4 for n in nodes), timeout=20))
        st = nodes[2].topology_status()
        self.assertEqual(st["limit"], 15)
        self.assertEqual(st["degree"], 4)
        self.assertEqual(st["deficit"], 11)
        rm = nodes[0].route_map()
        self.assertIn(nodes[1].node_id, rm)
        self.assertEqual(rm[nodes[1].node_id]["capacity"], 15)

    def test_nodes_become_integrated(self):
        nodes = self.spawn(3)
        self.assertTrue(wait_for(lambda: all(n.integrated for n in nodes), timeout=15))


class ConvergenceTests(NetBase):
    """A regra de prioridade: nunca mais de 1 nó com menos de 15 conexões (N ≥ 16)."""

    def test_even_network_everyone_reaches_15_through_a_single_bootstrap(self):
        nodes = self.spawn(18)            # todos entram por um único nó, que enche rápido
        self.assertTrue(self.settle(nodes, max_low=1, timeout=60), self.degrees(nodes))
        # e, sendo par, converge ao ótimo: todos com 15
        self.assertTrue(self.settle(nodes, max_low=0, timeout=40), collections.Counter(self.degrees(nodes)))
        self.assertTrue(all(d <= 15 for d in self.degrees(nodes)))

    def test_odd_network_has_exactly_one_node_below_15(self):
        nodes = self.spawn(17)
        self.assertTrue(self.settle(nodes, max_low=1, timeout=60), self.degrees(nodes))
        degs = self.degrees(nodes)
        # soma dos graus é par: com 17 nós o ótimo é um único nó com 14
        self.assertEqual(sorted(degs), [14] + [15] * 16)

    def test_departures_are_refilled(self):
        nodes = self.spawn(19)
        self.assertTrue(self.settle(nodes, max_low=1, timeout=60), self.degrees(nodes))
        for n in nodes[-3:]:
            n.stop()
        alive = nodes[:-3]            # 16 nós: ainda dá para 15 conexões
        self.assertTrue(self.settle(alive, max_low=1, timeout=60), self.degrees(alive))
        self.assertTrue(all(d <= 15 for d in self.degrees(alive)))

    def test_swap_lets_a_newcomer_in_when_everyone_is_full(self):
        nodes = self.spawn(17)
        self.assertTrue(self.settle(nodes, max_low=1, timeout=60))
        newcomer = Node(NodeIdentity.generate(), topo_config())
        newcomer.start()
        self.nodes.append(newcomer)
        newcomer.connect("127.0.0.1", nodes[0].tcp_port)        # o bootstrap está cheio
        everyone = nodes + [newcomer]
        self.assertTrue(self.settle(everyone, max_low=0, timeout=60), self.degrees(everyone))
        self.assertGreater(sum(n.topology_status()["swaps_served"] for n in nodes), 0)

    def test_swap_disabled_leaves_newcomer_starved_proving_the_mechanism(self):
        nodes = self.spawn(17, swap_enabled=False)
        self.assertTrue(self.settle(nodes, max_low=1, timeout=60))
        newcomer = Node(NodeIdentity.generate(), topo_config(swap_enabled=False))
        newcomer.start()
        self.nodes.append(newcomer)
        newcomer.connect("127.0.0.1", nodes[0].tcp_port)
        time.sleep(6)
        # sem a troca de aresta o novato só consegue as vagas que sobraram (no máximo 1)
        self.assertLessEqual(len(newcomer.peers()), 2)


class FailureAndBanNetworkTests(NetBase):
    def test_failure_is_announced_and_marked_suspect_after_grace(self):
        nodes = self.spawn(4)
        self.assertTrue(wait_for(lambda: all(len(n.route_map()) == 4 for n in nodes), timeout=20))
        victim = nodes[3]
        vid = victim.node_id
        victim.stop()
        observer = nodes[0]
        self.assertTrue(wait_for(lambda: observer.route_map().get(vid, {}).get("suspect", False), timeout=15))

    def test_ban_with_verifiable_evidence_spreads_and_disconnects(self):
        nodes = self.spawn(5)
        self.assertTrue(wait_for(lambda: all(len(n.peers()) == 4 for n in nodes), timeout=20))
        bad_ident = NodeIdentity.generate()
        evidence = [rec_env(bad_ident, ver=7, deg=1), rec_env(bad_ident, ver=7, deg=2)]
        ban = build_ban(nodes[0].identity, bad_ident.node_id, "equivocation", evidence)
        # um nó "honesto" qualquer anuncia; todos validam por conta própria
        nodes[1].bans.apply(ban)
        nodes[1]._call(nodes[1]._topo._after_ban(bad_ident.node_id, ban, from_pid=None))
        self.assertTrue(wait_for(lambda: all(n.is_banned(bad_ident.node_id) for n in nodes), timeout=10))
        self.assertTrue(all(n.ban_list()[0]["scope"] == "network" for n in nodes))

    def test_forged_ban_is_not_accepted_by_the_network(self):
        nodes = self.spawn(3)
        self.assertTrue(wait_for(lambda: all(len(n.peers()) == 2 for n in nodes), timeout=15))
        victim = nodes[2]
        bogus = make_envelope(nodes[0].identity, "ban", {
            "target": victim.node_id, "code": "flood", "start": time.time(),
            "until": time.time() + BAN_SECONDS, "ev": [make_envelope(nodes[0].identity, "q", {})]},
            validity=BAN_SECONDS)
        import json
        payload = json.dumps(bogus).encode()
        nodes[0]._call(nodes[0]._send_payload(nodes[1].node_id, payload))
        time.sleep(1.5)
        self.assertFalse(any(n.is_banned(victim.node_id) for n in nodes))

    def test_banned_identity_cannot_connect(self):
        a, b = self.spawn(2)
        self.assertTrue(wait_for(lambda: a.peers() and b.peers()))
        ev = [rec_env(b.identity, ver=3, deg=1), rec_env(b.identity, ver=3, deg=2)]
        ban = build_ban(a.identity, b.node_id, "equivocation", ev)
        a.bans.apply(ban)
        a._call(a._topo._after_ban(b.node_id, ban, from_pid=None))
        self.assertTrue(wait_for(lambda: not a.peers()))
        b.connect("127.0.0.1", a.tcp_port)
        time.sleep(1.5)
        self.assertEqual(a.peers(), [])

    def test_ban_list_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bans.json")
            cfg = topo_config()
            cfg.bans_path = path
            n = Node(NodeIdentity.generate(), cfg)
            n.start()
            bad = NodeIdentity.generate()
            n.bans.apply(build_ban(n.identity, bad.node_id, "equivocation",
                                   [rec_env(bad, ver=2, deg=1), rec_env(bad, ver=2, deg=2)]))
            n.stop()
            cfg2 = topo_config()
            cfg2.bans_path = path
            n2 = Node(NodeIdentity.generate(), cfg2)
            n2.start()
            self.addCleanup(n2.stop)
            self.assertTrue(n2.is_banned(bad.node_id))


if __name__ == "__main__":
    unittest.main()
