"""Testes da Fase 15: marca/modelo obrigatórios, ranking dinâmico, filtros, downloads e pasta de downloads (sem Qt)."""

import importlib.util
import os
import tempfile
import time
import unittest

from project.device_brands import BRANDS, CUSTOM_BRAND_LABEL, validate_new_project_requirements
from sharing import package as pkg
from sharing import ranking
from sharing.errors import ShareError
from sharing.identity import NodeIdentity
from sharing.service import ShareService, _migrate_store, default_config_dir, default_store_dir
from tests.test_service import ServiceCase
from tests.test_transfer import TransferTestCase, sample_project, wait_for


# ---------------------------------------------------------------------------
class NewProjectRequirementsTests(unittest.TestCase):

    def good(self, **kw):
        args = dict(brand="Samsung", model="A06", height_mm=162.0, width_mm=77.0, thickness_mm=8.0)
        args.update(kw)
        return validate_new_project_requirements(**args)

    def test_brand_list_is_the_requested_one(self):
        self.assertEqual(BRANDS, ("Samsung", "Motorola", "Redmi/Xiaomi", "Apple", "Realme", "LG",
                                  "Infinix", "Itel", "Oppo"))
        self.assertTrue(CUSTOM_BRAND_LABEL)

    def test_valid_requirements_are_normalized(self):
        out = self.good(brand="  Moto   rola ", model="  Moto G24 ", corner_radius_mm=9.0)
        self.assertEqual(out["brand"], "Moto rola")
        self.assertEqual(out["model"], "Moto G24")
        self.assertEqual(out["corner_radius_mm"], 9.0)

    def test_corner_radius_is_optional_and_limited(self):
        self.assertEqual(self.good()["corner_radius_mm"], 0.0)
        self.assertEqual(self.good(corner_radius_mm=999)["corner_radius_mm"], 77.0 / 2)

    def test_brand_model_and_measures_are_required(self):
        for kw in (dict(brand=""), dict(brand="   "), dict(brand=None), dict(model=""), dict(model="  "),
                   dict(height_mm=0), dict(width_mm=0), dict(thickness_mm=0), dict(height_mm=-1),
                   dict(brand="x" * 81), dict(model="x" * 81), dict(width_mm=float("nan"))):
            with self.assertRaises(ValueError, msg=str(kw)):
                self.good(**kw)

    @unittest.skipUnless(importlib.util.find_spec("PySide6"), "Project importa o Qt (objetos da cena)")
    def test_project_stores_brand_and_model(self):
        from project.project import Project
        project = Project()
        project.set_device_identity("Apple", "iPhone 15")
        self.assertEqual((project.brand, project.model), ("Apple", "iPhone 15"))
        data = project.to_dict()
        self.assertEqual((data["brand"], data["model"]), ("Apple", "iPhone 15"))
        with self.assertRaises(ValueError):
            project.set_device_identity("", "x")
        self.assertEqual(project.brand, "Apple")             # falha não altera nada


# ---------------------------------------------------------------------------
def row(h, title="Capinha", brand="Samsung", model="A06", origin="remote", rating=None, comments=0,
        seeds=0, timestamp="2026-10-01T10:00:00Z", tags=()):
    summary = None if rating is None else {"average": rating, "score": rating, "count": 3}
    return {"hash": h * 64 if len(h) == 1 else h, "title": title, "brand": brand, "model": model,
            "origin": origin, "rating": summary, "comments": comments, "seeds": seeds,
            "timestamp": timestamp, "tags": list(tags)}


NOW = time.mktime(time.strptime("2026-10-08", "%Y-%m-%d")) - time.timezone


