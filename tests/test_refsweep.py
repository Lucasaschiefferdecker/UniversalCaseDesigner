"""Fase 26 — varredura ordenada e limitada dos nós de referência (sharing/refsweep.py)."""

import os
import socket
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sharing.identity import NodeIdentity  # noqa: E402
from sharing.node import Node  # noqa: E402
from sharing.topology import TopologyConfig  # noqa: E402
from tests.test_transfer import fast_config, wait_for  # noqa: E402


def dead_port():
    """Porta livre (nada escutando): conectar nela falha na hora."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class SweepCase(unittest.TestCase):

    def make(self, sweep=None, on_event=None, **kw):
        topo = dict(sweep_reply_timeout=1.5, sweep_retry_min=0.5, sweep_retry_max=2.0)
        topo.update(sweep or {})
        node = Node(NodeIdentity.generate(), fast_config(topology=TopologyConfig(**topo), **kw),
                    on_event=on_event)
        node.start()
        self.addCleanup(node.stop)
        return node


class OrderTests(SweepCase):

    def test_references_keep_registration_order_and_dedupe(self):
        node = self.make()
        a, b, c = (NodeIdentity.generate().node_id for _ in range(3))
        node.add_seed(a, "127.0.0.1", 1111)
        node.add_seed(b, "127.0.0.1", 2222)
        node.learn_address(None, "127.0.0.1", 3333, "bootstrap")
        node.add_seed(c, "127.0.0.1", 4444)
        node.add_seed(a, "127.0.0.1", 1112)                  # repetida: só atualiza o endereço, mesma posição
        self.assertEqual([r[0] for r in node._ref_nodes], [a, b, None, c])
        self.assertEqual(node._ref_nodes[0][2], 1112)

    def test_suggestions_from_other_nodes_are_not_references(self):
        node = self.make()
        node.learn_address(NodeIdentity.generate().node_id, "203.0.113.5", 4000, "alt")
        node.learn_address(NodeIdentity.generate().node_id, "203.0.113.6", 4000, "cache")
        self.assertEqual(node._ref_nodes, [])


class LimitTests(SweepCase):

    def test_consults_from_the_first_with_limit_and_window_advances(self):
        events, lock = [], threading.Lock()

        def on_event(e):
            if e.get("type") == "reference_checked":
                with lock:
                    events.append(e["port"])

        ports = [dead_port() for _ in range(5)]
        while len(set(ports)) < 5:
            ports = [dead_port() for _ in range(5)]
        client = self.make(sweep={"sweep_limit": 2}, on_event=on_event)
        for p in ports:
            client.add_seed(NodeIdentity.generate().node_id, "127.0.0.1", p)
        # rodada 1: só as DUAS primeiras, na ordem; rodada 2: as falhas ficam em espera e a janela anda
        self.assertTrue(wait_for(lambda: len(events) >= 4, 15))
        with lock:
            self.assertEqual(events[:2], ports[:2])
            self.assertEqual(events[2:4], ports[2:4])
        self.assertLessEqual(client._topo.sweep.stats["consulted"], 2 * client._topo.sweep.stats["rounds"])
        self.assertFalse(client._topo.sweep.found)


class EmptyReferenceTests(SweepCase):

    def test_empty_first_reference_is_skipped_and_real_network_is_found(self):
        isolated = self.make()                                # conecta, mas não conhece ninguém
        hub = self.make()
        other = self.make(seeds=[(hub.node_id, "127.0.0.1", hub.tcp_port)])
        self.assertTrue(wait_for(lambda: hub.node_id in {p["node_id"] for p in other.peers()}, 15))

        client = self.make(seeds=[
            (isolated.node_id, "127.0.0.1", isolated.tcp_port),               # 1ª registrada: ruim
            (hub.node_id, "127.0.0.1", hub.tcp_port),                         # 2ª: rede de verdade
        ])

        sweep = client._topo.sweep
        self.assertTrue(wait_for(lambda: sweep.found, 20))
        self.assertGreaterEqual(sweep.stats["empty"], 1)
        verdicts = dict(sweep.last_verdicts)
        self.assertEqual(verdicts.get(isolated.node_id), "empty")
        self.assertEqual(verdicts.get(hub.node_id), "useful")
        self.assertTrue(wait_for(lambda: other.node_id in client._topo.map.known_nodes(), 15))

    def test_only_bad_references_means_not_found_and_keeps_retrying(self):
        isolated = self.make()
        client = self.make()
        client.add_seed(isolated.node_id, "127.0.0.1", isolated.tcp_port)
        client.add_seed(NodeIdentity.generate().node_id, "127.0.0.1", dead_port())
        sweep = client._topo.sweep
        self.assertTrue(wait_for(lambda: sweep.stats["rounds"] >= 2, 20))
        self.assertFalse(sweep.found)

    def test_sweep_can_be_disabled(self):
        node = self.make(sweep={"sweep_enabled": False})
        self.assertIsNone(node._topo.sweep)


if __name__ == "__main__":
    unittest.main()
