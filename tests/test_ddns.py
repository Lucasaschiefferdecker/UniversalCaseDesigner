"""Fase 28 — nós de referência por NOME DDNS: re-resolução a cada discagem, proteção contra DNS apontando para a
rede interna, nome preservado no livro de endereços, avisos/conferência do arquivo e convite do operador."""

import asyncio
import io
import json
import logging
import os
import socket
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sharing import headless, netaddr, refnodes  # noqa: E402
from sharing.identity import NodeIdentity  # noqa: E402
from sharing.node import Node  # noqa: E402
from sharing.peercache import make_invite  # noqa: E402
from sharing.refnodes import is_ddns_name, parse_reference_data, resolve_report  # noqa: E402
from tests.test_node import fast_config, wait_for  # noqa: E402

A = "aa" * 32
B = "bb" * 32
PUB = "93.184.216.34"          # endereço global qualquer (os de documentação 203.0.113.x não contam como públicos)


class FakeDns:
    """Substitui socket.getaddrinfo: nomes de teste -> IP que o teste pode trocar a qualquer momento."""

    def __init__(self, table):
        self.table = dict(table)
        self.real = socket.getaddrinfo
        self.calls = []

    def __call__(self, host, port, *args, **kw):
        if isinstance(host, str) and host in self.table:
            self.calls.append(host)
            ip = self.table[host]
            if ip is None:
                raise socket.gaierror(socket.EAI_NONAME, "nome não encontrado")
            fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
            return [(fam, socket.SOCK_STREAM, 6, "", (ip, port))]
        return self.real(host, port, *args, **kw)


class FileWarningTests(unittest.TestCase):
    def test_ddns_name_has_no_warning(self):
        refs = parse_reference_data({"seeds": [f"ucd://no.duckdns.org:47778/{A}"], "bootstrap": ["no2.example.org:47778"]})
        self.assertEqual((refs.errors, refs.warnings), ([], []))
        self.assertEqual(refs.hosts(), ["no.duckdns.org", "no2.example.org"])

    def test_fixed_ip_is_used_but_warned(self):
        refs = parse_reference_data({"seeds": [f"ucd://203.0.113.10:47778/{A}", f"ucd://[2001:db8::1]:47778/{B}"],
                                     "bootstrap": ["198.51.100.7:47778"]})
        self.assertEqual(len(refs.seeds), 2)
        self.assertEqual(len(refs.bootstrap), 1)
        self.assertEqual(refs.errors, [])
        self.assertEqual(len(refs.warnings), 3)
        self.assertTrue(all("DDNS" in w for w in refs.warnings))
        self.assertIn("seeds nº 1", refs.warnings[0])

    def test_disabled_and_invalid_entries_do_not_warn(self):
        refs = parse_reference_data({"seeds": [{"invite": f"ucd://203.0.113.10:47778/{A}", "enabled": False}, "lixo"]})
        self.assertEqual(refs.warnings, [])
        self.assertEqual(len(refs.errors), 1)

    def test_is_ddns_name(self):
        self.assertTrue(is_ddns_name("no.duckdns.org"))
        self.assertFalse(is_ddns_name("203.0.113.10"))
        self.assertFalse(is_ddns_name("2001:db8::1"))
        self.assertFalse(is_ddns_name(""))

    def test_name_is_stored_in_lowercase(self):
        refs = parse_reference_data({"seeds": [f"ucd://No.DuckDNS.Org:47778/{A}"]})
        self.assertEqual(refs.seeds[0][1], "no.duckdns.org")

    def test_template_mentions_ddns_and_stays_empty(self):
        doc = refnodes.template_document()
        self.assertIn("DDNS", doc["_comentario_seeds"])
        self.assertEqual((doc["seeds"], doc["bootstrap"]), ([], []))


