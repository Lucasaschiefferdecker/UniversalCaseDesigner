"""
Servidor P2P sem interface (Fase 23) — o que `main_terminal.py` executa.

Faz UMA coisa: manter um nó da comunidade ligado, lendo tudo de um arquivo de configuração (JSON ou TOML), para
rodar em servidores (systemd, Docker, nohup...). Sem Qt, sem janela, sem perguntas. Ele serve como:

  * ponto de entrada na rede (semente): outros nós importam o convite `ucd://[ip]:porta/id` dele;
  * hospedeiro de dados: guarda e serve pacotes (cota de disco, limites de banda e banco temporário configuráveis);
  * relay de dados para quem está atrás de NAT (opcional, `relay.offer_relay`).

Reaproveita `ShareService` (a mesma lógica da interface, sem Qt): identidade, armazenamento, moderação, sementes,
cache de pares e banimentos. Dono único da pasta de dados (`InstanceLock`): dois servidores na mesma pasta não rodam.

Resumo do ciclo de vida: lê e VALIDA a configuração (erro de digitação = recusa clara, nunca "ignora em silêncio")
-> pega a trava -> liga a rede (com nova tentativa e espera crescente se falhar, p.ex. rede ainda subindo no boot)
-> vigia o nó (se o thread dele morrer, religa) -> registra um resumo a cada `status_interval_seconds`
-> SIGINT/SIGTERM: desliga a rede com calma e sai com código 0.

Códigos de saída: 0 normal; 1 erro inesperado; 2 configuração inválida; 3 pasta de dados já em uso.
"""

import argparse
import dataclasses
import json
import logging
import os
import signal
import sys
import threading
import time
from logging.handlers import RotatingFileHandler

from sharing.control import ControlServer
from sharing.addrpolicy import is_safe_remote_host
from sharing.errors import ShareError
from sharing.identity import NodeIdentity
from sharing.instance import ROLE_BACKGROUND, InstanceLock
from sharing.netaddr import canonical_host, format_hostport, parse_ip, split_hostport
from sharing.node import NodeConfig
from sharing.peercache import make_invite, parse_invite, valid_host
from sharing.refnodes import find_reference_file, load_reference_nodes
from sharing.power import lower_process_priority
from sharing.resources import FIELDS as RESOURCE_FIELDS
from sharing.service import ShareService
from sharing.winsetup import NullIntegration

log = logging.getLogger("ucd.sharing.headless")

DEFAULT_CONFIG_NAME = "server_config.json"
EXIT_OK, EXIT_ERROR, EXIT_CONFIG, EXIT_BUSY = 0, 1, 2, 3
SUPERVISE_SECONDS = 2.0            # de quanto em quanto o laço confere sinal de parada, saúde do nó e hora do resumo
ADVANCED_SECTIONS = {              # seção de "advanced" -> como chegar ao dataclass dentro do NodeConfig
    "node": lambda c: c, "transfer": lambda c: c.transfer, "topology": lambda c: c.topology,
    "search": lambda c: c.search, "catalog": lambda c: c.catalog, "punch": lambda c: c.punch,
    "relay": lambda c: c.relay, "nat": lambda c: c.nat,
}


class ConfigError(Exception):
    """Configuração inválida (a mensagem diz qual chave e por quê)."""


# --------------------------------------------------------------------------
# Esquema da configuração
# --------------------------------------------------------------------------
# tipo: str | str? (ou null) | int | int? | float | bool | strlist | dict (livre; validado depois)

SCHEMA = {
    "data_dir": ("str", "data/server"),
    "store_dir": ("str?", None),
    "network": {
        "listen_host": ("str?", None),
        "listen_port": ("int?", 47778),
        "prefer_ipv6": ("bool", True),
        "ipv6_privacy_off": ("bool", True),   # Windows: ao iniciar, roda `netsh interface ipv6 set privacy state=disabled`
        "discovery": ("bool", False),
        "allow_private_addresses": ("bool", False),
        "advertise": ("strlist", []),
        "ddns_name": ("str?", None),
        "ddns_port": ("int?", None),
        "seeds": ("strlist", []),
        "reference_file": ("str?", None),
        "peers": ("strlist", []),
    },
    "nat": {
        "auto_port_mapping": ("bool", False),
        "auto_hole_punch": ("bool", True),
    },
    "relay": {
        "use_relay": ("bool", True),
        "offer_relay": ("bool", True),
    },
    "sharing": {
        "share_catalog": ("bool", True),
        "serve_enabled": ("bool", True),
    },
    "resources": ("dict", {}),
    "tempdb": ("dict", {}),
    "advanced": ("dict", {}),
    "logging": {
        "level": ("str", "INFO"),
        "file": ("str?", "data/logs/server.log"),
        "max_bytes": ("int", 5_000_000),
        "backups": ("int", 5),
        "console": ("bool", True),
    },
    "status_interval_seconds": ("float", 300.0),
    "updates": {
        "auto": ("bool", True),
        "interval_hours": ("float", 6.0),
    },
    "low_priority": ("bool", False),
    "retry": {
        "min_seconds": ("float", 5.0),
        "max_seconds": ("float", 120.0),
    },
}


