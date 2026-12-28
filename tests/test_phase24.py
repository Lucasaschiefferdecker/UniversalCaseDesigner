"""Fase 24: JSON profundo vindo da rede e balde de descoberta por origem."""
import time
import unittest

from sharing import safejson
from sharing.discovery import Discovery, parse_announce
from sharing.node import Node
from sharing.secure_channel import ChannelError


class SafeJsonTests(unittest.TestCase):
    def test_deep_array_is_value_error(self):
        for payload in (b"[" * 30000, b"{\"a\":" * 30000, b"[" * 200000):
            with self.assertRaises(ValueError):
                safejson.loads(payload)

    def test_brackets_inside_strings_do_not_count(self):
        self.assertEqual(safejson.loads(b'{"t":"' + b"[" * 500 + b'"}'), {"t": "[" * 500})

    def test_normal_and_invalid(self):
        self.assertEqual(safejson.loads(b'{"a":[1,2,{"b":3}]}'), {"a": [1, 2, {"b": 3}]})
        with self.assertRaises(ValueError):
            safejson.loads(b"\xff\xfe")

    def test_node_parse_converts_to_channel_error(self):
        with self.assertRaises(ChannelError):
            Node._parse(b"[" * 30000)

    def test_announce_deep_is_ignored(self):
        self.assertIsNone(parse_announce(b"[" * 400, "192.168.1.5"))


class DiscoveryFairnessTests(unittest.TestCase):
    def _disc(self):
        from sharing.identity import NodeIdentity
        return Discovery(NodeIdentity.generate(), 47778, lambda *a: None)

    def test_noisy_neighbour_does_not_starve_others(self):
        d = self._disc()
        seen = []
        d.on_peer = lambda *a: seen.append(a)
        for _ in range(500):
            d._on_datagram(b"{}", ("192.168.1.66", 1))     # vizinho barulhento
        self.assertGreater(d._budget.tokens, 150)           # teto global quase intacto
        self.assertTrue(d._per_source.take("192.168.1.7"))  # outro vizinho continua com ficha


if __name__ == "__main__":
    unittest.main()
