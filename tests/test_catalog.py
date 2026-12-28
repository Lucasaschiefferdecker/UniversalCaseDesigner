"""Testes da Fase 4: catálogo, busca e alegações de metadados entre pares."""

import asyncio
import json
import os
import tempfile
import time
import unittest
import uuid

from sharing import package as pkg
from sharing.catalog import (
    CatalogConfig, CatalogIndex, CatalogManager, ENTRY_FIELDS, entry_from_meta, validate_entry,
)
from sharing.errors import ShareError
from sharing.identity import NodeIdentity
from sharing.node import Node
from sharing.secure_channel import SecureChannel
from sharing.store import ContentStore
from tests.test_transfer import (
    Recorder, TransferTestCase, fast_config, sample_project, tcfg, wait_for,
)


def make_meta_pkg(title="Capinha", brand="Samsung", model="A08", tags=(), project_id=None,
                  parent=None, relation="original", timestamp=None, author=None):
    proj = sample_project()
    proj["name"], proj["brand"], proj["model"] = title, brand, model
    package = pkg.build_package(
        proj, author or NodeIdentity.generate(), project_id=project_id, parent_version=parent,
        relation=relation, title=title, tags=list(tags), timestamp=timestamp,
    )
    data, h = pkg.serialize(package)
    return data, h, package


def make_entry(**kw):
    entry = {
        "hash": uuid.uuid4().hex + uuid.uuid4().hex,
        "project_id": str(uuid.uuid4()), "version_id": str(uuid.uuid4()),
        "parent_version": None, "relation": "original", "author_id": str(uuid.uuid4()),
        "timestamp": "2026-01-01T00:00:00Z", "title": "Capinha", "brand": "Samsung",
        "model": "A08", "tags": [], "size": 1000,
    }
    entry.update(kw)
    return entry


class TempStoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ContentStore(os.path.join(self.tmp.name, "store"))
        self.index = CatalogIndex(self.store)

    def put(self, **kw):
        data, h, package = make_meta_pkg(**kw)
        self.store.put(data)
        return h, package

    def titles(self, result):
        return [r["title"] for r in result["results"]]


# ----------------------------------------------------------------------------
class EntryValidationTests(unittest.TestCase):

    def test_valid_entry_roundtrip_ignores_extra_fields(self):
        raw = dict(make_entry(), campo_futuro="x")
        out = validate_entry(raw)
        self.assertEqual(set(out), set(ENTRY_FIELDS))

    def test_rejects_malformed_entries(self):
        h = "a" * 64
        pid = str(uuid.uuid4())
        bad_cases = {
            "não é dict": "texto",
            "hash curto": make_entry(hash="abc"),
            "hash maiúsculo": make_entry(hash="A" * 64),
            "uuid ruim": make_entry(project_id="não-uuid"),
            "relation": make_entry(relation="hack"),
            "original com pai": make_entry(parent_version=pid),
            "fix sem pai": make_entry(relation="fix", parent_version=None),
            "pai de si mesmo": make_entry(relation="fix", version_id=pid, parent_version=pid),
            "timestamp": make_entry(timestamp="ontem"),
            "título gigante": make_entry(title="x" * 121),
            "título não-texto": make_entry(title=5),
            "tags não-lista": make_entry(tags="a,b"),
            "tags demais": make_entry(tags=["t"] * 21),
            "tag gigante": make_entry(tags=["x" * 41]),
            "tag não-texto": make_entry(tags=[1]),
            "size zero": make_entry(size=0),
            "size gigante": make_entry(size=9 * 1024 * 1024),
            "size bool": make_entry(size=True),
            "size texto": make_entry(size="10"),
        }
        for name, raw in bad_cases.items():
            with self.subTest(name):
                with self.assertRaises(ShareError):
                    validate_entry(raw)
        missing = make_entry(hash=h)
        del missing["model"]
        with self.assertRaises(ShareError):
            validate_entry(missing)

    def test_local_entries_built_by_store_are_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ContentStore(tmp)
            data, h, _ = make_meta_pkg(tags=["a", "b"])
            store.put(data)
            meta = store._catalog()[h]
            entry = entry_from_meta(h, meta, store.size_of(h))
            self.assertEqual(validate_entry(entry), entry)