class ResolveReportTests(unittest.TestCase):
    def refs(self):
        return parse_reference_data({"seeds": [f"ucd://ok.example.org:1/{A}", f"ucd://caiu.example.org:1/{B}"],
                                     "bootstrap": ["lan.example.org:47778", "198.51.100.7:47778"]})

    def test_report_flags_dead_and_non_public_names_and_skips_literals(self):
        table = {"ok.example.org": [PUB], "lan.example.org": ["192.168.1.5"]}

        async def fake(host):
            if host not in table:
                raise socket.gaierror(socket.EAI_NONAME, "nome não encontrado")
            return table[host]

        rows = {h: (ips, problem) for h, ips, problem in resolve_report(self.refs(), resolver=fake)}
        self.assertEqual(set(rows), {"ok.example.org", "caiu.example.org", "lan.example.org"})   # o IP literal não entra
        self.assertEqual(rows["ok.example.org"], ([PUB], None))
        self.assertIsNone(rows["ok.example.org"][1])
        self.assertIn("não resolve", rows["caiu.example.org"][1])
        self.assertIn("não público", rows["lan.example.org"][1])

    def test_cli_resolve_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "reference_nodes.json")
            with open(path, "w") as fh:
                json.dump({"seeds": [f"ucd://ok.example.org:47778/{A}"]}, fh)
            for ips, expected in (([PUB], 0), ([], 1)):
                async def fake(host, port=0, timeout=5.0, _ips=ips):
                    if not _ips:
                        raise socket.gaierror(socket.EAI_NONAME, "x")
                    return _ips
                out, err = io.StringIO(), io.StringIO()
                with mock.patch.object(refnodes, "resolve_host", fake), redirect_stdout(out), redirect_stderr(err):
                    code = refnodes.main(["--resolve", path])
                self.assertEqual(code, expected, err.getvalue())
                self.assertIn("DNS ok.example.org", out.getvalue())

    def test_cli_with_only_literals_says_so_and_warns(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "r.json")
            with open(path, "w") as fh:
                json.dump({"seeds": [f"ucd://203.0.113.10:47778/{A}"]}, fh)
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = refnodes.main(["--resolve", path])
            self.assertEqual(code, 0)                                   # aviso de IP fixo não reprova
            self.assertIn("IP fixo", err.getvalue())
            self.assertIn("nenhum nome DNS", out.getvalue())


class DialTests(unittest.IsolatedAsyncioTestCase):
    async def _server(self):
        async def serve(r, w):
            w.write(b"ok")
            await w.drain()
            w.close()
        srv = await asyncio.start_server(serve, "127.0.0.1", 0)
        self.addCleanup(srv.close)
        return srv.sockets[0].getsockname()[1]

    async def test_name_is_resolved_again_on_every_dial(self):
        port = await self._server()
        dns = FakeDns({"no.ddns.test": "127.0.0.2"})              # IP "velho": ninguém escuta lá
        with mock.patch("socket.getaddrinfo", dns):
            with self.assertRaises(OSError):
                await netaddr.open_connection_ipv6_first("no.ddns.test", port, 2.0)
            dns.table["no.ddns.test"] = "127.0.0.1"                # o operador mudou de IP; o DDNS atualizou
            r, w = await netaddr.open_connection_ipv6_first("no.ddns.test", port, 2.0)
            self.assertEqual(await r.readexactly(2), b"ok")
            w.close()
        self.assertEqual(len(dns.calls), 2)

    async def test_ip_change_is_logged(self):
        dns = FakeDns({"muda.ddns.test": "203.0.113.1"})
        netaddr._LAST_RESOLVED.pop("muda.ddns.test", None)
        with mock.patch("socket.getaddrinfo", dns):
            with self.assertLogs("ucd.sharing.netaddr", level="INFO") as cap:
                for ip in ("203.0.113.1", "203.0.113.1", "203.0.113.2"):
                    dns.table["muda.ddns.test"] = ip
                    with self.assertRaises((OSError, asyncio.TimeoutError)):
                        await netaddr.open_connection_ipv6_first("muda.ddns.test", 9, 0.3)
        changes = [m for m in cap.output if "mudou de endereço" in m]
        self.assertEqual(len(changes), 1)
        self.assertIn("203.0.113.1 -> 203.0.113.2", changes[0])

    async def test_name_pointing_to_private_address_is_refused_unless_allowed(self):
        port = await self._server()
        dns = FakeDns({"rebind.ddns.test": "127.0.0.1"})           # o DDNS (ou quem o controla) aponta para dentro
        with mock.patch("socket.getaddrinfo", dns):
            with self.assertRaises(OSError) as ctx:
                await netaddr.open_connection_ipv6_first("rebind.ddns.test", port, 2.0, allow_private=False)
            self.assertIn("sem endereço utilizável", str(ctx.exception))
            r, w = await netaddr.open_connection_ipv6_first("rebind.ddns.test", port, 2.0, allow_private=True)
            self.assertEqual(await r.readexactly(2), b"ok")
            w.close()

    async def test_literal_ip_is_not_filtered(self):
        port = await self._server()
        r, w = await netaddr.open_connection_ipv6_first("127.0.0.1", port, 2.0, allow_private=False)
        self.assertEqual(await r.readexactly(2), b"ok")
        w.close()

    async def test_resolve_host_orders_ipv6_first_and_passes_literals(self):
        def fake(host, port, *a, **k):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("203.0.113.1", port)),
                    (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::1", port, 0, 0)),
                    (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("203.0.113.1", port))]
        with mock.patch("socket.getaddrinfo", fake):
            self.assertEqual(await netaddr.resolve_host("x.ddns.test"), ["2001:db8::1", "203.0.113.1"])
        self.assertEqual(await netaddr.resolve_host("[2001:DB8::1]"), ["2001:db8::1"])


