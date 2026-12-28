"""Testes da Fase 5: serviço de compartilhamento (sem Qt) e vínculo projeto <-> publicação."""

import json
import os
import tempfile
import unittest
import uuid

from tests.fakes import TINY_PNG_B64
from project.validation import validate_project_data, validate_share_link
from sharing import package as pkg
from sharing.errors import ShareError
from sharing.identity import NodeIdentity
from sharing.service import ShareService, ShareSettings, make_link, parse_tags
from tests.test_transfer import Recorder, fast_config, sample_project, wait_for


def make_service(tmp, name="a", **kw):
    kw.setdefault("node_config_factory", fast_config)
    kw.setdefault("identity", NodeIdentity.generate())
    return ShareService(os.path.join(tmp, name), **kw)


class ServiceCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def service(self, name="a", **kw):
        svc = make_service(self.tmp.name, name, **kw)
        self.addCleanup(svc.shutdown)
        return svc


# ---------------------------------------------------------------------------
class ShareLinkValidationTests(unittest.TestCase):

    def good(self, **kw):
        link = {"project_id": str(uuid.uuid4()), "version_id": str(uuid.uuid4()),
                "hash": "a" * 64, "author_id": str(uuid.uuid4()), "title": "Capinha"}
        link.update(kw)
        return link

    def test_none_and_valid(self):
        self.assertIsNone(validate_share_link(None))
        link = self.good()
        self.assertEqual(validate_share_link(link), link)

    def test_rejects_malformed(self):
        for bad in ("texto", [], self.good(project_id="x"), self.good(version_id=None),
                    self.good(author_id=5), self.good(hash="abc"), self.good(hash="A" * 64),
                    self.good(title=5), self.good(title="t" * 121)):
            with self.assertRaises(ValueError, msg=repr(bad)):
                validate_share_link(bad)

    def test_ignores_extra_fields(self):
        out = validate_share_link(dict(self.good(), extra="x"))
        self.assertNotIn("extra", out)

    def test_project_data_accepts_missing_none_and_valid_share(self):
        data = sample_project()
        validate_project_data(data)                    # projetos antigos: sem o campo
        data["share"] = None
        validate_project_data(data)
        data["share"] = self.good()
        validate_project_data(data)
        data["share"] = {"project_id": "x"}
        with self.assertRaises(ValueError):
            validate_project_data(data)

    def test_package_never_carries_the_local_link(self):
        proj = sample_project()
        proj["share"] = self.good()
        package = pkg.build_package(proj, NodeIdentity.generate())
        self.assertNotIn("share", package["project"])
        self.assertIn("share", proj)                   # o dict do chamador não é alterado


# ---------------------------------------------------------------------------
class ParseTagsTests(unittest.TestCase):

    def test_parse_tags(self):
        self.assertEqual(parse_tags("fina, preta ,, Fina; câmera protegida"), ["fina", "preta", "câmera protegida"])
        self.assertEqual(parse_tags(""), [])
        self.assertEqual(parse_tags(None), [])
        self.assertEqual(len(parse_tags(",".join(f"t{i}" for i in range(50)))), pkg.MAX_TAGS)
        self.assertEqual(len(parse_tags("x" * 100)[0]), 40)


