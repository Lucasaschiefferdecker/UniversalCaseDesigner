"""Testes dos pacotes assinados pelo publicador (ucd_share v2, Fase 7). Fase 8: v2 é o ÚNICO formato."""

import json
import os
import tempfile
import unittest

from sharing import package as pkg
from sharing.errors import ShareError
from sharing.identity import NodeIdentity
from sharing.ids import content_hash
from sharing.service import ShareService
from sharing.store import ContentStore
from tests.test_service import ServiceCase
from tests.test_transfer import fast_config, sample_project


def make_v1_bytes(ident):
    """Bytes de um pacote v1 (sem assinatura), o formato extinto na Fase 8."""
    package = pkg.build_package(sample_project(), ident)
    v1 = {k: v for k, v in package.items() if k not in pkg.SIGNATURE_FIELDS}
    v1["schema_version"] = 1
    return pkg.canonical_bytes(v1)


class SignedPackageTests(unittest.TestCase):

    def setUp(self):
        self.ident = NodeIdentity.generate()

    def signed(self, **kw):
        return pkg.build_package(sample_project(), self.ident, **kw)

    def test_signed_package_roundtrip(self):
        package = self.signed(title="Capa")
        self.assertEqual(package["schema_version"], 2)
        self.assertEqual(package["author_id"], self.ident.author_uuid)
        self.assertEqual(pkg.publisher_key_of(package), self.ident.public_bytes)
        data, h = pkg.serialize(package)
        self.assertEqual(pkg.parse(data, h), package)

    def test_v1_package_is_rejected(self):
        data = make_v1_bytes(self.ident)
        self.assertTrue(pkg.is_legacy_v1(data))
        self.assertFalse(pkg.is_legacy_v1(pkg.serialize(self.signed())[0]))
        self.assertFalse(pkg.is_legacy_v1(b"nao json"))
        with self.assertRaises(ShareError) as ctx:
            pkg.parse(data)
        self.assertIn("v1", str(ctx.exception))
        self.assertNotIn("atualize", str(ctx.exception))

    def test_v1_with_signature_fields_is_rejected_too(self):
        v1 = dict(self.signed(), schema_version=1)
        with self.assertRaises(ShareError):
            pkg.validate_package_dict(v1)

    def test_unsigned_v2_is_rejected(self):
        package = self.signed()
        unsigned = {k: v for k, v in package.items() if k not in pkg.SIGNATURE_FIELDS}
        with self.assertRaises(ShareError):
            pkg.validate_package_dict(unsigned)

    def test_any_tampering_breaks_the_signature(self):
        package = self.signed()
        for field, value in (("title", "outro"), ("timestamp", "2020-01-01T00:00:00Z"),
                             ("tags", ["x"]), ("description", "nova")):
            with self.assertRaises(ShareError, msg=field):
                pkg.validate_package_dict(dict(package, **{field: value}))
        bad = json.loads(json.dumps(package))
        bad["project"]["name"] = "adulterado"
        with self.assertRaises(ShareError):
            pkg.validate_package_dict(bad)

    def test_author_must_match_the_signing_key(self):
        other = NodeIdentity.generate()
        package = self.signed()
        forged = dict(package, author_id=other.author_uuid)
        with self.assertRaises(ShareError):
            pkg.validate_package_dict(forged)
        # chave trocada por outra (com assinatura da primeira)
        with self.assertRaises(ShareError):
            pkg.validate_package_dict(dict(package, publisher_key=other.public_bytes.hex()))

    def test_cannot_sign_for_someone_else(self):
        other = NodeIdentity.generate()
        theirs = pkg.build_package(sample_project(), other)
        with self.assertRaises(ShareError):
            pkg.sign_package(theirs, self.ident)

    def test_malformed_signature_fields(self):
        package = self.signed()
        for bad in (dict(package, signature="zz"), dict(package, signature="0" * 128),
                    dict(package, publisher_key="A" * 64), dict(package, publisher_key=5)):
            with self.assertRaises(ShareError):
                pkg.validate_package_dict(bad)
        missing = {k: v for k, v in package.items() if k != "signature"}
        with self.assertRaises(ShareError):
            pkg.validate_package_dict(missing)

    def test_signature_is_context_bound(self):
        """Assinatura de pacote não vale como outro tipo de registro (prefixo de contexto)."""
        package = self.signed()
        raw = pkg.canonical_bytes({k: v for k, v in package.items() if k != "signature"})
        from sharing.identity import verify_signature
        self.assertFalse(verify_signature(self.ident.public_bytes, bytes.fromhex(package["signature"]), raw))

    def test_hash_changes_with_signature_and_is_stable(self):
        package = self.signed()
        self.assertEqual(pkg.serialize(package)[1], pkg.serialize(json.loads(json.dumps(package)))[1])


class SignedStoreTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ContentStore(os.path.join(self.tmp.name, "s"))
        self.ident = NodeIdentity.generate()

    def put(self):
        package = pkg.build_package(sample_project(), self.ident)
        return self.store.put(pkg.serialize(package)[0])

    def test_entry_records_schema_version(self):
        h = self.put()
        self.assertEqual(self.store._catalog()[h]["schema_version"], 2)
        self.assertNotIn("signed", self.store._catalog()[h])

    def test_reindex_completes_old_entries(self):
        h = self.put()
        catalog = self.store._catalog()
        del catalog[h]["schema_version"]
        self.store._write_catalog(catalog)
        self.assertEqual(self.store.reindex(only_missing=True), 1)
        self.assertEqual(self.store._catalog()[h]["schema_version"], 2)
        self.assertEqual(self.store.reindex(only_missing=True), 0)

    def test_store_refuses_v1(self):
        with self.assertRaises(ShareError):
            self.store.put(make_v1_bytes(self.ident))
        self.assertEqual(self.store.hashes(), set())

    def test_reindex_quarantines_leftover_v1_files(self):
        good = self.put()
        data = make_v1_bytes(self.ident)
        old = content_hash(data)
        with open(os.path.join(self.store.objects_dir, old + ".json"), "wb") as f:
            f.write(data)
        # simula catálogo da Fase 7: a entrada do v1 existia com signed=False
        catalog = self.store._catalog()
        catalog[old] = {"title": "antigo", "timestamp": "2026-01-01T00:00:00Z", "signed": False, "tags": []}
        self.store._write_catalog(catalog)
        self.store.reindex(only_missing=True)
        self.assertEqual(self.store.hashes(), {good})
        self.assertNotIn(old, self.store._catalog())
        self.assertTrue(os.path.isfile(os.path.join(self.store.root, "legacy_v1", old + ".json")))
        self.assertEqual([e["content_hash"] for e in self.store.list_entries()], [good])

    def test_reindex_keeps_corrupt_non_v1_files_in_place(self):
        junk = b"{isto nao e um pacote"
        h = content_hash(junk)
        path = os.path.join(self.store.objects_dir, h + ".json")
        with open(path, "wb") as f:
            f.write(junk)
        self.store.reindex()
        self.assertTrue(os.path.isfile(path))
        self.assertNotIn(h, self.store._catalog())

    def test_tampered_signed_file_is_rejected_by_the_store(self):
        package = pkg.build_package(sample_project(), self.ident)
        data = pkg.serialize(package)[0].replace(b'"title":"', b'"title":"X')
        with self.assertRaises(ShareError):
            self.store.put(data)


class ServiceSigningTests(ServiceCase):

    def test_publish_is_signed_and_searchable_as_signed(self):
        svc = self.service()
        res = svc.publish(sample_project(), title="Capa assinada", tags=["fina"])
        self.assertEqual(res["package"]["author_id"], svc.author_id)
        self.assertEqual(res["package"]["schema_version"], 2)
        self.assertEqual(pkg.publisher_key_of(res["package"]), svc.identity.public_bytes)
        rows = svc.search("assinada")["results"]
        self.assertEqual(len(rows), 1)
        self.assertIs(rows[0]["signed"], True)
        self.assertEqual(svc.import_package(res["hash"])["package"]["publisher_key"],
                         svc.identity.public_bytes.hex())

    def test_v1_package_is_refused_by_the_service_store(self):
        svc = self.service()
        with self.assertRaises(ShareError):
            svc.store.put(make_v1_bytes(svc.identity))
        self.assertEqual(svc.search("")["results"], [])


if __name__ == "__main__":
    unittest.main()