# ----------------------------------------------------------------------------
class StoreCatalogTests(TempStoreCase):

    def test_catalog_keeps_tags(self):
        h, _ = self.put(tags=["transparente", "anti-impacto"])
        self.assertEqual(self.store._catalog()[h]["tags"], ["transparente", "anti-impacto"])
        self.assertEqual(self.store.list_entries()[0]["tags"], ["transparente", "anti-impacto"])

    def test_reindex_upgrades_legacy_catalog_and_drops_orphans(self):
        h1, _ = self.put(title="Um", tags=["x"])
        h2, _ = self.put(title="Dois", tags=["y"])
        catalog = self.store._catalog()
        for meta in catalog.values():          # simula catálogo das fases 1–3
            del meta["tags"]
        catalog["f" * 64] = dict(next(iter(catalog.values())))   # entrada órfã
        self.store._write_catalog(catalog)
        self.assertEqual(self.store.reindex(only_missing=True), 2)
        fresh = self.store._catalog()
        self.assertEqual(fresh[h1]["tags"], ["x"])
        self.assertEqual(fresh[h2]["tags"], ["y"])
        self.assertNotIn("f" * 64, fresh)
        self.assertEqual(self.store.reindex(only_missing=True), 0)   # nada a fazer

    def test_reindex_skips_corrupted_object_without_deleting_it(self):
        h, _ = self.put()
        path = os.path.join(self.store.objects_dir, h + ".json")
        with open(path, "ab") as f:
            f.write(b" ")
        self.store.reindex()
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(self.store.reindex(), 0)