class SettingsTests(ServiceCase):

    def test_defaults_keep_network_off(self):
        s = ShareSettings.load(os.path.join(self.tmp.name, "nao_existe.json"))
        self.assertFalse(s.network_enabled)
        self.assertFalse(s.consent_given)
        self.assertTrue(s.share_catalog and s.serve_enabled)

    def test_roundtrip_and_corrupt_file(self):
        path = os.path.join(self.tmp.name, "s.json")
        ShareSettings(network_enabled=True, serve_enabled=False).save(path)
        loaded = ShareSettings.load(path)
        self.assertTrue(loaded.network_enabled)
        self.assertFalse(loaded.serve_enabled)
        for junk in ("{não é json", "[1, 2]", json.dumps({"network_enabled": "sim", "serve_enabled": 1})):
            with open(path, "w", encoding="utf-8") as f:
                f.write(junk)
            s = ShareSettings.load(path)
            self.assertFalse(s.network_enabled, junk)
            self.assertTrue(s.serve_enabled, junk)

    def test_consent_is_remembered(self):
        svc = self.service()
        svc.give_consent()
        again = ShareService(svc.config_dir, identity=svc.identity, node_config_factory=fast_config)
        self.assertTrue(again.settings.consent_given)
        self.assertFalse(again.settings.network_enabled)   # consentir não liga a rede

    def test_service_persists_preferences_and_applies_policy(self):
        svc = self.service()
        self.assertFalse(svc.network_running)
        svc.set_network_enabled(True)
        svc.update_sharing_policy(serve_enabled=False, share_catalog=False)
        self.assertFalse(svc.node.transfer_config.serve_enabled)
        self.assertFalse(svc.node.catalog_config.share_catalog)
        again = ShareService(svc.config_dir, identity=svc.identity, node_config_factory=fast_config)
        self.assertTrue(again.settings.network_enabled)
        self.assertFalse(again.settings.serve_enabled)
        self.assertFalse(again.node.transfer_config.serve_enabled)   # política vale no nó novo


