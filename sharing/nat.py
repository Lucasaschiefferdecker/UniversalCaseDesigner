"""
Fase 8 — alcançabilidade pela internet: abertura automática de porta no roteador.

Atrás de um roteador doméstico (NAT) ninguém de fora consegue discar para o nó. Este módulo pede
ao roteador, de forma opcional e sem servidor nenhum, que encaminhe uma porta externa para a porta
TCP do nó:

  1. NAT-PMP (RFC 6886)  UDP direto para o roteador, porta 5351. Simples e rápido.
  2. UPnP IGD            SSDP (multicast) acha o roteador, a descrição XML aponta o serviço
                         WANIPConnection/WANPPPConnection e o SOAP faz AddPortMapping.

Só stdlib. Tudo que o roteador responde é tratado como DADO NÃO CONFIÁVEL: respostas pequenas
com tamanho conferido, resposta UDP só vale se vier do IP do roteador, o endereço do serviço UPnP
tem que ser do mesmo host que respondeu ao SSDP (sem SSRF para outro IP) e o XML é lido com limite.

`NatManager` roda no laço do nó: mapeia, renova antes de vencer, tenta de novo se falhar
(roteador sem suporte, CGNAT) e remove o mapeamento ao encerrar. Se o IP externo que o roteador
informa não for público (CGNAT/duplo NAT), o mapeamento é marcado `public=False` e NÃO é anunciado:
ninguém de fora chegaria nele.

Limites honestos: testado com roteadores falsos em localhost (tests/test_nat.py), nunca com um
roteador de verdade. Não há PCP, nem travessia sem roteador cooperando (hole punching), nem relay
dedicado; sem mapeamento o nó continua sendo alcançado só pelas conexões que ele mesmo abre.
"""

import asyncio
import ipaddress
import logging
import random
import socket
import struct
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass

log = logging.getLogger("ucd.nat")

PMP_PORT = 5351
SSDP_ADDR = ("239.255.255.250", 1900)
SSDP_ST = "urn:schemas-upnp-org:device:InternetGatewayDevice:1"
WAN_SERVICES = ("WANIPConnection", "WANPPPConnection")
MAX_HTTP_BYTES = 64 * 1024
METHODS = ("natpmp", "upnp")


class NatError(Exception):
    """O roteador não ajudou (sem suporte, recusou, resposta inválida ou sem resposta)."""


@dataclass
class NatConfig:
    enabled: bool = False                 # o ShareService liga conforme a preferência do usuário
    methods: tuple = METHODS
    lease: int = 3600                     # segundos pedidos ao roteador (renovado na metade)
    timeout: float = 2.0                  # por tentativa de rede
    retry_interval: float = 300.0         # sem sucesso, tenta de novo depois disso
    gateway: object = None                # IP do roteador (None: detectar)
    pmp_port: int = PMP_PORT
    ssdp_addr: tuple = SSDP_ADDR          # testes apontam para um roteador falso
    description: str = "UniversalCaseDesigner"


@dataclass
class Mapping:
    method: str
    external_ip: str
    external_port: int
    internal_port: int
    lease: int
    gateway: str
    public: bool                          # False: o IP externo não é público (CGNAT/duplo NAT)

    def as_dict(self):
        return {"method": self.method, "external_ip": self.external_ip,
                "external_port": self.external_port, "internal_port": self.internal_port,
                "lease": self.lease, "gateway": self.gateway, "public": self.public}


def is_public_ip(text):
    """True para endereço IPv4/IPv6 roteável na internet (nem privado, nem loopback, nem CGNAT).
    Fase 22: também recusa IPv6 de transição que embute IPv4 qualquer (6to4, Teredo, NAT64) e `%escopo`."""
    from sharing.addrpolicy import is_safe_remote_host      # import tardio: evita ciclo no carregamento
    return is_safe_remote_host(text)


# --------------------------------------------------------------------------
# Descoberta do roteador e do IP local
# --------------------------------------------------------------------------

def default_gateway():
    """IP do roteador padrão: tabela de rotas do Linux; nos demais sistemas, o final .1 da rede local."""
    try:
        with open("/proc/net/route", "r", encoding="ascii") as f:
            next(f)
            for line in f:
                parts = line.split()
                if len(parts) > 3 and parts[1] == "00000000" and int(parts[3], 16) & 2:
                    return socket.inet_ntoa(struct.pack("<L", int(parts[2], 16)))
    except (OSError, ValueError, StopIteration):
        pass
    ip = local_ip_for("192.0.2.1")
    if ip and ip.count(".") == 3:
        return ".".join(ip.split(".")[:3] + ["1"])
    return None


