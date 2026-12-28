"""
Testes da Fase 8: porta aberta no roteador (NAT-PMP e UPnP) com roteadores FALSOS em localhost.

Nenhum destes testes fala com um roteador de verdade: eles provam o protocolo e as defesas, não
a compatibilidade com cada modelo de roteador.
"""

import asyncio
import socket
import struct
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from sharing import nat
from sharing.identity import NodeIdentity
from sharing.node import Node
from tests.test_transfer import fast_config, wait_for

PUBLIC_IP = "93.184.216.34"          # endereço público qualquer (os de documentação não são "globais")


# ---------------------------------------------------------------------------
# Roteadores falsos
# ---------------------------------------------------------------------------

class FakePmpGateway:
    """NAT-PMP: responde ao pedido de IP externo e ao mapeamento TCP."""

    def __init__(self, external_ip=PUBLIC_IP, offset=1000, result=0, bad_length=False):
        self.external_ip, self.offset, self.result, self.bad_length = external_ip, offset, result, bad_length
        self.maps, self.unmaps = [], []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self._stop = False
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        while not self._stop:
            try:
                data, addr = self.sock.recvfrom(64)
            except (socket.timeout, OSError):
                continue
            if data == b"\x00\x00":
                resp = struct.pack("!BBHI", 0, 128, self.result, 1) + socket.inet_aton(self.external_ip)
            elif len(data) == 12 and data[1] == 2:
                _v, _op, _r, iport, eport, life = struct.unpack("!BBHHHI", data)
                if life == 0:
                    self.unmaps.append(iport)
                    ext = 0
                else:
                    ext = iport + self.offset
                    self.maps.append((iport, ext, life))
                resp = struct.pack("!BBHIHHI", 0, 130, self.result, 1, iport, ext, life)
            else:
                continue
            if self.bad_length:
                resp = resp[:-1]
            self.sock.sendto(resp, addr)

    def close(self):
        self._stop = True
        self._thread.join(2)
        self.sock.close()


DESC = """<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0"><device><deviceList><device>
<deviceList><device><serviceList><service>
<serviceType>urn:schemas-upnp-org:service:{stype}:1</serviceType>
<controlURL>{ctl}</controlURL></service></serviceList></device></deviceList></device></deviceList></device></root>"""


class FakeIgd:
    """UPnP IGD: SSDP por UDP unicast + descrição e SOAP por HTTP."""

    def __init__(self, external_ip=PUBLIC_IP, conflict_ports=(), permanent_only=False,
                 location_host=None, control_url="/ctl", service_type="WANIPConnection"):
        self.external_ip, self.conflict_ports, self.permanent_only = external_ip, set(conflict_ports), permanent_only
        self.location_host, self.control_url, self.service_type = location_host, control_url, service_type
        self.mappings, self.deleted = [], []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                body = DESC.format(stype=outer.service_type, ctl=outer.control_url).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"])).decode()
                action = self.headers["SOAPAction"].strip('"').split("#")[1]
                code, body = outer.soap(action, raw)
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body.encode())

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http_port = self.http.server_address[1]
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("127.0.0.1", 0))
        self.udp.settimeout(0.2)
        self.ssdp_port = self.udp.getsockname()[1]
        self._stop = False
        self._thread = threading.Thread(target=self._ssdp, daemon=True)
        self._thread.start()

    @staticmethod
    def _field(raw, name):
        a, b = raw.find(f"<{name}>"), raw.find(f"</{name}>")
        return raw[a + len(name) + 2:b] if a >= 0 and b >= 0 else ""

    def soap(self, action, raw):
        if action == "GetExternalIPAddress":
            return 200, f"<s:Envelope xmlns:s='x'><s:Body><u:R xmlns:u='y'><NewExternalIPAddress>{self.external_ip}</NewExternalIPAddress></u:R></s:Body></s:Envelope>"
        if action == "AddPortMapping":
            ext, lease = int(self._field(raw, "NewExternalPort")), int(self._field(raw, "NewLeaseDuration"))
            if self.permanent_only and lease != 0:
                return 500, "<e><errorCode>725</errorCode></e>"
            if ext in self.conflict_ports:
                return 500, "<e><errorCode>718</errorCode></e>"
            self.mappings.append({"ext": ext, "internal": int(self._field(raw, "NewInternalPort")),
                                  "client": self._field(raw, "NewInternalClient"), "lease": lease})
            return 200, "<s:Envelope xmlns:s='x'><s:Body/></s:Envelope>"
        if action == "DeletePortMapping":
            self.deleted.append(int(self._field(raw, "NewExternalPort")))
            return 200, "<s:Envelope xmlns:s='x'><s:Body/></s:Envelope>"
        return 500, "<e><errorCode>401</errorCode></e>"

    def _ssdp(self):
        while not self._stop:
            try:
                _data, addr = self.udp.recvfrom(2048)
            except (socket.timeout, OSError):
                continue
            host = self.location_host or "127.0.0.1"
            reply = ("HTTP/1.1 200 OK\r\nLOCATION: http://%s:%d/desc.xml\r\nST: x\r\n\r\n"
                     % (host, self.http_port)).encode()
            self.udp.sendto(reply, addr)

    def close(self):
        self._stop = True
        self.http.shutdown()
        self.http.server_close()
        self._thread.join(2)
        self.udp.close()