def _is_comment(key):
    return isinstance(key, str) and key.startswith("_")


def _check_value(value, kind, where):
    if kind in ("str?", "int?") and value is None:
        return None
    base = kind.rstrip("?")
    if base == "str" and isinstance(value, str):
        return value
    if base == "bool" and isinstance(value, bool):
        return value
    if base == "int" and isinstance(value, int) and not isinstance(value, bool):
        return value
    if base == "float" and isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if base == "dict" and isinstance(value, dict):
        return {k: v for k, v in value.items() if not _is_comment(k)}
    if base == "strlist" and isinstance(value, list) and all(isinstance(v, str) for v in value):
        return list(value)
    names = {"str": "texto", "bool": "verdadeiro/falso", "int": "número inteiro", "float": "número",
             "dict": "objeto { }", "strlist": "lista de textos"}
    raise ConfigError(f"{where}: esperado {names.get(base, base)}"
                      f"{' (ou null)' if kind.endswith('?') else ''}, veio {value!r}.")


def _merge(schema, user, where=""):
    out = {}
    for key, spec in schema.items():
        out[key] = _merge(spec, {}, f"{where}{key}.") if isinstance(spec, dict) else (
            list(spec[1]) if isinstance(spec[1], list) else dict(spec[1]) if isinstance(spec[1], dict) else spec[1])
    for key, value in (user or {}).items():
        if _is_comment(key):
            continue
        if key not in schema:
            raise ConfigError(f"{where}{key}: opção desconhecida (confira a grafia; veja server_config.example.json).")
        spec = schema[key]
        if isinstance(spec, dict):
            if not isinstance(value, dict):
                raise ConfigError(f"{where}{key}: esperado um objeto {{ }}.")
            out[key] = _merge(spec, value, f"{where}{key}.")
        else:
            out[key] = _check_value(value, spec[0], f"{where}{key}")
    return out


def validate_config(raw):
    """Aplica os padrões, confere tipos e valores. Devolve o dicionário completo. Levanta ConfigError."""
    if not isinstance(raw, dict):
        raise ConfigError("o arquivo precisa conter um objeto { ... } no nível de cima.")
    cfg = _merge(SCHEMA, raw)
    net = cfg["network"]
    port = net["listen_port"]
    if port is not None and not 0 <= port <= 65535:
        raise ConfigError("network.listen_port: use 1-65535 (0 = porta livre qualquer; null = 47778 ou a primeira livre).")
    if net["listen_host"] not in (None, "", "::", "0.0.0.0") and parse_ip(net["listen_host"]) is None:
        raise ConfigError("network.listen_host: use null (IPv6+IPv4), \"::\", \"0.0.0.0\" ou um IP literal.")
    if cfg["logging"]["level"].upper() not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
        raise ConfigError("logging.level: use DEBUG, INFO, WARNING ou ERROR.")
    if cfg["retry"]["min_seconds"] <= 0 or cfg["retry"]["max_seconds"] < cfg["retry"]["min_seconds"]:
        raise ConfigError("retry: min_seconds > 0 e max_seconds >= min_seconds.")
    if cfg["status_interval_seconds"] < 0:
        raise ConfigError("status_interval_seconds: 0 desliga o resumo periódico; não pode ser negativo.")
    cfg["_advertise"] = _parse_advertise(net, port)
    cfg["_ddns"] = _parse_ddns(net, port)
    cfg["_seeds"] = _parse_seeds(net["seeds"])
    cfg["_peers"] = _parse_peers(net["peers"])
    _check_resources(cfg["resources"])
    _check_advanced(cfg["advanced"])
    return cfg


def _parse_advertise(net, listen_port):
    out = []
    for text in net["advertise"]:
        try:
            host, port = split_hostport(text)
        except ValueError:
            host, port = canonical_host(text.strip()), listen_port
            if parse_ip(host) is None or not port:
                raise ConfigError(f"network.advertise: {text!r} — escreva IP:porta ou [IPv6]:porta "
                                  "(sem porta, só vale com network.listen_port fixo).") from None
        if parse_ip(host) is None:
            raise ConfigError(f"network.advertise: {text!r} — use o IP público literal; nomes DNS não são aceitos "
                              "como endereço anunciado.")
        if not is_safe_remote_host(host, net["allow_private_addresses"]):
            raise ConfigError(f"network.advertise: {host} não é um endereço público (nem privado/loopback/reservado "
                              "valem; para LAN fechada use network.allow_private_addresses).")
        out.append((host, port))
    return out


