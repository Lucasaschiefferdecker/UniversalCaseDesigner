"""Testes da Fase 7: avaliações assinadas (`ucd_rating`), estado, protocolo `rat` e serviço."""

import asyncio
import json
import os
import tempfile
import time
import unittest

from sharing.catalog import CatalogConfig
from sharing.errors import ShareError
from sharing.identity import NodeIdentity
from sharing.node import Node
from sharing.ratings import (
    RatingConfig, RatingState, rater_author_uuid, sign_rating, validate_rating,
)
from sharing.secure_channel import SecureChannel
from sharing.service import ShareService
from sharing.store import ContentStore
from tests.test_service import ServiceCase, make_service
from tests.test_transfer import Recorder, TransferTestCase, fast_config, sample_project, wait_for

NOW = 1_800_000_000.0


def H(n):
    return f"{n:064x}"


def new_state(tmp, name="rat.json", now=NOW, **kw):
    extra = {k: kw.pop(k) for k in ("own_rater_id", "author_of", "trusted_ids") if k in kw}
    state = RatingState(os.path.join(tmp, name), RatingConfig(**kw), **extra)
    state._now = lambda: now
    return state


class TempCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)


class RatingFormatTests(unittest.TestCase):

    def test_sign_and_validate(self):
        ident = NodeIdentity.generate()
        rat = sign_rating(ident, H(1), 4, "ótima\ncapa", now=NOW)
        self.assertEqual(rat["comment"], "ótima capa")
        self.assertEqual(validate_rating(rat, now=NOW, ttl=1e9), rat)

    def test_invalid_stars_on_sign(self):
        ident = NodeIdentity.generate()
        for bad in (-1, 6, 3.5, "5", True, None):
            with self.assertRaises(ShareError, msg=repr(bad)):
                sign_rating(ident, H(1), bad)
        with self.assertRaises(ShareError):
            sign_rating(ident, "xyz", 3)

    def test_tampering_forgery_and_malformed(self):
        ident = NodeIdentity.generate()
        good = sign_rating(ident, H(1), 5, "x", now=NOW)
        for bad in (dict(good, stars=1), dict(good, comment="y"), dict(good, target=H(2)),
                    dict(good, rater_key="0" * 64), dict(good, signature="0" * 128),
                    dict(good, stars=9), dict(good, stars=True), dict(good, timestamp="ontem"),
                    dict(good, extra=1), {"lixo": 1}, "texto", None, [],
                    dict(good, schema_version=2), dict(good, comment="a" * 201)):
            with self.assertRaises(ShareError, msg=repr(bad)):
                validate_rating(bad)

    def test_withdrawn_has_no_comment(self):
        ident = NodeIdentity.generate()
        w = sign_rating(ident, H(1), 0, "ignorado", now=NOW)
        self.assertEqual(w["comment"], "")
        validate_rating(w)
        with self.assertRaises(ShareError):
            validate_rating(dict(w, comment="x"))

    def test_signature_not_valid_as_a_report(self):
        from sharing import moderation as mod
        ident = NodeIdentity.generate()
        rat = sign_rating(ident, H(1), 5, "", now=NOW)
        fake = {"schema": "ucd_report", "schema_version": 1, "target": H(1), "reason": "spam",
                "note": "", "timestamp": rat["timestamp"], "reporter_key": rat["rater_key"],
                "signature": rat["signature"]}
        with self.assertRaises(ShareError):
            mod.validate_report(fake)

    def test_dates(self):
        ident = NodeIdentity.generate()
        future = sign_rating(ident, H(1), 3, now=NOW + 3 * 86400)
        old = sign_rating(ident, H(1), 3, now=NOW - 400 * 86400)
        with self.assertRaises(ShareError):
            validate_rating(future, now=NOW, ttl=365 * 86400)
        with self.assertRaises(ShareError):
            validate_rating(old, now=NOW, ttl=365 * 86400)
        validate_rating(sign_rating(ident, H(1), 3, now=NOW + 3600), now=NOW, ttl=365 * 86400)