def pmp_cfg(gw, **kw):
    return nat.NatConfig(enabled=True, methods=("natpmp",), gateway="127.0.0.1", pmp_port=gw.port,
                         timeout=0.5, **kw)


def upnp_cfg(igd, **kw):
    return nat.NatConfig(enabled=True, methods=("upnp",), ssdp_addr=("127.0.0.1", igd.ssdp_port),
                         timeout=0.5, **kw)


# ---------------------------------------------------------------------------
class NatPmpTests(unittest.TestCase):

    def test_maps_and_reports_public_address(self):
        gw = FakePmpGateway()
        self.addCleanup(gw.close)
        mapping, session = nat.map_port(pmp_cfg(gw), 47778)
        self.assertIsNone(session)
        self.assertEqual((mapping.method, mapping.external_ip, mapping.external_port), ("natpmp", PUBLIC_IP, 48778))
        self.assertTrue(mapping.public)
        self.assertEqual(gw.maps[0][:2], (47778, 48778))

    def test_private_or_cgnat_address_is_not_public(self):
        for ip in ("192.168.0.5", "100.64.1.1", "10.0.0.2"):
            gw = FakePmpGateway(external_ip=ip)
            self.addCleanup(gw.close)
            mapping, _ = nat.map_port(pmp_cfg(gw), 47778)
            self.assertFalse(mapping.public, ip)

    def test_refusal_bad_length_and_silence(self):
        refuse = FakePmpGateway(result=2)
        short = FakePmpGateway(bad_length=True)
        for gw in (refuse, short):
            self.addCleanup(gw.close)
            with self.assertRaises(nat.NatError):
                nat.map_port(pmp_cfg(gw), 47778)
        silent = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        silent.bind(("127.0.0.1", 0))
        self.addCleanup(silent.close)
        cfg = nat.NatConfig(methods=("natpmp",), gateway="127.0.0.1", pmp_port=silent.getsockname()[1], timeout=0.3)
        with self.assertRaises(nat.NatError):
            nat.map_port(cfg, 47778)

    def test_reply_from_another_address_is_ignored(self):
        """Quem não é o roteador não consegue responder pelo roteador."""
        gw = FakePmpGateway()
        self.addCleanup(gw.close)
        cfg = pmp_cfg(gw)
        cfg.gateway = "127.0.0.2"          # o roteador "oficial" é outro; a resposta vem de 127.0.0.1
        with self.assertRaises(nat.NatError):
            nat.map_port(cfg, 47778)

    def test_unmap(self):
        gw = FakePmpGateway()
        self.addCleanup(gw.close)
        nat.natpmp_unmap("127.0.0.1", 47778, 0.5, gw.port)
        self.assertEqual(gw.unmaps, [47778])