# ---------------------------------------------------------------------------
class PublishTests(ServiceCase):

    def test_suggestions_by_link(self):
        svc = self.service()
        self.assertEqual(svc.suggest_publish(None)["options"], ["original"])
        own = make_link(pkg.build_package(sample_project(), svc.identity), "b" * 64)
        s = svc.suggest_publish(own)
        self.assertEqual(s["default"], "version")
        self.assertTrue(s["own_parent"])
        self.assertEqual(s["parent_hash"], "b" * 64)
        other = dict(own, author_id=str(uuid.uuid4()))
        s = svc.suggest_publish(other)
        self.assertEqual(s["default"], "derivative")
        self.assertIn("fix", s["options"])
        self.assertNotIn("version", s["options"])
        self.assertFalse(s["own_parent"])

    def test_publish_original_uses_node_identity_and_works_offline(self):
        svc = self.service()
        res = svc.publish(sample_project(), title="Minha capa", description="d", tags=["fina", "  ", "preta"])
        package = res["package"]
        self.assertEqual(package["author_id"], svc.identity.author_uuid)
        self.assertEqual(package["relation"], "original")
        self.assertIsNone(package["parent_version"])
        self.assertEqual(package["tags"], ["fina", "preta"])
        self.assertFalse(res["announced"])             # rede desligada: só guardado
        self.assertTrue(svc.has_local(res["hash"]))
        self.assertEqual(svc.store.get_package(res["hash"]), package)
        self.assertEqual(res["link"]["hash"], res["hash"])
        found = svc.search("minha")["results"]          # nó adormecido também pesquisa
        self.assertEqual([r["hash"] for r in found], [res["hash"]])
        self.assertEqual(found[0]["state"], "local")
        self.assertTrue(svc.is_mine(found[0]["author_id"]))
        self.assertEqual(svc.author_label(found[0]["author_id"]), "Você")

    def test_images_are_left_out_unless_requested(self):
        svc = self.service()
        proj = sample_project()
        proj["images"] = {"Traseira": {"format": "PNG", "data": TINY_PNG_B64}}
        self.assertEqual(svc.publish(proj)["package"]["project"]["images"], {})
        with_img = svc.publish(proj, include_images=True)["package"]["project"]["images"]
        self.assertIn("Traseira", with_img)

    def test_version_fix_derivative_original_lineage(self):
        svc = self.service()
        first = svc.publish(sample_project(), title="Capa")
        link = first["link"]
        v2 = svc.publish(sample_project(2), title="Capa v2", link=link)           # padrão: version
        self.assertEqual(v2["package"]["relation"], "version")
        self.assertEqual(v2["package"]["project_id"], link["project_id"])
        self.assertEqual(v2["package"]["parent_version"], link["version_id"])

        other_link = dict(link, author_id=str(uuid.uuid4()))                      # projeto de outra pessoa
        fix = svc.publish(sample_project(), link=other_link, relation="fix")
        self.assertEqual(fix["package"]["project_id"], link["project_id"])
        self.assertEqual(fix["package"]["parent_version"], link["version_id"])
        deriv = svc.publish(sample_project(), link=other_link)                    # padrão: derivative
        self.assertEqual(deriv["package"]["relation"], "derivative")
        self.assertNotEqual(deriv["package"]["project_id"], link["project_id"])
        self.assertEqual(deriv["package"]["parent_version"], link["version_id"])
        orig = svc.publish(sample_project(), link=link, relation="original")     # desvincular
        self.assertEqual(orig["package"]["relation"], "original")
        self.assertIsNone(orig["package"]["parent_version"])
        self.assertNotEqual(orig["package"]["project_id"], link["project_id"])

        history = svc.project_history(link["project_id"])
        self.assertEqual([e["version_id"] for e in history],
                         sorted([e["version_id"] for e in history],
                                key=lambda v: next(x["timestamp"] for x in history if x["version_id"] == v)))
        self.assertGreaterEqual(len(history), 3)       # original + version + fix

    def test_rejects_relations_that_do_not_apply(self):
        svc = self.service()
        with self.assertRaises(ShareError):
            svc.publish(sample_project(), relation="version")          # sem vínculo
        with self.assertRaises(ShareError):
            svc.publish(sample_project(), relation="inventada")
        own = svc.publish(sample_project())["link"]
        with self.assertRaises(ShareError):
            svc.publish(sample_project(), link=own, relation="fix")    # fix só para projeto alheio
        self.assertEqual(len(svc.store.hashes()), 1)                   # nada foi gravado nas falhas

    def test_invalid_project_is_not_published(self):
        svc = self.service()
        bad = sample_project()
        bad["faces"]["Traseira"][0]["raio"] = -1
        with self.assertRaises(ShareError):
            svc.publish(bad)
        self.assertEqual(svc.store.hashes(), set())

    def test_import_package_returns_loadable_dict_with_link(self):
        svc = self.service()
        res = svc.publish(sample_project(3), title="Importar")
        imported = svc.import_package(res["hash"])
        validate_project_data(imported["project"])                     # o editor aceita
        self.assertEqual(imported["project"]["share"], res["link"])
        self.assertEqual(len(imported["project"]["faces"]["Traseira"]), 3)
        self.assertNotIn("share", imported["package"]["project"])      # o pacote em disco não mudou
        with self.assertRaises(ShareError):
            svc.import_package("c" * 64)                               # sem cópia local
        with self.assertRaises(ShareError):
            svc.import_package("curto")

    def test_import_detects_corrupted_file(self):
        svc = self.service()
        h = svc.publish(sample_project())["hash"]
        with open(os.path.join(svc.store.objects_dir, h + ".json"), "ab") as f:
            f.write(b" ")
        with self.assertRaises(ShareError):
            svc.import_package(h)


# ---------------------------------------------------------------------------
class NetworkLifecycleTests(ServiceCase):

    def test_start_stop_restart_creates_fresh_nodes(self):
        svc = self.service()
        dormant = svc.node
        svc.start_network()
        self.assertTrue(svc.network_running)
        self.assertIsNot(svc.node, dormant)
        self.assertGreater(svc.node.tcp_port, 0)
        running = svc.node
        svc.start_network()                                            # idempotente
        self.assertIs(svc.node, running)
        svc.stop_network()
        self.assertFalse(svc.network_running)
        self.assertIsNot(svc.node, running)
        svc.search("")                                                 # nó adormecido responde
        svc.start_network()                                            # religar funciona
        self.assertTrue(svc.network_running)
        self.assertGreater(svc.node.tcp_port, 0)

    def test_event_callback_is_wired_to_every_node(self):
        rec = Recorder()
        svc = self.service(on_event=rec)
        svc.start_network()
        self.assertTrue(wait_for(lambda: rec.of("started")))
        svc.stop_network()
        svc.start_network()
        self.assertTrue(wait_for(lambda: len(rec.of("started")) == 2))

    def test_failed_start_keeps_dormant_node(self):
        def bad_config():
            cfg = fast_config()
            cfg.listen_host = "256.256.256.256"                        # endereço impossível
            return cfg
        svc = self.service(node_config_factory=bad_config)
        dormant = svc.node
        with self.assertRaises(ShareError):
            svc.start_network()
        self.assertFalse(svc.network_running)
        self.assertIs(svc.node, dormant)
        svc.publish(sample_project())                                  # CAD/armazenamento seguem funcionando

    def test_peers_empty_while_off(self):
        self.assertEqual(self.service().peers(), [])