class StateTests(TempCase):

    def rate(self, state, ident, target, stars, **kw):
        return state.add_rating(sign_rating(ident, target, stars, now=kw.pop("now", NOW), **kw))

    def test_replace_withdraw_and_order(self):
        s = new_state(self.tmp.name)
        a = NodeIdentity.generate()
        self.assertEqual(self.rate(s, a, H(1), 5), "new")
        self.assertEqual(self.rate(s, a, H(1), 5), "duplicate")
        self.assertEqual(self.rate(s, a, H(1), 2, now=NOW + 5), "updated")
        self.assertEqual(self.rate(s, a, H(1), 5, now=NOW - 5), "stale")
        self.assertEqual(s.summary(H(1))["average"], 2.0)
        self.assertEqual(self.rate(s, a, H(1), 0, now=NOW + 10), "updated")
        self.assertIsNone(s.summary(H(1)))
        self.assertEqual(s.stats()["ratings"], 1)

    def test_summary_numbers(self):
        s = new_state(self.tmp.name)
        for stars in (5, 5, 4, 1):
            self.rate(s, NodeIdentity.generate(), H(1), stars)
        sm = s.summary(H(1))
        self.assertEqual(sm["count"], 4)
        self.assertEqual(sm["average"], 3.75)
        self.assertEqual(sm["histogram"], {1: 1, 2: 0, 3: 0, 4: 1, 5: 2})
        # (15 + 3*3) / (4 + 3)
        self.assertAlmostEqual(sm["score"], 24 / 7, places=2)
        self.assertIsNone(sm["trusted_average"])
        self.assertIsNone(s.summary(H(9)))

    def test_one_vote_does_not_beat_many(self):
        s = new_state(self.tmp.name)
        self.rate(s, NodeIdentity.generate(), H(1), 5)
        for _ in range(10):
            self.rate(s, NodeIdentity.generate(), H(2), 4)
        self.assertLess(s.summary(H(1))["score"], s.summary(H(2))["score"])

    def test_trusted_average_and_mine(self):
        me, boss, other = NodeIdentity.generate(), NodeIdentity.generate(), NodeIdentity.generate()
        s = new_state(self.tmp.name, own_rater_id=me.node_id, trusted_ids=lambda: [boss.node_id])
        self.rate(s, me, H(1), 3)
        self.rate(s, boss, H(1), 5)
        self.rate(s, other, H(1), 1)
        sm = s.summary(H(1))
        self.assertEqual((sm["trusted_count"], sm["trusted_average"], sm["mine"]), (1, 5.0, 3))
        rows = s.ratings_for(H(1))
        self.assertEqual({r["trusted"] for r in rows}, {True, False})
        self.assertEqual(sum(r["mine"] for r in rows), 1)

    def test_author_self_rating_is_excluded(self):
        author, fan = NodeIdentity.generate(), NodeIdentity.generate()
        s = new_state(self.tmp.name, author_of=lambda h: author.author_uuid)
        self.rate(s, author, H(1), 5)
        self.rate(s, fan, H(1), 3)
        sm = s.summary(H(1))
        self.assertEqual((sm["count"], sm["average"], sm["self_excluded"]), (1, 3.0, 1))
        self.assertEqual(rater_author_uuid(sign_rating(author, H(1), 5)), author.author_uuid)
        only_author = new_state(self.tmp.name, "b.json", author_of=lambda h: author.author_uuid)
        self.rate(only_author, author, H(1), 5)
        self.assertIsNone(only_author.summary(H(1)))

    def test_caps_and_privileged(self):
        me = NodeIdentity.generate()
        s = new_state(self.tmp.name, own_rater_id=me.node_id, max_per_rater=2, max_per_target=2, max_ratings=4)
        spammer = NodeIdentity.generate()
        self.assertEqual(self.rate(s, spammer, H(1), 5), "new")
        self.assertEqual(self.rate(s, spammer, H(2), 5), "new")
        self.assertEqual(self.rate(s, spammer, H(3), 5), "rejected")      # teto por avaliador
        self.assertEqual(self.rate(s, NodeIdentity.generate(), H(1), 5), "new")
        self.assertEqual(self.rate(s, NodeIdentity.generate(), H(1), 5), "rejected")   # teto por alvo
        self.assertEqual(self.rate(s, NodeIdentity.generate(), H(4), 5), "new")        # total 4
        self.assertEqual(self.rate(s, NodeIdentity.generate(), H(5), 5), "rejected")   # total cheio
        self.assertEqual(self.rate(s, me, H(6), 4), "new")                # a sua sempre entra (expulsa estranho)
        self.assertEqual(s.stats()["ratings"], 4)

    def test_persistence_corruption_and_expiry(self):
        s = new_state(self.tmp.name, own_rater_id=None)
        a = NodeIdentity.generate()
        self.rate(s, a, H(1), 4, comment="bom")
        s.update_policy(share_ratings=False)
        self.assertTrue(s.save())
        again = RatingState(s.path, RatingConfig())
        self.assertEqual(again.summary(H(1))["count"], 1)
        self.assertEqual(again.ratings_for(H(1))[0]["comment"], "bom")
        self.assertFalse(again.cfg.share_ratings)
        with open(s.path, "w", encoding="utf-8") as f:
            f.write("{não é json")
        broken = RatingState(s.path, RatingConfig())
        self.assertEqual(broken.stats()["ratings"], 0)
        self.assertTrue(os.path.exists(s.path + ".corrompido"))
        # entradas inválidas no arquivo são ignoradas
        with open(s.path, "w", encoding="utf-8") as f:
            json.dump({"ratings": [{"x": 1}, sign_rating(a, H(2), 5)]}, f)
        self.assertEqual(RatingState(s.path, RatingConfig()).stats()["ratings"], 1)
        old = new_state(self.tmp.name, "o.json", now=NOW + 400 * 86400, rating_ttl=365 * 86400.0)
        old.add_rating(sign_rating(a, H(1), 5, now=NOW + 400 * 86400 - 10))
        old._now = lambda: NOW + 900 * 86400
        self.assertEqual(old.prune(), 1)

    def test_unknown_input_raises(self):
        s = new_state(self.tmp.name)
        with self.assertRaises(ShareError):
            s.add_rating({"lixo": 1})