class UpnpTests(unittest.TestCase):

    def igd(self, **kw):
        igd = FakeIgd(**kw)
        self.addCleanup(igd.close)
        return igd

    def test_maps_with_upnp(self):
        igd = self.igd()
        mapping, session = nat.map_port(upnp_cfg(igd, lease=600), 47778)
        self.assertEqual((mapping.method, mapping.external_ip, mapping.external_port), ("upnp", PUBLIC_IP, 47778))
        self.assertTrue(mapping.public)
        self.assertEqual(igd.mappings, [{"ext": 47778, "internal": 47778, "client": "127.0.0.1", "lease": 600}])
        nat.upnp_unmap(session, mapping.external_port, 0.5)
        self.assertEqual(igd.deleted, [47778])

    def test_conflict_tries_another_port(self):
        igd = self.igd(conflict_ports=[47778])
        mapping, _ = nat.map_port(upnp_cfg(igd), 47778)
        self.assertNotEqual(mapping.external_port, 47778)
        self.assertEqual(igd.mappings[0]["internal"], 47778)

    def test_router_that_only_accepts_permanent_leases(self):
        igd = self.igd(permanent_only=True)
        mapping, _ = nat.map_port(upnp_cfg(igd), 47778)
        self.assertEqual(igd.mappings[0]["lease"], 0)
        self.assertEqual(mapping.external_port, 47778)

    def test_wanppp_service_is_accepted(self):
        igd = self.igd(service_type="WANPPPConnection")
        mapping, _ = nat.map_port(upnp_cfg(igd), 47778)
        self.assertEqual(mapping.method, "upnp")

    def test_description_must_come_from_the_host_that_answered(self):
        """SSRF: um 'roteador' falso não consegue nos mandar buscar a descrição em outro IP."""
        igd = self.igd(location_host="127.0.0.2")
        with self.assertRaises(nat.NatError):
            nat.map_port(upnp_cfg(igd), 47778)

    def test_control_url_must_stay_on_the_same_host(self):
        igd = self.igd(control_url="http://127.0.0.9:80/ctl")
        with self.assertRaises(nat.NatError):
            nat.map_port(upnp_cfg(igd), 47778)

    def test_no_router_answers(self):
        silent = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        silent.bind(("127.0.0.1", 0))
        self.addCleanup(silent.close)
        cfg = nat.NatConfig(methods=("upnp",), ssdp_addr=("127.0.0.1", silent.getsockname()[1]), timeout=0.3)
        with self.assertRaises(nat.NatError):
            nat.map_port(cfg, 47778)

    def test_falls_back_from_natpmp_to_upnp(self):
        igd = self.igd()
        silent = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        silent.bind(("127.0.0.1", 0))
        self.addCleanup(silent.close)
        cfg = nat.NatConfig(methods=("natpmp", "upnp"), gateway="127.0.0.1", pmp_port=silent.getsockname()[1],
                            ssdp_addr=("127.0.0.1", igd.ssdp_port), timeout=0.3)
        mapping, _ = nat.map_port(cfg, 47778)
        self.assertEqual(mapping.method, "upnp")


