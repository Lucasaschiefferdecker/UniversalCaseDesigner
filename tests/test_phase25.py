"""Fase 25 — vulnerabilidade do "flood provocado", reputação, lista amarela, banimentos temporário/eterno e lista azul."""

import asyncio
import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sharing import bans as bans_mod  # noqa: E402
from sharing import reputation as rep  # noqa: E402
from sharing.bans import BAN_SECONDS, BanError, BanState, build_ban  # noqa: E402
from sharing.envelope import make_envelope  # noqa: E402
from sharing.identity import NodeIdentity  # noqa: E402
from sharing.netsearch import _safe_own_bucket, SearchConfig, NetSearch  # noqa: E402
from sharing.node import Node  # noqa: E402
from sharing.reputation import BlueList, ReputationBook, DAY  # noqa: E402
from sharing.topology import TopologyManager  # noqa: E402

from tests.test_topology import NetBase, rec_env, topo_config, wait_for  # noqa: E402


class Clock:
    def __init__(self, t=None):
        self.t = time.time() if t is None else t

    def __call__(self):
        return self.t


def evidence(bad, ts, ver=7):
    return [rec_env(bad, ver=ver, deg=1, now=ts), rec_env(bad, ver=ver, deg=2, now=ts)]


def report(acc, bad, ts, ver=7):
    """Aviso de equivocação com evidência datada de `ts` (o relógio do teste precisa estar em `ts`)."""
    return build_ban(acc, bad.node_id, "equivocation", evidence(bad, ts, ver), now=ts)


def make_trusted(book, pid, now):
    """Dá a `pid` histórico suficiente para ser confiável em `now`."""
    start = now - 10 * DAY
    for d in range(5):
        book.interaction(pid, now=start + d * DAY, n=10)
    book.observe(pid, now=start)
    for _ in range(rep.TRUST_MIN_WITNESSES):
        book.witness(pid, NodeIdentity.generate().node_id, now=start)
    assert book.is_trusted(pid, now), book.stats(pid, now)