class RatingNetworkCase(TransferTestCase):

    def make_rat_node(self, *, ident=None, **cfg):
        self._n += 1
        cfg.setdefault("flush_interval", 0.1)
        cfg.setdefault("send_interval", 0.0)
        ident = ident or NodeIdentity.generate()
        state = RatingState(os.path.join(self.tmp.name, f"rat{self._n}.json"), RatingConfig(**cfg))
        store = ContentStore(os.path.join(self.tmp.name, f"store{self._n}"))
        rec = Recorder()
        node = Node(ident, fast_config(catalog=CatalogConfig(flush_interval=0.1)), rec,
                    store=store, ratings=state)
        node.start()
        self.nodes.append(node)
        self.addCleanup(node.stop)
        node.rec, node.state, node.ident = rec, state, ident
        return node

    @staticmethod
    def rate_from(node, target, stars, comment=""):
        rat = sign_rating(node.ident, target, stars, comment)
        node.state.add_rating(rat, validated=True)
        return rat

    @staticmethod
    def has(node, target, rater):
        return any(r["rater_id"] == rater.node_id for r in node.state.ratings_for(target))


class RatingGossipTests(RatingNetworkCase):

    def test_ratings_sent_on_connect_and_live(self):
        a, b = self.make_rat_node(), self.make_rat_node()
        self.rate_from(a, H(1), 5, "antes")
        self.link(a, b)
        self.assertTrue(wait_for(lambda: self.has(b, H(1), a.ident)))
        live = self.rate_from(a, H(2), 2)
        a.announce_ratings([live])
        self.assertTrue(wait_for(lambda: self.has(b, H(2), a.ident)))
        self.assertEqual(b.state.summary(H(2))["average"], 2.0)
        self.assertTrue(b.rec.of("ratings_updated"))

    def test_relay_through_middle_node_and_withdrawal(self):
        a, b, c = self.make_rat_node(), self.make_rat_node(), self.make_rat_node()
        self.link(a, b)
        self.link(b, c)
        rat = self.rate_from(a, H(1), 4)
        a.announce_ratings([rat])
        self.assertTrue(wait_for(lambda: self.has(c, H(1), a.ident)))
        w = sign_rating(a.ident, H(1), 0, now=time.time() + 2)
        a.state.add_rating(w, validated=True)
        a.announce_ratings([w])
        self.assertTrue(wait_for(lambda: not self.has(c, H(1), a.ident)))

    def test_share_and_accept_switches(self):
        a, b, c = self.make_rat_node(), self.make_rat_node(share_ratings=False), self.make_rat_node()
        self.link(a, b)
        self.link(c, b)
        a.announce_ratings([self.rate_from(a, H(1), 5)])
        self.assertTrue(wait_for(lambda: self.has(b, H(1), a.ident)))
        time.sleep(0.5)
        self.assertFalse(self.has(c, H(1), a.ident))
        b.state.update_policy(accept_ratings=False)
        a.announce_ratings([self.rate_from(a, H(2), 5)])
        time.sleep(0.6)
        self.assertFalse(self.has(b, H(2), a.ident))

    def test_duplicates_not_relayed_again_and_node_without_ratings_ignores(self):
        a, b = self.make_rat_node(), self.make_rat_node()
        self.link(a, b)
        rat = self.rate_from(a, H(1), 5)
        for _ in range(3):
            a.announce_ratings([rat])
        self.assertTrue(wait_for(lambda: self.has(b, H(1), a.ident)))
        time.sleep(0.5)
        self.assertEqual(len(b.rec.of("ratings_updated")), 1)
        plain = self.make_node()                         # sem avaliações (Fases 5–6)
        self.link(a, plain)
        a.announce_ratings([self.rate_from(a, H(3), 3)])
        time.sleep(0.4)
        self.assertEqual(len(plain.peers()), 1)