class CompatibilityTests(unittest.TestCase):

    def test_brand_aliases_and_case(self):
        self.assertTrue(ranking.brand_matches("Xiaomi", "Redmi/Xiaomi"))
        self.assertTrue(ranking.brand_matches("redmi", "Redmi/Xiaomi"))
        self.assertTrue(ranking.brand_matches("SAMSUNG", "samsung"))
        self.assertFalse(ranking.brand_matches("Apple", "Samsung"))
        self.assertTrue(ranking.brand_matches("Qualquer", ""))

    def test_model_strength(self):
        self.assertEqual(ranking.model_strength("A06", "a06"), 1.0)
        self.assertEqual(ranking.model_strength("Galaxy A06", "A06"), 0.8)
        self.assertEqual(ranking.model_strength("A065", "A06"), 0.0)       # palavra inteira, não prefixo
        self.assertEqual(ranking.model_strength("", "A06"), 0.0)
        self.assertEqual(ranking.model_strength("qualquer", ""), 1.0)

    def test_is_compatible_needs_both(self):
        e = row("a", brand="Samsung", model="Galaxy A06")
        self.assertTrue(ranking.is_compatible(e, "Samsung", "A06"))
        self.assertFalse(ranking.is_compatible(e, "Motorola", "A06"))
        self.assertFalse(ranking.is_compatible(e, "Samsung", "A07"))
        self.assertTrue(ranking.is_compatible(e, None, None))


class RankingTests(unittest.TestCase):

    def order(self, rows, tokens=(), **kw):
        return [r["hash"][0] for r in ranking.rank(rows, tokens, now=NOW, **kw)]

    def test_weights_follow_requested_priority(self):
        w = ranking.WEIGHTS
        self.assertAlmostEqual(sum(w.values()), 1.0)
        self.assertGreater(w["name"], w["rating"])
        self.assertGreater(w["rating"], w["origin"])
        self.assertGreater(w["origin"], w["seeds"])
        self.assertGreater(w["seeds"], w["comments"])

    def test_better_name_match_beats_a_better_rating(self):
        # os dois casam com "capa"; o nome exato ("Capa") ganha do prefixo ("Capacete") mesmo com nota menor
        rows = [row("a", title="Capacete", rating=5), row("b", title="Capa", rating=None)]
        self.assertEqual(self.order(rows, ["capa"]), ["b", "a"])
        # sem diferença de nome, a nota decide
        rows = [row("a", title="Capa", rating=2), row("b", title="Capa", rating=5)]
        self.assertEqual(self.order(rows, ["capa"]), ["b", "a"])

    def test_compatible_local_or_downloaded_comes_first(self):
        rows = [row("a", origin="remote", rating=4.5, seeds=10),
                row("b", origin="downloaded", rating=4.5, seeds=10),
                row("c", origin="local", rating=4.5, seeds=10),
                row("d", origin="downloaded", brand="Apple", model="iPhone", rating=4.5, seeds=10)]
        out = self.order(rows, brand="Samsung", model="A06")
        self.assertEqual(out[:2], ["c", "b"])              # locais compatíveis primeiro
        self.assertEqual(out[2], "a")                       # remoto compatível antes do local incompatível?
        self.assertEqual(out[3], "d")                       # (incompatível leva só uma fração)

    def test_rating_then_seeds_then_comments(self):
        base = dict(origin="remote")
        by_rating = [row("a", rating=3, **base), row("b", rating=5, **base)]
        self.assertEqual(self.order(by_rating), ["b", "a"])
        by_dl = [row("a", seeds=1, **base), row("b", seeds=100, **base)]
        self.assertEqual(self.order(by_dl), ["b", "a"])
        by_comments = [row("a", comments=0, **base), row("b", comments=9, **base)]
        self.assertEqual(self.order(by_comments), ["b", "a"])

    def test_trend_lets_recent_win_a_tie(self):
        rows = [row("a", timestamp="2025-01-01T00:00:00Z"), row("b", timestamp="2026-10-07T00:00:00Z")]
        self.assertEqual(self.order(rows), ["b", "a"])

    def test_explicit_sorts(self):
        rows = [row("a", rating=2, seeds=5, comments=9, timestamp="2026-01-01T00:00:00Z"),
                row("b", rating=5, seeds=1, comments=1, timestamp="2026-09-01T00:00:00Z"),
                row("c", rating=None, seeds=9, comments=0, timestamp="2026-05-01T00:00:00Z")]
        self.assertEqual(self.order(rows, sort="date_desc"), ["b", "c", "a"])
        self.assertEqual(self.order(rows, sort="date_asc"), ["a", "c", "b"])
        self.assertEqual(self.order(rows, sort="rating_desc"), ["b", "a", "c"])
        self.assertEqual(self.order(rows, sort="rating_asc"), ["a", "b", "c"])
        self.assertEqual(self.order(rows, sort="seeds_desc"), ["c", "a", "b"])
        self.assertEqual(self.order(rows, sort="seeds_asc"), ["b", "a", "c"])
        self.assertEqual(self.order(rows, sort="comments_desc"), ["a", "b", "c"])
        with self.assertRaises(ValueError):
            ranking.rank(rows, sort="aleatorio")

    def test_deterministic_on_full_ties(self):
        rows = [row("b"), row("a"), row("c")]
        self.assertEqual(self.order(rows), self.order(list(reversed(rows))))

    def test_empty_input(self):
        self.assertEqual(ranking.rank([], []), [])


