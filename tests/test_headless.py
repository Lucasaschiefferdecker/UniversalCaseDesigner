"""Fase 23: servidor P2P sem interface (`main_terminal.py` / `sharing/headless.py`)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

from sharing import headless
from sharing.headless import ConfigError, ServerHost, load_config, validate_config
from sharing.identity import NodeIdentity
from sharing.node import Node
from tests.test_node import fast_config, wait_for

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def cfg_for(tmp, **net):
    network = {"listen_port": 0, "discovery": False, "allow_private_addresses": True}
    network.update(net)
    return validate_config({"data_dir": os.path.join(tmp, "dados"), "network": network,
                            "nat": {"auto_hole_punch": False}, "logging": {"file": None, "console": False},
                            "status_interval_seconds": 0, "retry": {"min_seconds": 0.2, "max_seconds": 0.5}})


class ConfigTests(unittest.TestCase):
    def test_defaults_are_complete_and_example_is_valid(self):
        cfg = validate_config({})
        self.assertEqual(cfg["network"]["listen_port"], 47778)
        self.assertTrue(cfg["network"]["prefer_ipv6"])
        self.assertIsNone(cfg["network"]["listen_host"])           # pilha dupla
        validate_config(headless.example_config())                  # o exemplo distribuído tem de passar

    def test_typos_and_wrong_types_are_refused_not_ignored(self):
        for bad, needle in (({"netwrok": {}}, "netwrok"),
                            ({"network": {"listen_prot": 1}}, "listen_prot"),
                            ({"network": {"listen_port": "47778"}}, "listen_port"),
                            ({"network": {"listen_port": 70000}}, "listen_port"),
                            ({"network": {"prefer_ipv6": 1}}, "prefer_ipv6"),
                            ({"logging": {"level": "FALAR"}}, "level"),
                            ({"resources": {"max_store": 1}}, "max_store"),
                            ({"resources": {"auto_evict": 1}}, "auto_evict"),
                            ({"advanced": {"nada": {}}}, "nada"),
                            ({"advanced": {"node": {"max_peerz": 3}}}, "max_peerz"),
                            ({"advanced": {"node": {"max_peers": "muitos"}}}, "max_peers"),
                            ({"advanced": {"node": {"listen_host": "x"}}}, "listen_host"),
                            ({"retry": {"min_seconds": 10, "max_seconds": 1}}, "retry"),
                            ([], "objeto")):
            with self.assertRaises(ConfigError, msg=str(bad)) as ctx:
                validate_config(bad)
            self.assertIn(needle, str(ctx.exception))

    def test_comments_are_ignored_everywhere(self):
        cfg = validate_config({"_c": 1, "network": {"_c": "x", "listen_port": 5000}, "resources": {"_c": 1}})
        self.assertEqual(cfg["network"]["listen_port"], 5000)

    def test_advertise_accepts_public_ip_literals_only(self):
        cfg = validate_config({"network": {"advertise": ["8.8.8.8:47778", "[2606:4700::1111]:4000", "2606:4700::1112"]}})
        self.assertEqual(cfg["_advertise"], [("8.8.8.8", 47778), ("2606:4700::1111", 4000), ("2606:4700::1112", 47778)])
        for bad in ("exemplo.com:47778", "127.0.0.1:47778", "10.0.0.5:47778", "2002:7f00:1::1", "[::1]:5", "8.8.8.8:0"):
            with self.assertRaises(ConfigError, msg=bad):
                validate_config({"network": {"advertise": [bad]}})

    def test_seeds_and_peers_parse_invites_and_ipv6(self):
        nid = "ab" * 32
        cfg = validate_config({"network": {
            "seeds": [f"ucd://[2606:4700::1111]:47778/{nid}"],
            "peers": ["1.2.3.4:5000", "[2606:4700::1]:5001", f"ucd://8.8.8.8:5002/{nid}", "host.exemplo:5003"]}})
        self.assertEqual(cfg["_seeds"], [(nid, "2606:4700::1111", 47778)])
        self.assertEqual(cfg["_peers"], [("1.2.3.4", 5000, None), ("2606:4700::1", 5001, None),
                                         ("8.8.8.8", 5002, nid), ("host.exemplo", 5003, None)])
        for bad in ("2606:4700::1:5000", "ucd://x/y", "semporta"):
            with self.assertRaises(ConfigError, msg=bad):
                validate_config({"network": {"peers": [bad]}})

    def test_load_json_and_toml_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            pj = os.path.join(tmp, "a.json")
            with open(pj, "w", encoding="utf-8") as f:
                json.dump({"network": {"listen_port": 5001}}, f)
            cfg, base = load_config(pj)
            self.assertEqual((cfg["network"]["listen_port"], base), (5001, os.path.abspath(tmp)))
            pt = os.path.join(tmp, "a.toml")
            with open(pt, "w", encoding="utf-8") as f:
                f.write('[network]\nlisten_port = 5002\nadvertise = ["8.8.8.8:5002"]\n')
            self.assertEqual(load_config(pt)[0]["network"]["listen_port"], 5002)
            bad = os.path.join(tmp, "b.json")
            with open(bad, "w", encoding="utf-8") as f:
                f.write("{ nao é json")
            for path in (bad, os.path.join(tmp, "nao_existe.json")):
                with self.assertRaises(ConfigError):
                    load_config(path)


class ServerRunTests(unittest.TestCase):
    def _tmp(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)         # registrado ANTES do `request_stop`: roda depois dele
        return tmp

    def _start(self, tmp, **net):
        host = ServerHost(cfg_for(tmp, **net), tmp)
        box = {}
        t = threading.Thread(target=lambda: box.setdefault("code", host.run()), daemon=True)
        t.start()
        self.addCleanup(lambda: (host.request_stop(), t.join(20)))
        self.assertTrue(host.ready.wait(20), "o servidor não subiu")
        return host, t, box

    def test_server_accepts_a_client_node_and_stops_cleanly(self):
        if True:
            tmp = self._tmp()
            host, t, box = self._start(tmp, advertise=["8.8.8.8:47778"])
            node = host.service.node
            self.assertTrue(node.running)
            self.assertIn(("8.8.8.8", 47778), node.own_addresses())      # endereço declarado vale sem quórum
            self.assertTrue(host.invites()[0].startswith("ucd://8.8.8.8:47778/"))
            client = Node(NodeIdentity.generate(), fast_config(allow_private_addresses=True))
            client.start()
            self.addCleanup(client.stop)
            client.connect("127.0.0.1", node.tcp_port, node.node_id)
            self.assertTrue(wait_for(lambda: len(node.peers()) == 1, timeout=15))
            self.assertIn("vizinhos=1/", host.status_line())
            host.request_stop("teste")
            t.join(20)
            self.assertFalse(t.is_alive())
            self.assertEqual(box["code"], headless.EXIT_OK)

    def test_second_server_on_the_same_data_dir_is_refused(self):
        if True:
            tmp = self._tmp()
            self._start(tmp)
            other = ServerHost(cfg_for(tmp), tmp)
            self.assertEqual(other.run(), headless.EXIT_BUSY)

    def test_dead_node_is_restarted_by_the_watchdog(self):
        if True:
            tmp = self._tmp()
            host, _t, _box = self._start(tmp)
            old = host.service.node
            old.stop()                                    # simula o nó morrendo por baixo do servidor
            self.assertFalse(old.running)
            host.ready.clear()
            self.assertTrue(host.ready.wait(20), "o servidor não religou o nó")
            self.assertTrue(host.service.node.running)
            self.assertIsNot(host.service.node, old)

    def test_config_values_reach_the_node(self):
        if True:
            tmp = self._tmp()
            cfg = cfg_for(tmp)
            cfg["advanced"] = {"node": {"max_transfer_links": 7}, "transfer": {"max_uploads_per_peer": 3}}
            cfg["resources"] = {"max_uploads": 6}
            cfg["relay"]["offer_relay"] = False
            host = ServerHost(cfg, tmp)
            svc = headless.build_service(cfg, tmp)
            self.addCleanup(svc.shutdown)
            nc = svc._fresh_node_config()
            self.assertEqual(nc.max_transfer_links, 7)
            self.assertEqual(nc.transfer.max_uploads_per_peer, 3)
            self.assertFalse(svc.settings.offer_relay)
            self.assertEqual(svc.resource_limits()["max_uploads"], 6)
            self.assertFalse(nc.discovery)
            self.assertTrue(host.cfg["network"]["prefer_ipv6"])


class CommandLineTests(unittest.TestCase):
    def _run(self, *args):
        return subprocess.run([sys.executable, os.path.join(ROOT, "main_terminal.py"), *args],
                              capture_output=True, text=True, timeout=60, cwd=ROOT)

    def test_example_check_and_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "s.json")
            self.assertEqual(self._run("--write-example", path).returncode, 0)
            self.assertEqual(self._run("--write-example", path).returncode, headless.EXIT_CONFIG)   # não sobrescreve
            self.assertEqual(self._run("--check", "-c", path).returncode, 0)
            with open(path, "w", encoding="utf-8") as f:
                f.write('{"network": {"listen_prot": 1}}')
            r = self._run("--check", "-c", path)
            self.assertEqual(r.returncode, headless.EXIT_CONFIG)
            self.assertIn("listen_prot", r.stderr)
            r = self._run("--check", "-c", os.path.join(tmp, "nada.json"))
            self.assertEqual(r.returncode, headless.EXIT_CONFIG)
            self.assertIn("--write-example", r.stderr)

    def test_show_id_prints_invite_for_advertised_address(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "s.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"data_dir": "d", "network": {"advertise": ["[2606:4700::1111]:47778"]}}, f)
            out = self._run("--show-id", "-c", path)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn("convite:  ucd://[2606:4700::1111]:47778/", out.stdout)
            again = self._run("--show-id", "-c", path)
            self.assertEqual(out.stdout, again.stdout)           # a identidade persiste na pasta de dados

    def test_entry_point_does_not_import_qt(self):
        code = ("import sys; sys.modules['PySide6']=None; sys.argv=['x','--check','-c','/nonexistent'];"
                "import runpy; runpy.run_path('main_terminal.py', run_name='not_main'); print('ok')")
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