def _parse_ddns(net, listen_port):
    """
    Fase 28: `network.ddns_name` (+ `ddns_port`, padrão = listen_port) é o NOME DDNS deste servidor. Serve SÓ para
    montar o convite que o operador divulga (`ucd://nome:porta/id`): o nome nunca vai no protocolo (os vizinhos só
    aceitam IP literal de terceiros) e não substitui `advertise`. Devolve (nome, porta) ou None.
    """
    name = net.get("ddns_name")
    if name is None or not name.strip():
        return None
    name = name.strip().rstrip(".").lower()
    if parse_ip(name) is not None or not valid_host(name) or "." not in name:
        raise ConfigError(f"network.ddns_name: {name!r} — use um nome DNS completo (ex.: meuno.duckdns.org), "
                          "não um IP.")
    port = net.get("ddns_port") or listen_port
    if not port or isinstance(port, bool) or not 1 <= port <= 65535:
        raise ConfigError("network.ddns_name: informe network.ddns_port ou fixe network.listen_port "
                          "(o convite precisa de uma porta).")
    return name, int(port)


def _parse_seeds(items):
    out = []
    for text in items:
        try:
            out.append(parse_invite(text))
        except ValueError as exc:
            raise ConfigError(f"network.seeds: {text!r} — {exc}") from None
    return out


def _parse_peers(items):
    out = []
    for text in items:
        if text.strip().startswith("ucd://"):
            try:
                node_id, host, port = parse_invite(text)
            except ValueError as exc:
                raise ConfigError(f"network.peers: {text!r} — {exc}") from None
            out.append((host, port, node_id))
            continue
        try:
            host, port = split_hostport(text)
        except ValueError as exc:
            raise ConfigError(f"network.peers: {text!r} — use IP:porta, [IPv6]:porta, nome:porta ou um convite "
                              f"ucd://. ({exc})") from None
        out.append((host, port, None))
    return out


def _check_resources(values):
    for key, val in values.items():
        if key not in RESOURCE_FIELDS:
            raise ConfigError(f"resources.{key}: opção desconhecida. Válidas: {', '.join(RESOURCE_FIELDS)}.")
        if key == "auto_evict":
            if not isinstance(val, bool):
                raise ConfigError("resources.auto_evict: esperado verdadeiro/falso.")
        elif isinstance(val, bool) or not isinstance(val, int):
            raise ConfigError(f"resources.{key}: esperado número inteiro.")


def _override(obj, values, where):
    names = {f.name for f in dataclasses.fields(obj)}
    for key, val in values.items():
        if _is_comment(key):
            continue
        if key not in names:
            raise ConfigError(f"{where}.{key}: opção desconhecida.")
        cur = getattr(obj, key)
        if dataclasses.is_dataclass(cur):
            raise ConfigError(f"{where}.{key}: é um grupo de opções; use advanced.{key}.")
        if isinstance(cur, bool):
            ok = isinstance(val, bool)
        elif isinstance(cur, int):
            ok = isinstance(val, int) and not isinstance(val, bool)
        elif isinstance(cur, float):
            ok = isinstance(val, (int, float)) and not isinstance(val, bool)
            val = float(val) if ok else val
        elif isinstance(cur, str):
            ok = isinstance(val, str)
        else:
            raise ConfigError(f"{where}.{key}: não pode ser alterado por arquivo (use a chave própria dele).")
        if not ok:
            raise ConfigError(f"{where}.{key}: tipo errado (esperado {type(cur).__name__}), veio {val!r}.")
        setattr(obj, key, val)


def _check_advanced(advanced):
    probe = NodeConfig()
    for section, values in advanced.items():
        if section not in ADVANCED_SECTIONS:
            raise ConfigError(f"advanced.{section}: seção desconhecida. Válidas: {', '.join(ADVANCED_SECTIONS)}.")
        if not isinstance(values, dict):
            raise ConfigError(f"advanced.{section}: esperado um objeto {{ }}.")
        _override(ADVANCED_SECTIONS[section](probe), values, f"advanced.{section}")


