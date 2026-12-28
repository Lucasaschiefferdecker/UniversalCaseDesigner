"""Arquivo único dos nós de referência (sharing/refnodes.py) — interface (ShareService) e terminal (headless)."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sharing import headless, refnodes  # noqa: E402
from sharing.errors import ShareError  # noqa: E402
from sharing.identity import NodeIdentity  # noqa: E402
from sharing.peercache import make_invite  # noqa: E402
from sharing.refnodes import (MAX_BOOTSTRAP, MAX_SEEDS, load_reference_nodes, parse_reference_data,  # noqa: E402
                              write_template)
from sharing.seeds import SeedList  # noqa: E402
from tests.test_seeds import ShareServiceFor  # noqa: E402,F401  (garante o mesmo ambiente dos testes de sementes)
from tests.test_service import make_service  # noqa: E402
from tests.test_transfer import fast_config, wait_for  # noqa: E402

A = "aa" * 32
B = "bb" * 32
C = "cc" * 32


def inv(nid, host="seed.example.org", port=47778):
    return make_invite(nid, host, port)


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        if isinstance(data, str):
            fh.write(data)
        else:
            json.dump(data, fh)
    return path


class ParseTests(unittest.TestCase):

    def test_all_entry_shapes_and_order(self):
        refs = parse_reference_data({
            "v": 1, "_comentario": "ignorado",
            "seeds": [inv(A),
                      {"invite": inv(B, "203.0.113.9", 5000), "note": "  João  "},
                      {"id": C, "host": "[2001:db8::1]", "port": 4000, "note": "x" * 200}],
            "bootstrap": ["198.51.100.7:47778", {"host": "boot.example.org", "port": 80}, "[2001:db8::2]:9"],
        })
        self.assertEqual(refs.errors, [])
        self.assertEqual([s[0] for s in refs.seeds], [A, B, C])                  # ordem do arquivo
        self.assertEqual(refs.seeds[1][3], "João")
        self.assertEqual(len(refs.seeds[2][3]), 80)
        self.assertEqual(refs.bootstrap, [("198.51.100.7", 47778), ("boot.example.org", 80), ("2001:db8::2", 9)])

    def test_enabled_false_is_skipped_silently(self):
        refs = parse_reference_data({"seeds": [{"invite": inv(A), "enabled": False}, inv(B)],
                                     "bootstrap": [{"host": "h.org", "port": 1, "enabled": False}]})
        self.assertEqual([s[0] for s in refs.seeds], [B])
        self.assertEqual((refs.bootstrap, refs.errors), ([], []))

    def test_bad_entries_are_reported_and_the_rest_survives(self):
        refs = parse_reference_data({
            "seeds": ["lixo", inv(A), {"invite": 5}, {"id": "zz", "host": "h", "port": 1}, 42, inv(A),
                      {"invite": inv(B), "enabled": "sim"}],
            "bootstrap": ["sem-porta", "x:99999", inv(A), {"host": "h.org", "port": True}, "ok.example.org:5"],
            "extra": 1, "_ok": 2})
        self.assertEqual([s[0] for s in refs.seeds], [A])
        self.assertEqual(refs.bootstrap, [("ok.example.org", 5)])
        text = "\n".join(refs.errors)
        self.assertIn("seeds nº 1", text)
        self.assertIn("seeds nº 6: id repetido", text)
        self.assertIn("bootstrap nº 1", text)
        self.assertIn("chave desconhecida", text)
        self.assertNotIn("_ok", text)                                            # comentário não é erro
        self.assertEqual(len(refs.errors), 11)

    def test_wrong_top_level_shapes(self):
        self.assertTrue(parse_reference_data([]).errors)
        self.assertTrue(parse_reference_data({"seeds": "ucd://x"}).errors)
        self.assertEqual(parse_reference_data({"seeds": None}).seeds, [])        # erro, mas sem derrubar
        self.assertTrue(parse_reference_data({"seeds": None}).errors)

    def test_limits(self):
        many = [inv(f"{i:064x}") for i in range(MAX_SEEDS + 5)]
        boots = [f"h{i}.example.org:{1000 + i}" for i in range(MAX_BOOTSTRAP + 3)]
        refs = parse_reference_data({"seeds": many, "bootstrap": boots})
        self.assertEqual((len(refs.seeds), len(refs.bootstrap)), (MAX_SEEDS, MAX_BOOTSTRAP))
        self.assertEqual(len([e for e in refs.errors if "limite" in e]), 2)


class FileTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "reference_nodes.json")

    def test_missing_empty_and_corrupt_never_raise(self):
        refs = load_reference_nodes(self.path)
        self.assertEqual((refs.exists, len(refs), refs.errors), (False, 0, []))
        write_json(self.path, "   \n")
        refs = load_reference_nodes(self.path)
        self.assertEqual((refs.exists, len(refs), refs.errors), (True, 0, []))
        write_json(self.path, "{ não é json")
        refs = load_reference_nodes(self.path)
        self.assertTrue(refs.exists)
        self.assertIn("malformado", refs.errors[0])
        with open(self.path, "wb") as fh:
            fh.write(b"\xff\xfe\x00bad")
        self.assertTrue(load_reference_nodes(self.path).errors)
        self.assertEqual(len(load_reference_nodes(None)), 0)

    def test_huge_file_is_refused(self):
        write_json(self.path, " " * (refnodes.MAX_FILE_BYTES + 1))
        refs = load_reference_nodes(self.path)
        self.assertEqual(len(refs), 0)
        self.assertIn("grande demais", refs.errors[0])

    def test_utf8_bom_is_accepted(self):
        with open(self.path, "wb") as fh:
            fh.write(b"\xef\xbb\xbf" + json.dumps({"seeds": [inv(A)]}).encode())
        self.assertEqual(len(load_reference_nodes(self.path).seeds), 1)

    def test_template_is_valid_empty_and_never_overwrites(self):
        self.assertTrue(write_template(self.path))
        refs = load_reference_nodes(self.path)
        self.assertEqual((refs.exists, len(refs), refs.errors), (True, 0, []))
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(" ")
        self.assertFalse(write_template(self.path))

    def test_shipped_file_is_valid(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        refs = load_reference_nodes(os.path.join(root, refnodes.REFERENCE_FILENAME))
        self.assertTrue(refs.exists)
        self.assertEqual(refs.errors, [])

    def test_find_reference_file_order(self):
        cfg_dir = os.path.join(self.tmp.name, "cfg")
        os.makedirs(cfg_dir)
        self.assertEqual(refnodes.find_reference_file("/x/y.json", cfg_dir), "/x/y.json")
        self.assertEqual(refnodes.find_reference_file(None, cfg_dir), refnodes.program_reference_file())
        mine = write_json(os.path.join(cfg_dir, refnodes.REFERENCE_FILENAME), {})
        self.assertEqual(refnodes.find_reference_file(None, cfg_dir), mine)

    def test_cli(self):
        self.assertEqual(refnodes.main([self.path]), 2)                           # não existe
        self.assertEqual(refnodes.main(["--init", self.path]), 0)
        self.assertEqual(refnodes.main(["--init", self.path]), 2)                 # já existe
        self.assertEqual(refnodes.main([self.path]), 0)
        write_json(self.path, {"seeds": ["lixo"]})
        self.assertEqual(refnodes.main([self.path]), 1)
        self.assertEqual(refnodes.main(["--nada"]), 2)


class SeedListBuiltinTests(unittest.TestCase):

    def test_builtin_with_notes_and_replacement(self):
        s = SeedList(None, builtin=[(inv(A), "Maria"), inv(B), (inv(C), ""), ("lixo", "x")])
        rows = {r["id"]: r for r in s.details()}
        self.assertEqual([r["id"] for r in s.details()], [A, B, C])
        self.assertEqual((rows[A]["note"], rows[B]["note"], rows[C]["note"]), ("Maria", "embutida", "embutida"))
        self.assertTrue(all(r["builtin"] for r in rows.values()))
        s.set_builtin([(inv(B), "só B")])
        self.assertEqual([(r["id"], r["note"]) for r in s.details()], [(B, "só B")])
        self.assertFalse(s.remove(B))                                             # embutida não se remove


class ServiceTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ref_path = os.path.join(self.tmp.name, "reference_nodes.json")

    def service(self, name="a", **kw):
        kw.setdefault("node_config_factory", fast_config)
        svc = make_service(self.tmp.name, name, reference_file=self.ref_path, **kw)
        self.addCleanup(svc.shutdown)
        return svc

    def test_without_a_file_nothing_changes(self):
        svc = self.service()
        info = svc.reference_info()
        self.assertEqual((info["exists"], info["seeds"], info["bootstrap"], info["errors"]), (False, [], [], []))

    def test_file_seeds_become_builtin_and_reach_the_node(self):
        write_json(self.ref_path, {"seeds": [{"invite": inv(A, "203.0.113.1", 7000), "note": "Maria"}],
                                   "bootstrap": ["203.0.113.2:7001"]})
        svc = self.service()
        rows = svc.seed_rows()
        self.assertEqual((rows[0]["id"], rows[0]["builtin"], rows[0]["note"]), (A, True, "Maria"))
        self.assertFalse(svc.remove_seed(A))
        svc.start_network()
        self.assertEqual(svc.node.addr_book[A]["src"], "seed")
        self.assertTrue(any(e["src"] == "bootstrap" and e["host"] == "203.0.113.2" and e["port"] == 7001
                            for e in svc.node.addr_book.values()))
        self.assertEqual(svc.node._ref_nodes[0][0], A)                           # varredura: ordem do arquivo

    def test_user_seeds_come_after_file_seeds(self):
        write_json(self.ref_path, {"seeds": [inv(B)]})
        svc = self.service()
        svc.add_seeds(inv(A))
        self.assertEqual([r["id"] for r in svc.seed_rows()], [B, A])
        self.assertEqual([r["builtin"] for r in svc.seed_rows()], [True, False])

    def test_editing_the_file_and_restarting_the_network_applies_it(self):
        write_json(self.ref_path, {"seeds": [inv(A, "203.0.113.1", 7000)]})
        svc = self.service()
        svc.start_network()
        self.assertIn(A, svc.node.addr_book)
        svc.stop_network()
        write_json(self.ref_path, {"seeds": [inv(B, "203.0.113.5", 7005)]})
        svc.start_network()
        self.assertIn(B, svc.node.addr_book)
        self.assertNotIn(A, svc.node.addr_book)

    def test_reload_while_running_reaches_the_current_node(self):
        svc = self.service()
        svc.start_network()
        write_json(self.ref_path, {"seeds": [inv(C, "203.0.113.9", 7009)], "bootstrap": ["203.0.113.10:7010"]})
        info = svc.reload_references()
        self.assertEqual([r["id"] for r in info["seeds"]], [C])
        self.assertTrue(wait_for(lambda: C in svc.node.addr_book, 5))
        self.assertTrue(wait_for(lambda: any(e["host"] == "203.0.113.10" for e in svc.node.addr_book.values()), 5))

    def test_broken_file_does_not_stop_the_service(self):
        write_json(self.ref_path, "{ quebrado")
        svc = self.service()
        svc.start_network()
        info = svc.reference_info()
        self.assertTrue(info["exists"])
        self.assertTrue(info["errors"])
        self.assertEqual(info["seeds"], [])

    def test_create_reference_file(self):
        svc = self.service()
        self.assertEqual(svc.create_reference_file(), self.ref_path)
        self.assertTrue(os.path.isfile(self.ref_path))
        self.assertTrue(svc.reload_references()["exists"])
        bare = make_service(self.tmp.name, "sem-arquivo", node_config_factory=fast_config)
        self.addCleanup(bare.shutdown)
        with self.assertRaises(ShareError):
            bare.create_reference_file()


class HeadlessTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def cfg(self, **net):
        net.setdefault("listen_port", 0)
        return headless.validate_config({"data_dir": os.path.join(self.tmp.name, "dados"), "network": net,
                                         "logging": {"file": None, "console": False}})

    def test_example_config_declares_the_key(self):
        self.assertIn("reference_file", headless.example_config()["network"])
        self.assertIsNone(self.cfg()["network"]["reference_file"])
        with self.assertRaises(headless.ConfigError):
            self.cfg(reference_file=5)

    def test_path_resolution(self):
        base = self.tmp.name
        self.assertEqual(headless.reference_file_path(self.cfg(), base), refnodes.program_reference_file())
        mine = write_json(os.path.join(base, "reference_nodes.json"), {})
        self.assertEqual(headless.reference_file_path(self.cfg(), base), mine)
        self.assertEqual(headless.reference_file_path(self.cfg(reference_file="sub/x.json"), base),
                         os.path.normpath(os.path.join(base, "sub", "x.json")))

    def test_check_references(self):
        base = self.tmp.name
        _, refs, problems = headless.check_references(self.cfg(), base)           # padrão ausente: normal
        self.assertEqual(problems, [])
        _, _, problems = headless.check_references(self.cfg(reference_file="faltando.json"), base)
        self.assertIn("não encontrado", problems[0])
        write_json(os.path.join(base, "ok.json"), {"seeds": [inv(A)]})
        _, refs, problems = headless.check_references(self.cfg(reference_file="ok.json"), base)
        self.assertEqual((len(refs.seeds), problems), (1, []))
        write_json(os.path.join(base, "ruim.json"), {"seeds": ["lixo"]})
        self.assertTrue(headless.check_references(self.cfg(reference_file="ruim.json"), base)[2])

    def test_server_node_gets_file_and_config_seeds(self):
        base = self.tmp.name
        write_json(os.path.join(base, "reference_nodes.json"),
                   {"seeds": [inv(A, "203.0.113.1", 7000)], "bootstrap": ["203.0.113.2:7001"]})
        service = headless.build_service(self.cfg(seeds=[inv(B, "203.0.113.3", 7002)]), base)
        self.addCleanup(service.shutdown)
        ids = [e[0] for e in service.node.config.seeds]
        self.assertEqual(sorted(ids), sorted([A, B]))
        self.assertIn(("203.0.113.2", 7001), service.node.config.topology.bootstrap)
        self.assertEqual(service.reference_info()["seeds"][0]["id"], A)

    def test_main_check_exit_codes(self):
        base = self.tmp.name
        conf = write_json(os.path.join(base, "server_config.json"), {"network": {"listen_port": 0}})
        self.assertEqual(headless.main(["--check", "-c", conf]), headless.EXIT_OK)
        write_json(os.path.join(base, "reference_nodes.json"), {"seeds": ["lixo"]})
        self.assertEqual(headless.main(["--check", "-c", conf]), headless.EXIT_CONFIG)


if __name__ == "__main__":
    unittest.main()
