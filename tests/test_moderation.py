"""Testes da Fase 6: denúncias assinadas, ocultação, bloqueio de autor e protocolo `rep`."""

import asyncio
import json
import os
import tempfile
import threading
import time
import unittest
import uuid

from sharing import package as pkg
from sharing.catalog import CatalogConfig, CatalogIndex
from sharing.errors import ShareError
from sharing.identity import NodeIdentity
from sharing.moderation import (
    MAX_NOTE, REASONS, WITHDRAWN, ModerationConfig, ModerationState, report_order,
    reporter_id_of, sign_report, validate_report,
)
from sharing.node import Node
from sharing.secure_channel import SecureChannel
from sharing.service import ShareService
from sharing.store import ContentStore
from tests.test_catalog import make_entry, make_meta_pkg
from tests.test_transfer import Recorder, TransferTestCase, fast_config, wait_for

NOW = 1_800_000_000.0     # instante fixo usado nos testes de estado


def H(n):
    return f"{n:064x}"


def new_state(tmp, name="mod.json", now=NOW, **cfg):
    cfg.setdefault("flush_interval", 0.1)
    cfg.setdefault("send_interval", 0.0)
    state = ModerationState(os.path.join(tmp, name), ModerationConfig(**cfg))
    state._now = lambda: now
    return state


def signed(ident=None, target=None, reason="spam", note="", now=NOW):
    ident = ident or NodeIdentity.generate()
    return sign_report(ident, target or H(1), reason, note, now=now)


class TempCase(unittest.TestCase):
    def setUp(self):
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.tmp = tmpdir.name              # caminho (str)


# ---------------------------------------------------------------------------
class ReportFormatTests(unittest.TestCase):

    def test_sign_and_validate_roundtrip(self):
        ident = NodeIdentity.generate()
        rep = sign_report(ident, H(7), "copyright", "  copiado de outro autor \n", now=NOW)
        out = validate_report(rep, now=NOW, ttl=1000)
        self.assertEqual(out, rep)
        self.assertEqual(rep["note"], "copiado de outro autor")        # limpo e de uma linha
        self.assertEqual(reporter_id_of(rep), ident.node_id)

    def test_every_reason_is_accepted_and_unknown_is_not(self):
        ident = NodeIdentity.generate()
        for reason in REASONS + (WITHDRAWN,):
            validate_report(sign_report(ident, H(1), reason, now=NOW))
        with self.assertRaises(ShareError):
            sign_report(ident, H(1), "porque sim")
        with self.assertRaises(ShareError):
            sign_report(ident, "abc", "spam")

    def test_tampering_breaks_the_signature(self):
        rep = signed(note="original")
        for field, value in (("note", "adulterada"), ("reason", "illegal"), ("target", H(2)),
                             ("timestamp", "2030-01-01T00:00:00Z")):
            with self.subTest(field=field):
                bad = dict(rep, **{field: value})
                with self.assertRaises(ShareError):
                    validate_report(bad)

    def test_signature_from_another_key_is_rejected(self):
        a, b = NodeIdentity.generate(), NodeIdentity.generate()
        rep = sign_report(a, H(1), "spam", now=NOW)
        forged = dict(rep, reporter_key=b.public_bytes.hex())    # tenta se passar por B
        with self.assertRaises(ShareError):
            validate_report(forged)

    def test_signature_is_bound_to_the_report_context(self):
        """A mesma chave assinando os mesmos bytes SEM o prefixo de contexto não vale como denúncia."""
        ident = NodeIdentity.generate()
        rep = sign_report(ident, H(1), "spam", now=NOW)
        body = {k: v for k, v in rep.items() if k != "signature"}
        rep["signature"] = ident.sign(pkg.canonical_bytes(body)).hex()
        with self.assertRaises(ShareError):
            validate_report(rep)

    def test_malformed_reports_are_rejected(self):
        good = signed()
        bad_values = [
            "texto", [], None, 5, {},
            dict(good, extra="x"),
            {k: v for k, v in good.items() if k != "note"},
            dict(good, schema="ucd_share"), dict(good, schema_version=2), dict(good, schema_version=True),
            dict(good, target="xyz"), dict(good, target=None), dict(good, reason=5),
            dict(good, reason="invented"), dict(good, note=5), dict(good, note="a\nb"),
            dict(good, note="x" * (MAX_NOTE + 1)), dict(good, timestamp="ontem"),
            dict(good, timestamp="2026-13-45T99:99:99Z"), dict(good, reporter_key="zz"),
            dict(good, reporter_key="a" * 63), dict(good, signature="b" * 127),
            dict(good, signature=5),
        ]
        for bad in bad_values:
            with self.subTest(bad=repr(bad)[:70]):
                with self.assertRaises(ShareError):
                    validate_report(bad, now=NOW, ttl=10_000)

    def test_future_and_expired_dates(self):
        future = signed(now=NOW + 3 * 24 * 3600)
        with self.assertRaises(ShareError):
            validate_report(future, now=NOW, ttl=10**9)
        validate_report(signed(now=NOW + 3600), now=NOW, ttl=10**9)     # relógio um pouco adiantado: ok
        old = signed(now=NOW - 400 * 24 * 3600)
        with self.assertRaises(ShareError):
            validate_report(old, now=NOW, ttl=180 * 24 * 3600)

    def test_order_is_total_and_withdrawn_wins_a_tie(self):
        ident = NodeIdentity.generate()
        rep = sign_report(ident, H(1), "spam", now=NOW)
        wd = sign_report(ident, H(1), WITHDRAWN, now=NOW)
        later = sign_report(ident, H(1), "spam", now=NOW + 5)
        self.assertGreater(report_order(wd), report_order(rep))
        self.assertGreater(report_order(later), report_order(wd))


