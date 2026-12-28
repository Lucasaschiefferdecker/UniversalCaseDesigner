import copy
import json
import os
import tempfile
import unittest
import uuid

from tests.fakes import TINY_PNG_B64
from project.migrations import CURRENT_FORMAT_VERSION
from sharing import package as pkg
from sharing.errors import ShareError
from sharing.identity import NodeIdentity, load_or_create_author_id
from sharing.ids import content_hash
from sharing.store import ContentStore


def sample_project():
    return {
        "format_version": CURRENT_FORMAT_VERSION,
        "name": "Samsung A08", "brand": "Samsung", "model": "A08",
        "description": "teste", "unit": "pixel",
        "device": {"altura_mm": 162.0, "largura_mm": 77.3, "espessura_mm": 8.0, "raio_canto_mm": 9.3},
        "current_face": "Traseira", "image_transforms": {},
        "images": {"Traseira": TINY_PNG_B64},
        "faces": {
            "Traseira": [{"id": str(uuid.uuid4()), "tipo": "circle", "x": 1, "y": 2, "raio": 5}],
            "Inferior": [], "Superior": [], "Esquerda": [], "Direita": [],
        },
    }


class SharingTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.author = load_or_create_author_id(os.path.join(self.tmp.name, "id"))
        self.ident = NodeIdentity.generate()
        self.store = ContentStore(os.path.join(self.tmp.name, "store"))

    def make(self, **kw):
        return pkg.build_package(sample_project(), self.ident, **kw)

    def test_author_id_is_stable(self):
        again = load_or_create_author_id(os.path.join(self.tmp.name, "id"))
        self.assertEqual(self.author, again)

    def test_images_stripped_by_default(self):
        self.assertEqual(self.make()["project"]["images"], {})
        self.assertTrue(self.make(include_images=True)["project"]["images"])

    def test_canonical_hash_is_deterministic(self):
        p = self.make()
        shuffled = json.loads(json.dumps(p))
        _, h1 = pkg.serialize(p)
        _, h2 = pkg.serialize(dict(reversed(list(shuffled.items()))))
        self.assertEqual(h1, h2)

    def test_tampered_bytes_rejected(self):
        data, h = pkg.serialize(self.make())
        with self.assertRaises(ShareError):
            pkg.parse(data.replace(b"Samsung", b"Hackeado", 1), h)

    def test_invalid_json_and_wrong_schema(self):
        with self.assertRaises(ShareError):
            pkg.parse(b"{nao json")
        bad = self.make()
        bad["schema"] = "outro"
        with self.assertRaises(ShareError):
            pkg.validate_package_dict(bad)

    def test_future_schema_version_asks_for_update(self):
        bad = self.make()
        bad["schema_version"] = 99
        with self.assertRaises(ShareError) as ctx:
            pkg.validate_package_dict(bad)
        self.assertIn("atualize", str(ctx.exception))

    def test_absurd_device_rejected(self):
        proj = sample_project()
        proj["device"]["altura_mm"] = -5
        with self.assertRaises(ShareError):
            pkg.build_package(proj, self.ident)

    def test_relation_rules(self):
        with self.assertRaises(ShareError):
            self.make(relation="fix")  # sem parent
        with self.assertRaises(ShareError):
            self.make(parent_version=str(uuid.uuid4()))  # original com pai

    def test_store_dedup_and_roundtrip(self):
        data, h = pkg.serialize(self.make())
        self.assertEqual(self.store.put(data, h), h)
        self.assertEqual(self.store.put(data, h), h)
        self.assertEqual(len(self.store.list_entries()), 1)
        self.assertEqual(self.store.get_package(h)["brand"], "Samsung")

    def test_store_detects_disk_corruption(self):
        data, h = pkg.serialize(self.make())
        self.store.put(data, h)
        path = os.path.join(self.store.objects_dir, h + ".json")
        with open(path, "ab") as f:
            f.write(b" ")
        with self.assertRaises(ShareError):
            self.store.get_bytes(h)

    def test_store_rejects_wrong_expected_hash(self):
        data, _ = pkg.serialize(self.make())
        with self.assertRaises(ShareError):
            self.store.put(data, content_hash(b"outro"))

    def test_lineage_original_fix_derivative(self):
        orig = self.make()
        d0, _ = pkg.serialize(orig)
        self.store.put(d0)
        fix = pkg.build_package(sample_project(), self.ident, project_id=orig["project_id"],
                                parent_version=orig["version_id"], relation="fix")
        d1, _ = pkg.serialize(fix)
        self.store.put(d1)
        chain = self.store.lineage(fix["version_id"])
        self.assertEqual([c["relation"] for c in chain], ["fix", "original"])
        self.assertEqual(len(self.store.history_of(orig["project_id"])), 2)


if __name__ == "__main__":
    unittest.main()