class HostileRatingTests(RatingNetworkCase):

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

    def test_forged_ratings_rejected_and_peer_dropped(self):
        b = self.make_rat_node(max_violations=5)
        good = sign_rating(NodeIdentity.generate(), H(1), 5)
        forged = [dict(good, stars=1), dict(good, rater_key="0" * 64), {"lixo": 1}]

        async def scenario(ch):
            for _ in range(10):
                for bad in forged:
                    try:
                        await self.send(ch, {"type": "rat", "ratings": [bad]})
                    except Exception:
                        return
                await asyncio.sleep(0.02)
            await asyncio.sleep(1.0)

        self.raw(b, scenario)
        self.assertEqual(b.state.stats()["ratings"], 0)
        self.assertTrue(wait_for(lambda: len(b.peers()) == 0))

    def test_malformed_messages_counted_and_good_one_accepted(self):
        b = self.make_rat_node(max_violations=1000)
        ident = NodeIdentity.generate()
        ok = sign_rating(ident, H(3), 4)

        async def scenario(ch):
            for junk in ({"type": "rat"}, {"type": "rat", "ratings": "texto"},
                         {"type": "rat", "ratings": [1, None, "x"]},
                         {"type": "rat", "ratings": [ok] * 65}):
                await self.send(ch, junk)
            await self.send(ch, {"type": "rat", "ratings": [ok]})
            for _ in range(100):
                if await asyncio.get_running_loop().run_in_executor(None, lambda: b.state.stats()["ratings"]):
                    break
                await asyncio.sleep(0.05)

        self.raw(b, scenario, ident)
        self.assertEqual(b.state.stats()["ratings"], 1)

    def test_flood_is_cut_off(self):
        b = self.make_rat_node(msg_burst=5, msgs_per_sec=1.0, max_violations=5)
        ok = sign_rating(NodeIdentity.generate(), H(4), 5)

        async def scenario(ch):
            for _ in range(200):
                try:
                    await self.send(ch, {"type": "rat", "ratings": [ok]})
                except Exception:
                    return
                await asyncio.sleep(0.002)
            await asyncio.sleep(1.0)

        self.raw(b, scenario)
        self.assertTrue(wait_for(lambda: len(b.peers()) == 0))