# ======================================================================== a vulnerabilidade
class FloodEvidenceTests(unittest.TestCase):
    """O nó honesto assina envelopes que terceiros conseguem provocar; eles NÃO podem valer como flood."""

    def setUp(self):
        self.acc, self.victim = NodeIdentity.generate(), NodeIdentity.generate()

    def burst(self, kind, n=bans_mod.FLOOD_COUNT):
        return [make_envelope(self.victim, kind, {"i": i}) for i in range(n)]

    def test_only_queries_count_as_flood(self):
        env = build_ban(self.acc, self.victim.node_id, "flood", self.burst("q"))
        self.assertEqual(BanState().apply(env), "new")
        for kind in ("down", "sr", "ban", "rec", "hp"):
            with self.assertRaises(BanError, msg=kind):
                build_ban(self.acc, self.victim.node_id, "flood", self.burst(kind))

    def test_one_foreign_envelope_in_the_evidence_invalidates_it(self):
        envs = self.burst("q", bans_mod.FLOOD_COUNT - 1) + self.burst("down", 1)
        with self.assertRaises(BanError):
            build_ban(self.acc, self.victim.node_id, "flood", envs)

    def test_unknown_kind_is_never_malformed(self):
        """Uma versão mais nova pode ter tipos novos: desconhecido não é prova de má-fé (antes virava banimento)."""
        newer = make_envelope(self.victim, "tipo-novo", {"x": 1})
        self.assertIsNone(bans_mod.content_error("tipo-novo", {"x": 1}))
        with self.assertRaises(BanError):
            build_ban(self.acc, self.victim.node_id, "malformed", [newer])

    def test_provoked_failure_announcements_are_capped_and_never_evidence(self):
        """Centenas de vizinhos caindo juntos (provocado de fora) não fazem o nó assinar uma enxurrada de `down`."""
        cfg = topo_config(fail_grace=0.01)
        node = Node(self.victim, cfg)
        topo = TopologyManager(node)
        sent = []

        async def fake_flood(env, exclude):
            sent.append(env)
            return 0
        topo._flood = fake_flood

        async def run():
            pids = [NodeIdentity.generate().node_id for _ in range(300)]
            for pid in pids:
                topo._watch[pid] = {"since": 0, "ver": 0, "announced": False}
            await asyncio.gather(*(topo._confirm_failure(pid) for pid in pids))
        asyncio.run(run())
        self.assertTrue(all(e["kind"] == "down" for e in sent))
        self.assertLessEqual(len(sent), cfg.topology.down_burst + 3)
        self.assertLess(len(sent), bans_mod.FLOOD_COUNT)
        # e, mesmo que um atacante junte esses avisos, eles não provam nada
        with self.assertRaises(BanError):
            build_ban(self.acc, self.victim.node_id, "flood", sent * 10)

    def test_own_query_bucket_can_never_reach_the_flood_threshold(self):
        for rate, burst in ((2.0, 12), (1000.0, 1000), (50.0, 5), (0.5, 500)):
            b = _safe_own_bucket(rate, burst)
            self.assertLess(b.burst + b.rate * bans_mod.FLOOD_WINDOW, bans_mod.FLOOD_COUNT, (rate, burst))
        default = SearchConfig()
        b = _safe_own_bucket(default.own_rate, default.own_burst)
        self.assertEqual((b.rate, b.burst), (default.own_rate, float(default.own_burst)))   # padrão intacto

    def test_default_emission_budgets_leave_a_margin_below_the_threshold(self):
        cfg = topo_config().topology
        sc = SearchConfig()
        worst = (cfg.down_burst + cfg.down_rate * bans_mod.FLOOD_WINDOW
                 + sc.own_burst + sc.own_rate * bans_mod.FLOOD_WINDOW)
        self.assertLess(worst, bans_mod.FLOOD_COUNT)

    def test_replies_with_invalid_results_are_never_signed(self):
        good = {"hash": "a" * 64, "bs": 16384}
        self.assertFalse(NetSearch._result_ok(good))                  # sem os campos do catálogo
        self.assertFalse(NetSearch._result_ok({"bs": -1, "root": "zz"}))
        self.assertFalse(NetSearch._result_ok(None))

    def test_accusations_are_throttled_per_incident(self):
        """Alvo na lista amarela continua conectado e errando: não se assina um aviso por mensagem."""
        node = Node(NodeIdentity.generate(), topo_config())
        topo = TopologyManager(node)
        floods = []

        async def fake_flood(env, exclude):
            floods.append(env)
            return 0
        topo._flood = fake_flood
        bad = NodeIdentity.generate()
        make_trusted(node.reputation, bad.node_id, time.time())

        async def run():
            await topo._accuse(bad.node_id, "equivocation", evidence(bad, time.time(), ver=1))
            await topo._accuse(bad.node_id, "equivocation", evidence(bad, time.time(), ver=2))
            await topo._accuse(bad.node_id, "equivocation", evidence(bad, time.time(), ver=3))
        asyncio.run(run())
        self.assertEqual(len([e for e in floods if e["kind"] == "ban"]), 1)
        self.assertEqual(node.standing_of(bad.node_id)["status"], rep.STATUS_YELLOW)


# ======================================================================== histórico
class ReputationBookTests(unittest.TestCase):
    def setUp(self):
        self.pid = NodeIdentity.generate().node_id
        self.now = time.time()

    def test_new_node_has_no_trust(self):
        book = ReputationBook()
        self.assertFalse(book.is_trusted(self.pid, self.now))
        book.observe(self.pid, self.now)
        self.assertFalse(book.is_trusted(self.pid, self.now))

    def test_trust_needs_age_interactions_days_and_witnesses(self):
        book = ReputationBook()
        make_trusted(book, self.pid, self.now)
        stats = book.stats(self.pid, self.now)
        self.assertGreaterEqual(stats["age"], rep.TRUST_MIN_AGE)
        # falta uma condição por vez
        for broken in ("age", "interactions", "days", "witnesses"):
            b = ReputationBook()
            start = self.now - (10 * DAY if broken != "age" else 2 * DAY)
            days = 5 if broken != "days" else 1
            per = 10 if broken != "interactions" else 1
            for d in range(days):
                b.interaction(self.pid, now=start + d * (DAY if days > 1 else 0), n=per)
            b.observe(self.pid, now=start)
            for _ in range(rep.TRUST_MIN_WITNESSES if broken != "witnesses" else 0):
                b.witness(self.pid, NodeIdentity.generate().node_id, now=start)
            self.assertFalse(b.is_trusted(self.pid, self.now), broken)

    def test_interactions_are_capped_per_day(self):
        book = ReputationBook()
        book.interaction(self.pid, now=self.now, n=10_000)
        self.assertEqual(book.stats(self.pid, self.now)["interactions"], rep.MAX_PER_DAY)

    def test_sessions_closer_than_the_gap_count_once(self):
        book = ReputationBook()
        for i in range(20):
            book.observe(self.pid, now=self.now + i)
        self.assertEqual(book.stats(self.pid, self.now + 20)["sessions"], 1)

    def test_a_node_cannot_witness_itself_and_witnesses_are_distinct(self):
        book = ReputationBook()
        other = NodeIdentity.generate().node_id
        book.witness(self.pid, self.pid, self.now)
        book.witness(self.pid, other, self.now)
        book.witness(self.pid, other, self.now)
        self.assertEqual(book.stats(self.pid, self.now)["witnesses"], 1)

    def test_wipe_loses_all_trust(self):
        book = ReputationBook()
        make_trusted(book, self.pid, self.now)
        book.wipe(self.pid, self.now)
        self.assertFalse(book.is_trusted(self.pid, self.now))
        self.assertEqual(book.stats(self.pid, self.now)["interactions"], 0)

    def test_persistence_and_corrupt_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "reputation.json")
            book = ReputationBook(path)
            make_trusted(book, self.pid, self.now)
            book.note_refusal(NodeIdentity.generate().node_id, "perm", 0, self.now)
            book.save()
            again = ReputationBook(path)
            self.assertGreaterEqual(again.load(), 1)
            self.assertTrue(again.is_trusted(self.pid, self.now))
            self.assertEqual(len(again.refusals(self.now)), 1)
            with open(path, "w") as f:
                f.write("{lixo")
            self.assertEqual(ReputationBook(path).load(), 0)       # arquivo ilegível nunca derruba o nó