def load_config(path):
    """Lê JSON (`.json`) ou TOML (`.toml`) e valida. Devolve (config completa, pasta do arquivo)."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as exc:
        raise ConfigError(f"não consegui ler {path}: {exc}") from exc
    try:
        if str(path).lower().endswith(".toml"):
            try:
                import tomllib
            except ImportError as exc:  # pragma: no cover - Python < 3.11
                raise ConfigError("TOML exige Python 3.11+; use JSON.") from exc
            raw = tomllib.loads(data.decode("utf-8"))
        else:
            raw = json.loads(data.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{path}: arquivo malformado: {exc}") from exc
    return validate_config(raw), os.path.dirname(os.path.abspath(path))


def _resolve(base_dir, path):
    return path if os.path.isabs(path) else os.path.normpath(os.path.join(base_dir, path))


# --------------------------------------------------------------------------
# Serviço
# --------------------------------------------------------------------------

class HostService(ShareService):
    """`ShareService` que aplica a configuração do servidor a TODO nó que cria (ligar/religar a rede)."""

    def __init__(self, cfg, *args, **kw):
        self._host_cfg = cfg                  # antes do super(): ele já cria um nó adormecido
        super().__init__(*args, **kw)

    def _fresh_node_config(self):
        config = super()._fresh_node_config()
        cfg = self._host_cfg
        for section, values in cfg["advanced"].items():           # primeiro o avançado...
            _override(ADVANCED_SECTIONS[section](config), values, f"advanced.{section}")
        net = cfg["network"]                                       # ... e as chaves próprias vencem
        config.listen_host = net["listen_host"] or None
        config.listen_port = net["listen_port"]
        config.prefer_ipv6 = net["prefer_ipv6"]
        config.discovery = net["discovery"]
        config.allow_private_addresses = net["allow_private_addresses"]
        config.advertise = list(cfg["_advertise"])
        known = {e[0] for e in config.seeds}
        config.seeds = list(config.seeds) + [s for s in cfg["_seeds"] if s[0] not in known]
        return config


def reference_file_path(cfg, base_dir):
    """`reference_nodes.json` do servidor: `network.reference_file`, senão ao lado do config, senão ao lado do programa."""
    explicit = cfg["network"]["reference_file"]
    return find_reference_file(_resolve(base_dir, explicit) if explicit else None, base_dir)


def check_references(cfg, base_dir):
    """Para `--check`: devolve (caminho, ReferenceNodes, [problemas]). Arquivo pedido em `reference_file` e
    inexistente é problema; arquivo padrão ausente é normal (servidor sem referências além de network.seeds)."""
    path = reference_file_path(cfg, base_dir)
    refs = load_reference_nodes(path)
    problems = list(refs.errors)
    if cfg["network"]["reference_file"] and not refs.exists:
        problems.insert(0, "network.reference_file: arquivo não encontrado")
    return path, refs, problems


def build_service(cfg, base_dir):
    data_dir = _resolve(base_dir, cfg["data_dir"])
    store_dir = _resolve(base_dir, cfg["store_dir"]) if cfg["store_dir"] else os.path.join(data_dir, "store")
    service = HostService(cfg, data_dir, store_dir=store_dir, system=NullIntegration(), use_instance_lock=False,
                          reference_file=reference_file_path(cfg, base_dir))
    s = service.settings                      # só em memória: o arquivo de configuração é a fonte da verdade
    s.consent_given = s.network_enabled = True
    s.auto_port_mapping = cfg["nat"]["auto_port_mapping"]
    s.auto_hole_punch = cfg["nat"]["auto_hole_punch"]
    s.use_relay = cfg["relay"]["use_relay"]
    s.offer_relay = cfg["relay"]["offer_relay"]
    s.share_catalog = cfg["sharing"]["share_catalog"]
    s.serve_enabled = cfg["sharing"]["serve_enabled"]
    try:
        if cfg["resources"]:
            service.update_resources(**cfg["resources"])          # valida, aplica ao nó e grava resources.json
        if cfg["tempdb"]:
            service.update_tempdb(**cfg["tempdb"])
    except (ShareError, TypeError, ValueError) as exc:
        service.shutdown()
        raise ConfigError(f"resources/tempdb: {exc}") from exc
    return service


# --------------------------------------------------------------------------
# Laço principal
# --------------------------------------------------------------------------

def _fmt_bytes(n):
    n = float(n or 0)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or unit == "TiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


class ServerHost:

    def __init__(self, cfg, base_dir):
        self.cfg = cfg
        self.base_dir = base_dir
        self.data_dir = _resolve(base_dir, cfg["data_dir"])
        self.service = None
        self._stop = threading.Event()
        self._dump = threading.Event()
        self.restart_requested = False
        self.reload_requested = False          # o painel pediu para reler a configuração
        self.log_path = None
        self._next_update = None
        self.ready = threading.Event()        # a rede subiu (testes e supervisores esperam por isto)

    def request_stop(self, reason=""):
        if reason:
            log.info("parada pedida: %s", reason)
        self._stop.set()

    def request_status(self):
        self._dump.set()

    # --------------------------------------------------------------- painel

    def control(self, cmd, authorized):
        """Pedidos do painel (sharing/control.py). Sem o segredo, só o estado resumido."""
        if cmd == "status":
            node = self.service.node if self.service else None
            out = {"running": True, "ready": self.ready.is_set(), "authorized": authorized, "pid": os.getpid(),
                   "summary": "", "peers": [], "invites": [], "node_id": "", "port": None}
            if node is not None and self.ready.is_set():
                out.update(node_id=node.node_id, port=node.tcp_port, neighbors=len(node.peers()))
                if authorized:
                    out.update(summary=self.status_line(), peers=node.peers(), invites=self.invites())
            return out
        if not authorized:
            return {"error": "sem permissão: abra o painel como administrador (ou com o usuário do servidor)"}
        if cmd == "log":
            try:
                with open(self.log_path, "rb") as f:
                    f.seek(max(0, os.fstat(f.fileno()).st_size - 30000))
                    return {"text": f.read().decode("utf-8", "replace")}
            except (OSError, TypeError):
                return {"text": "(sem arquivo de log)"}
        if cmd in ("stop", "restart"):
            self.reload_requested = cmd == "restart"
            self.request_stop("painel")
            return {"ok": True}
        return {"error": "pedido desconhecido"}

    # -------------------------------------------------------------- partida

    def _start_network(self):
        """Liga a rede com espera crescente entre tentativas. False se pediram para parar antes de subir."""
        retry = self.cfg["retry"]["min_seconds"]
        while not self._stop.is_set():
            try:
                self.service.start_network()
                self._after_start()
                return True
            except (ShareError, OSError) as exc:
                log.warning("a rede não subiu (nova tentativa em %.0f s): %s", retry, exc)
                try:
                    self.service.stop_network()
                except Exception:  # pragma: no cover
                    pass
                if self._stop.wait(retry):
                    return False
                retry = min(retry * 2, self.cfg["retry"]["max_seconds"])
        return False

    def _after_start(self):
        node = self.service.node
        net = self.cfg["network"]
        log.info("nó %s ouvindo na porta TCP %s (IPv6 %s)", node.node_id, node.tcp_port,
                 "preferido" if net["prefer_ipv6"] else "não preferido")
        log.info("libere a porta TCP %s no firewall (entrada), em IPv6 e IPv4.", node.tcp_port)
        if net["allow_private_addresses"]:
            log.warning("allow_private_addresses ligado: endereços de LAN/loopback de outros nós são aceitos. "
                        "Só use em rede fechada.")
        for text in self.invites():
            log.info("convite: %s", text)
        refs = self.service.reference_info()
        log.info("nós de referência: %d semente(s), %d bootstrap%s", len(refs["seeds"]), len(refs["bootstrap"]),
                 f" ({refs['path']})" if refs["exists"] else "")
        for warn in refs.get("warnings", ()):
            log.warning("nós de referência: %s", warn)
        if not refs["seeds"] and not refs["bootstrap"] and not self.cfg["_peers"]:
            log.warning("nenhum nó de referência configurado: este nó só será achado por quem tiver o convite dele.")
        if not self.cfg["_advertise"] and not self.cfg["nat"]["auto_port_mapping"]:
            log.info("sem network.advertise: o endereço público só será conhecido quando 2 vizinhos de redes "
                     "diferentes o confirmarem; para ser semente de entrada declare-o em network.advertise.")
        for host, port, expected in self.cfg["_peers"]:
            try:
                node.connect(host, port, expected)
            except (ShareError, ValueError) as exc:
                log.warning("par fixo %s ignorado: %s", format_hostport(host, port), exc)
        self.ready.set()

    def invites(self):
        node = self.service.node if self.service else None
        if node is None or not node.tcp_port:
            return []
        out = []
        ddns = self.cfg.get("_ddns")
        if ddns:                                   # Fase 28: o convite por NOME vai primeiro (é o que sobrevive a troca de IP)
            out.append(make_invite(node.node_id, ddns[0], ddns[1]))
        for host, port in self._own_addresses(node):
            try:
                out.append(make_invite(node.node_id, host, port))
            except ValueError:
                continue
        return out

    @staticmethod
    def _own_addresses(node):
        try:
            return node.own_addresses()
        except RuntimeError:        # tabela mudou durante a leitura (outro thread): tenta no próximo resumo
            return []

    # --------------------------------------------------------------- resumo

    def status_line(self):
        node = self.service.node
        parts = []
        try:
            topo = node.topology_status()
            parts.append(f"vizinhos={len(node.peers())}/{topo.get('limit', '?')}")
            parts.append(f"integrado={'sim' if topo.get('integrated') else 'não'}")
        except Exception:  # pragma: no cover - resumo nunca derruba o servidor
            parts.append("vizinhos=?")
        try:
            use = self.service.resource_usage()
            quota = use["quota_bytes"]
            parts.append(f"disco={_fmt_bytes(use['storage_bytes'])}" + (f"/{_fmt_bytes(quota)}" if quota else ""))
            parts.append(f"envios={use['uploads']} baixas={use['downloads']}")
        except Exception:  # pragma: no cover
            pass
        try:
            parts.append(f"nat={node.nat_status().get('state')}")
        except Exception:  # pragma: no cover
            pass
        addrs = [format_hostport(h, p) for h, p in self._own_addresses(node)]
        parts.append("endereços=" + (",".join(addrs) if addrs else "(ainda desconhecidos)"))
        return "  ".join(parts)

    # --------------------------------------------------------- atualização

    def _check_update(self):
        """Baixa e instala a última Release. True = instalou e o servidor precisa reiniciar."""
        conf = self.cfg["updates"]
        if not conf["auto"]:
            return False
        self._next_update = time.monotonic() + max(0.25, conf["interval_hours"]) * 3600
        from updates import autoupdate
        status, text = autoupdate.update_now(cancelled=self._stop.is_set)
        level = logging.WARNING if status == autoupdate.FAILED else logging.INFO
        log.log(level, "atualização: %s", text)
        self.restart_requested = status == autoupdate.UPDATED
        return self.restart_requested

    # ----------------------------------------------------------------- laço

    def _apply_ipv6_privacy(self):
        """
        Windows: a cada início, confere (sem administrador) se os endereços IPv6 temporários estão desligados e, se
        não estiverem, roda `netsh interface ipv6 set privacy state=disabled` COM administrador (direto, se o
        servidor já é administrador; senão com o pedido do UAC). Em Linux/macOS não faz nada. Desligue com
        network.ipv6_privacy_off = false. Nunca impede o servidor de subir: se falhar, só avisa o comando.
        """
        if os.name != "nt" or not self.cfg["network"]["ipv6_privacy_off"]:
            return
        from sharing import winsetup
        try:
            system = winsetup.WindowsIntegration()
            if system.ipv6_privacy_disabled() is True:
                log.info("privacidade IPv6 já está desativada (endereço IPv6 estável).")
                return
            log.info("pré-configuração com administrador: %s", winsetup.IPV6_PRIVACY_TEXT)
            result = system.configure_ipv6_privacy()
        except Exception:  # noqa: BLE001
            log.exception("falha ao aplicar a privacidade IPv6")
            return
        if result.ok:
            log.info("privacidade IPv6 desativada.")
        else:
            log.warning("não foi possível aplicar a privacidade IPv6 (%s). Rode como administrador: %s",
                        result.message, winsetup.IPV6_PRIVACY_TEXT)

    def run(self):
        os.makedirs(self.data_dir, exist_ok=True)
        lock = InstanceLock(self.data_dir, ROLE_BACKGROUND)
        if not lock.acquire():
            log.error("a pasta de dados %s já está em uso por outro processo.", self.data_dir)
            return EXIT_BUSY
        control = None
        try:
            try:
                control = ControlServer(self.data_dir, self.control)
                control.start()
            except OSError as exc:
                log.warning("sem canal para o painel: %s", exc)
            if self._check_update():
                return EXIT_OK
            if self.cfg["low_priority"]:
                lower_process_priority()
            self._apply_ipv6_privacy()
            self.service = build_service(self.cfg, self.base_dir)
            if self._start_network():
                self._supervise()
            return EXIT_OK
        finally:
            if self.service is not None:
                log.info("encerrando a rede...")
                self.service.shutdown()
            if control is not None:
                control.close()
            lock.release()
            log.info("servidor encerrado.")

    def _supervise(self):
        interval = self.cfg["status_interval_seconds"]
        next_status = time.monotonic() + interval if interval else None
        while not self._stop.wait(SUPERVISE_SECONDS):
            if not self.service.node.running:
                log.error("o nó P2P parou sozinho; religando a rede.")
                self.ready.clear()
                try:
                    self.service.stop_network()
                except Exception:  # pragma: no cover
                    log.exception("erro ao parar o nó morto")
                if not self._start_network():
                    return
            now = time.monotonic()
            if self._dump.is_set() or (next_status is not None and now >= next_status):
                self._dump.clear()
                log.info("%s", self.status_line())
                if next_status is not None:
                    next_status = now + interval
            if self._next_update is not None and now >= self._next_update and self._check_update():
                return


# --------------------------------------------------------------------------
# Linha de comando
# --------------------------------------------------------------------------

EXAMPLE_FILENAME = "server_config.example.json"


def configure_logging(cfg, base_dir, verbose=False):
    root = logging.getLogger("ucd")
    for h in list(root.handlers):
        if getattr(h, "_ucd_headless", False):
            root.removeHandler(h)
    level = logging.DEBUG if verbose else getattr(logging, cfg["logging"]["level"].upper())
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    handlers = []
    if cfg["logging"]["console"]:
        handlers.append(logging.StreamHandler(sys.stdout))
    if cfg["logging"]["file"]:
        path = _resolve(base_dir, cfg["logging"]["file"])
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            handlers.append(RotatingFileHandler(path, maxBytes=max(10_000, cfg["logging"]["max_bytes"]),
                                                backupCount=max(0, cfg["logging"]["backups"]), encoding="utf-8"))
        except OSError as exc:
            print(f"aviso: sem arquivo de log ({exc}); seguindo só no console.", file=sys.stderr)
    for h in handlers:
        h._ucd_headless = True
        h.setFormatter(fmt)
        root.addHandler(h)
    root.setLevel(level)


def _install_signals(host):
    def stop(signum, _frame):
        host.request_stop(signal.Signals(signum).name)

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):            # SIGBREAK: Ctrl+Break no Windows
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, stop)
            except (ValueError, OSError):  # pragma: no cover - fora do thread principal
                pass
    usr1 = getattr(signal, "SIGUSR1", None)
    if usr1 is not None:
        try:
            signal.signal(usr1, lambda *_: host.request_status())   # `kill -USR1 <pid>` imprime o resumo agora
        except (ValueError, OSError):  # pragma: no cover
            pass


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="main_terminal.py", description="Universal Case Designer: nó P2P sem interface, para servidores.")
    parser.add_argument("-c", "--config", default=DEFAULT_CONFIG_NAME,
                        help=f"arquivo de configuração .json/.toml (padrão: {DEFAULT_CONFIG_NAME})")
    parser.add_argument("--write-example", metavar="ARQUIVO", help="grava uma configuração de exemplo e sai")
    parser.add_argument("--check", action="store_true", help="só valida a configuração e sai")
    parser.add_argument("--show-id", action="store_true",
                        help="mostra o id do nó e os convites (de network.advertise) e sai; cria a identidade se não houver")
    parser.add_argument("-v", "--verbose", action="store_true", help="registro detalhado (DEBUG)")
    args = parser.parse_args(argv)

    try:                                    # temporários em data/temp (nada do programa fora de "data")
        from app_paths import use_data_temp
        use_data_temp()
    except Exception:  # noqa: BLE001
        pass

    if args.write_example:
        if os.path.exists(args.write_example):
            print(f"{args.write_example} já existe; não sobrescrevo.", file=sys.stderr)
            return EXIT_CONFIG
        with open(args.write_example, "w", encoding="utf-8") as f:
            json.dump(example_config(), f, indent=2, ensure_ascii=False)
            f.write("\n")
        print(f"exemplo gravado em {args.write_example}")
        return EXIT_OK

    try:
        cfg, base_dir = load_config(args.config)
    except ConfigError as exc:
        print(f"configuração inválida: {exc}", file=sys.stderr)
        if not os.path.exists(args.config):
            print(f"dica: python main_terminal.py --write-example {DEFAULT_CONFIG_NAME}", file=sys.stderr)
        return EXIT_CONFIG
    if args.check:
        ref_path, refs, problems = check_references(cfg, base_dir)
        n_seeds = len(refs.seeds) + len(cfg["_seeds"])
        print(f"nós de referência: {n_seeds} semente(s), {len(refs.bootstrap)} bootstrap"
              + (f" ({ref_path})" if refs.exists else " (sem reference_nodes.json)"))
        for problem in problems:
            print(f"  AVISO: {problem}", file=sys.stderr)
        for warn in refs.warnings:                 # Fase 28: recomendações (IP fixo em vez de DDNS) não reprovam a checagem
            print(f"  DICA: {warn}", file=sys.stderr)
        if problems:
            return EXIT_CONFIG
        print(f"configuração OK ({args.config})")
        return EXIT_OK
    if args.show_id:
        data_dir = _resolve(base_dir, cfg["data_dir"])
        os.makedirs(data_dir, exist_ok=True)
        identity = NodeIdentity.load_or_create(data_dir)
        print(f"id do nó: {identity.node_id}")
        if cfg["_ddns"]:
            print(f"convite (DDNS, recomendado):  {make_invite(identity.node_id, *cfg['_ddns'])}")
        for host, port in cfg["_advertise"]:
            print(f"convite:  {make_invite(identity.node_id, host, port)}")
        if not cfg["_advertise"] and not cfg["_ddns"]:
            print("(sem network.ddns_name nem network.advertise: não há endereço declarado para montar um convite)")
        return EXIT_OK

    configure_logging(cfg, base_dir, args.verbose)
    host = ServerHost(cfg, base_dir)
    host.log_path = _resolve(base_dir, cfg["logging"]["file"]) if cfg["logging"]["file"] else None
    _install_signals(host)
    try:
        code = host.run()                    # ao voltar, a rede já parou e a trava foi solta
        if host.restart_requested:
            restart_server()
        while host.reload_requested and code == EXIT_OK:      # "Reiniciar" do painel: mesmo processo
            console = cfg["logging"]["console"]
            try:
                cfg, base_dir = load_config(args.config)
            except ConfigError as exc:
                log.error("configuração inválida (mantida a anterior): %s", exc)
            cfg["logging"]["console"] = console              # o executável sem janela continua sem console
            configure_logging(cfg, base_dir, args.verbose)
            host = ServerHost(cfg, base_dir)
            host.log_path = _resolve(base_dir, cfg["logging"]["file"]) if cfg["logging"]["file"] else None
            _install_signals(host)
            code = host.run()
            if host.restart_requested:
                restart_server()
        return code
    except ConfigError as exc:
        log.error("configuração inválida: %s", exc)
        return EXIT_CONFIG
    except Exception:  # noqa: BLE001 - última barreira: registra e sai com código de erro
        log.exception("erro inesperado")
        return EXIT_ERROR


def restart_server():
    """Reabre o servidor já atualizado, com as mesmas opções. No Linux mantém o PID (bom para o systemd)."""
    from sharing.winsetup import launch_args
    from updates.installer import restart_env

    args = launch_args(*sys.argv[1:])
    if "--service-run" in sys.argv:          # a tarefa do arranque reabre em até 5 minutos
        log.info("versão nova instalada; o servidor volta em até 5 minutos")
        return
    log.info("reiniciando para usar a versão nova")
    logging.shutdown()
    if os.name != "nt":
        os.execve(args[0], args, restart_env())
    import subprocess
    flags = (getattr(subprocess, "DETACHED_PROCESS", 0x8) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200))
    subprocess.Popen(args, env=restart_env(), creationflags=flags, close_fds=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def example_config():
    """Configuração de exemplo, com `_comentarios` (chaves que começam com `_` são ignoradas)."""
    return {
        "_comentario": "Chaves que começam com _ são comentários. Caminhos relativos valem a partir da pasta DESTE arquivo.",
        "data_dir": "data/server",
        "store_dir": None,
        "network": {
            "_comentario_porta": "Libere esta porta TCP no firewall (IPv6 e IPv4). null = 47778 ou a primeira livre.",
            "listen_port": 47778,
            "_comentario_host": "null = IPv6 + IPv4 (pilha dupla). \"0.0.0.0\" = só IPv4. \"::\" = pilha dupla explícita.",
            "listen_host": None,
            "prefer_ipv6": True,
            "ipv6_privacy_off": True,
            "_comentario_discovery": "Multicast da LAN: servidor de internet normalmente deixa desligado.",
            "discovery": False,
            "allow_private_addresses": False,
            "_comentario_advertise": "IP(s) público(s) fixos deste servidor. Obrigatório para ser semente de entrada. IPv6 entre colchetes.",
            "advertise": [],
            "_comentario_ddns": "NOME DDNS deste servidor (ex.: meuno.duckdns.org) para o convite que você divulga: o nome "
                                "acompanha o IP quando ele muda. Só monta o convite (--show-id/log); a porta é ddns_port ou listen_port.",
            "ddns_name": None,
            "ddns_port": None,
            "_comentario_seeds": "Convites ucd://... de outros servidores/sementes para entrar na rede.",
            "seeds": [],
            "_comentario_reference_file": "Arquivo JSON só com os nós de referência (o MESMO formato que a interface usa). "
                                          "null = reference_nodes.json ao lado deste arquivo ou do programa, se existir.",
            "reference_file": None,
            "_comentario_peers": "Pares para manter conectados: IP:porta, [IPv6]:porta, nome:porta ou convite ucd://.",
            "peers": [],
        },
        "nat": {"auto_port_mapping": False, "auto_hole_punch": True},
        "relay": {
            "use_relay": True,
            "_comentario_offer": "true = oferece relay de dados a nós atrás de NAT (gasta a banda DESTE servidor).",
            "offer_relay": True,
        },
        "sharing": {"share_catalog": True, "serve_enabled": True},
        "resources": {
            "_comentario": "max_store_bytes: cota de disco (0 = sem limite). *_rate_bps: bytes/s (0 = sem limite).",
            "max_store_bytes": 50 * 1024 ** 3,
            "auto_evict": True,
            "upload_rate_bps": 0,
            "download_rate_bps": 0,
            "max_uploads": 20,
            "max_downloads": 10,
        },
        "tempdb": {},
        "advanced": {
            "_comentario": "Ajuste fino: seções node, transfer, topology, search, catalog, punch, relay, nat; ex.: {\"node\": {\"max_transfer_links\": 128}}",
        },
        "logging": {"level": "INFO", "file": "data/logs/server.log", "max_bytes": 5_000_000, "backups": 5, "console": True},
        "status_interval_seconds": 300,
        "updates": {
            "_comentario": "auto = baixa e instala sozinho a última Release do GitHub e reinicia o servidor.",
            "auto": True,
            "interval_hours": 6,
        },
        "low_priority": False,
        "retry": {"min_seconds": 5, "max_seconds": 120},
    }