class NodeDdnsTests(unittest.TestCase):
    def make(self, **kw):
        node = Node(NodeIdentity.generate(), fast_config(**kw))
        node.start()
        self.addCleanup(node.stop)
        return node

    def test_seed_found_by_name_after_the_ip_changes(self):
        seed = self.make()
        dns = FakeDns({"semente.ddns.test": "127.0.0.2"})          # começa apontando para o lugar errado
        patcher = mock.patch("socket.getaddrinfo", dns)
        patcher.start()
        self.addCleanup(patcher.stop)
        client = self.make(seeds=[(seed.node_id, "semente.ddns.test", seed.tcp_port)])
        self.assertFalse(wait_for(lambda: client.peers(), 1.0))
        dns.table["semente.ddns.test"] = "127.0.0.1"               # DDNS atualizado; NENHUM arquivo foi editado
        self.assertTrue(wait_for(lambda: seed.node_id in {p["node_id"] for p in client.peers()}, 25))
        self.assertGreaterEqual(len(dns.calls), 2)

    def test_reference_name_survives_an_inbound_connection_from_its_ip(self):
        node = Node(NodeIdentity.generate(), fast_config())
        node.learn_address(A, "ref.ddns.test", 47778, "seed")
        node.learn_address(A, "203.0.113.50", 47778, "inbound")      # o IP visto agora NÃO apaga o nome
        node.learn_address(A, "203.0.113.51", 47778, "alt")
        self.assertEqual(node.addr_book[A]["host"], "ref.ddns.test")
        self.assertEqual(node.addr_book[A]["src"], "seed")
        node.learn_address(A, "ref2.ddns.test", 47778, "seed")        # recarregar o arquivo troca o nome
        self.assertEqual(node.addr_book[A]["host"], "ref2.ddns.test")
        node.learn_address(A, "ref3.ddns.test", 47778, "static")      # nome novo vindo de outra origem também vale
        self.assertEqual(node.addr_book[A]["host"], "ref3.ddns.test")

    def test_ip_reference_is_still_updated_by_new_observations(self):
        node = Node(NodeIdentity.generate(), fast_config())
        node.learn_address(B, "203.0.113.60", 47778, "seed")
        node.learn_address(B, "203.0.113.61", 47778, "inbound")
        self.assertEqual(node.addr_book[B]["host"], "203.0.113.61")   # só nome é "pegajoso"; IP segue o comportamento antigo


class OperatorConfigTests(unittest.TestCase):
    def cfg(self, **net):
        return headless.validate_config({"network": net})

    def test_ddns_name_normalised_and_defaults_to_listen_port(self):
        cfg = self.cfg(ddns_name=" Meu.DuckDNS.org. ", listen_port=47778)
        self.assertEqual(cfg["_ddns"], ("meu.duckdns.org", 47778))
        self.assertEqual(self.cfg(ddns_name="a.b.org", ddns_port=5000, listen_port=47778)["_ddns"], ("a.b.org", 5000))
        self.assertIsNone(self.cfg()["_ddns"])

    def test_bad_values_are_refused(self):
        for bad in ("203.0.113.9", "2001:db8::1", "semponto", "a b.org", "x" * 300 + ".org"):
            with self.assertRaises(headless.ConfigError, msg=bad):
                self.cfg(ddns_name=bad, listen_port=47778)
        with self.assertRaises(headless.ConfigError):                   # sem porta nenhuma não há convite possível
            self.cfg(ddns_name="no.duckdns.org", listen_port=0)

    def test_advertise_still_refuses_names(self):
        with self.assertRaises(headless.ConfigError):
            self.cfg(advertise=["no.duckdns.org:47778"])

    def test_invite_uses_the_name_first(self):
        cfg = self.cfg(ddns_name="no.duckdns.org", listen_port=47778)
        host = headless.ServerHost.__new__(headless.ServerHost)
        host.cfg = cfg
        node = mock.Mock(node_id=A, tcp_port=47778)
        node.own_addresses.return_value = [("203.0.113.9", 47778)]
        host.service = mock.Mock(node=node)
        self.assertEqual(host.invites(), [make_invite(A, "no.duckdns.org", 47778), make_invite(A, "203.0.113.9", 47778)])

    def test_example_config_is_valid_and_has_the_keys(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server_config.example.json")
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
        cfg = headless.validate_config(raw)
        self.assertIn("ddns_name", raw["network"])
        self.assertIsNone(cfg["_ddns"])


if __name__ == "__main__":
    logging.disable(logging.NOTSET)
    unittest.main()
