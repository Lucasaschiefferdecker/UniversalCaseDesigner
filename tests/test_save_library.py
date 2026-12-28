import os
import tempfile
import time
import unittest

from project.save_library import SaveLibrary, SAVE_MODE_DEFAULT, sanitize_filename


def touch(path, text="{}"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


class SaveLibraryTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.lib = SaveLibrary(os.path.join(self.root, "cfg"))
        self.default_dir = os.path.join(self.root, "padrao")
        self.lib.update_settings(default_save_dir=self.default_dir)

    def test_saved_project_is_listed(self):
        p = os.path.join(self.root, "x", "A.ucdproj")
        touch(p)
        self.lib.register_save(p, "A")
        items = self.lib.recent_projects()
        self.assertEqual([i["name"] for i in items], ["A"])
        self.assertTrue(items[0]["exists"])

    def test_default_dir_is_scanned_even_without_index(self):
        touch(os.path.join(self.default_dir, "B.ucdproj"))
        self.assertEqual([i["name"] for i in self.lib.recent_projects()], ["B"])

    def test_no_duplicates_between_index_and_scan(self):
        p = os.path.join(self.default_dir, "C.ucdproj")
        touch(p)
        self.lib.register_save(p, "C")
        self.assertEqual(len(self.lib.recent_projects()), 1)

    def test_missing_file_flagged_not_crashing(self):
        p = os.path.join(self.root, "gone.ucdproj")
        self.lib.register_open(p, "gone")
        item = self.lib.recent_projects()[0]
        self.assertFalse(item["exists"])

    def test_remove_entry_keeps_file(self):
        p = os.path.join(self.root, "k.ucdproj")
        touch(p)
        self.lib.register_save(p, "k")
        self.lib.remove_entry(p)
        self.assertEqual(self.lib.recent_projects(), [])
        self.assertTrue(os.path.exists(p))

    def test_settings_roundtrip_and_invalid_mode(self):
        self.lib.update_settings(save_mode=SAVE_MODE_DEFAULT)
        self.assertEqual(self.lib.save_mode(), SAVE_MODE_DEFAULT)
        self.lib.update_settings(save_mode="lixo")
        self.assertEqual(self.lib.save_mode(), "ask")

    def test_unique_path_in_default_dir(self):
        first = self.lib.unique_path_in_default_dir("Meu/Projeto?")
        touch(first)
        second = self.lib.unique_path_in_default_dir("Meu/Projeto?")
        self.assertNotEqual(first, second)
        self.assertTrue(second.endswith("(2).ucdproj"))
        self.assertEqual(sanitize_filename("a/b"), "a_b")

    def test_snapshots_listed_and_restored_as_copy(self):
        proj = os.path.join(self.root, "w", "Capa.ucdproj")
        touch(proj, "atual")
        b = os.path.join(self.root, "w", "backup")
        touch(os.path.join(b, "Capa_20260101_100000.ucdproj"), "v1")
        touch(os.path.join(b, "Capa_20260102_100000_2.ucdproj"), "v2")
        touch(os.path.join(b, "Capa2_20260103_100000.ucdproj"), "outro projeto")
        snaps = self.lib.list_snapshots(proj)
        self.assertEqual(len(snaps), 2)
        self.assertTrue(snaps[0]["time"] > snaps[1]["time"])
        copy_path = self.lib.restore_snapshot_as_copy(snaps[1]["path"], proj)
        with open(copy_path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "v1")
        with open(proj, encoding="utf-8") as f:
            self.assertEqual(f.read(), "atual")  # nunca sobrescreve


if __name__ == "__main__":
    unittest.main()