def local_ip_for(host):
    """IP local que seria usado para falar com `host` (nenhum pacote é enviado)."""
    family = socket.AF_INET6 if isinstance(host, str) and ":" in host else socket.AF_INET     # Fase 22
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as s:
            s.connect((host, 9))
            return s.getsockname()[0]
    except OSError:
        return None


# --------------------------------------------------------------------------
# NAT-PMP (RFC 6886)
# --------------------------------------------------------------------------

def _pmp_exchange(sock, gateway, pmp_port, request, expect_len):
    sock.sendto(request, (gateway, pmp_port))
    while True:
        try:
            data, addr = sock.recvfrom(64)
        except socket.timeout:
            raise NatError("NAT-PMP: o roteador não respondeu.") from None
        if addr[0] != gateway or addr[1] != pmp_port:
            continue                       # pacote de outro endereço: ignora (anti-falsificação simples)
        if len(data) != expect_len:
            raise NatError("NAT-PMP: resposta com tamanho inesperado.")
        return data


def natpmp_map(gateway, internal_port, lease, timeout, pmp_port=PMP_PORT):
    """Mapeia TCP `internal_port` por NAT-PMP. Retorna (ip_externo, porta_externa, lease). Levanta NatError."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        try:
            data = _pmp_exchange(sock, gateway, pmp_port, b"\x00\x00", 12)
            ver, op, result = struct.unpack("!BBH", data[:4])
            if ver != 0 or op != 128 or result != 0:
                raise NatError(f"NAT-PMP: endereço externo recusado (código {result}).")
            external_ip = socket.inet_ntoa(data[8:12])
            req = struct.pack("!BBHHHI", 0, 2, 0, internal_port, internal_port, lease)
            data = _pmp_exchange(sock, gateway, pmp_port, req, 16)
        except OSError as exc:
            raise NatError(f"NAT-PMP: {exc}") from exc
    ver, op, result, _epoch, iport, eport, life = struct.unpack("!BBHIHHI", data)
    if ver != 0 or op != 130 or result != 0 or iport != internal_port or eport == 0:
        raise NatError(f"NAT-PMP: mapeamento recusado (código {result}).")
    return external_ip, eport, life


def natpmp_unmap(gateway, internal_port, timeout, pmp_port=PMP_PORT):
    """Remove o mapeamento (tempo de vida 0). Melhor esforço."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout)
            _pmp_exchange(sock, gateway, pmp_port,
                          struct.pack("!BBHHHI", 0, 2, 0, internal_port, 0, 0), 16)
    except (OSError, NatError):
        pass


# --------------------------------------------------------------------------
# UPnP IGD
# --------------------------------------------------------------------------

def _ssdp_search(addr, timeout):
    """[(location, ip_de_quem_respondeu)] dos roteadores que responderam ao M-SEARCH."""
    msg = ("M-SEARCH * HTTP/1.1\r\nHOST: %s:%d\r\nMAN: \"ssdp:discover\"\r\nMX: 1\r\nST: %s\r\n\r\n"
           % (addr[0], addr[1], SSDP_ST)).encode("ascii")
    found = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sock.sendto(msg, addr)
        while not found:
            try:
                data, sender = sock.recvfrom(4096)
            except OSError:               # inclui o timeout: ninguém (mais) respondeu
                break
            for line in data.decode("latin-1", "replace").split("\r\n")[1:]:
                name, _, value = line.partition(":")
                if name.strip().lower() == "location" and value.strip():
                    found.append((value.strip(), sender[0]))
    return found


def _http(url, timeout, data=None, headers=None):
    req = urllib.request.Request(url, data=data, headers=headers or {})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # nunca por proxy: é a rede local
    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read(MAX_HTTP_BYTES + 1)
    except urllib.error.HTTPError as exc:
        body = exc.read(MAX_HTTP_BYTES + 1)
        raise NatError("UPnP: erro %s%s" % (exc.code, _soap_error(body))) from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise NatError(f"UPnP: {exc}") from exc
    if len(body) > MAX_HTTP_BYTES:
        raise NatError("UPnP: resposta grande demais.")
    return body


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _parse_xml(body):
    try:
        return ET.fromstring(body)
    except ET.ParseError as exc:
        raise NatError("UPnP: XML inválido.") from exc