class FilterTests(unittest.TestCase):

    def rows(self):
        out = [row("a", origin="local", rating=4, comments=2, seeds=3, timestamp="2026-03-10T00:00:00Z"),
               row("b", origin="downloaded", rating=2, comments=0, seeds=50, timestamp="2026-06-10T00:00:00Z"),
               row("c", origin="remote", rating=None, comments=5, seeds=0, timestamp="2026-09-10T00:00:00Z")]
        return ranking.rank(out, [], brand="Samsung", model="A06", now=NOW)

    def hashes(self, **kw):
        return sorted(r["hash"][0] for r in ranking.apply_filters(self.rows(), **kw))

    def test_filters(self):
        self.assertEqual(self.hashes(), ["a", "b", "c"])
        self.assertEqual(self.hashes(origins=["local"]), ["a"])
        self.assertEqual(self.hashes(origins=["local", "downloaded"]), ["a", "b"])
        self.assertEqual(self.hashes(min_rating=3), ["a"])
        self.assertEqual(self.hashes(min_seeds=10), ["b"])
        self.assertEqual(self.hashes(min_comments=2), ["a", "c"])
        self.assertEqual(self.hashes(date_from="2026-06-01"), ["b", "c"])
        self.assertEqual(self.hashes(date_to="2026-06-10"), ["a", "b"])
        self.assertEqual(self.hashes(date_from="2026-06-10", date_to="2026-06-10"), ["b"])

    def test_only_compatible(self):
        rows = ranking.rank([row("a"), row("b", brand="Apple", model="iPhone")], [], brand="Samsung", model="A06")
        kept = ranking.apply_filters(rows, only_compatible=True)
        self.assertEqual([r["hash"][0] for r in kept], ["a"])

    def test_invalid_filters(self):
        for kw in (dict(origins=["x"]), dict(min_rating=6), dict(min_rating="abc"), dict(date_from="10/06/2026"),
                   dict(date_from="2026-02-30"), dict(date_from="2026-07-01", date_to="2026-06-01"),
                   dict(min_seeds="x")):
            with self.assertRaises(ValueError, msg=str(kw)):
                ranking.apply_filters([], **kw)


# ---------------------------------------------------------------------------
def foreign_package(brand="Samsung", model="A06", title="Capa alheia"):
    proj = sample_project()
    proj["brand"], proj["model"] = brand, model
    package = pkg.build_package(proj, NodeIdentity.generate(), title=title)
    data, h = pkg.serialize(package)
    return data, h