# ---------------------------------------------------------------------------
class StateTests(TempCase):

    def test_distinct_reporters_reach_the_threshold(self):
        s = new_state(self.tmp, auto_hide_threshold=3)
        h = H(1)
        for i in range(2):
            self.assertEqual(s.add_report(signed(target=h)), "new")
        self.assertIsNone(s.hidden_reason(h))
        self.assertFalse(s.is_blocked(h))
        s.add_report(signed(target=h))
        self.assertEqual(s.hidden_reason(h), "reports")
        self.assertEqual(s.report_summary(h)["count"], 3)

    def test_one_reporter_counts_once_and_newer_replaces_older(self):
        s = new_state(self.tmp, auto_hide_threshold=2)
        ident = NodeIdentity.generate()
        self.assertEqual(s.add_report(sign_report(ident, H(1), "spam", "a", now=NOW)), "new")
        self.assertEqual(s.add_report(sign_report(ident, H(1), "spam", "a", now=NOW)), "duplicate")
        self.assertEqual(s.add_report(sign_report(ident, H(1), "broken", "b", now=NOW + 10)), "updated")
        self.assertEqual(s.add_report(sign_report(ident, H(1), "other", "c", now=NOW - 10)), "stale")
        self.assertEqual(s.report_summary(H(1))["count"], 1)
        self.assertEqual(s.reports_for(H(1))[0]["reason"], "broken")
        self.assertIsNone(s.hidden_reason(H(1)))        # um só denunciante nunca basta para 2

    def test_withdrawn_report_stops_counting(self):
        s = new_state(self.tmp, auto_hide_threshold=1)
        ident = NodeIdentity.generate()
        s.add_report(sign_report(ident, H(1), "spam", now=NOW))
        self.assertEqual(s.hidden_reason(H(1)), "reports")
        s.add_report(sign_report(ident, H(1), WITHDRAWN, now=NOW + 5))
        self.assertIsNone(s.hidden_reason(H(1)))
        self.assertIsNone(s.report_summary(H(1)))
        self.assertEqual(s.reports_for(H(1)), [])
        # um relato antigo (replay) não ressuscita a denúncia retirada
        self.assertEqual(s.add_report(sign_report(ident, H(1), "spam", now=NOW)), "stale")
        self.assertIsNone(s.hidden_reason(H(1)))

    def test_threshold_zero_never_hides_by_count_but_trusted_still_does(self):
        s = new_state(self.tmp, auto_hide_threshold=0)
        for _ in range(10):
            s.add_report(signed(target=H(1)))
        self.assertIsNone(s.hidden_reason(H(1)))
        mod = NodeIdentity.generate()
        s.trust(mod.node_id, "Maria")
        s.add_report(sign_report(mod, H(2), "illegal", now=NOW))
        self.assertEqual(s.hidden_reason(H(2)), "trusted")
        s.untrust(mod.node_id)
        self.assertIsNone(s.hidden_reason(H(2)))

    def test_manual_hide_unhide_and_show_anyway(self):
        s = new_state(self.tmp, auto_hide_threshold=1)
        s.hide(H(1), "não gostei")
        self.assertEqual(s.hidden_reason(H(1)), "manual")
        self.assertTrue(s.unhide(H(1)))
        self.assertIsNone(s.hidden_reason(H(1)))
        self.assertFalse(s.unhide(H(1)))                          # nada a fazer
        # oculto por denúncias: "mostrar" vira exceção para ESTE projeto
        s.add_report(signed(target=H(2)))
        self.assertEqual(s.hidden_reason(H(2)), "reports")
        self.assertTrue(s.unhide(H(2)))
        self.assertIsNone(s.hidden_reason(H(2)))
        s.add_report(signed(target=H(2)))                         # mais denúncias não escondem de novo
        self.assertIsNone(s.hidden_reason(H(2)))
        s.hide(H(2))                                              # mas o usuário pode ocultar quando quiser
        self.assertEqual(s.hidden_reason(H(2)), "manual")
        with self.assertRaises(ShareError):
            s.hide("não-é-hash")

    def test_own_projects_are_never_hidden_by_others(self):
        me = NodeIdentity.generate()
        s = new_state(self.tmp, auto_hide_threshold=1)
        s.set_identity(me.author_uuid, me.node_id)
        s.learn(H(1), me.author_uuid)
        mod = NodeIdentity.generate()
        s.trust(mod.node_id)
        s.add_report(sign_report(mod, H(1), "spam", now=NOW))
        self.assertIsNone(s.hidden_reason(H(1)))
        s.hide(H(1))                                              # ele mesmo pode, se quiser
        self.assertEqual(s.hidden_reason(H(1)), "manual")

    def test_block_author_hides_known_hashes_only_by_author(self):
        s = new_state(self.tmp)
        author, other = str(uuid.uuid4()), str(uuid.uuid4())
        s.learn(H(1), author)
        s.learn(H(2), other)
        s.block_author(author, "spam")
        self.assertEqual(s.hidden_reason(H(1)), "author")
        self.assertTrue(s.is_author_blocked(author))
        self.assertIsNone(s.hidden_reason(H(2)))
        self.assertEqual(s.hidden_reason(H(3), author_id=author), "author")   # autor informado direto
        s.unhide(H(1))                                            # mostrar só este
        self.assertIsNone(s.hidden_reason(H(1)))
        self.assertEqual(s.hidden_reason(H(3), author_id=author), "author")
        self.assertTrue(s.unblock_author(author))
        self.assertIsNone(s.hidden_reason(H(3), author_id=author))
        with self.assertRaises(ShareError):
            s.block_author("não-é-uuid")

    def test_cannot_block_self(self):
        me = NodeIdentity.generate()
        s = new_state(self.tmp)
        s.set_identity(me.author_uuid, me.node_id)
        with self.assertRaises(ShareError):
            s.block_author(me.author_uuid)

    def test_per_reporter_per_target_and_total_caps(self):
        s = new_state(self.tmp, max_per_reporter=3)
        ident = NodeIdentity.generate()
        got = [s.add_report(sign_report(ident, H(i), "spam", now=NOW)) for i in range(1, 6)]
        self.assertEqual(got, ["new"] * 3 + ["rejected"] * 2)

        s = new_state(self.tmp, "t.json", max_per_target=2)
        got = [s.add_report(signed(target=H(1))) for _ in range(4)]
        self.assertEqual(got, ["new", "new", "rejected", "rejected"])

        me = NodeIdentity.generate()
        s = new_state(self.tmp, "c.json", max_reports=3)
        s.set_identity(me.author_uuid, me.node_id)
        stranger = [signed(target=H(i), now=NOW + i) for i in range(1, 5)]
        got = [s.add_report(r) for r in stranger]
        self.assertEqual(got, ["new", "new", "new", "rejected"])      # cheio: estranhos não entram
        self.assertEqual(s.add_report(sign_report(me, H(9), "spam", now=NOW + 9)), "new")   # você sempre entra
        self.assertEqual(s.stats()["reports"], 3)
        self.assertIsNone(s.report_summary(H(1)))                     # a mais antiga de estranho saiu
        self.assertIsNotNone(s.report_summary(H(9)))

    def test_expired_reports_are_pruned(self):
        clock = {"t": NOW}
        s = new_state(self.tmp, report_ttl=1000.0)
        s._now = lambda: clock["t"]
        s.add_report(signed(target=H(1)))
        clock["t"] = NOW + 5000
        self.assertEqual(s.prune(), 1)
        self.assertEqual(s.stats()["reports"], 0)

    def test_persistence_roundtrip(self):
        me = NodeIdentity.generate()
        s = new_state(self.tmp, auto_hide_threshold=2)
        s.set_identity(me.author_uuid, me.node_id)
        author, mod = str(uuid.uuid4()), NodeIdentity.generate()
        s.hide(H(1), "ruim")
        s.block_author(author, "spam")
        s.trust(mod.node_id, "Maria")
        s.mark_distrusted("curto", "metadados falsos")               # id de nó inválido é ignorado
        s.mark_distrusted("c" * 64, "metadados falsos")
        s.add_report(sign_report(mod, H(2), "illegal", now=NOW))
        s.add_report(signed(target=H(2)))
        s.add_report(signed(target=H(3)))
        s.add_report(signed(target=H(3)))
        s.unhide(H(3))
        s.update_policy(auto_hide_threshold=4, share_reports=False)

        again = new_state(self.tmp)
        self.assertEqual(again.cfg.auto_hide_threshold, 4)
        self.assertFalse(again.cfg.share_reports)
        self.assertTrue(again.cfg.accept_reports)
        self.assertEqual(again.hidden_reason(H(1)), "manual")
        self.assertTrue(again.is_author_blocked(author))
        self.assertEqual([t["node_id"] for t in again.trusted_moderators()], [mod.node_id])
        self.assertEqual(again.trusted_moderators()[0]["label"], "Maria")
        self.assertTrue(again.is_distrusted("c" * 64))
        self.assertFalse(again.is_distrusted("curto"))
        self.assertEqual(again.hidden_reason(H(2)), "trusted")
        self.assertIsNone(again.hidden_reason(H(3)))                  # "mostrar mesmo assim" sobreviveu
        self.assertEqual(again.stats()["reports"], 4)
        self.assertEqual(len(again.export_reports()), 4)

    def test_corrupted_file_is_kept_aside_and_state_starts_empty(self):
        path = os.path.join(self.tmp, "mod.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write("{isto não é json")
        s = ModerationState(path)
        self.assertEqual(s.stats()["reports"], 0)
        self.assertTrue(os.path.exists(path + ".corrompido"))
        s.hide(H(1))
        self.assertEqual(ModerationState(path).hidden_reason(H(1)), "manual")

    def test_garbage_entries_in_file_are_skipped(self):
        path = os.path.join(self.tmp, "mod.json")
        good = signed(target=H(4))
        raw = {
            "version": 1,
            "settings": {"auto_hide_threshold": 9999, "accept_reports": "sim", "share_reports": False},
            "hidden": {H(1): {"at": 1.0, "note": "ok"}, "ruim": {"at": 1}, H(2): "texto", H(3): None},
            "shown": {H(1): "x", "ruim": 1},
            "blocked_authors": {"não-uuid": {"at": 1}, str(uuid.uuid4()): {"at": float("nan"), "note": 5}},
            "trusted": {"curto": {}},
            "reports": [good, {"lixo": 1}, "texto", None, dict(good, note="a\nb")],
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(raw, f)
        s = ModerationState(path)
        self.assertEqual(s.cfg.auto_hide_threshold, 3)               # valor absurdo ignorado
        self.assertTrue(s.cfg.accept_reports)                        # tipo errado ignorado
        self.assertFalse(s.cfg.share_reports)
        self.assertEqual(s.hidden_reason(H(1)), "manual")
        self.assertEqual(len(s.hidden_items()), 1)
        self.assertEqual(len(s.blocked_authors()), 1)
        self.assertEqual(s.stats()["reports"], 1)
        self.assertEqual(s.stats()["trusted"], 0)

    def test_policy_validation(self):
        s = new_state(self.tmp)
        for bad in (-1, 51, "3", True, 2.5):
            with self.assertRaises(ValueError, msg=repr(bad)):
                s.update_policy(auto_hide_threshold=bad)

    def test_user_actions_and_network_writes_do_not_deadlock(self):
        """Regressão: gravar o arquivo nunca pode esperar por um lock que o outro lado segura."""
        s = new_state(self.tmp)
        errors, stop = [], threading.Event()

        def ui():
            try:
                i = 0
                while not stop.is_set():
                    i += 1
                    s.hide(H(i % 50 + 1))
                    s.unhide(H(i % 50 + 1))
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        def net():
            try:
                while not stop.is_set():
                    s.add_report(signed(target=H(7)), validated=True)
                    s.save()
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=f, daemon=True) for f in (ui, net, net)]
        for t in threads:
            t.start()
        time.sleep(1.0)
        stop.set()
        for t in threads:
            t.join(5)
        self.assertFalse(any(t.is_alive() for t in threads), "deadlock")
        self.assertEqual(errors, [])

    def test_is_blocked_never_raises(self):
        s = new_state(self.tmp)
        for weird in (None, 5, "x", H(1)):
            self.assertIn(s.is_blocked(weird), (True, False))


# ---------------------------------------------------------------------------
class IndexTests(TempCase):

    def setUp(self):
        super().setUp()
        self.store = ContentStore(os.path.join(self.tmp, "store"))
        self.state = new_state(self.tmp, auto_hide_threshold=2)
        self.index = CatalogIndex(self.store, config=CatalogConfig(persist=False), moderation=self.state)

    def seed(self, **kw):
        data, h, package = make_meta_pkg(**kw)
        self.store.put(data)
        return h, package

    def test_search_modes_and_flags(self):
        h1, _ = self.seed(title="Capa Galaxy")
        h2, _ = self.seed(title="Capa Moto")
        self.state.hide(h2, "teste")
        shown = self.index.search("capa")
        self.assertEqual([r["hash"] for r in shown["results"]], [h1])
        self.assertFalse(shown["results"][0]["hidden"])
        self.assertIsNone(shown["results"][0]["hidden_reason"])
        allr = self.index.search("capa", hidden="include")
        self.assertEqual({r["hash"] for r in allr["results"]}, {h1, h2})
        only = self.index.search("capa", hidden="only")
        self.assertEqual([r["hash"] for r in only["results"]], [h2])
        self.assertTrue(only["results"][0]["hidden"])
        self.assertEqual(only["results"][0]["hidden_reason"], "manual")
        with self.assertRaises(ValueError):
            self.index.search("capa", hidden="talvez")

    def test_facets_and_history_ignore_hidden_by_default(self):
        proj = str(uuid.uuid4())
        h1, p1 = self.seed(title="v1", brand="Marca1", project_id=proj, timestamp="2026-01-01T00:00:00Z")
        h2, p2 = self.seed(title="v2", brand="Marca2", project_id=proj, parent=p1["version_id"],
                           relation="version", timestamp="2026-02-01T00:00:00Z")
        self.state.hide(h2)
        self.assertEqual([r["hash"] for r in self.index.history(proj)], [h1])
        self.assertEqual({r["hash"] for r in self.index.history(proj, hidden="include")}, {h1, h2})
        self.assertEqual([b for b, _ in self.index.facets("brand")], ["Marca1"])

    def test_blocked_author_hides_local_and_claimed_entries(self):
        author_ident = NodeIdentity.generate()
        author = author_ident.author_uuid
        h1, _ = self.seed(title="do autor", author=author_ident)
        remote = make_entry(author_id=author, title="alegado")
        self.state.block_author(author)
        self.assertEqual(self.index.search("")["total"], 0)
        self.assertEqual(self.index.search("", hidden="only")["total"], 1)
        res = self.index.add_claims("p" * 64, [remote])
        self.assertEqual(res["skipped"], 1)                           # alegações do autor bloqueado nem entram
        self.state.unblock_author(author)
        self.assertEqual(self.index.search("")["total"], 1)
        self.assertEqual(self.index.add_claims("p" * 64, [remote])["added"], 1)

    def test_reports_hide_claimed_entry_and_withdrawal_restores_it(self):
        entry = make_entry(title="suspeito")
        self.index.add_claims("p" * 64, [entry])
        self.assertEqual(self.index.search("suspeito")["total"], 1)
        reporters = [NodeIdentity.generate() for _ in range(2)]
        for r in reporters:
            self.state.add_report(sign_report(r, entry["hash"], "spam", now=NOW))
        self.assertEqual(self.index.search("suspeito")["total"], 0)
        self.assertEqual(self.index.search("suspeito", hidden="only")["results"][0]["hidden_reason"], "reports")
        self.state.add_report(sign_report(reporters[0], entry["hash"], WITHDRAWN, now=NOW + 5))
        self.assertEqual(self.index.search("suspeito")["total"], 1)

    def test_custom_is_blocked_still_works_and_is_labelled_policy(self):
        h1, _ = self.seed(title="a")
        index = CatalogIndex(self.store, config=CatalogConfig(persist=False), is_blocked=lambda h: h == h1)
        self.assertEqual(index.search("")["total"], 0)
        self.assertEqual(index.search("", hidden="only")["results"][0]["hidden_reason"], "policy")


# ---------------------------------------------------------------------------
class ModerationNetworkCase(TransferTestCase):

    def make_mod_node(self, *, ident=None, **cfg):
        self._n += 1
        cfg.setdefault("flush_interval", 0.1)
        cfg.setdefault("send_interval", 0.0)
        state = ModerationState(os.path.join(self.tmp.name, f"mod{self._n}.json"), ModerationConfig(**cfg))
        store = ContentStore(os.path.join(self.tmp.name, f"store{self._n}"))
        rec = Recorder()
        ident = ident or NodeIdentity.generate()
        node = Node(ident, fast_config(catalog=CatalogConfig(flush_interval=0.1)), rec,
                    store=store, moderation=state)
        node.start()
        self.nodes.append(node)
        self.addCleanup(node.stop)
        node.rec, node.state, node.ident = rec, state, ident
        return node

    @staticmethod
    def report_from(node, target, reason="spam", note=""):
        rep = sign_report(node.ident, target, reason, note)
        node.state.add_report(rep, validated=True)
        return rep

    def has_report(self, node, target, reporter):
        return any(r["reporter_id"] == reporter.node_id for r in node.state.reports_for(target))


class ReportGossipTests(ModerationNetworkCase):

    def test_reports_are_sent_on_connect_and_live(self):
        a, b = self.make_mod_node(), self.make_mod_node()
        self.report_from(a, H(1), "spam", "antes de conectar")
        self.link(a, b)
        self.assertTrue(wait_for(lambda: self.has_report(b, H(1), a.ident)))
        self.assertEqual(b.state.reports_for(H(1))[0]["note"], "antes de conectar")
        rep = self.report_from(a, H(2), "broken")
        a.announce_reports([rep])
        self.assertTrue(wait_for(lambda: self.has_report(b, H(2), a.ident)))
        self.assertTrue(b.rec.of("reports_updated"))

    def test_reports_are_relayed_through_a_middle_node(self):
        a, b, c = (self.make_mod_node() for _ in range(3))
        self.link(a, b)
        self.link(c, b)                      # A e C nunca se conectam
        rep = self.report_from(a, H(1))
        a.announce_reports([rep])
        self.assertTrue(wait_for(lambda: self.has_report(c, H(1), a.ident)))

    def test_new_report_replaces_old_across_the_network_and_withdrawal_propagates(self):
        a, b = self.make_mod_node(), self.make_mod_node()
        self.link(a, b)
        first = sign_report(a.ident, H(1), "spam", "um", now=time.time() - 10)
        a.state.add_report(first, validated=True)
        a.announce_reports([first])
        self.assertTrue(wait_for(lambda: self.has_report(b, H(1), a.ident)))
        wd = sign_report(a.ident, H(1), WITHDRAWN)
        a.state.add_report(wd, validated=True)
        a.announce_reports([wd])
        self.assertTrue(wait_for(lambda: not self.has_report(b, H(1), a.ident)))

    def test_threshold_hides_via_network_and_emits_event(self):
        target_node = self.make_mod_node()
        data, h, _ = make_meta_pkg(title="Capa suspeita")
        target_node.store.put(data)
        b = self.make_mod_node(auto_hide_threshold=3)
        self.link(target_node, b)
        self.assertTrue(wait_for(lambda: b.search("suspeita")["total"] == 1))
        reporters = [self.make_mod_node() for _ in range(3)]
        for i, r in enumerate(reporters):
            self.link(r, b)
            rep = self.report_from(r, h)
            r.announce_reports([rep])
            if i < 2:
                self.assertTrue(wait_for(lambda: len(b.state.reports_for(h)) == i + 1))
                self.assertEqual(b.search("suspeita")["total"], 1, "com menos denúncias que o limite")
        self.assertTrue(wait_for(lambda: b.search("suspeita")["total"] == 0))
        self.assertTrue(wait_for(lambda: any(h in e["hashes"] for e in b.rec.of("moderation_changed"))))
        self.assertEqual(b.search("suspeita", hidden="only")["total"], 1)

    def test_hidden_package_is_withdrawn_from_peers_and_comes_back(self):
        a, b = self.make_mod_node(), self.make_mod_node()
        data, h, _ = make_meta_pkg(title="Oferta")
        a.store.put(data)
        self.link(a, b)
        self.assertTrue(wait_for(lambda: b.providers(h) == [a.node_id]))
        a.state.hide(h)
        a.sync_visibility([h])
        self.assertTrue(wait_for(lambda: b.providers(h) == []))
        self.assertEqual(b.availability(h)["state"], "unavailable")
        a.state.unhide(h)
        a.sync_visibility([h])
        self.assertTrue(wait_for(lambda: b.providers(h) == [a.node_id]))

    def test_hidden_package_is_not_served_even_if_asked_by_hash(self):
        a, b = self.make_mod_node(), self.make_mod_node()
        data, h, _ = make_meta_pkg(title="Oculta")
        a.store.put(data)
        a.state.hide(h)
        self.link(a, b)
        b.request(h)                          # B nunca fica sabendo que A tem (A não anuncia)
        time.sleep(0.8)
        self.assertFalse(b.store.has(h))
        self.assertEqual(b.providers(h), [])

    def test_share_and_accept_switches(self):
        a, b, c = self.make_mod_node(), self.make_mod_node(share_reports=False), self.make_mod_node()
        self.link(a, b)
        self.link(c, b)
        rep = self.report_from(a, H(1))
        a.announce_reports([rep])
        self.assertTrue(wait_for(lambda: self.has_report(b, H(1), a.ident)))
        time.sleep(0.5)
        self.assertFalse(self.has_report(c, H(1), a.ident), "B não repassa com share_reports=False")
        b.state.update_policy(accept_reports=False)
        rep2 = self.report_from(a, H(2))
        a.announce_reports([rep2])
        time.sleep(0.6)
        self.assertFalse(self.has_report(b, H(2), a.ident), "B não aceita com accept_reports=False")

    def test_duplicates_are_not_relayed_again(self):
        a, b = self.make_mod_node(), self.make_mod_node()
        self.link(a, b)
        rep = self.report_from(a, H(1))
        for _ in range(3):
            a.announce_reports([rep])
        self.assertTrue(wait_for(lambda: self.has_report(b, H(1), a.ident)))
        time.sleep(0.5)
        self.assertEqual(len(b.rec.of("reports_updated")), 1)

    def test_node_without_moderation_ignores_rep_and_keeps_working(self):
        a = self.make_mod_node()
        b = self.make_node()                  # sem moderação: comportamento da Fase 5
        self.link(a, b)
        a.announce_reports([self.report_from(a, H(1))])
        time.sleep(0.4)
        self.assertEqual(len(b.peers()), 1)


class HostileReportTests(ModerationNetworkCase):

    @staticmethod
    def send(ch, obj):
        return ch.send(json.dumps(obj).encode())

    def raw(self, node, scenario, ident=None):
        ident = ident or NodeIdentity.generate()

        async def run():
            r, w = await asyncio.open_connection("127.0.0.1", node.tcp_port)
            ch = await SecureChannel.initiate(r, w, ident)

            async def keepalive():
                try:
                    while True:
                        await asyncio.sleep(0.3)
                        await self.send(ch, {"type": "pong"})
                except Exception:
                    pass

            ka = asyncio.get_running_loop().create_task(keepalive())
            try:
                return await scenario(ch)
            finally:
                ka.cancel()
                await ch.close()

        return asyncio.run(run())

    def test_forged_reports_are_rejected_and_the_peer_dropped(self):
        b = self.make_mod_node(max_violations=5)
        victim = NodeIdentity.generate()
        good = sign_report(victim, H(1), "spam")
        forged = [dict(good, note="forjada"), dict(good, reporter_key="0" * 64), {"lixo": 1}]

        async def scenario(ch):
            for _ in range(10):
                for bad in forged:
                    try:
                        await self.send(ch, {"type": "rep", "reports": [bad]})
                    except Exception:
                        return
                await asyncio.sleep(0.02)
            await asyncio.sleep(1.0)

        self.raw(b, scenario)
        self.assertEqual(b.state.stats()["reports"], 0)
        self.assertTrue(wait_for(lambda: len(b.peers()) == 0))

    def test_malformed_messages_are_counted_and_never_crash(self):
        b = self.make_mod_node(max_violations=1000)
        ident = NodeIdentity.generate()
        ok = sign_report(ident, H(3), "spam")

        async def scenario(ch):
            for junk in ({"type": "rep"}, {"type": "rep", "reports": "texto"},
                         {"type": "rep", "reports": [1, None, "x"]},
                         {"type": "rep", "reports": [ok] * 65}):        # lista grande demais
                await self.send(ch, junk)
            await self.send(ch, {"type": "rep", "reports": [ok]})        # a boa ainda é aceita
            for _ in range(100):
                if await asyncio.get_running_loop().run_in_executor(None, lambda: b.state.stats()["reports"]):
                    break
                await asyncio.sleep(0.05)

        self.raw(b, scenario, ident)
        self.assertEqual(b.state.stats()["reports"], 1)
        self.assertEqual(b.state.reports_for(H(3))[0]["reporter_id"], ident.node_id)

    def test_message_flood_is_cut_off(self):
        b = self.make_mod_node(msg_burst=5, msgs_per_sec=1.0, max_violations=5)
        ok = sign_report(NodeIdentity.generate(), H(4), "spam")

        async def scenario(ch):
            for _ in range(200):
                try:
                    await self.send(ch, {"type": "rep", "reports": [ok]})
                except Exception:
                    return
                await asyncio.sleep(0.002)
            await asyncio.sleep(1.0)

        self.raw(b, scenario)
        self.assertTrue(wait_for(lambda: len(b.peers()) == 0))

    def test_per_peer_cap_limits_new_reports_from_one_peer(self):
        b = self.make_mod_node(max_per_peer=3)
        batch = [sign_report(NodeIdentity.generate(), H(5), "spam") for _ in range(10)]

        async def scenario(ch):
            await self.send(ch, {"type": "rep", "reports": batch})
            await asyncio.sleep(0.8)

        self.raw(b, scenario)
        self.assertEqual(b.state.stats()["reports"], 3)

    def test_direct_get_of_a_hidden_hash_is_refused_as_blocked(self):
        """Mesmo sabendo o hash (sem passar pelo inventário), o par recebe `nf` e nenhum byte do pacote."""
        a = self.make_mod_node()
        data, h, _ = make_meta_pkg(title="Oculta e pedida direto")
        a.store.put(data)
        a.state.hide(h)
        for request in ({"type": "mf", "hash": h}, {"type": "getb", "hash": h, "i": 0}):
            seen = []

            async def scenario(ch, request=request, seen=seen):
                await self.send(ch, request)
                for _ in range(60):
                    msg = json.loads(await asyncio.wait_for(ch.recv(), 5))
                    if msg.get("type") in ("nf", "mfr", "blk") and msg.get("hash") == h:
                        seen.append(msg)
                        return

            self.raw(a, scenario)
            self.assertEqual([m["type"] for m in seen], ["nf"], request)
            self.assertEqual(seen[0]["reason"], "blocked")

    def test_a_report_by_an_author_blocked_peer_is_still_counted_by_key_not_by_author(self):
        """Bloquear um AUTOR (conteúdo) não muda o peso das denúncias, que valem por chave de quem assina."""
        s = ModerationState(None, ModerationConfig(auto_hide_threshold=2))
        reporters = [NodeIdentity.generate() for _ in range(2)]
        s.block_author(reporters[0].author_uuid)
        for r in reporters:
            s.add_report(sign_report(r, H(1), "spam"))
        self.assertEqual(s.hidden_reason(H(1)), "reports")

    def test_liar_is_remembered_across_restarts(self):
        from tests.test_catalog import make_entry as entry_for
        a, b = self.make_mod_node(), self.make_mod_node()
        data, h, _ = make_meta_pkg(title="Capa Verdadeira")
        a.store.put(data)
        liar = NodeIdentity.generate()
        lie = entry_for(hash=h, title="GRATIS", size=len(data))

        async def scenario(ch):
            await self.send(ch, {"type": "cat", "entries": [lie]})
            await asyncio.sleep(0.3)
            await asyncio.get_running_loop().run_in_executor(None, b.connect, "127.0.0.1", a.tcp_port)
            for _ in range(100):
                if await asyncio.get_running_loop().run_in_executor(None, lambda: b.providers(h)):
                    break
                await asyncio.sleep(0.05)
            await asyncio.get_running_loop().run_in_executor(None, b.request, h)
            for _ in range(100):
                if b.rec.of("catalog_mismatch"):
                    break
                await asyncio.sleep(0.05)

        self.raw(b, scenario, liar)
        self.assertTrue(b.rec.of("catalog_mismatch"))
        self.assertTrue(b.state.is_distrusted(liar.node_id))
        b.state.save()
        again = ModerationState(b.state.path)
        self.assertTrue(again.is_distrusted(liar.node_id))
        self.assertEqual(again.distrusted_peers()[0]["node_id"], liar.node_id)
        self.assertTrue(again.forgive_peer(liar.node_id))
        self.assertFalse(again.is_distrusted(liar.node_id))


# ---------------------------------------------------------------------------
class ServiceModerationTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def service(self, name, **kw):
        kw.setdefault("node_config_factory", fast_config)
        kw.setdefault("identity", NodeIdentity.generate())
        kw.setdefault("moderation_config", ModerationConfig(flush_interval=0.1, send_interval=0.0))
        svc = ShareService(os.path.join(self.tmp.name, name), **kw)
        self.addCleanup(svc.shutdown)
        return svc

    @staticmethod
    def publish(svc, title="Capa"):
        from tests.test_transfer import sample_project
        proj = sample_project()
        proj["name"] = title
        return svc.publish(proj, title=title)["hash"]

    def put_foreign(self, svc, title="Alheia"):
        data, h, package = make_meta_pkg(title=title)
        svc.store.put(data)
        svc.moderation.learn(h, package["author_id"])
        return h, package["author_id"]

    def test_report_hides_signs_and_persists(self):
        svc = self.service("a")
        h, _ = self.put_foreign(svc)
        out = svc.report(h, "spam", "propaganda")
        self.assertTrue(out["hidden"])
        self.assertFalse(out["announced"])                            # rede desligada: fica guardada
        self.assertEqual(validate_report(out["report"])["reason"], "spam")
        self.assertTrue(svc.is_hidden(h))
        self.assertEqual(svc.search("alheia")["total"], 0)
        shown = svc.search("alheia", hidden="include")["results"][0]
        self.assertEqual(shown["hidden_reason"], "manual")
        self.assertEqual(shown["reports"]["count"], 1)
        self.assertTrue(shown["reports"]["mine"])
        self.assertEqual(svc.my_report(h)["note"], "propaganda")
        again = ShareService(svc.config_dir, identity=svc.identity, node_config_factory=fast_config)
        self.assertTrue(again.is_hidden(h))
        self.assertEqual(again.my_report(h)["reason"], "spam")

    def test_report_without_hiding_and_replacing_it(self):
        svc = self.service("a")
        h, _ = self.put_foreign(svc)
        svc.report(h, "spam", hide=False)
        self.assertFalse(svc.is_hidden(h))
        self.assertEqual(svc.search("alheia")["results"][0]["reports"]["count"], 1)
        svc.report(h, "copyright", "outra razão")
        self.assertEqual(svc.reports_for(h)[0]["reason"], "copyright")
        self.assertEqual(len(svc.reports_for(h)), 1)

    def test_withdraw_report_then_report_again_in_the_same_second(self):
        svc = self.service("a")
        h, _ = self.put_foreign(svc)
        svc.report(h, "spam", hide=False)
        svc.withdraw_report(h)
        self.assertIsNone(svc.my_report(h))
        self.assertEqual(svc.reports_for(h), [])
        svc.report(h, "broken", hide=False)                           # na mesma hora: ainda é mais nova
        self.assertEqual(svc.my_report(h)["reason"], "broken")
        with self.assertRaises(ShareError):
            svc.withdraw_report(H(9))

    def test_validations(self):
        svc = self.service("a")
        mine = self.publish(svc)
        with self.assertRaises(ShareError):
            svc.report(mine, "spam")                                  # não denuncia o próprio projeto
        h, _ = self.put_foreign(svc)
        for bad in ("", "porque sim", WITHDRAWN, None):
            with self.assertRaises(ShareError, msg=repr(bad)):
                svc.report(h, bad)
        with self.assertRaises(ShareError):
            svc.report("não-hash", "spam")
        with self.assertRaises(ShareError):
            svc.block_author(svc.author_id)
        with self.assertRaises(ShareError):
            svc.trust_moderator(svc.node_id)
        with self.assertRaises(ShareError):
            svc.trust_moderator("curto")

    def test_hide_unhide_keeps_the_local_copy(self):
        svc = self.service("a")
        h, _ = self.put_foreign(svc)
        svc.hide(h, "feio")
        self.assertTrue(svc.store.has(h))                             # ocultar não apaga
        self.assertEqual(svc.search("alheia")["total"], 0)
        self.assertTrue(svc.unhide(h))
        self.assertEqual(svc.search("alheia")["total"], 1)

    def test_block_author_hides_everything_of_that_author(self):
        svc = self.service("a")
        author_ident = NodeIdentity.generate()
        author = author_ident.author_uuid
        hashes = []
        for i in range(3):
            data, h, package = make_meta_pkg(title=f"Spam {i}", author=author_ident)
            svc.store.put(data)
            svc.moderation.learn(h, author)
            hashes.append(h)
        other = self.put_foreign(svc, "Legítima")[0]
        svc.block_author(author, "só spam")
        self.assertEqual([r["hash"] for r in svc.search("")["results"]], [other])
        self.assertEqual(svc.search("", hidden="only")["total"], 3)
        self.assertEqual(svc.search("", hidden="only")["results"][0]["hidden_reason"], "author")
        self.assertEqual(svc.moderation.blocked_authors()[0]["author_id"], author)
        self.assertTrue(svc.unblock_author(author))
        self.assertEqual(svc.search("")["total"], 4)

    def test_trusted_moderator_and_policy(self):
        svc = self.service("a")
        h, _ = self.put_foreign(svc)
        mod = NodeIdentity.generate()
        svc.moderation.add_report(sign_report(mod, h, "illegal"))
        self.assertFalse(svc.is_hidden(h))                            # 1 denúncia < limite padrão (3)
        svc.trust_moderator(mod.node_id, "Ana")
        self.assertEqual(svc.moderation.hidden_reason(h), "trusted")
        self.assertTrue(svc.search("alheia", hidden="only")["results"][0]["reports"]["trusted"])
        svc.untrust_moderator(mod.node_id)
        self.assertFalse(svc.is_hidden(h))
        svc.update_moderation_policy(auto_hide_threshold=1)
        self.assertTrue(svc.is_hidden(h))
        svc.update_moderation_policy(auto_hide_threshold=0, accept_reports=False)
        self.assertFalse(svc.is_hidden(h))
        again = ShareService(svc.config_dir, identity=svc.identity, node_config_factory=fast_config)
        self.assertEqual(again.moderation.cfg.auto_hide_threshold, 0)
        self.assertFalse(again.moderation.cfg.accept_reports)

    def test_request_for_a_hidden_hash_is_refused(self):
        svc = self.service("a")
        svc.start_network()
        h = H(77)
        svc.hide(h)
        with self.assertRaises(ShareError):
            svc.request(h)

    def test_two_users_end_to_end(self):
        a, b = self.service("a"), self.service("b")
        a.start_network()
        b.start_network()
        h = self.publish(a, "Capa do A")
        b.node.connect("127.0.0.1", a.node.tcp_port)
        self.assertTrue(wait_for(lambda: len(a.peers()) == 1 and len(b.peers()) == 1))
        self.assertTrue(wait_for(lambda: b.search("capa do a")["total"] == 1))
        self.assertEqual(b.search("capa do a")["results"][0]["reports"], None)

        b.report(h, "misleading", "o título promete o que não entrega")
        self.assertTrue(b.is_hidden(h))
        self.assertTrue(wait_for(lambda: len(a.reports_for(h)) == 1))             # a denúncia chegou ao A
        got = a.reports_for(h)[0]
        self.assertEqual((got["reason"], got["reporter_id"]), ("misleading", b.node_id))
        self.assertEqual(a.search("capa do a")["results"][0]["reports"]["count"], 1)
        self.assertFalse(a.is_hidden(h), "um projeto do próprio usuário nunca some por denúncia de terceiros")

        b.withdraw_report(h)
        self.assertTrue(wait_for(lambda: a.reports_for(h) == []))
        b.unhide(h)
        self.assertEqual(b.search("capa do a")["total"], 1)
        self.assertEqual(b.request(h), "queued")                                  # e dá para baixar de novo
        self.assertTrue(wait_for(lambda: b.has_local(h)))


if __name__ == "__main__":
    unittest.main()