# ---------------------------------------------------------------------------
class TwoUsersTests(ServiceCase):
    """Fluxo completo da Fase 5 entre dois usuários: publicar, achar, baixar, abrir, corrigir."""

    def connect(self, a, b):
        a.start_network()
        b.start_network()
        a.node.connect("127.0.0.1", b.node.tcp_port)
        self.assertTrue(wait_for(lambda: a.peers() and b.peers()), "não conectou")

    def test_publish_discover_download_import_and_fix(self):
        alice = self.service("alice", on_event=Recorder())
        bob_rec = Recorder()
        bob = self.service("bob", on_event=bob_rec)

        # Alice publica ANTES de ligar a rede: é anunciado quando conectar.
        pub = alice.publish(sample_project(2), title="Galaxy A08 fina", tags=["fina"])
        self.connect(alice, bob)

        # Bob acha sem baixar nada.
        self.assertTrue(wait_for(lambda: bob.search("galaxy")["total"] == 1))
        found = bob.search("galaxy")["results"][0]
        self.assertEqual(found["hash"], pub["hash"])
        self.assertEqual(found["state"], "available")
        self.assertFalse(found["verified"])
        self.assertFalse(bob.is_mine(found["author_id"]))
        self.assertEqual(bob.author_label(found["author_id"]), alice.author_id[:8])
        self.assertFalse(bob.has_local(pub["hash"]))

        # Baixa (assíncrono) e abre.
        self.assertEqual(bob.request(pub["hash"]), "queued")
        self.assertTrue(wait_for(lambda: bob_rec.of("content_received")))
        self.assertTrue(bob.has_local(pub["hash"]))
        self.assertEqual(bob.search("galaxy")["results"][0]["state"], "local")
        imported = bob.import_package(pub["hash"])
        self.assertEqual(imported["link"]["author_id"], alice.author_id)
        self.assertEqual(len(imported["project"]["faces"]["Traseira"]), 2)
        self.assertEqual(bob.request(pub["hash"]), "local")

        # Bob corrige o projeto de Alice: mesma linhagem, autoria dele.
        suggestion = bob.suggest_publish(imported["link"])
        self.assertEqual(suggestion["default"], "derivative")
        fixed = bob.publish(sample_project(3), title="Galaxy A08 fina (corrigida)",
                            link=imported["link"], relation="fix")
        self.assertTrue(fixed["announced"])
        self.assertEqual(fixed["package"]["author_id"], bob.author_id)
        self.assertEqual(fixed["package"]["project_id"], pub["package"]["project_id"])
        self.assertEqual(fixed["package"]["parent_version"], pub["package"]["version_id"])

        # Alice vê a correção no histórico do projeto dela e pode baixá-la.
        pid = pub["package"]["project_id"]
        self.assertTrue(wait_for(lambda: len(alice.project_history(pid)) == 2))
        latest = alice.search("", latest_only=True)["results"]
        self.assertEqual(len(latest), 1)
        self.assertEqual(latest[0]["versions"], 2)

    def test_sharing_policy_off_hides_catalog_from_peers(self):
        alice = self.service("alice")
        bob = self.service("bob")
        alice.update_sharing_policy(share_catalog=False)
        alice.publish(sample_project(), title="Segredo")
        self.connect(alice, bob)
        self.assertFalse(wait_for(lambda: bob.search("segredo")["total"] > 0, timeout=1.5))


if __name__ == "__main__":
    unittest.main()
