"""Testes das correções da análise de segurança (itens 1, 2 e 8)."""
import base64
import copy
import io
import unittest
import uuid

from project.migrations import CURRENT_FORMAT_VERSION
from project.validation import (
    MAX_OBJECTS_PER_FACE, validate_project_data,
)
from sharing.addrpolicy import is_safe_remote_address, is_safe_remote_host
from sharing.routemap import validate_record_data
from tests.fakes import TINY_PNG_B64


def project(**over):
    data = {
        "format_version": CURRENT_FORMAT_VERSION, "name": "Capa", "brand": "X", "model": "Y",
        "description": "d", "unit": "pixel",
        "device": {"altura_mm": 160.0, "largura_mm": 75.0, "espessura_mm": 8.0, "raio_canto_mm": 9.0},
        "image_transforms": {}, "images": {},
        "faces": {f: [] for f in ("Traseira", "Inferior", "Superior", "Esquerda", "Direita")},
    }
    data.update(over)
    return data


def circle(**over):
    c = {"id": str(uuid.uuid4()), "tipo": "circle", "x": 1, "y": 1, "raio": 5}
    c.update(over)
    return c


class ValidationLimitTests(unittest.TestCase):
    def test_valid_project_still_passes(self):
        d = project()
        d["faces"]["Traseira"] = [circle()]
        d["images"] = {"Traseira": TINY_PNG_B64}
        validate_project_data(d)

    def test_text_fields(self):
        for key, value in (("name", "a" * 500), ("name", 123), ("name", "a\x00b"), ("brand", ["x"]),
                           ("description", "z" * 5000), ("unit", "parsec"), ("unit", 5)):
            with self.assertRaises(ValueError, msg=(key, value)):
                validate_project_data(project(**{key: value}))

    def test_object_count_and_ranges(self):
        d = project()
        d["faces"]["Traseira"] = [circle() for _ in range(MAX_OBJECTS_PER_FACE + 1)]
        with self.assertRaises(ValueError):
            validate_project_data(d)
        for over in ({"raio": 1e12}, {"x": 1e12}, {"profundidade_mm": 1e9}, {"tolerancia_mm": 1e9},
                     {"papel": "p" * 100}):
            d = project()
            d["faces"]["Traseira"] = [circle(**over)]
            with self.assertRaises(ValueError, msg=over):
                validate_project_data(d)

    def test_device_dimension_limit(self):
        d = project()
        d["device"]["altura_mm"] = 1e9
        with self.assertRaises(ValueError):
            validate_project_data(d)

    def test_image_limits(self):
        from PIL import Image
        buf = io.BytesIO()
        Image.new("1", (9000, 9000)).save(buf, "PNG")          # 81 Mpx
        big = base64.b64encode(buf.getvalue()).decode()
        for img in (big, "AAAA", "@@@@", {"data": big}, 42):
            d = project(images={"Traseira": img})
            with self.assertRaises(ValueError, msg=str(img)[:20]):
                validate_project_data(d)


class AddressPolicyTests(unittest.TestCase):
    def test_rejects_unsafe_hosts(self):
        for h in ("127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.1.1", "100.64.0.1", "0.0.0.0",
                  "224.0.0.1", "::1", "fe80::1", "::ffff:127.0.0.1", "localhost", "example.com", "", "a" * 70):
            self.assertFalse(is_safe_remote_host(h), h)

    def test_accepts_public_ip(self):
        for h in ("8.8.8.8", "93.184.216.34", "2606:4700:4700::1111"):
            self.assertTrue(is_safe_remote_host(h), h)

    def test_private_allowed_only_with_flag(self):
        self.assertTrue(is_safe_remote_host("127.0.0.1", allow_private=True))
        self.assertTrue(is_safe_remote_host("192.168.0.9", allow_private=True))
        self.assertFalse(is_safe_remote_host("0.0.0.0", allow_private=True))
        self.assertFalse(is_safe_remote_host("224.0.0.1", allow_private=True))
        self.assertFalse(is_safe_remote_host("localhost", allow_private=True))

    def test_ports(self):
        for port in (0, 22, 80, 443, 1023, 65536, True, "8000", None):
            self.assertFalse(is_safe_remote_address("8.8.8.8", port), port)
        self.assertTrue(is_safe_remote_address("8.8.8.8", 1024))
        self.assertTrue(is_safe_remote_address("8.8.8.8", 45123))

    def test_route_record_drops_unsafe_addresses(self):
        a, b, c, d = ("%064x" % i for i in range(1, 5))
        rec = {"nbrs": {a: ["127.0.0.1", 9000], b: ["8.8.8.8", 9000], c: ["host.evil", 9000], d: ["8.8.4.4", 22]},
               "deg": 4, "cap": 15, "port": 9000, "st": "up"}
        out = validate_record_data(copy.deepcopy(rec))
        self.assertIsNone(out["nbrs"][a])
        self.assertEqual(out["nbrs"][b], ["8.8.8.8", 9000])
        self.assertIsNone(out["nbrs"][c])
        self.assertIsNone(out["nbrs"][d])
        self.assertEqual(validate_record_data(copy.deepcopy(rec), allow_private=True)["nbrs"][a], ["127.0.0.1", 9000])