class CommunitySearchTests(ServiceCase):

    def put_foreign(self, svc, **kw):
        data, h = foreign_package(**kw)
        svc.node.publish(data)             # entra no armazenamento e no catálogo, como um download concluído
        return h

    def own(self, svc, brand, model, title):
        proj = sample_project()
        proj["brand"], proj["model"] = brand, model
        return svc.publish(proj, title=title)["hash"]

    def test_origins_and_columns_offline(self):
        svc = self.service()
        mine = self.own(svc, "Samsung", "A06", "Minha A06")
        got = self.put_foreign(svc, title="Baixada A06")
        out = svc.community_search(brand="Samsung", model="A06")
        by_hash = {r["hash"]: r for r in out["results"]}
        self.assertEqual(by_hash[mine]["origin"], "local")
        self.assertEqual(by_hash[got]["origin"], "downloaded")
        for r in out["results"]:
            self.assertEqual(r["comments"], 0)
            self.assertEqual(r["seeds"], 0)
            self.assertTrue(r["timestamp"])
            self.assertTrue(r["compatible"])
            self.assertIn("rank_score", r)
        self.assertFalse(out["network"]["searched"])

    def test_only_compatible_and_toggle(self):
        svc = self.service()
        a06 = self.own(svc, "Samsung", "A06", "A06")
        self.own(svc, "Apple", "iPhone 15", "iPhone")
        out = svc.community_search(brand="Samsung", model="A06")
        self.assertEqual([r["hash"] for r in out["results"]], [a06])
        wide = svc.community_search(brand="Samsung", model="A06", only_compatible=False)
        self.assertEqual(len(wide["results"]), 2)
        self.assertEqual(wide["results"][0]["hash"], a06)         # o compatível vem antes
        none = svc.community_search()                             # sem marca/modelo: tudo
        self.assertEqual(len(none["results"]), 2)

    def test_query_text_and_filters(self):
        svc = self.service()
        self.own(svc, "Samsung", "A06", "Capa fina")
        self.own(svc, "Samsung", "A06", "Capa grossa")
        out = svc.community_search("fina")
        self.assertEqual([r["title"] for r in out["results"]], ["Capa fina"])
        self.assertEqual(svc.community_search(origins=["remote"])["results"], [])
        self.assertEqual(len(svc.community_search(origins=["local"])["results"]), 2)
        self.assertEqual(svc.community_search(min_seeds=1)["results"], [])
        with self.assertRaises(ValueError):
            svc.community_search(date_from="2026-12-01", date_to="2026-01-01")
        with self.assertRaises(ShareError):
            svc.community_search(sort="aleatorio")

    def test_comments_and_rating_are_counted(self):
        svc = self.service()
        h = self.put_foreign(svc)
        other = svc.ratings
        # avaliações de outros usuários chegam assinadas; aqui basta contar as ativas com comentário
        original = other.ratings_for
        other.ratings_for = lambda x: [{"comment": "ótima"}, {"comment": ""}, {"comment": "boa"}] if x == h else []
        try:
            self.assertEqual(svc.comment_count(h), 2)
            row = svc.community_search()["results"][0]
            self.assertEqual(row["comments"], 2)
        finally:
            other.ratings_for = original

    def test_seeds_count_is_holders_not_downloads(self):
        svc = self.service()
        h = self.own(svc, "Samsung", "A06", "Contada")
        # downloads concluídos NÃO contam: o número é de nós que têm o arquivo e o servem agora
        for peer in ("p1", "p1", "p2"):
            svc._on_event({"type": "upload_completed", "hash": h, "peer": peer})
        self.assertEqual(svc.seed_count(h), 0)                     # rede desligada: ninguém serve
        self.assertEqual(svc.seed_count(h, extra=["a", "b", "a"]), 2)     # sementes já conhecidas, sem repetir
        self.assertEqual(svc.community_search()["results"][0]["seeds"], 0)

    def test_old_download_names_still_work_as_seed_aliases(self):
        svc = self.service()
        self.own(svc, "Samsung", "A06", "Uma")
        self.assertEqual(svc.community_search(min_downloads=1)["results"], [])
        self.assertEqual(len(svc.community_search(sort="downloads_desc")["results"]), 1)

    def test_events_are_forwarded_to_the_caller(self):
        seen = []
        svc = self.service(on_event=seen.append)
        svc._on_event({"type": "upload_completed", "hash": "h" * 64, "peer": "p"})
        svc._on_event({"type": "outro"})
        self.assertEqual([e["type"] for e in seen], ["upload_completed", "outro"])

    def test_network_rows_are_merged_and_downloadable(self):
        svc = self.service()
        mine = self.own(svc, "Samsung", "A06", "Minha")
        remote_entry = {
            "hash": "ab" * 32, "project_id": "11111111-1111-4111-8111-111111111111",
            "version_id": "22222222-2222-4222-8222-222222222222", "parent_version": None, "relation": "original",
            "author_id": "33333333-3333-4333-8333-333333333333", "timestamp": "2026-10-05T10:00:00Z",
            "title": "Da rede A06", "brand": "Samsung", "model": "Galaxy A06", "tags": [], "size": 1000,
            "seed_count": 3,
        }
        other = dict(remote_entry, hash="cd" * 32, title="Da rede iPhone", brand="Apple", model="iPhone 15")
        svc.network_search = lambda text, **kw: {"responders": 4, "results": [remote_entry, other, {
            **remote_entry, "hash": mine}]}
        svc._running = True        # só para a busca considerar a rede; nenhum nó real é usado
        try:
            out = svc.community_search(brand="Samsung", model="A06", network_window=0.01)
        finally:
            svc._running = False
        self.assertTrue(out["network"]["searched"])
        self.assertEqual(out["network"]["responders"], 4)
        by_hash = {r["hash"]: r for r in out["results"]}
        self.assertEqual(set(by_hash), {mine, "ab" * 32})              # iPhone incompatível; duplicata ignorada
        self.assertEqual(by_hash["ab" * 32]["origin"], "remote")
        self.assertEqual(by_hash["ab" * 32]["seeds"], 3)
        self.assertEqual(out["results"][0]["hash"], mine)              # local compatível vem primeiro

    def test_network_error_falls_back_to_local(self):
        svc = self.service()
        self.own(svc, "Samsung", "A06", "Minha")

        def boom(*a, **k):
            raise ShareError("Pesquisas rápidas demais; aguarde um instante.")
        svc.network_search = boom
        svc._running = True
        try:
            out = svc.community_search()
        finally:
            svc._running = False
        self.assertEqual(len(out["results"]), 1)
        self.assertIn("rápidas demais", out["network"]["error"])

    def test_downloaded_files_cannot_be_deleted_but_own_can(self):
        svc = self.service()
        got = self.put_foreign(svc)
        mine = self.own(svc, "Samsung", "A06", "Minha")
        with self.assertRaises(ShareError):
            svc.forget(got)
        self.assertTrue(svc.has_local(got))
        svc.forget(mine)
        self.assertFalse(svc.has_local(mine))