# ======================================================================== política de denúncias
class StandingPolicyTests(unittest.TestCase):
    def setUp(self):
        self.acc, self.bad = NodeIdentity.generate(), NodeIdentity.generate()
        self.clock = Clock()
        self.book = ReputationBook(clock=self.clock)
        self.st = BanState(clock=self.clock, reputation=self.book)
        self.t0 = self.clock.t

    def at(self, seconds):
        self.clock.t = self.t0 + seconds
        return self.clock.t

    def test_unknown_node_is_banned_forever(self):
        self.assertEqual(self.st.apply(report(self.acc, self.bad, self.t0)), "new")
        self.assertTrue(self.st.is_banned(self.bad.node_id))
        self.assertEqual(self.st.status(self.bad.node_id)["status"], rep.STATUS_PERM)
        self.at(500 * DAY)
        self.assertTrue(self.st.is_banned(self.bad.node_id))

    def test_trusted_node_goes_to_the_yellow_list_and_keeps_connecting(self):
        make_trusted(self.book, self.bad.node_id, self.t0)
        self.assertEqual(self.st.apply(report(self.acc, self.bad, self.t0)), "new")
        info = self.st.status(self.bad.node_id)
        self.assertEqual(info["status"], rep.STATUS_YELLOW)
        self.assertEqual(info["incidents"], 1)
        self.assertFalse(self.st.is_banned(self.bad.node_id))
        self.assertEqual(self.st.active_entries(), [])             # amarela não é banimento

    def test_more_reports_make_a_24h_ban_and_total_loss_of_trust(self):
        make_trusted(self.book, self.bad.node_id, self.t0)
        self.st.apply(report(self.acc, self.bad, self.t0, ver=1))
        self.assertEqual(self.st.apply(report(self.acc, self.bad, self.at(1000), ver=2)), "extended")
        self.assertFalse(self.st.is_banned(self.bad.node_id))      # 2 incidentes: ainda amarela
        self.assertEqual(self.st.apply(report(self.acc, self.bad, self.at(2000), ver=3)), "extended")
        self.assertTrue(self.st.is_banned(self.bad.node_id))
        info = self.st.status(self.bad.node_id)
        self.assertEqual(info["status"], rep.STATUS_TEMP)
        self.assertAlmostEqual(info["until"] - info["since"], BAN_SECONDS)
        self.assertFalse(self.book.is_trusted(self.bad.node_id, self.clock.t))      # perdeu TODA a confiança
        self.assertEqual(self.book.stats(self.bad.node_id, self.clock.t)["interactions"], 0)

    def test_reports_of_the_same_incident_count_once(self):
        make_trusted(self.book, self.bad.node_id, self.t0)
        self.st.apply(report(self.acc, self.bad, self.t0, ver=1))
        for ver in range(2, 8):                                    # rajada de avisos do MESMO incidente
            other = NodeIdentity.generate()
            self.assertEqual(self.st.apply(report(other, self.bad, self.t0 + ver, ver=ver)), "duplicate")
        self.assertEqual(self.st.status(self.bad.node_id)["incidents"], 1)
        self.assertEqual(self.st.status(self.bad.node_id)["accusers"], 7)

    def test_after_24h_probation_and_persistence_means_forever(self):
        make_trusted(self.book, self.bad.node_id, self.t0)
        for i, ver in enumerate((1, 2, 3)):
            self.st.apply(report(self.acc, self.bad, self.at(i * 1000), ver=ver))
        self.assertTrue(self.st.is_banned(self.bad.node_id))
        self.at(2000 + BAN_SECONDS + 10)                           # cumpriu as 24 h
        self.assertFalse(self.st.is_banned(self.bad.node_id))
        self.assertEqual(self.st.status(self.bad.node_id)["status"], rep.STATUS_PROBATION)
        # evidência ANTERIOR ao fim do banimento não conta
        old = report(self.acc, self.bad, self.t0 + 2500, ver=9)
        self.assertEqual(self.st.apply(old, mode=bans_mod.MODE_SYNC), "older")
        # reincidiu depois: eterno
        self.assertEqual(self.st.apply(report(self.acc, self.bad, self.clock.t, ver=10)), "extended")
        self.assertTrue(self.st.is_banned(self.bad.node_id))
        self.assertEqual(self.st.status(self.bad.node_id)["status"], rep.STATUS_PERM)
        self.at(900 * DAY)
        self.assertTrue(self.st.is_banned(self.bad.node_id))

    def test_a_clean_probation_returns_to_no_reputation(self):
        make_trusted(self.book, self.bad.node_id, self.t0)
        for i, ver in enumerate((1, 2, 3)):
            self.st.apply(report(self.acc, self.bad, self.at(i * 1000), ver=ver))
        self.at(2000 + BAN_SECONDS + rep.PROBATION_SECONDS + 10)
        self.assertEqual(self.st.status(self.bad.node_id)["status"], rep.STATUS_NEW)
        self.assertFalse(self.st.is_banned(self.bad.node_id))

    def test_yellow_list_empties_when_nothing_new_happens(self):
        make_trusted(self.book, self.bad.node_id, self.t0)
        self.st.apply(report(self.acc, self.bad, self.t0))
        self.at(rep.YELLOW_DECAY + 10)
        self.assertNotEqual(self.st.status(self.bad.node_id)["status"], rep.STATUS_YELLOW)

    def test_forged_evidence_never_changes_anything(self):
        make_trusted(self.book, self.bad.node_id, self.t0)
        other = NodeIdentity.generate()
        with self.assertRaises(BanError):
            build_ban(self.acc, self.bad.node_id, "equivocation",
                      [rec_env(other, ver=7, deg=1), rec_env(other, ver=7, deg=2)])
        self.assertEqual(self.st.standing_entries(), [])

    def test_reports_about_this_node_are_only_informational(self):
        me = NodeIdentity.generate()
        st = BanState(clock=self.clock, reputation=self.book, self_id=me.node_id)
        env = report(self.acc, me, self.t0)
        self.assertEqual(st.apply(env), "new")
        self.assertFalse(st.is_banned(me.node_id))
        self.assertEqual(len(st.self_reports()), 1)
        self.assertEqual(st.apply(env), "duplicate")

    def test_flagged_listing_for_the_interface(self):
        make_trusted(self.book, self.bad.node_id, self.t0)
        self.st.apply(report(self.acc, self.bad, self.t0))
        unknown = NodeIdentity.generate()
        self.st.apply(report(self.acc, unknown, self.t0))
        rows = {r["node_id"]: r["status"] for r in self.st.standing_entries()}
        self.assertEqual(rows, {self.bad.node_id: rep.STATUS_YELLOW, unknown.node_id: rep.STATUS_PERM})
        self.assertEqual([r["status"] for r in self.st.standing_entries()][0], rep.STATUS_PERM)   # ordena do pior

    def test_every_node_applies_its_own_reputation_view(self):
        """O mesmo aviso: para quem não conhece o alvo é eterno; para quem confia nele, só lista amarela."""
        env = report(self.acc, self.bad, self.t0)
        stranger = BanState(clock=self.clock)
        self.assertEqual(stranger.apply(env), "new")
        self.assertEqual(stranger.status(self.bad.node_id)["status"], rep.STATUS_PERM)
        make_trusted(self.book, self.bad.node_id, self.t0)
        self.assertEqual(self.st.apply(env), "new")
        self.assertEqual(self.st.status(self.bad.node_id)["status"], rep.STATUS_YELLOW)