# ----------------------------------------------------------------------------
class SearchTests(TempStoreCase):

    def test_empty_query_lists_everything_newest_first(self):
        self.put(title="Velha", timestamp="2025-01-01T00:00:00Z")
        self.put(title="Nova", timestamp="2026-06-01T00:00:00Z")
        res = self.index.search("")
        self.assertEqual(res["total"], 2)
        self.assertEqual(self.titles(res), ["Nova", "Velha"])

    def test_accents_case_and_all_terms_must_match(self):
        self.put(title="Capa da Câmera", brand="Samsung", model="Galaxy A08")
        self.assertEqual(self.index.search("CAMERA")["total"], 1)
        self.assertEqual(self.index.search("samsung a08")["total"], 1)
        self.assertEqual(self.index.search("samsung a09")["total"], 0)
        self.assertEqual(self.index.search("   ")["total"], 1)       # só espaços = tudo
        self.assertEqual(self.index.search("!!!")["total"], 0)       # só pontuação: nada casa

    def test_word_prefix_and_substring_matching(self):
        self.put(title="Transparente", brand="Samsung", model="A08")
        self.assertEqual(self.index.search("transp")["total"], 1)    # prefixo
        self.assertEqual(self.index.search("parente")["total"], 1)   # trecho (≥ 3 letras)
        self.assertEqual(self.index.search("pa")["total"], 0)        # trecho curto não vale
        self.assertEqual(self.index.search("sung")["total"], 1)

    def test_relevance_title_beats_tag(self):
        self.put(title="Capa", tags=["transparente"], timestamp="2026-06-01T00:00:00Z")
        self.put(title="Transparente", timestamp="2025-01-01T00:00:00Z")
        res = self.index.search("transparente")
        self.assertEqual(self.titles(res), ["Transparente", "Capa"])

    def test_tags_are_searchable(self):
        self.put(title="Capa", tags=["Anti-Impacto"])
        self.assertEqual(self.index.search("impacto")["total"], 1)
        self.assertEqual(self.index.search("anti impacto")["total"], 1)

    def test_filters(self):
        a_ident = NodeIdentity.generate()
        a_author = a_ident.author_uuid
        h1, p1 = self.put(title="A", brand="Apple", model="iPhone 15", tags=["fina"], author=a_ident)
        self.put(title="B", brand="Samsung", model="A08", tags=["grossa"])
        self.put(title="C", brand="samsung", model="A09", relation="fix", parent=p1["version_id"],
                 project_id=p1["project_id"])
        self.assertEqual(self.index.search(brand="APPLE")["total"], 1)
        self.assertEqual(self.index.search(brand="Samsung")["total"], 2)
        self.assertEqual(self.index.search(model="iphone 15")["total"], 1)
        self.assertEqual(self.index.search(tag="FINA")["total"], 1)
        self.assertEqual(self.index.search(relation="fix")["total"], 1)
        self.assertEqual(self.index.search(author_id=a_author)["total"], 1)
        self.assertEqual(self.index.search(project_id=p1["project_id"])["total"], 2)
        self.assertEqual(self.index.search("samsung", tag="grossa")["total"], 1)
        with self.assertRaises(ValueError):
            self.index.search(relation="inventada")
        with self.assertRaises(ValueError):
            self.index.search(states={"qualquer"})

    def test_pagination_and_limits(self):
        for i in range(7):
            self.put(title=f"Item {i}", timestamp=f"2026-01-0{i + 1}T00:00:00Z")
        page1 = self.index.search("", limit=3)
        page2 = self.index.search("", limit=3, offset=3)
        page3 = self.index.search("", limit=3, offset=6)
        self.assertEqual((page1["total"], len(page1["results"]), len(page2["results"]),
                          len(page3["results"])), (7, 3, 3, 1))
        self.assertEqual(self.titles(page1)[0], "Item 6")
        self.assertEqual(self.index.search("", limit=9999)["limit"], 200)
        self.assertEqual(self.index.search("", limit=0)["limit"], 1)
        with self.assertRaises(ValueError):
            self.index.search("", limit="muitos")

    def test_latest_only_groups_versions_per_project(self):
        h1, p1 = self.put(title="Capa v1", timestamp="2026-01-01T00:00:00Z")
        self.put(title="Capa v2", relation="version", parent=p1["version_id"],
                 project_id=p1["project_id"], timestamp="2026-02-01T00:00:00Z")
        self.put(title="Outra", timestamp="2025-01-01T00:00:00Z")
        res = self.index.search("", latest_only=True)
        self.assertEqual(res["total"], 2)
        by_title = {r["title"]: r for r in res["results"]}
        self.assertEqual(by_title["Capa v2"]["versions"], 2)
        self.assertEqual(by_title["Outra"]["versions"], 1)
        self.assertNotIn("Capa v1", by_title)
        self.assertEqual([r["title"] for r in self.index.history(p1["project_id"])],
                         ["Capa v1", "Capa v2"])

    def test_states_and_providers(self):
        h_local, _ = self.put(title="Local")
        remote = make_entry(title="Remota")
        silent = make_entry(title="Silenciosa")
        self.index.add_claims("peer1", [remote, silent])
        provided = {remote["hash"]: 2}
        res = self.index.search("", providers_of=lambda h: provided.get(h, 0))
        states = {r["title"]: (r["state"], r["providers"], r["verified"]) for r in res["results"]}
        self.assertEqual(states["Local"], ("local", 0, True))
        self.assertEqual(states["Remota"], ("available", 2, False))
        self.assertEqual(states["Silenciosa"], ("unavailable", 0, False))
        only = self.index.search("", states=["unavailable"], providers_of=lambda h: provided.get(h, 0))
        self.assertEqual(self.titles(only), ["Silenciosa"])

    def test_local_entry_wins_over_claim_for_same_hash(self):
        h, package = self.put(title="Verdadeiro")
        lie = make_entry(hash=h, title="Mentira")
        result = self.index.add_claims("peer1", [validate_entry(lie)])
        self.assertEqual(result["skipped"], 1)
        res = self.index.search("")
        self.assertEqual(self.titles(res), ["Verdadeiro"])
        self.assertTrue(res["results"][0]["verified"])

    def test_blocked_hashes_are_hidden_everywhere(self):
        h, _ = self.put(title="Oculta")
        remote = make_entry(title="Remota oculta")
        self.put(title="Visível")
        self.index.add_claims("peer1", [remote])
        self.index.is_blocked = lambda x: x in (h, remote["hash"])
        self.assertEqual(self.titles(self.index.search("")), ["Visível"])
        self.assertEqual(self.index.facets("brand"), [("Samsung", 1)])
        self.assertEqual(self.index.add_claims("p", [make_entry(hash=h)])["skipped"], 1)

    def test_facets(self):
        self.put(brand="Samsung", model="A08", tags=["fina", "preta"])
        self.put(brand="samsung", model="A09", tags=["fina"])
        self.put(brand="Apple", model="iPhone 15")
        self.assertEqual(self.index.facets("brand"), [("Samsung", 2), ("Apple", 1)])
        self.assertEqual(self.index.facets("tag")[0], ("fina", 2))
        with self.assertRaises(ValueError):
            self.index.facets("autor")

    def test_get_and_prefix(self):
        h, _ = self.put(title="Local")
        remote = make_entry(title="Remota")
        self.index.add_claims("p", [remote])
        self.assertTrue(self.index.get(h)["verified"])
        got = self.index.get(remote["hash"])
        self.assertFalse(got["verified"])
        self.assertIsNone(self.index.get("0" * 64))
        self.assertIsNone(self.index.get("curto"))
        self.assertEqual(self.index.find_by_prefix(remote["hash"][:8]), [remote["hash"]])
        self.assertEqual(self.index.find_by_prefix("ab"), [])      # prefixo curto demais