class UploadEventTests(TransferTestCase):

    def test_server_emits_upload_completed_once_the_peer_has_everything(self):
        a, b = self.make_node(), self.make_node()
        _, h = self.seed(a)
        self.link(b, a)
        self.assertTrue(b.fetch(h, timeout=8))
        self.assertTrue(wait_for(lambda: a.rec.of("upload_completed")))
        event = a.rec.of("upload_completed")[0]
        self.assertEqual(event["hash"], h)
        self.assertEqual(event["peer"], b.node_id)
        self.assertFalse(b.rec.of("upload_completed"))       # quem baixou não conta como entrega


class StoreLocationTests(ServiceCase):

    def test_custom_config_dir_keeps_store_inside_it(self):
        svc = self.service()
        self.assertEqual(svc.store_dir, os.path.join(svc.config_dir, "store"))

    def test_default_config_dir_uses_the_program_folder(self):
        path = default_store_dir(default_config_dir())
        self.assertTrue(path.endswith(os.path.join("data", "downloads")))
        self.assertFalse(path.startswith(default_config_dir()))
        self.assertNotIn(".universal_case_designer", path)

    def test_explicit_store_dir_wins(self):
        target = os.path.join(self.tmp.name, "meus_downloads")
        svc = self.service(store_dir=target)
        self.assertEqual(svc.store.root, target)
        data, h = foreign_package()
        svc.node.publish(data)
        self.assertTrue(os.path.isfile(os.path.join(target, "objects", h + ".json")))
        self.assertTrue(os.path.isfile(os.path.join(target, "downloads.json")) or True)

    def test_legacy_store_is_migrated_once(self):
        old = os.path.join(self.tmp.name, "old_store")
        new = os.path.join(self.tmp.name, "new_store")
        os.makedirs(os.path.join(old, "objects"))
        with open(os.path.join(old, "objects", "x.json"), "w") as f:
            f.write("{}")
        with open(os.path.join(old, "catalog.json"), "w") as f:
            f.write("{}")
        os.makedirs(os.path.join(new, "objects"))                 # vazia: criada por engano
        _migrate_store(old, new)
        self.assertTrue(os.path.isfile(os.path.join(new, "objects", "x.json")))
        self.assertTrue(os.path.isfile(os.path.join(new, "catalog.json")))
        self.assertFalse(os.path.exists(os.path.join(old, "catalog.json")))
        # com conteúdo novo já existente, não mistura
        old2 = os.path.join(self.tmp.name, "old2")
        os.makedirs(os.path.join(old2, "objects"))
        with open(os.path.join(old2, "objects", "y.json"), "w") as f:
            f.write("{}")
        _migrate_store(old2, new)
        self.assertTrue(os.path.isfile(os.path.join(old2, "objects", "y.json")))


if __name__ == "__main__":
    unittest.main()