def _soap_error(body):
    try:
        root = ET.fromstring(body)
        for el in root.iter():
            if _local(el.tag) == "errorCode" and el.text:
                return " (código %s)" % el.text.strip()[:6]
    except ET.ParseError:
        pass
    return ""


def _same_origin(a, b):
    pa, pb = urllib.parse.urlsplit(a), urllib.parse.urlsplit(b)
    return pa.scheme == pb.scheme and pa.hostname == pb.hostname and pa.port == pb.port


def _find_wan_service(description, location):
    """(url de controle, tipo do serviço) do primeiro WANIPConnection/WANPPPConnection."""
    root = _parse_xml(description)
    for svc in root.iter():
        if _local(svc.tag) != "service":
            continue
        fields = {_local(c.tag): (c.text or "").strip() for c in svc}
        stype, ctl = fields.get("serviceType", ""), fields.get("controlURL", "")
        if any(f":{name}:" in stype for name in WAN_SERVICES) and ctl:
            url = urllib.parse.urljoin(location, ctl)
            if not _same_origin(url, location):
                raise NatError("UPnP: o serviço aponta para outro endereço.")
            return url, stype
    raise NatError("UPnP: o roteador não oferece WANIPConnection.")


def _soap(control_url, service_type, action, args, timeout):
    body = "".join(f"<{k}>{_xml_text(v)}</{k}>" for k, v in args)
    envelope = (
        '<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
        f'<u:{action} xmlns:u="{service_type}">{body}</u:{action}></s:Body></s:Envelope>'
    ).encode("utf-8")
    headers = {"Content-Type": 'text/xml; charset="utf-8"', "SOAPAction": f'"{service_type}#{action}"'}
    reply = _parse_xml(_http(control_url, timeout, envelope, headers))
    return {_local(el.tag): (el.text or "").strip() for el in reply.iter() if len(el) == 0}