class PersistenceAndSyncTests(unittest.TestCase):
    def setUp(self):
        self.acc, self.bad = NodeIdentity.generate(), NodeIdentity.generate()
        self.clock = Clock()
        self.t0 = self.clock.t
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "bans.json")

    def test_every_level_survives_a_restart(self):
        book = ReputationBook(clock=self.clock)
        st = BanState(self.path, clock=self.clock, reputation=book)
        yellow, temp, perm = (NodeIdentity.generate() for _ in range(3))
        make_trusted(book, yellow.node_id, self.t0)
        make_trusted(book, temp.node_id, self.t0)
        st.apply(report(self.acc, yellow, self.t0))
        for i in range(3):
            self.clock.t = self.t0 + i * 1000
            st.apply(report(self.acc, temp, self.clock.t, ver=i + 1))
        self.clock.t = self.t0 + 3000
        st.apply(report(self.acc, perm, self.clock.t))
        st.save()
        again = BanState(self.path, clock=self.clock, reputation=ReputationBook(clock=self.clock))
        self.assertEqual(again.load(), 3)
        for ident, expected in ((yellow, rep.STATUS_YELLOW), (temp, rep.STATUS_TEMP), (perm, rep.STATUS_PERM)):
            self.assertEqual(again.status(ident.node_id)["status"], expected)

    def test_tampered_file_cannot_ban_an_honest_node(self):
        st = BanState(self.path, clock=self.clock)
        st.apply(report(self.acc, self.bad, self.t0))
        st.save()
        honest = NodeIdentity.generate()
        doc = json.load(open(self.path, encoding="utf-8"))
        entry = doc["standing"][self.bad.node_id]
        doc["standing"][honest.node_id] = entry            # tenta acusar um inocente com a prova de outro
        json.dump(doc, open(self.path, "w", encoding="utf-8"))
        again = BanState(self.path, clock=self.clock)
        again.load()
        self.assertTrue(again.is_banned(self.bad.node_id))
        self.assertFalse(again.is_banned(honest.node_id))

    def test_old_format_file_is_migrated(self):
        st = BanState(clock=self.clock)
        env = report(self.acc, self.bad, self.t0)
        json.dump({"version": 1, "watermark": self.t0, "bans": [env], "local": {}},
                  open(self.path, "w", encoding="utf-8"))
        again = BanState(self.path, clock=self.clock)
        self.assertEqual(again.load(), 1)
        self.assertTrue(again.is_banned(self.bad.node_id))
        self.assertIsNotNone(st)

    def test_perm_bans_are_synced_with_their_original_evidence(self):
        old_ts = self.t0 - 3 * DAY
        sender = BanState(clock=self.clock)
        env = report(self.acc, self.bad, old_ts)
        self.assertEqual(sender.apply(env, mode=bans_mod.MODE_SYNC), "new")
        self.assertEqual(sender.active(), [])                   # o aviso de 24 h já venceu...
        proofs = sender.perm_envelopes()
        self.assertEqual(len(proofs), 1)                        # ...mas o eterno continua sendo repassado
        newcomer = BanState(clock=self.clock)
        with self.assertRaises(BanError):
            newcomer.apply(proofs[0])                           # pelo caminho comum, evidência velha não entra
        self.assertEqual(newcomer.apply(proofs[0], mode=bans_mod.MODE_SYNC), "new")
        self.assertTrue(newcomer.is_banned(self.bad.node_id))

    def test_ancient_evidence_is_not_synced(self):
        ancient = self.t0 - rep.PERM_SYNC_MAX_AGE - 10 * DAY
        env = report(self.acc, self.bad, ancient)
        with self.assertRaises(BanError):
            BanState(clock=self.clock).apply(env, mode=bans_mod.MODE_SYNC)

    def test_synced_ban_with_future_start_is_refused(self):
        env = report(self.acc, self.bad, self.t0 + 5 * DAY)
        with self.assertRaises(BanError):
            BanState(clock=self.clock).apply(env, mode=bans_mod.MODE_SYNC)