class ManagerTests(unittest.TestCase):

    def test_maps_then_unmaps_on_close(self):
        gw = FakePmpGateway()
        self.addCleanup(gw.close)

        async def scenario():
            changes = []
            mgr = nat.NatManager(pmp_cfg(gw), on_change=changes.append)
            mgr.start(47778)
            for _ in range(100):
                if mgr.status()["state"] == "mapped":
                    break
                await asyncio.sleep(0.05)
            status = mgr.status()
            await mgr.close()
            return status, changes, mgr.status()

        status, changes, after = asyncio.run(scenario())
        self.assertEqual(status["state"], "mapped")
        self.assertEqual(status["mapping"]["external_port"], 48778)
        self.assertEqual(len(changes), 1)
        self.assertEqual(gw.unmaps, [47778])
        self.assertEqual(after["state"], "off")

    def test_failure_is_reported_and_retried(self):
        gw = FakePmpGateway(result=2)
        self.addCleanup(gw.close)

        async def scenario():
            mgr = nat.NatManager(pmp_cfg(gw, retry_interval=0.2))
            mgr.start(47778)
            for _ in range(60):
                if mgr.status()["state"] == "failed":
                    break
                await asyncio.sleep(0.05)
            failed = mgr.status()
            gw.result = 0                              # o roteador passa a aceitar
            for _ in range(100):
                if mgr.status()["state"] == "mapped":
                    break
                await asyncio.sleep(0.05)
            ok = mgr.status()
            await mgr.close()
            return failed, ok

        failed, ok = asyncio.run(scenario())
        self.assertEqual(failed["state"], "failed")
        self.assertTrue(failed["error"])
        self.assertEqual(ok["state"], "mapped")

    def test_cgnat_is_state_private_and_close_without_mapping_is_safe(self):
        gw = FakePmpGateway(external_ip="100.64.3.3")
        self.addCleanup(gw.close)

        async def scenario():
            mgr = nat.NatManager(pmp_cfg(gw))
            mgr.start(47778)
            for _ in range(100):
                if mgr.status()["state"] in ("private", "mapped"):
                    break
                await asyncio.sleep(0.05)
            state = mgr.status()["state"]
            await mgr.close()
            await nat.NatManager(pmp_cfg(gw)).close()
            return state

        self.assertEqual(asyncio.run(scenario()), "private")


class NodeNatTests(unittest.TestCase):

    def make_node(self, gw, **cfg):
        node = Node(NodeIdentity.generate(), fast_config(nat=pmp_cfg(gw), **cfg))
        node.start()
        self.addCleanup(node.stop)
        return node

    def test_node_maps_advertises_and_unmaps(self):
        gw = FakePmpGateway()
        self.addCleanup(gw.close)
        node = self.make_node(gw)
        self.assertTrue(wait_for(lambda: node.nat_status()["state"] == "mapped"))
        port = node._tcp_port
        ext = port + 1000
        self.assertEqual(node.own_addresses()[0], (PUBLIC_IP, ext))
        # quem nos vê por IP público disca na porta externa; a LAN e o desconhecido, na real
        self.assertEqual(node._advertised_port("203.0.113.9"), port)     # documentação: não é "global"
        self.assertEqual(node._advertised_port(PUBLIC_IP), ext)
        self.assertEqual(node._advertised_port("192.168.1.20"), port)
        self.assertEqual(node._advertised_port("127.0.0.1"), port)
        self.assertEqual(node._advertised_port(None), port)
        self.assertEqual(node._hello_fields(PUBLIC_IP)["port"], ext)
        self.assertEqual(node._hello_fields("10.0.0.7")["port"], port)
        node.stop()
        self.assertEqual(gw.unmaps, [port])

    def test_private_mapping_is_never_advertised(self):
        gw = FakePmpGateway(external_ip="100.64.9.9")
        self.addCleanup(gw.close)
        node = self.make_node(gw)
        self.assertTrue(wait_for(lambda: node.nat_status()["state"] == "private"))
        self.assertEqual(node._advertised_port(PUBLIC_IP), node._tcp_port)
        self.assertEqual(node.own_addresses(), [])

    def test_disabled_by_default(self):
        node = Node(NodeIdentity.generate(), fast_config())
        node.start()
        self.addCleanup(node.stop)
        self.assertEqual(node.nat_status()["state"], "off")
        self.assertIsNone(node._nat)

    def test_event_is_emitted_when_the_mapping_changes(self):
        gw = FakePmpGateway()
        self.addCleanup(gw.close)
        events = []
        node = Node(NodeIdentity.generate(), fast_config(nat=pmp_cfg(gw)), events.append)
        node.start()
        self.addCleanup(node.stop)
        self.assertTrue(wait_for(lambda: any(e.get("type") == "nat" and e.get("state") == "mapped" for e in events)))


if __name__ == "__main__":
    unittest.main()