if __name__ == "__main__":
    unittest.main()


class NetworkKeyTests(unittest.TestCase):
    def test_grouping(self):
        from sharing.addrpolicy import is_limit_exempt, network_key
        self.assertEqual(network_key("8.8.8.1"), network_key("8.8.8.200"))
        self.assertNotEqual(network_key("8.8.8.1"), network_key("8.8.9.1"))
        self.assertEqual(network_key("::ffff:8.8.8.9"), network_key("8.8.8.9"))
        self.assertIsNone(network_key("nome.com"))
        self.assertTrue(is_limit_exempt("127.0.0.1", True))
        self.assertFalse(is_limit_exempt("127.0.0.1", False))
        self.assertFalse(is_limit_exempt("8.8.8.8", True))


class HandshakeLimitTests(unittest.TestCase):
    """Limite de handshakes simultâneos por IP (item 3). Loopback só é contado com allow_private_addresses=False."""

    def test_idle_connections_from_one_ip_are_capped(self):
        import socket
        import time
        from tests.test_node import Node, NodeIdentity, Recorder, fast_config

        node = Node(NodeIdentity.generate(),
                    fast_config(allow_private_addresses=False, handshake_timeout=3.0,
                                max_handshakes_per_ip=2, max_handshakes_per_subnet=4),
                    Recorder())
        node.start()
        self.addCleanup(node.stop)
        socks = []
        try:
            for _ in range(3):
                socks.append(socket.create_connection(("127.0.0.1", node.tcp_port), timeout=2))
                time.sleep(0.15)
            third = socks[2]
            third.settimeout(1.0)
            closed = False
            try:
                closed = third.recv(1) == b""        # recusada: o servidor fecha sem responder
            except (ConnectionError, OSError):
                closed = True
            self.assertTrue(closed, "a 3ª conexão ociosa do mesmo IP deveria ser recusada")
            socks[0].settimeout(0.3)
            with self.assertRaises(socket.timeout):   # as duas primeiras seguem em handshake
                socks[0].recv(1)
        finally:
            for s in socks:
                s.close()


class SeenCacheTests(unittest.TestCase):
    def test_id_is_remembered_until_the_envelope_expires(self):
        import time
        from sharing.envelope import CLOCK_SKEW, SeenCache
        cache = SeenCache(keep_seconds=60.0)
        env = {"id": "a" * 32, "ts": time.time(), "exp": 24 * 3600.0}
        self.assertTrue(cache.add_env(env, now=1000.0))
        # bem depois do `keep` curto, mas dentro da validade: ainda é duplicata
        self.assertFalse(cache.add_env(env, now=1000.0 + 3600.0))
        self.assertFalse(cache.add_env(env, now=1000.0 + 24 * 3600.0))
        self.assertTrue(cache.add_env(env, now=1000.0 + 24 * 3600.0 + CLOCK_SKEW + 5))

    def test_flood_of_short_messages_does_not_evict_long_ones(self):
        from sharing.envelope import SeenCache
        cache = SeenCache(max_entries=50, keep_seconds=60.0)
        cache.add("longa", now=0.0, ttl=86400.0)
        for i in range(500):
            cache.add(f"curta{i}", now=1.0 + i * 0.001)
        self.assertFalse(cache.add("longa", now=10.0))
        self.assertLessEqual(len(cache), 50)


class CanonicalPackageTests(unittest.TestCase):
    def _pkg(self):
        from sharing import package as pkg
        from sharing.identity import NodeIdentity
        from tests.test_transfer import sample_project
        return pkg, pkg.build_package(sample_project(2), NodeIdentity.generate(), title="T")

    def test_canonical_bytes_parse_but_variants_do_not(self):
        import json
        from sharing.errors import ShareError
        pkg, package = self._pkg()
        data, h = pkg.serialize(package)
        self.assertEqual(pkg.parse(data, h)["title"], "T")
        variants = [
            json.dumps(package, ensure_ascii=False, sort_keys=True).encode(),        # espaços após separadores
            json.dumps(package, ensure_ascii=False).encode(),                        # ordem original
            json.dumps(package, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode(),
            data + b"\n",
        ]
        for v in variants:
            if v == data:
                continue
            with self.assertRaises(ShareError, msg=v[:40]):
                pkg.parse(v)