# ----------------------------------------------------------------------------
class KnownCatalogTests(TempStoreCase):

    def test_claim_added_updated_and_disputed(self):
        e = make_entry()
        self.assertEqual(self.index.add_claims("A", [e])["added"], 1)
        self.assertEqual(self.index.add_claims("A", [e])["updated"], 1)
        self.assertEqual(self.index.add_claims("B", [e])["updated"], 1)   # mesma alegação
        self.assertFalse(self.index.get(e["hash"])["disputed"])
        other = dict(e, title="Outro título")
        self.index.add_claims("B", [other])
        got = self.index.get(e["hash"])
        self.assertTrue(got["disputed"])
        self.assertEqual(got["title"], "Capinha")          # a primeira alegação (com par vivo) vale

    def test_orphan_claim_is_replaced_by_live_peer(self):
        e = make_entry(title="Antiga")
        self.index.add_claims("A", [e])
        self.index.peer_gone("A")
        self.index.add_claims("B", [dict(e, title="Nova")])
        got = self.index.get(e["hash"])
        self.assertEqual((got["title"], got["disputed"]), ("Nova", False))

    def test_per_peer_cap(self):
        self.index.cfg.max_per_peer = 3
        entries = [make_entry() for _ in range(10)]
        res = self.index.add_claims("A", entries)
        self.assertEqual((res["added"], res["skipped"]), (3, 7))
        self.assertEqual(self.index.stats()["known_remote"], 3)
        self.assertEqual(self.index.add_claims("B", entries[:2])["updated"], 2)   # outro par: ok

    def test_global_cap_evicts_oldest_without_live_claimer_first(self):
        clock = [1000.0]
        self.index._now = lambda: clock[0]
        self.index.cfg.max_known = 3
        old = make_entry(title="velha")
        self.index.add_claims("X", [old])
        self.index.peer_gone("X")                       # sem par por trás
        clock[0] = 2000.0
        live = [make_entry(title=f"viva{i}") for i in range(3)]
        self.index.add_claims("Y", live)                # 4 entradas, limite 3
        self.assertIsNone(self.index.get(old["hash"]))
        self.assertEqual(self.index.stats()["known_remote"], 3)

    def test_peer_gone_keeps_entries_as_unavailable(self):
        e = make_entry()
        self.index.add_claims("A", [e])
        self.index.peer_gone("A")
        res = self.index.search("", providers_of=lambda h: 0)
        self.assertEqual((res["total"], res["results"][0]["state"]), (1, "unavailable"))

    def test_ttl_prunes_only_orphans(self):
        clock = [0.0]
        self.index._now = lambda: clock[0]
        self.index.cfg.known_ttl = 100.0
        gone, live = make_entry(title="sumiu"), make_entry(title="viva")
        self.index.add_claims("A", [gone])
        self.index.peer_gone("A")
        self.index.add_claims("B", [live])
        clock[0] = 500.0
        self.assertEqual(self.index.prune(), 1)
        self.assertIsNone(self.index.get(gone["hash"]))
        self.assertIsNotNone(self.index.get(live["hash"]))

    def test_persistence_roundtrip(self):
        e = make_entry(title="Persistida", tags=["a"])
        self.index.add_claims("A", [e])
        self.assertTrue(self.index.dirty)
        self.assertTrue(self.index.save())
        self.assertFalse(self.index.dirty)
        again = CatalogIndex(self.store)
        got = again.get(e["hash"])
        self.assertEqual((got["title"], got["verified"]), ("Persistida", False))
        self.assertEqual(again.search("persistida")["results"][0]["state"], "unavailable")

    def test_load_survives_corruption_and_drops_invalid_records(self):
        good = make_entry(title="Boa")
        bad_type = make_entry(title="Ruim", size=True)
        wrong_key = make_entry(title="Chave errada")
        payload = {"version": 1, "entries": {
            good["hash"]: {"entry": good, "last_seen": time.time()},
            bad_type["hash"]: {"entry": bad_type, "last_seen": time.time()},
            "b" * 64: {"entry": wrong_key, "last_seen": time.time()},     # chave != entry.hash
            "c" * 64: {"entry": good, "last_seen": "ontem"},
            "d" * 64: "lixo",
        }}
        with open(self.index.path, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        self.assertEqual([r["title"] for r in CatalogIndex(self.store).search("")["results"]], ["Boa"])
        for junk in ("{não json", "[]", '{"entries": 5}', ""):
            with open(self.index.path, "w", encoding="utf-8") as f:
                f.write(junk)
            self.assertEqual(CatalogIndex(self.store).search("")["total"], 0)

    def test_persist_disabled_writes_nothing(self):
        idx = CatalogIndex(self.store, config=CatalogConfig(persist=False))
        idx.add_claims("A", [make_entry()])
        self.assertFalse(idx.save())
        self.assertFalse(os.path.exists(idx.path))

    def test_reconcile_detects_false_claim(self):
        data, h, package = make_meta_pkg(title="Verdadeiro", tags=["a"])
        honest = entry_from_meta(h, {**package, "tags": package["tags"]}, len(data))
        lie = dict(honest, title="Mentira")
        self.index.add_claims("honesto", [honest])
        self.store.put(data)           # o pacote real chegou
        self.assertIsNone(self.index.reconcile_local(h))
        self.assertEqual(self.index.stats()["known_remote"], 0)    # alegação descartada
        self.index.add_claims("mentiroso", [lie])                  # (volta a registrar de propósito)
        self.index._remote[h] = {"entry": lie, "last_seen": 1.0, "disputed": False}
        self.index._claimer[h] = "mentiroso"
        self.assertEqual(self.index.reconcile_local(h), "mentiroso")

    def test_reconcile_wrong_size_or_tags_count_as_lie(self):
        data, h, package = make_meta_pkg(tags=["a", "b"])
        self.store.put(data)
        truth = entry_from_meta(h, self.store._catalog()[h], len(data))
        for field, value in (("size", len(data) + 1), ("tags", ["a"]), ("author_id", str(uuid.uuid4()))):
            with self.subTest(field):
                self.index._remote[h] = {"entry": dict(truth, **{field: value}), "last_seen": 1.0,
                                         "disputed": False}
                self.index._claimer[h] = "p"
                self.assertEqual(self.index.reconcile_local(h), "p")

    def test_drop_peer_claims_only_removes_that_peers_entries(self):
        mine, theirs = make_entry(title="do A"), make_entry(title="do B")
        self.index.add_claims("A", [mine])
        self.index.add_claims("B", [theirs])
        self.index.drop_peer_claims("A")
        self.assertIsNone(self.index.get(mine["hash"]))
        self.assertIsNotNone(self.index.get(theirs["hash"]))


# ----------------------------------------------------------------------------
class BatchingTests(unittest.TestCase):
    def test_batches_respect_entry_count_and_byte_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ContentStore(tmp)
            cfg = CatalogConfig(max_entries_per_msg=10, max_payload_bytes=8 * 1024)
            mgr = CatalogManager(store, CatalogIndex(store), None, lambda e: None, cfg)
            heavy = [make_entry(title="ç" * 120, brand="ã" * 80, model="é" * 80,
                                tags=["ü" * 40] * 20) for _ in range(40)]
            small = [make_entry() for _ in range(25)]
            for entries, expect_batches_min in ((heavy, 4), (small, 3)):
                batches = list(mgr._batches(entries))
                self.assertGreaterEqual(len(batches), expect_batches_min)
                self.assertEqual(sum(len(b) for b in batches), len(entries))
                for b in batches:
                    self.assertLessEqual(len(b), 10)
                    payload = json.dumps({"type": "cat", "entries": b}, ensure_ascii=False,
                                         separators=(",", ":")).encode("utf-8")
                    self.assertLessEqual(len(payload), 8 * 1024 + 1024)
                    self.assertLess(len(payload), 64 * 1024)


# ----------------------------------------------------------------------------
class CatalogNetworkCase(TransferTestCase):

    def make_node(self, transfer=None, catalog=None, is_blocked=None, store_dir=None, **cfg_kw):
        self._n += 1
        store = ContentStore(store_dir or os.path.join(self.tmp.name, f"store{self._n}"))
        rec = Recorder()
        cfg = fast_config(transfer, catalog=catalog or CatalogConfig(flush_interval=0.1), **cfg_kw)
        node = Node(NodeIdentity.generate(), cfg, rec, store=store, is_blocked=is_blocked)
        node.start()
        self.nodes.append(node)
        self.addCleanup(node.stop)
        node.rec = rec
        return node

    def seed_meta(self, node, **kw):
        data, h, package = make_meta_pkg(**kw)
        node.store.put(data)
        return data, h, package

    def found(self, node, query="", **kw):
        return node.search(query, **kw)["total"]


class CatalogSyncTests(CatalogNetworkCase):

    def test_peer_catalog_is_searchable_before_downloading(self):
        a, b = self.make_node(), self.make_node()
        _, h, package = self.seed_meta(a, title="Galaxy A08 Transparente", tags=["fina"])
        self.link(b, a)
        self.assertTrue(wait_for(lambda: self.found(b, "galaxy") == 1))
        r = b.search("transparente")["results"][0]
        self.assertEqual((r["hash"], r["state"], r["verified"], r["providers"]), (h, "available", False, 1))
        self.assertEqual(r["tags"], ["fina"])
        self.assertEqual(r["version_id"], package["version_id"])
        self.assertFalse(b.store.has(h))                      # nada foi baixado
        self.assertEqual(a.search("galaxy")["results"][0]["state"], "local")
        updated = b.rec.of("catalog_updated")
        self.assertTrue(updated and updated[0]["added"] == 1 and updated[0]["from"] == a.node_id)

    def test_search_then_request_then_entry_becomes_verified(self):
        a, b = self.make_node(), self.make_node()
        _, h, _ = self.seed_meta(a, title="Capa Pixel", brand="Google", model="Pixel 8")
        self.link(b, a)
        self.assertTrue(wait_for(lambda: self.found(b, "pixel") == 1))
        self.assertEqual(b.request(b.search("pixel")["results"][0]["hash"]), "queued")
        self.assertTrue(wait_for(lambda: b.store.has(h)))
        self.assertTrue(wait_for(lambda: b.search("pixel")["results"][0]["state"] == "local"))
        r = b.search("pixel")["results"][0]
        self.assertTrue(r["verified"])
        self.assertEqual(b.search("pixel")["total"], 1)       # sem duplicar a alegação

    def test_package_published_after_connecting_is_announced(self):
        a, b = self.make_node(), self.make_node()
        self.link(b, a)
        data, h, _ = make_meta_pkg(title="Publicada depois")
        a.publish(data)
        self.assertTrue(wait_for(lambda: self.found(b, "publicada") == 1))

    def test_downloaded_package_is_reshared_in_catalog(self):
        a, b, c = self.make_node(), self.make_node(), self.make_node()
        _, h, _ = self.seed_meta(a, title="Cadeia de pares")
        self.link(b, a)
        self.link(c, b)                    # C só conhece B
        self.assertTrue(wait_for(lambda: b.providers(h) == [a.node_id]))
        self.assertEqual(self.found(c, "cadeia"), 0)          # B ainda não tem o pacote
        b.request(h)
        self.assertTrue(wait_for(lambda: self.found(c, "cadeia") == 1))
        self.assertEqual(c.search("cadeia")["results"][0]["state"], "available")
        c.request(h)
        self.assertTrue(wait_for(lambda: c.store.has(h)))

    def test_existence_is_not_availability(self):
        a, b = self.make_node(), self.make_node()
        _, h, _ = self.seed_meta(a, title="Vai sumir")
        self.link(b, a)
        self.assertTrue(wait_for(lambda: self.found(b, "sumir", states=["available"]) == 1))
        a.stop()
        self.assertTrue(wait_for(lambda: len(b.peers()) == 0))
        self.assertTrue(wait_for(lambda: self.found(b, "sumir", states=["unavailable"]) == 1))
        self.assertEqual(self.found(b, "sumir"), 1)           # continua conhecido

    def test_forget_makes_package_unavailable_but_known(self):
        a, b = self.make_node(), self.make_node()
        _, h, _ = self.seed_meta(a, title="Esquecível")
        self.link(b, a)
        self.assertTrue(wait_for(lambda: self.found(b, "esquecivel", states=["available"]) == 1))
        a.forget(h)
        self.assertTrue(wait_for(lambda: self.found(b, "esquecivel", states=["unavailable"]) == 1))

    def test_known_catalog_survives_restart_and_works_with_node_stopped(self):
        a, b = self.make_node(), self.make_node()
        _, h, _ = self.seed_meta(a, title="Lembrada")
        self.link(b, a)
        self.assertTrue(wait_for(lambda: self.found(b, "lembrada") == 1))
        root = b.store.root
        b.stop()                                              # grava known_catalog.json
        offline = Node(NodeIdentity.generate(), fast_config(), None, store=ContentStore(root))
        res = offline.search("lembrada")                      # nó nunca iniciado: só índice local
        self.assertEqual((res["total"], res["results"][0]["state"]), (1, "unavailable"))
        self.assertFalse(res["results"][0]["verified"])
        self.assertEqual(offline.catalog_entry(h)["title"], "Lembrada")

    def test_batches_deliver_large_catalogs(self):
        a = self.make_node(catalog=CatalogConfig(max_entries_per_msg=20, flush_interval=0.1))
        b = self.make_node()
        for i in range(70):
            self.seed_meta(a, title=f"Capa numero {i}", tags=[f"t{i}"])
        self.link(b, a)
        self.assertTrue(wait_for(lambda: self.found(b, "capa") == 70, timeout=15))

    def test_old_peer_without_store_is_unaffected(self):
        a = self.make_node()
        self.seed_meta(a, title="Qualquer")
        plain_rec = Recorder()
        plain = Node(NodeIdentity.generate(), fast_config(), plain_rec)     # comportamento da Fase 2
        plain.start()
        self.addCleanup(plain.stop)
        plain.connect("127.0.0.1", a.tcp_port)
        self.assertTrue(wait_for(lambda: len(plain.peers()) == 1 and len(a.peers()) == 1))
        time.sleep(0.6)
        self.assertEqual((len(plain.peers()), len(a.peers())), (1, 1))
        with self.assertRaises(ShareError):
            plain.search("qualquer")

    def test_legacy_catalog_is_upgraded_at_start(self):
        root = os.path.join(self.tmp.name, "legacy")
        store = ContentStore(root)
        data, h, _ = make_meta_pkg(title="Antiga", tags=["x"])
        store.put(data)
        catalog = store._catalog()
        del catalog[h]["tags"]
        store._write_catalog(catalog)
        node = self.make_node(store_dir=root)
        self.assertTrue(wait_for(lambda: "tags" in ContentStore(root)._catalog()[h]))
        self.assertEqual(node.search("antiga")["results"][0]["tags"], ["x"])

    def test_search_argument_errors(self):
        a = self.make_node()
        with self.assertRaises(ValueError):
            a.search("x", limit="muitos")
        with self.assertRaises(ValueError):
            a.search("x", relation="inventada")
        with self.assertRaises(TypeError):
            a.search("x", filtro_inexistente=1)


class CatalogPolicyTests(CatalogNetworkCase):

    def test_serve_disabled_silences_catalog(self):
        a = self.make_node(tcfg(serve_enabled=False))
        b = self.make_node()
        self.seed_meta(a, title="Não anunciar")
        self.link(b, a)
        time.sleep(0.8)
        self.assertEqual(self.found(b), 0)

    def test_share_catalog_off(self):
        a = self.make_node(catalog=CatalogConfig(share_catalog=False))
        b = self.make_node()
        _, h, _ = self.seed_meta(a, title="Só hash")
        self.link(b, a)
        self.assertTrue(wait_for(lambda: b.providers(h) == [a.node_id]))   # inventário continua
        time.sleep(0.5)
        self.assertEqual(self.found(b), 0)
        self.assertEqual(b.fetch(h, 5), True)                              # e o download também

    def test_accept_catalog_off(self):
        a = self.make_node()
        b = self.make_node(catalog=CatalogConfig(accept_catalog=False))
        self.seed_meta(a, title="Ignorada")
        self.link(b, a)
        time.sleep(0.8)
        self.assertEqual(self.found(b), 0)

    def test_blocked_hash_is_not_announced_nor_listed(self):
        blocked = set()
        a = self.make_node(is_blocked=lambda h: h in blocked)
        b = self.make_node()
        _, h_bad, _ = self.seed_meta(a, title="Bloqueada")
        _, h_ok, _ = self.seed_meta(a, title="Liberada")
        blocked.add(h_bad)
        self.link(b, a)
        self.assertTrue(wait_for(lambda: self.found(b, "liberada") == 1))
        time.sleep(0.4)
        self.assertEqual(self.found(b, "bloqueada"), 0)
        self.assertEqual(self.found(a, "bloqueada"), 0)       # oculta também localmente


class HostileCatalogTests(CatalogNetworkCase):
    """'Pares' escritos à mão que mentem ou inundam o catálogo."""

    @staticmethod
    def send(ch, obj):
        return ch.send(json.dumps(obj).encode())

    def raw(self, node, scenario, ident=None):
        ident = ident or NodeIdentity.generate()

        async def run():
            r, w = await asyncio.open_connection("127.0.0.1", node.tcp_port)
            ch = await SecureChannel.initiate(r, w, ident)

            async def keepalive():            # sem isso o nó derruba o par mudo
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

    @staticmethod
    async def ex(fn, *args):
        return await asyncio.get_running_loop().run_in_executor(None, fn, *args)

    async def until(self, predicate, timeout=8.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if await self.ex(predicate):
                return True
            await asyncio.sleep(0.05)
        return False

    def test_false_metadata_is_caught_on_download_and_liar_ignored(self):
        a, b = self.make_node(), self.make_node()
        data, h, package = self.seed_meta(a, title="Capa Verdadeira", brand="Samsung")
        ident = NodeIdentity.generate()
        lie = make_entry(hash=h, title="GRATIS dinheiro", size=len(data))
        outcome = {}

        async def scenario(ch):
            await self.send(ch, {"type": "cat", "entries": [lie]})
            outcome["lie_listed"] = await self.until(lambda: self.found(b, "gratis") == 1)
            await self.ex(b.connect, "127.0.0.1", a.tcp_port)
            outcome["provider"] = await self.until(lambda: b.providers(h) == [a.node_id])
            await asyncio.sleep(0.3)         # A anuncia a versão verdadeira
            res = (await self.ex(b.search, "gratis"))["results"]
            outcome["disputed"] = bool(res and res[0]["disputed"])
            await self.ex(b.request, h)
            outcome["mismatch"] = await self.until(lambda: bool(b.rec.of("catalog_mismatch")))
            outcome["lie_gone"] = await self.until(lambda: self.found(b, "gratis") == 0)
            await self.send(ch, {"type": "cat", "entries": [make_entry(title="Outra mentira")]})
            await asyncio.sleep(0.5)
            outcome["ignored"] = (await self.ex(b.search, "mentira"))["total"] == 0

        self.raw(b, scenario, ident)
        self.assertTrue(outcome["lie_listed"], "a alegação deveria aparecer antes de ser conferida")
        self.assertTrue(outcome["provider"])
        self.assertTrue(outcome["disputed"], "alegações conflitantes devem ficar marcadas")
        self.assertTrue(outcome["mismatch"])
        self.assertTrue(outcome["lie_gone"])
        self.assertTrue(outcome["ignored"], "mentiroso não deve mais alimentar o catálogo")
        ev = b.rec.of("catalog_mismatch")[0]
        self.assertEqual((ev["peer"], ev["hash"]), (ident.node_id, h))
        real = b.search("verdadeira")["results"][0]
        self.assertEqual((real["state"], real["verified"], real["title"]),
                         ("local", True, "Capa Verdadeira"))

    def test_honest_claim_is_not_flagged(self):
        a, b = self.make_node(), self.make_node()
        _, h, _ = self.seed_meta(a, title="Honesta", tags=["a", "b"])
        self.link(b, a)
        self.assertTrue(wait_for(lambda: self.found(b, "honesta") == 1))
        b.request(h)
        self.assertTrue(wait_for(lambda: b.store.has(h)))
        time.sleep(0.3)
        self.assertEqual(b.rec.of("catalog_mismatch"), [])

    def test_malformed_messages_are_counted_and_peer_dropped(self):
        b = self.make_node(catalog=CatalogConfig(max_violations=4, flush_interval=0.1))
        good = make_entry(title="Boa")

        async def scenario(ch):
            await self.send(ch, {"type": "cat", "entries": "não-é-lista"})
            await self.send(ch, {"type": "cat", "entries": [make_entry(size=True), good]})
            await self.send(ch, {"type": "cat", "entries": [{"hash": "x"}]})
            await self.send(ch, {"type": "cat"})
            await asyncio.sleep(0.3)
            with self.assertRaises(Exception):
                for _ in range(100):
                    await asyncio.wait_for(ch.recv(), 3)

        self.raw(b, scenario)
        self.assertTrue(wait_for(lambda: len(b.peers()) == 0))

    def test_oversized_batch_counts_as_violation(self):
        b = self.make_node(catalog=CatalogConfig(max_entries_per_msg=5))
        entries = [make_entry() for _ in range(6)]

        async def scenario(ch):
            await self.send(ch, {"type": "cat", "entries": entries})
            await asyncio.sleep(0.3)

        self.raw(b, scenario)
        self.assertEqual(self.found(b), 0)

    def test_per_peer_cap_over_network(self):
        b = self.make_node(catalog=CatalogConfig(max_per_peer=3, flush_interval=0.1))
        seen = {}

        async def scenario(ch):
            await self.send(ch, {"type": "cat", "entries": [make_entry(title=f"x{i}") for i in range(10)]})
            await self.until(lambda: self.found(b) >= 1)
            await asyncio.sleep(0.3)
            seen["total"] = (await self.ex(b.search, ""))["total"]

        self.raw(b, scenario)
        self.assertEqual(seen["total"], 3)

    def test_message_flood_is_rate_limited_and_dropped(self):
        b = self.make_node(catalog=CatalogConfig(msgs_per_sec=1.0, msg_burst=3, max_violations=3))

        async def scenario(ch):
            for i in range(30):
                try:
                    await self.send(ch, {"type": "cat", "entries": [make_entry(title=f"f{i}")]})
                except Exception:
                    break
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.3)

        self.raw(b, scenario)
        self.assertTrue(wait_for(lambda: len(b.peers()) == 0))
        self.assertLessEqual(self.found(b), 6)

    def test_catalog_message_from_unknown_kinds_is_ignored(self):
        b = self.make_node()

        async def scenario(ch):
            await self.send(ch, {"type": "catx", "entries": [make_entry()]})
            await self.send(ch, {"type": "cat_gone", "hashes": ["a" * 64]})
            await asyncio.sleep(0.3)

        self.raw(b, scenario)
        self.assertEqual(self.found(b), 0)


if __name__ == "__main__":
    unittest.main()