def _xml_text(value):
    return (str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


class _UpnpSession:
    """Roteador UPnP já localizado (controle + tipo de serviço)."""

    def __init__(self, control_url, service_type, gateway):
        self.control_url, self.service_type, self.gateway = control_url, service_type, gateway


def _upnp_locate(cfg):
    last = None
    for location, sender in _ssdp_search(cfg.ssdp_addr, cfg.timeout):
        try:
            parts = urllib.parse.urlsplit(location)
            if parts.scheme != "http" or parts.hostname != sender:
                last = NatError("UPnP: a descrição não está no endereço de quem respondeu.")
                continue
            description = _http(location, cfg.timeout)
            control, stype = _find_wan_service(description, location)
            return _UpnpSession(control, stype, sender)
        except NatError as exc:
            last = exc
    raise last or NatError("UPnP: nenhum roteador respondeu.")


def upnp_map(cfg, internal_port):
    """Mapeia TCP `internal_port` por UPnP. Retorna (sessão, ip_externo, porta_externa, lease)."""
    session = _upnp_locate(cfg)
    gw_host = urllib.parse.urlsplit(session.control_url).hostname
    client = local_ip_for(gw_host)
    if not client:
        raise NatError("UPnP: não foi possível descobrir o IP local.")
    external_ip = _soap(session.control_url, session.service_type, "GetExternalIPAddress", [],
                        cfg.timeout).get("NewExternalIPAddress", "")
    try:
        ipaddress.ip_address(external_ip)
    except ValueError:
        raise NatError("UPnP: o roteador não informou o IP externo.") from None
    candidates = [internal_port] + [random.randint(49152, 65535) for _ in range(3)]
    lease, last = cfg.lease, None
    for ext in candidates:
        for attempt in range(2):
            args = [("NewRemoteHost", ""), ("NewExternalPort", ext), ("NewProtocol", "TCP"),
                    ("NewInternalPort", internal_port), ("NewInternalClient", client),
                    ("NewEnabled", 1), ("NewPortMappingDescription", cfg.description[:40]),
                    ("NewLeaseDuration", lease)]
            try:
                _soap(session.control_url, session.service_type, "AddPortMapping", args, cfg.timeout)
                return session, external_ip, ext, lease
            except NatError as exc:
                last = exc
                if "725" in str(exc) and lease:       # só aceita mapeamento permanente
                    lease = 0
                    continue
                break
        if "718" not in str(last):                   # só tenta outra porta se a porta estava em uso
            break
    raise last or NatError("UPnP: mapeamento recusado.")


def upnp_unmap(session, external_port, timeout):
    """Remove o mapeamento. Melhor esforço."""
    try:
        _soap(session.control_url, session.service_type, "DeletePortMapping",
              [("NewRemoteHost", ""), ("NewExternalPort", external_port), ("NewProtocol", "TCP")], timeout)
    except NatError:
        pass


# --------------------------------------------------------------------------
# Mapeamento síncrono e gerente assíncrono
# --------------------------------------------------------------------------

def map_port(cfg, internal_port):
    """
    Tenta cada método de `cfg.methods` até um funcionar. Retorna (Mapping, sessão_upnp|None).
    Levanta NatError com o motivo de cada tentativa.
    """
    gateway = cfg.gateway or default_gateway()
    errors = []
    for method in cfg.methods:
        try:
            if method == "natpmp":
                if not gateway:
                    raise NatError("NAT-PMP: roteador desconhecido.")
                ip, port, lease = natpmp_map(gateway, internal_port, cfg.lease, cfg.timeout, cfg.pmp_port)
                return Mapping("natpmp", ip, port, internal_port, lease, gateway, is_public_ip(ip)), None
            if method == "upnp":
                session, ip, port, lease = upnp_map(cfg, internal_port)
                return (Mapping("upnp", ip, port, internal_port, lease, session.gateway, is_public_ip(ip)),
                        session)
            raise NatError(f"método desconhecido: {method}")
        except NatError as exc:
            errors.append(str(exc))
    raise NatError("; ".join(errors) or "nenhum método configurado")


class NatManager:
    """Mantém o mapeamento no laço asyncio do nó. `status()` pode ser lido de qualquer thread."""

    def __init__(self, config, on_change=None):
        self.config = config
        self._on_change = on_change
        self._task = None
        self._mapping = None
        self._session = None
        self._state = "off"
        self._error = ""

    @property
    def mapping(self):
        return self._mapping

    def status(self):
        m = self._mapping
        return {"state": self._state, "error": self._error, "mapping": m.as_dict() if m else None}

    def start(self, internal_port):
        self._internal_port = internal_port
        self._state = "searching"
        self._task = asyncio.get_running_loop().create_task(self._run())

    async def _run(self):
        loop = asyncio.get_running_loop()
        cfg = self.config
        while True:
            try:
                mapping, session = await loop.run_in_executor(None, map_port, cfg, self._internal_port)
            except NatError as exc:
                self._set(None, None, "failed", str(exc))
                await asyncio.sleep(cfg.retry_interval)
                continue
            except Exception as exc:     # pragma: no cover - nunca derruba o nó por causa do roteador
                log.warning("erro inesperado no mapeamento de porta", exc_info=True)
                self._set(None, None, "failed", str(exc))
                await asyncio.sleep(cfg.retry_interval)
                continue
            self._set(mapping, session, "mapped" if mapping.public else "private", "")
            await asyncio.sleep(max(30.0, (mapping.lease or cfg.lease) / 2))

    def _set(self, mapping, session, state, error):
        changed = (mapping.as_dict() if mapping else None) != (self._mapping.as_dict() if self._mapping else None)
        self._mapping, self._session, self._state, self._error = mapping, session, state, error
        if changed and self._on_change is not None:
            try:
                self._on_change(self.status())
            except Exception:             # pragma: no cover
                log.warning("callback do NAT falhou", exc_info=True)

    async def close(self):
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        m, session = self._mapping, self._session
        self._mapping = self._session = None
        self._state = "off"
        if m is None:
            return
        loop, cfg = asyncio.get_running_loop(), self.config
        if m.method == "natpmp":
            await loop.run_in_executor(None, natpmp_unmap, m.gateway, m.internal_port, cfg.timeout, cfg.pmp_port)
        elif session is not None:
            await loop.run_in_executor(None, upnp_unmap, session, m.external_port, cfg.timeout)