# ======================================================================== lista azul
class BlueListTests(unittest.TestCase):
    def setUp(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        key = Ed25519PrivateKey.generate()
        self.priv = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                      serialization.NoEncryption()).hex()
        self.pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
        self.acc, self.bad = NodeIdentity.generate(), NodeIdentity.generate()
        self.clock = Clock()
        self.t0 = self.clock.t

    def doc(self, entries, serial=1, issued=None):
        issued = self.t0 + 60 if issued is None else issued
        return {"version": 1, "serial": serial, "issued": issued,
                "entries": [{"id": e, "n": i + 1, "issued": issued, "note": "ok"} for i, e in enumerate(entries)]}

    def signed(self, entries, **kw):
        return rep.sign_blue_list(self.doc(entries, **kw), self.priv)

    def test_signature_is_required_and_tampering_voids_the_whole_list(self):
        doc = self.signed([self.bad.node_id])
        self.assertEqual(len(BlueList.from_doc(doc, self.pub)), 1)
        with self.assertRaises(ValueError):
            BlueList.from_doc(self.doc([self.bad.node_id]), self.pub)                  # sem assinatura
        forged = json.loads(json.dumps(doc))
        forged["entries"].append({"id": NodeIdentity.generate().node_id, "n": 2, "issued": 1, "note": ""})
        with self.assertRaises(ValueError):
            BlueList.from_doc(forged, self.pub)                                         # entrada acrescentada à mão
        other_key = "0" * 64
        with self.assertRaises(ValueError):
            BlueList.from_doc(doc, other_key)                                           # chave que não é a do admin

    def test_invalid_file_is_ignored_not_fatal(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "blue_list.json")
            doc = self.signed([self.bad.node_id])
            doc["entries"][0]["issued"] = 1.0                                           # adulterada
            json.dump(doc, open(path, "w"))
            self.assertEqual(len(BlueList.load(path, public_key_hex=self.pub)), 0)
            self.assertEqual(len(BlueList.load(os.path.join(tmp, "nao-existe.json"), public_key_hex=self.pub)), 0)
        self.assertEqual(len(BlueList.load()), 0)                                       # a lista empacotada vem vazia

    def test_blue_list_revokes_an_eternal_ban_once_and_marks_the_node_blue(self):
        book = ReputationBook(clock=self.clock)
        st = BanState(clock=self.clock, reputation=book)
        st.apply(report(self.acc, self.bad, self.t0))
        self.assertTrue(st.is_banned(self.bad.node_id))
        st.blue = BlueList.from_doc(self.signed([self.bad.node_id]), self.pub)
        self.assertEqual(st.apply_blue(), [self.bad.node_id])
        self.assertFalse(st.is_banned(self.bad.node_id))
        self.assertEqual(st.status(self.bad.node_id)["status"], rep.STATUS_BLUE)
        self.assertFalse(book.is_trusted(self.bad.node_id, self.clock.t))              # volta sem confiança
        self.assertEqual(st.apply_blue(), [])                                           # não se aplica de novo

    def test_old_copies_of_pardoned_evidence_cannot_bring_the_ban_back(self):
        st = BanState(clock=self.clock)
        old = report(self.acc, self.bad, self.t0)
        st.blue = BlueList.from_doc(self.signed([self.bad.node_id]), self.pub)
        self.assertEqual(st.apply(old), "covered")                                      # a mesma evidência, reenviada
        self.assertFalse(st.is_banned(self.bad.node_id))

    def test_it_is_not_a_free_pass_new_evidence_after_the_release_bans_again(self):
        st = BanState(clock=self.clock)
        st.apply(report(self.acc, self.bad, self.t0))
        issued = self.t0 + 60
        st.blue = BlueList.from_doc(self.signed([self.bad.node_id], issued=issued), self.pub)
        st.apply_blue()
        self.assertFalse(st.is_banned(self.bad.node_id))
        self.clock.t = issued + 3600
        self.assertEqual(st.apply(report(self.acc, self.bad, self.clock.t, ver=99)), "new")
        self.assertTrue(st.is_banned(self.bad.node_id))                                 # banido de novo, para sempre
        self.assertEqual(st.apply_blue(), [])                                           # e a lista azul não vale mais
        self.assertTrue(st.is_banned(self.bad.node_id))
        self.clock.t += 400 * DAY
        self.assertTrue(st.is_banned(self.bad.node_id))

    def test_a_later_entry_can_pardon_the_same_node_again(self):
        st = BanState(clock=self.clock)
        st.apply(report(self.acc, self.bad, self.t0))
        st.blue = BlueList.from_doc(self.signed([self.bad.node_id], issued=self.t0 + 60), self.pub)
        st.apply_blue()
        self.clock.t = self.t0 + 3600
        st.apply(report(self.acc, self.bad, self.clock.t, ver=5))
        self.assertTrue(st.is_banned(self.bad.node_id))
        later = self.signed([self.bad.node_id], serial=2, issued=self.clock.t + 3600)
        st.blue = BlueList.from_doc(later, self.pub)
        self.assertEqual(st.apply_blue(), [self.bad.node_id])
        self.assertFalse(st.is_banned(self.bad.node_id))

    def test_blue_flag_and_pardon_persist_across_restarts(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bans.json")
            blue = BlueList.from_doc(self.signed([self.bad.node_id]), self.pub)
            st = BanState(path, clock=self.clock)                      # antes da atualização: sem lista azul
            st.apply(report(self.acc, self.bad, self.t0))
            st.save()
            again = BanState(path, clock=self.clock, blue=blue)         # "depois da atualização": a lista chegou
            again.load()
            self.assertFalse(again.is_banned(self.bad.node_id))
            self.assertEqual(again.status(self.bad.node_id)["status"], rep.STATUS_BLUE)
            again.save()
            third = BanState(path, clock=self.clock, blue=blue)
            third.load()
            self.assertEqual(third.status(self.bad.node_id)["status"], rep.STATUS_BLUE)
            self.assertFalse(third.is_banned(self.bad.node_id))

    def test_node_not_in_the_list_stays_banned(self):
        st = BanState(clock=self.clock)
        st.apply(report(self.acc, self.bad, self.t0))
        st.blue = BlueList.from_doc(self.signed([NodeIdentity.generate().node_id]), self.pub)
        self.assertEqual(st.apply_blue(), [])
        self.assertTrue(st.is_banned(self.bad.node_id))

    def test_admin_tool_signs_and_the_program_accepts(self):
        from tools import make_blue_list
        with tempfile.TemporaryDirectory() as tmp:
            keyfile, listfile = os.path.join(tmp, "k.hex"), os.path.join(tmp, "blue_list.json")
            open(keyfile, "w").write(self.priv)
            self.assertEqual(make_blue_list.main(["add", self.bad.node_id, "--key", keyfile, "--file", listfile,
                                                  "--note", "revisado"]), 0)
            bl = BlueList.load(listfile, public_key_hex=self.pub)
            self.assertEqual(bl.latest(self.bad.node_id)["note"], "revisado")
            self.assertEqual(bl.latest(self.bad.node_id)["n"], 1)
            make_blue_list.main(["add", NodeIdentity.generate().node_id, "--key", keyfile, "--file", listfile])
            self.assertEqual(json.load(open(listfile))["serial"], 2)                     # números nunca se repetem
            self.assertEqual(make_blue_list.main(["remove", self.bad.node_id, "--key", keyfile, "--file", listfile]), 0)
            self.assertEqual(BlueList.load(listfile, public_key_hex=self.pub).latest(self.bad.node_id), None)
            self.assertEqual(json.load(open(listfile))["serial"], 3)


# ======================================================================== texto para o usuário
class MessagesTests(unittest.TestCase):
    def test_every_status_has_label_and_color(self):
        for s in (rep.STATUS_NEW, rep.STATUS_TRUSTED, rep.STATUS_YELLOW, rep.STATUS_TEMP, rep.STATUS_PROBATION,
                  rep.STATUS_PERM, rep.STATUS_BLUE):
            self.assertTrue(rep.STATUS_LABELS[s])
            self.assertRegex(rep.STATUS_COLORS[s], r"(?i)^#[0-9a-f]{6}$")
        self.assertEqual(rep.STATUS_COLORS[rep.STATUS_BLUE], "#1a73e8")

    def test_review_request_carries_identity_contact_and_no_evidence(self):
        nid = NodeIdentity.generate().node_id
        text = rep.review_request_text(nid, rep.STATUS_PERM, app_version="0.16.0")
        self.assertIn(nid, text)
        self.assertIn(rep.CONTACT_EMAIL, text)
        self.assertEqual(rep.CONTACT_EMAIL, "lucassaschiefferdecker@gmail.com")
        self.assertIn("0.16.0", text)

    def test_temp_status_shows_remaining_time(self):
        now = time.time()
        self.assertIn("faltam 2 h", rep.describe_status(rep.STATUS_TEMP, now + 2 * 3600 + 120, now))


# ======================================================================== nós de verdade
class NodeIntegrationTests(NetBase):

    def test_a_banned_node_finds_out_and_the_ui_can_show_it(self):
        a, c, b = self.spawn(3)
        self.assertTrue(wait_for(lambda: all(len(n.peers()) == 2 for n in (a, b, c)), timeout=20))
        ev = [rec_env(b.identity, ver=3, deg=1), rec_env(b.identity, ver=3, deg=2)]
        ban = build_ban(a.identity, b.node_id, "equivocation", ev)
        for n in (a, c):
            n.bans.apply(ban)
            n._call(n._topo._after_ban(b.node_id, ban, from_pid=None))
        self.assertTrue(wait_for(lambda: not b.peers(), timeout=10))
        b.connect("127.0.0.1", a.tcp_port)
        b.connect("127.0.0.1", c.tcp_port)
        self.assertTrue(wait_for(lambda: b.my_standing()["status"] == rep.STATUS_PERM, timeout=15),
                        b.my_standing())
        info = b.my_standing()
        self.assertGreaterEqual(info["refusers"], 2)
        self.assertEqual(a.standing_of(b.node_id)["status"], rep.STATUS_PERM)
        self.assertEqual(a.standing_table()["flagged"][0]["node_id"], b.node_id)

    def test_one_lying_neighbor_does_not_scare_the_user(self):
        n = self.spawn(1)[0]
        n.note_refused_by(NodeIdentity.generate().node_id, {"level": "perm", "until": 0})
        self.assertEqual(n.my_standing()["status"], rep.SELF_OK)
        n.note_refused_by(NodeIdentity.generate().node_id, {"level": "perm", "until": 0})
        self.assertEqual(n.my_standing()["status"], rep.STATUS_PERM)

    def test_a_verified_report_against_this_node_is_shown_as_reported(self):
        n = self.spawn(1)[0]
        self.assertEqual(n.my_standing()["status"], rep.SELF_OK)
        ev = [rec_env(n.identity, ver=1, deg=1), rec_env(n.identity, ver=1, deg=2)]
        env = build_ban(NodeIdentity.generate(), n.node_id, "equivocation", ev)
        n._call(n._topo._on_ban("0" * 64, env, True))
        self.assertEqual(n.my_standing()["status"], rep.SELF_REPORTED)
        self.assertFalse(n.is_banned(n.node_id))

    def test_new_neighbor_receives_eternal_bans_through_sync(self):
        a, b = self.spawn(2)
        self.assertTrue(wait_for(lambda: a.peers() and b.peers()))
        bad = NodeIdentity.generate()
        old = time.time() - 3 * DAY
        a.bans.apply(report(a.identity, bad, old), mode=bans_mod.MODE_SYNC)
        self.assertTrue(a.is_banned(bad.node_id))
        self.assertEqual(a.bans.active(), [])
        self.assertFalse(b.is_banned(bad.node_id))
        a.stop()
        c = Node(NodeIdentity.generate(), topo_config())
        c.start()
        self.nodes.append(c)
        # `a` foi parado: religa um novo nó que herda o estado de bans de `a` não é o ponto; o ponto é o envio
        d = Node(a.identity, topo_config())
        d.start()
        self.nodes.append(d)
        d.bans.apply(report(d.identity, bad, old), mode=bans_mod.MODE_SYNC)
        c.connect("127.0.0.1", d.tcp_port)
        self.assertTrue(wait_for(lambda: c.is_banned(bad.node_id), timeout=15))

    def test_blue_list_in_an_update_revokes_the_saved_ban_at_startup(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        key = Ed25519PrivateKey.generate()
        priv = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                 serialization.NoEncryption()).hex()
        pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
        bad = NodeIdentity.generate()
        with tempfile.TemporaryDirectory() as tmp:
            bans_path = os.path.join(tmp, "bans.json")
            cfg = topo_config()
            cfg.bans_path = bans_path
            cfg.reputation_path = os.path.join(tmp, "reputation.json")
            n = Node(NodeIdentity.generate(), cfg)
            n.start()
            n.bans.apply(report(n.identity, bad, time.time()))
            self.assertTrue(n.is_banned(bad.node_id))
            n.stop()
            doc = rep.sign_blue_list({"version": 1, "serial": 1, "issued": time.time() + 30, "entries": [
                {"id": bad.node_id, "n": 1, "issued": time.time() + 30, "note": "revisado"}]}, priv)
            cfg2 = topo_config()
            cfg2.bans_path = bans_path
            cfg2.reputation_path = cfg.reputation_path
            cfg2.blue_list = BlueList.from_doc(doc, pub)              # a atualização trouxe a lista azul
            n2 = Node(NodeIdentity.generate(), cfg2)
            n2.start()
            self.nodes.append(n2)
            self.assertFalse(n2.is_banned(bad.node_id))
            self.assertEqual(n2.standing_of(bad.node_id)["status"], rep.STATUS_BLUE)


if __name__ == "__main__":
    unittest.main()