class ServiceRatingTests(ServiceCase):

    def two(self):
        a, b = self.service("a"), self.service("b")
        res = a.publish(sample_project(), title="Capa Galaxy", tags=["fina"])
        b.store.put(a.store.get_bytes(res["hash"]))
        return a, b, res["hash"]

    def test_rate_replace_withdraw_and_persist(self):
        a, b, h = self.two()
        out = b.rate(h, 4, "boa")
        self.assertEqual(out["rating"]["stars"], 4)
        self.assertEqual(b.my_rating(h)["stars"], 4)
        b.rate(h, 2, "")
        self.assertEqual(b.rating_summary(h)["average"], 2.0)
        row = b.search("galaxy")["results"][0]
        self.assertEqual(row["rating"]["mine"], 2)
        again = ShareService(b.config_dir, identity=b.identity, node_config_factory=fast_config)
        self.addCleanup(again.shutdown)
        self.assertEqual(again.my_rating(h)["stars"], 2)
        b.withdraw_rating(h)
        self.assertIsNone(b.my_rating(h))
        self.assertIsNone(b.rating_summary(h))
        with self.assertRaises(ShareError):
            b.withdraw_rating(h)

    def test_rules(self):
        a, b, h = self.two()
        for bad in (0, 6, True, "5", 2.5):
            with self.assertRaises(ShareError, msg=repr(bad)):
                b.rate(h, bad)
        with self.assertRaises(ShareError):
            b.rate("x", 3)
        with self.assertRaises(ShareError):
            b.rate("e" * 64, 3)                       # desconhecido
        with self.assertRaises(ShareError):
            a.rate(h, 5)                              # o próprio projeto

    def test_sort_by_rating(self):
        svc = self.service("a")
        other = self.service("o")
        good = other.publish(sample_project(), title="Capa boa")["hash"]
        bad = other.publish(sample_project(), title="Capa ruim")["hash"]
        for h in (good, bad):
            svc.store.put(other.store.get_bytes(h))
        svc.rate(bad, 1)
        svc.rate(good, 5)
        order = [r["hash"] for r in svc.search("capa", sort="rating")["results"]]
        self.assertEqual(order, [good, bad])
        with self.assertRaises(ShareError):
            svc.search("capa", sort="aleatório")

    def test_two_users_exchange_ratings_over_the_network(self):
        a, b, h = self.two()
        a.start_network()
        b.start_network()
        b.node.connect("127.0.0.1", a.node.tcp_port)
        self.assertTrue(wait_for(lambda: len(a.peers()) == 1 and len(b.peers()) == 1, 15))
        b.rate(h, 5, "ótima")
        self.assertTrue(wait_for(lambda: a.rating_summary(h) is not None, 15))
        self.assertEqual(a.rating_summary(h)["count"], 1)
        self.assertEqual(a.ratings_for(h)[0]["comment"], "ótima")
        with self.assertRaises(ShareError):
            a.rate(h, 5)


if __name__ == "__main__":
    unittest.main()
