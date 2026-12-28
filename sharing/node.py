"""
Nó P2P (Fase 2).

Roda num thread próprio, com seu próprio loop `asyncio`: o editor CAD
nunca espera pela rede. Não importa Qt. A comunicação com a interface é
por callback (`on_event`), chamado DENTRO do thread do nó; na interface,
use `ui/node_bridge.py`, que converte os eventos em sinais Qt.

Eventos (dict com a chave "type"):
  started, discovery_unavailable, discovered, peer_connected,
  peer_disconnected, message

O que a Fase 2 faz:
  - escuta conexões TCP, cifradas e autenticadas (secure_channel);
  - descobre pares na LAN (discovery) ou conecta por IP:porta;
  - mantém no máximo uma conexão por par e reconecta sozinho, com espera
    crescente, quando a conexão cai;
  - detecta conexão morta por ping/pong;
  - troca mensagens de texto curtas. Só DADOS circulam: nenhuma mensagem
    recebida é interpretada como código.

Fase 3 (armazenamento distribuído): se o nó recebe um `ContentStore`, ele
  - anuncia aos pares quais pacotes (hashes SHA-256) possui;
  - serve esses pacotes a quem pedir, dentro de limites de recursos;
  - baixa pacotes pedidos por hash (`fetch`/`request`), verifica hash e
    esquema e só então grava (veja sharing/transfer.py);
  - sabe quem está servindo o quê (`providers`/`availability`).
Sem `store`, o nó se comporta exatamente como na Fase 2.

Eventos novos (Fase 3): inventory, transfer_started, transfer_progress,
content_received, transfer_failed.

Fase 4 (catálogo e busca): além dos hashes, o nó anuncia os METADADOS leves dos
pacotes que guarda (título, marca, modelo, tags, versão, tamanho) e junta o que
os pares anunciam num índice local (sharing/catalog.py). `node.search(...)`
procura nesse índice sem baixar nada e diz se cada resultado está `local`,
`available` (algum par conectado serve) ou `unavailable`. Os metadados vindos da
rede são só alegações até o pacote ser baixado e conferido; quem alegar algo
diferente do pacote real é ignorado (evento `catalog_mismatch`). Sem `store`,
nada disso existe.

Eventos novos (Fase 4): catalog_updated, catalog_mismatch.
"""

import asyncio
import json
import logging
import os
import random
import threading
from concurrent.futures import ThreadPoolExecutor
import time
import uuid
from dataclasses import dataclass, field

from sharing.addrpolicy import (
    is_limit_exempt, is_safe_remote_address, is_safe_remote_host, network_key, source_key,
)
from sharing import reputation as rep_mod
from sharing.bans import BANS_FILENAME, BanState
from sharing.catalog import (
    CATALOG_KINDS, CatalogConfig, CatalogIndex, CatalogManager,
)
from sharing.discovery import DEFAULT_GROUP, DEFAULT_PORT, Discovery
from sharing.errors import ShareError
from sharing.identity import NodeIdentity
from sharing.ids import is_content_hash
from sharing.moderation import MODERATION_KINDS, ModerationManager
from sharing.netaddr import (
    canonical_host, family_rank, format_hostport, is_ipv6, make_listen_socket, open_connection_ipv6_first, parse_ip,
    sort_hints,
)
from sharing.nat import NatConfig, NatManager, is_public_ip
from sharing.envelope import RateBucket
from sharing.peercache import PeerCache, make_invite, parse_invite
from sharing.punch import PunchConfig, PunchManager
from sharing.ratings import RATING_KINDS, RatingManager
from sharing.relay import RELAY_KINDS, RelayConfig, RelayManager
from sharing.netsearch import NetSearch, SearchConfig
from sharing.power import ActivityGovernor, SearchPriority, tune_writer
from sharing import safejson
from sharing.secure_channel import DEFAULT_MAX_FRAME, ChannelError, SecureChannel
from sharing.topology import (
    DISCOVERY_LIMIT, TOPOLOGY_KINDS, TopologyConfig, TopologyManager,
)
from sharing.transfer import (
    MIN_FRAME_FOR_TRANSFER, TRANSFER_KINDS, TransferConfig, TransferManager,
)

log = logging.getLogger("ucd.sharing.node")


def blocking_pool_size():
    """Threads do pool de E/S do nó: 2 por núcleo, entre 8 e 32 (o padrão do asyncio é no máximo 32 e menor em CPUs fracas)."""
    return max(8, min(32, (os.cpu_count() or 4) * 2))

# Origens de endereço que vêm de OUTRO nó (passam pelo filtro de sharing/addrpolicy.py).
_REMOTE_SOURCES = frozenset({"alt", "swap"})

MAX_TEXT = 4096
DEFAULT_TCP_PORT = 47778


@dataclass
class NodeConfig:
    listen_host: object = None        # Fase 22: None = pilha dupla (IPv6 + IPv4; sem IPv6 no sistema, só IPv4). "0.0.0.0" = só IPv4
    prefer_ipv6: bool = True          # Fase 22: IPv6 primeiro ao discar e ao anunciar endereços; IPv4 é o plano B
    listen_port: object = None        # None: tenta 47778 e, se ocupada, uma porta livre
    discovery: bool = True
    discovery_group: str = DEFAULT_GROUP
    discovery_port: int = DEFAULT_PORT
    announce_interval: float = 5.0
    max_peers: int = DISCOVERY_LIMIT  # §2.1: limite da malha de DESCOBERTA (transferência tem limites próprios)
    max_frame: int = DEFAULT_MAX_FRAME
    max_handshakes: int = 8           # handshakes simultâneos aceitos
    max_handshakes_per_ip: int = 2    # Fase 13: ... dos quais, por IP de origem
    max_handshakes_per_subnet: int = 4  # Fase 13: ... e por /24 (IPv4) ou /48 (IPv6)
    max_peers_per_subnet: int = 2     # Fase 13: vizinhos da malha vindos da mesma sub-rede
    handshake_timeout: float = 5.0
    ping_interval: float = 60.0       # Fase 16: ping minúsculo por TCP em conexões paradas, 1 vez por minuto
    ping_timeout: float = 150.0       # sem NENHUM quadro por tanto tempo: a conexão é considerada morta
    tcp_keepalive_idle: float = 60.0  # Fase 16: keepalive do próprio sistema (não acorda o Python)
    power_saving: bool = True         # Fase 16: rotinas periódicas desaceleram quando a rede está ociosa
    idle_after: float = 20.0          # ... sem busca, transferência ou conexão nova por tanto tempo
    idle_factor: float = 6.0          # ... os intervalos periódicos ficam tantas vezes maiores
    reconnect_min: float = 1.0
    reconnect_max: float = 30.0
    discovered_ttl: float = 60.0      # esquece par descoberto que sumiu
    higher_id_dial_delay: float = 3.0 # o lado de id maior espera antes de discar
    transfer: TransferConfig = field(default_factory=TransferConfig)  # Fase 3
    catalog: CatalogConfig = field(default_factory=CatalogConfig)     # Fase 4
    topology: TopologyConfig = field(default_factory=TopologyConfig)  # Fase 6.5
    search: SearchConfig = field(default_factory=SearchConfig)        # Fase 6.5
    admission_wait: float = 0.25      # quanto o aceitador espera pelo `link_req` (pares antigos não mandam)
    admission_timeout: float = 1.5    # quanto quem disca espera pela resposta (aceitador antigo não responde)
    max_transfer_links: int = 64      # conexões de TRANSFERÊNCIA (fora do limite de 15 da descoberta)
    max_links_per_subnet: int = 4     # Fase 22: ... das quais, no máximo tantas por /24 (IPv4) ou /48 (IPv6)
    link_evict_idle: float = 5.0      # Fase 22: com os 64 slots cheios, o link ocioso há mais que isto cede a vaga
    max_discovered_targets: int = 64  # Fase 22: alvos criados por anúncios multicast da LAN (antes: sem teto)
    obs_quorum: int = 2               # Fase 22: sub-redes DIFERENTES que precisam concordar com o nosso endereço visto
    light_rate: float = 5.0           # Fase 22: `ping`/`msg` aceitos por segundo, por conexão
    light_burst: int = 20
    link_idle_timeout: float = 60.0
    allow_mesh_fallback: bool = True  # sem endereço discável (NAT), a transferência usa a conexão da malha
    bans_path: object = None          # arquivo bans.json (None: só em memória)
    reputation_path: object = None    # Fase 25: arquivo reputation.json (histórico dos outros nós; None: só em memória)
    blue_list: object = None          # Fase 25: `BlueList` (None: lê sharing/blue_list.json, assinado pelo administrador)
    nat: NatConfig = field(default_factory=NatConfig)                 # Fase 8: porta no roteador (NAT-PMP/UPnP)
    punch: PunchConfig = field(default_factory=PunchConfig)           # Fase 10: furo de NAT coordenado
    peer_cache_path: object = None                                    # Fase 10: arquivo do cache de pares (None = sem cache)
    relay: RelayConfig = field(default_factory=RelayConfig)           # Fase 12: relay de dados por nó público
    seeds: list = field(default_factory=list)                         # Fase 12: [(node_id, host, porta)] sementes de entrada
    # Fase 13 (segurança): endereços que OUTROS nós mandam (alt, troca, mapa de rotas, obs) só valem se
    # forem IP público e porta >= 1024. True libera LAN/loopback (rede local fechada, testes).
    allow_private_addresses: bool = False
    # Fase 23 (servidor sem interface): endereços PÚBLICOS fixos deste nó, [(host, porta)]. Um servidor de entrada na
    # rede conhece o próprio endereço; sem isto ele só o descobriria por quórum de vizinhos (que ainda não existem).
    advertise: list = field(default_factory=list)


class _Target:
    """Endereço que o nó tenta manter conectado."""

    def __init__(self, host, port, expected_id=None, discovered=False, initial_delay=0.0):
        self.host = host
        self.port = port
        self.expected_id = expected_id
        self.discovered = discovered
        self.initial_delay = initial_delay
        self.last_seen = time.monotonic()
        self.task = None


class _Conn:
    def __init__(self, channel, kind="mesh"):
        self.channel = channel
        self.peer_id = channel.peer_id
        self.since = time.time()
        self.last_rx = time.monotonic()
        self.replaced = False
        self.closed = False
        self.kind = kind              # "mesh" (descoberta) ou "link" (transferência)
        self.listen_port = None       # porta TCP em que o par escuta (informada no link_req/link_ok)
        self.swap_capable = False     # entende a troca de aresta (protocolo v2)
        self.relay_capable = False    # Fase 12: o par se declarou relay (`rly` no link_req/link_ok)
        self.relayed = False          # Fase 12: link que atravessa um relay (ponta a ponta cifrado)
        self.relay_via = None
        self.last_use = time.monotonic()
        self.light = None             # Fase 22: balde de `ping`/`msg` (criado por quem registra a conexão)
        self.light_drops = 0
        self.done = asyncio.Event()   # sinaliza o fim da conexão


class DialResult:
    """Resultado de `Node.dial`."""

    def __init__(self, ok, reason="", peer_id=None, conn=None, alt=None, swap=None):
        self.ok = ok
        self.reason = reason
        self.peer_id = peer_id
        self.conn = conn
        self.alt = alt or []
        self.swap = swap


class Node:

    def __init__(self, identity: NodeIdentity, config: NodeConfig = None, on_event=None,
                 store=None, is_blocked=None, moderation=None, ratings=None, search_observer=None):
        self.identity = identity
        # Fase 18: `(dados_da_consulta, origem|None, id)` -> chamado a cada pesquisa que passa por este nó
        self.search_observer = search_observer
        self.config = config or NodeConfig()
        self._on_event = on_event
        self._store = store
        self._moderation = moderation       # Fase 6: ModerationState (opcional)
        self._ratings = ratings             # Fase 7: RatingState (opcional)
        if ratings is not None:
            ratings.set_identity(identity.node_id)
        self._user_is_blocked = is_blocked
        if moderation is not None:
            moderation.set_identity(identity.author_uuid, identity.node_id)

            def is_blocked(h, _user=is_blocked, _mod=moderation):
                return bool((_user(h) if _user is not None else False) or _mod.is_blocked(h))
        self._is_blocked = is_blocked
        self._tm = None
        self._cm = None
        self._mm = None
        self._rm = None
        self._topo = None
        self._ns = None
        self._index = None
        self.reputation = rep_mod.ReputationBook(self.config.reputation_path)          # Fase 25
        self.blue_list = self.config.blue_list if self.config.blue_list is not None else rep_mod.BlueList.load()
        self.bans = BanState(self.config.bans_path, reputation=self.reputation, blue=self.blue_list,
                             self_id=identity.node_id)
        try:
            self.reputation.load()          # já na criação: a interface mostra a situação mesmo com a rede desligada
        except Exception:  # pragma: no cover
            log.warning("não foi possível ler reputation.json", exc_info=True)
        self.governor = ActivityGovernor(self.config.idle_after, self.config.idle_factor,
                                         enabled=self.config.power_saving)   # Fase 16: economia em ociosidade
        self.gate = SearchPriority()                                       # Fase 16: busca antes de enviar blocos
        self._keepalive_task = None
        self._links = {}                    # peer_id -> _Conn de transferência (fora do limite da malha)
        self._link_dials = {}               # peer_id -> tarefa de discagem em andamento
        self.addr_book = {}                 # chave -> {"id","host","port","src","seen"}
        self._ref_nodes = []                # Fase 26: [(node_id|None, host, porta)] referências, em ORDEM DE REGISTRO
        self._observed_hosts = {}           # host que os vizinhos dizem ver em nós
        self._nat = None                    # Fase 8: NatManager (só com config.nat.enabled)
        self._peer_cache = None             # Fase 10: PeerCache (só com config.peer_cache_path)
        self._punch = None                  # Fase 10: PunchManager (sempre; só repassa se `punch.enabled` for False)
        self._relay = None                  # Fase 12: RelayManager
        self._accepting = False
        if store is not None:
            self._index = CatalogIndex(store, config=self.config.catalog,
                                       is_blocked=self._user_is_blocked, moderation=moderation)
        if store is not None and self.config.max_frame < MIN_FRAME_FOR_TRANSFER:
            raise ShareError(
                f"max_frame deve ser de pelo menos {MIN_FRAME_FOR_TRANSFER} bytes "
                "para trocar pacotes."
            )
        self._loop = None
        self._thread = None
        self._ready = threading.Event()
        self._start_error = None
        self._server = None
        self._discovery = None
        self._stopping = False
        self._tcp_port = None
        # Só mexidos no thread do nó:
        self._peers = {}
        self._static_targets = {}
        self._discovered_targets = {}
        self._known_addr = {}
        self._active_handshakes = 0
        self._hs_by_ip = {}               # handshakes em andamento por IP de origem
        self._hs_by_net = {}              # ... e por sub-rede
        # Cópia para leitura por outros threads:
        self._public_lock = threading.Lock()
        self._public_peers = []

    # ------------------------------------------------------------------ API

    @property
    def node_id(self):
        return self.identity.node_id

    @property
    def tcp_port(self):
        return self._tcp_port

    @property
    def running(self):
        """Fase 23: True enquanto o thread do nó está vivo (vigilância do servidor sem interface)."""
        return self._thread is not None and self._thread.is_alive()

    def start(self, timeout=10.0):
        if self._thread is not None:
            raise ShareError("O nó já foi iniciado.")
        self._thread = threading.Thread(target=self._run, name="ucd-p2p-node", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout):
            raise ShareError("Tempo esgotado ao iniciar o nó P2P.")
        if self._start_error is not None:
            raise ShareError(f"Falha ao iniciar o nó P2P: {self._start_error}") from self._start_error

    def stop(self, timeout=10.0):
        if self._thread is None or self._loop is None:
            return
        loop = self._loop
        if loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(self._shutdown(), loop).result(timeout)
            except Exception:  # pragma: no cover
                log.exception("erro ao encerrar o nó")
            loop.call_soon_threadsafe(loop.stop)
        self._thread.join(timeout)
        self._thread = None

    def peers(self):
        with self._public_lock:
            return [dict(p) for p in self._public_peers]

    def connect(self, host, port, expected_id=None):
        """Mantém uma conexão com host:port (reconecta sozinho se cair)."""
        port = int(port)
        if not (1 <= port <= 65535):
            raise ValueError("Porta inválida.")
        host = canonical_host(str(host))
        if not host or len(host) > 253:
            raise ValueError("Endereço inválido.")
        self._call(self._add_static_target(host, port, expected_id))

    def send(self, peer_id, text, timeout=5.0):
        """Envia texto a um par conectado. Retorna True se enviou."""
        payload = self._encode_text(text)
        return bool(self._call(self._send_payload(peer_id, payload), timeout))

    def broadcast(self, text, timeout=5.0):
        """Envia texto a todos os pares conectados. Retorna quantos receberam."""
        payload = self._encode_text(text)
        return int(self._call(self._broadcast_payload(payload), timeout))

    # ------------------------------------------- topologia e banimentos (Fase 6.5)

    @property
    def topology(self):
        """`TopologyManager` (None com o nó parado). Use `topology_status()` de outros threads."""
        return self._topo

    def topology_status(self):
        """Resumo da topologia: grau, limite, vagas, registros do mapa, trocas, banimentos."""
        if self._topo is None:
            return {"degree": 0, "limit": self.config.max_peers, "deficit": self.config.max_peers,
                    "integrated": False, "records": 0, "suspects": 0, "with_spare": 0,
                    "reservations": 0, "pending": 0, "bans": len(self.bans.active_entries())}
        return self._call_sync(self._topo.status)

    @property
    def integrated(self):
        """True quando já recebeu a lista de banimentos de algum vizinho (ou ficou sozinho tempo suficiente)."""
        return bool(self._topo is not None and self._topo.integrated)

    def route_map(self):
        """Cópia do mapa de rotas: {node_id: {"ver","neighbors","degree","capacity","suspect"}}."""
        def snap():
            out = {}
            for nid in self._topo.map.known_nodes():
                rec = self._topo.map.get(nid)
                if rec is not None:
                    out[nid] = {"ver": rec["ver"], "neighbors": sorted(rec["data"]["nbrs"]),
                                "degree": rec["data"]["deg"], "capacity": rec["data"]["cap"],
                                "state": rec["data"]["st"], "suspect": rec["suspect"]}
            return out
        if self._topo is None:
            raise ShareError("O nó P2P não está em execução.")
        return self._call_sync(snap)

    def ban_list(self):
        """Banimentos e bloqueios locais ativos (cada um com escopo `network` ou `local`)."""
        return self.bans.active_entries()

    def is_banned(self, node_id):
        return self.bans.is_banned(node_id)

    def block_peer(self, node_id, seconds=None):
        """Bloqueio SÓ local (não é propagado: não há prova que outros nós possam verificar)."""
        from sharing.bans import BAN_SECONDS
        ok = self.bans.local_block(node_id, "manual", seconds or BAN_SECONDS)
        if ok and self._loop is not None and self._loop.is_running():
            try:
                self._call(self.drop_banned(node_id))
            except ShareError:
                pass
        self.save_bans()
        return ok

    def save_bans(self):
        try:
            self.bans.save()
        except OSError:
            log.warning("não foi possível gravar bans.json", exc_info=True)

    def save_reputation(self, only_if_dirty=False):
        if only_if_dirty and not self.reputation.dirty:
            return
        try:
            self.reputation.save()
        except OSError:
            log.warning("não foi possível gravar reputation.json", exc_info=True)

    # ------------------------------------------------ reputação e listas (Fase 25)

    def standing_of(self, node_id):
        """Situação de um nó para ESTE nó: new | trusted | yellow | temp | probation | perm | blue (+ detalhes)."""
        return self.bans.status(node_id)

    def standing_table(self):
        """
        Para a interface: {"peers": [{"node_id","address","status",...}], "flagged": [...]}.
        `peers` = vizinhos conectados agora; `flagged` = todos os nós com situação especial (amarela, banidos,
        em observação, lista azul).
        """
        peers = []
        for p in self.peers():
            st = self.bans.status(p["node_id"])
            peers.append(dict(st, address=p.get("address"), short_id=p.get("short_id")))
        return {"peers": peers, "flagged": self.bans.standing_entries()}

    def my_standing(self):
        """
        Como a rede trata ESTE nó, só para informar o usuário: {"status","detail","refusers","reports","until"}.
        `status`: ok | reported | temp | perm | blue. Quem nos recusou por banimento avisa no `link_no`; só
        mostramos "banido" quando ≥ SELF_MIN_REFUSERS nós DIFERENTES dizem isso (um nó mentiroso sozinho não
        assusta o usuário, e um banimento local de um único vizinho também não).
        """
        refusals = self.reputation.refusals()
        perm = [r for r in refusals.values() if r["level"] == rep_mod.STATUS_PERM]
        temp = [r for r in refusals.values() if r["level"] == rep_mod.STATUS_TEMP]
        reports = self.bans.self_reports()
        out = {"status": rep_mod.SELF_OK, "refusers": len(refusals), "reports": len(reports), "until": None,
               "detail": ""}
        if len(perm) >= rep_mod.SELF_MIN_REFUSERS:
            out.update(status=rep_mod.STATUS_PERM,
                       detail=f"{len(perm)} nós recusam a sua identidade para sempre.")
        elif len(perm) + len(temp) >= rep_mod.SELF_MIN_REFUSERS and temp:
            until = max(r["until"] for r in temp)
            out.update(status=rep_mod.STATUS_TEMP, until=until,
                       detail=f"{len(perm) + len(temp)} nós recusam a sua identidade por enquanto.")
        elif self.bans.blue_flag(self.node_id) is not None:
            out.update(status=rep_mod.STATUS_BLUE,
                       detail="O administrador revogou o banimento desta identidade (uso único).")
        elif reports:
            out.update(status=rep_mod.SELF_REPORTED,
                       detail=f"{len(reports)} denúncia(s) verificada(s) contra esta identidade.")
        return out

    def note_refused_by(self, pid, info):
        """Um nó nos recusou dizendo que estamos banidos (`info` = {"level","until"} vindo do `link_no`)."""
        if not isinstance(info, dict) or info.get("level") not in (rep_mod.STATUS_TEMP, rep_mod.STATUS_PERM):
            return
        until = info.get("until")
        self.reputation.note_refusal(pid, info["level"], until if isinstance(until, (int, float)) else 0.0)
        self._emit({"type": "self_refused", "by": pid, "level": info["level"]})

    async def drop_banned(self, node_id):
        conn = self._peers.get(node_id)
        if conn is not None:
            await self._close_conn(conn)
        link = self._links.get(node_id)
        if link is not None:
            await self._close_link(link)

    def peer_address(self, pid):
        """(host, porta) em que o vizinho conectado pode ser discado, ou None."""
        conn = self._peers.get(pid)
        if conn is None:
            return None
        addr = conn.channel.remote_address()
        if not addr or not conn.listen_port:
            return None
        return (addr[0], int(conn.listen_port))

    def addr_of(self, pid):
        """Melhor endereço conhecido de `pid` (vizinho, livro de endereços ou mapa de rotas)."""
        addr = self.peer_address(pid)
        if addr:
            return addr
        e = self.addr_book.get(pid)
        if e:
            return (e["host"], e["port"])
        if self._topo is not None:
            return self._topo.map.address_of(pid)
        return None

    def learn_address(self, node_id, host, port, src):
        """Lembra um endereço onde tentar conectar (descoberta, bootstrap, sugestão, troca)."""
        if not isinstance(host, str) or not host or isinstance(port, bool) or not isinstance(port, int):
            return
        host = canonical_host(host)          # Fase 22: [2001:DB8::1], 2001:db8:0::1 e ::ffff:1.2.3.4 não viram entradas duplicadas
        if not host or not (1 <= port <= 65535) or node_id == self.node_id:
            return
        # Endereços sugeridos por outros nós nunca apontam para loopback/LAN/hostname/porta de serviço.
        if src in _REMOTE_SOURCES and not is_safe_remote_address(host, port, self.config.allow_private_addresses):
            return
        if src in ("seed", "bootstrap"):
            self._note_reference(node_id, host, port)
        key = node_id or f"{host}:{port}"
        if node_id is None:
            for k, e in self.addr_book.items():
                if e["host"] == host and e["port"] == port:
                    return
        else:
            # o mesmo endereço antes sem identidade passa a ter dono (mantém a origem: static/discovery)
            for k, e in list(self.addr_book.items()):
                if e["id"] is None and e["host"] == host and e["port"] == port:
                    del self.addr_book[k]
                    src = e["src"] if e["src"] in ("static", "discovery") else src
        if key not in self.addr_book and len(self.addr_book) >= 2048:
            oldest = min(self.addr_book, key=lambda k: self.addr_book[k]["seen"])
            del self.addr_book[oldest]
        prev = self.addr_book.get(key)
        # Fase 28 (DDNS): o NOME de uma referência é mais durável que o IP visto numa conexão (um IP que muda
        # deixaria o endereço guardado errado). Depois de a referência ser registrada por nome, um IP literal
        # vindo de outra origem (conexão de entrada, "alt", cache...) só renova o "visto"; o nome é rediscado
        # (e re-resolvido pelo DNS) na próxima tentativa.
        if (prev is not None and node_id is not None and prev["src"] in ("seed", "bootstrap")
                and src not in ("seed", "bootstrap") and parse_ip(prev["host"]) is None
                and parse_ip(host) is not None):
            prev["seen"] = time.monotonic()
            return
        is_new = key not in self.addr_book
        self.addr_book[key] = {"id": node_id, "host": host, "port": port, "src": src,
                               "seen": time.monotonic()}
        if is_new and self._topo is not None:
            self._topo.nudge()

    def _note_reference(self, node_id, host, port):
        """Fase 26: guarda a referência na ordem em que chegou (a varredura consulta da mais antiga para a mais
        nova). Repetida só atualiza o endereço, sem mudar de posição; limite de 256 para nunca crescer à toa."""
        refs = self._ref_nodes
        for i, (rid, rhost, rport) in enumerate(refs):
            if (node_id is not None and rid == node_id) or (rid is None and rhost == host and rport == port):
                refs[i] = (node_id or rid, host, port)
                return
        if len(refs) >= 256:
            return
        refs.append((node_id, host, port))
        if self._topo is not None and getattr(self._topo, "sweep", None) is not None:
            self._topo.sweep.nudge(reset=True)

    def own_addresses(self):
        """
        Endereços [(host, porta)] pelos quais os outros nos veem (informado pelos vizinhos).

        Fase 22: só entra o endereço confirmado por `obs_quorum` sub-redes DIFERENTES (um único vizinho mentiroso
        não consegue nos fazer anunciar o IP de uma vítima), e a lista sai com IPv6 antes de IPv4.
        """
        if not self._tcp_port:
            return []
        out = []
        for host, port in self.config.advertise or ():     # Fase 23: endereço fixo declarado pelo operador
            host = canonical_host(host)
            if (isinstance(port, int) and 1 <= port <= 65535
                    and is_safe_remote_host(host, self.config.allow_private_addresses)
                    and (host, port) not in out):
                out.append((host, port))
        mapped = self._nat.mapping if self._nat is not None else None
        if mapped is not None and mapped.public:          # Fase 8: o que o roteador abriu vem primeiro (IPv4)
            out.append((mapped.external_ip, mapped.external_port))
        need = 1 if self.config.allow_private_addresses else max(1, int(self.config.obs_quorum))
        agreed = [h for h, rec in self._observed_hosts.items() if len(rec["w"]) >= need]
        agreed.sort(key=lambda h: (family_rank(h) if self.config.prefer_ipv6 else 0, -self._observed_hosts[h]["n"]))
        best, seen_fam = [], set()
        for h in agreed:                                  # no máximo um por família: o melhor IPv6 e o melhor IPv4
            fam = family_rank(h)
            if fam not in seen_fam:
                seen_fam.add(fam)
                best.append((h, self._advertised_port(h)))
        for item in best:
            if item not in out:
                out.append(item)
        if self.config.prefer_ipv6:
            out.sort(key=lambda hp: family_rank(hp[0]))   # sort estável: IPv6 na frente
        return out[:3]

    def _note_observed(self, obs, witness_host, witness_id):
        """Fase 22: registra "fulano disse que nos vê em `obs`", contando testemunhas por sub-rede."""
        obs = canonical_host(obs)
        rec = self._observed_hosts.get(obs)
        if rec is None:
            if len(self._observed_hosts) >= 16:
                # sai quem tem MENOS testemunhas (e menos relatos): um atacante reconectando não expulsa o que vários confirmaram
                victim = min(self._observed_hosts, key=lambda h: (len(self._observed_hosts[h]["w"]),
                                                                  self._observed_hosts[h]["n"]))
                del self._observed_hosts[victim]
            rec = self._observed_hosts[obs] = {"n": 0, "w": set()}
        rec["n"] += 1
        if len(rec["w"]) < 32:
            rec["w"].add(network_key(witness_host) or witness_id)

    # ------------------------------------------- internet / NAT (Fase 8)

    def _advertised_port(self, remote_host=None):
        """
        Porta em que dizemos escutar. Para quem nos vê por um IP PÚBLICO e há porta aberta no
        roteador, é a porta EXTERNA; para a LAN (e quando não há mapeamento) é a porta real.
        """
        mapped = self._nat.mapping if self._nat is not None else None
        if mapped is not None and mapped.public and remote_host and is_public_ip(remote_host):
            return mapped.external_port
        return self._tcp_port

    def _on_nat_change(self, status):
        self._emit({"type": "nat", **status})

    def nat_status(self):
        """{"state": off|searching|mapped|private|failed, "error", "mapping": {...}|None}. Qualquer thread."""
        if self._nat is None:
            return {"state": "off", "error": "", "mapping": None}
        return self._nat.status()

    # ------------------------------------------- furo de NAT (Fase 10)

    def punch_status(self):
        """{"enabled", "nat_type", "external", "active", "stats", "reasons", "last"}. Qualquer thread."""
        if self._punch is None:
            return {"enabled": bool(self.config.punch.enabled), "nat_type": None, "external": [],
                    "active": 0, "stats": {}, "reasons": {}, "last": None}
        return self._punch.status()

    def punch(self, peer_id, timeout=40.0):
        """
        Tenta abrir uma conexão de transferência DIRETA com `peer_id` por furo de NAT (coordenado pela
        malha). Bloqueia até terminar: nunca chame no thread da interface. True se o link abriu.
        """
        if not is_content_hash(peer_id):
            raise ShareError("Identificador de nó inválido.")
        if not self.config.punch.enabled:
            raise ShareError("O furo de NAT está desligado.")
        pm = self._punch
        if pm is None:
            raise ShareError("O nó P2P não está em execução.")
        return bool(self._call(pm.connect(peer_id), timeout))

    # ------------------------------------------- relay de dados (Fase 12)

    def relay_status(self):
        """{"serve", "enabled", "sessions", "incoming", "streams", "stats"}. Qualquer thread."""
        if self._relay is None:
            return {"serve": bool(self.config.relay.serve), "enabled": bool(self.config.relay.enabled),
                    "sessions": 0, "incoming": 0, "streams": 0, "stats": {}}
        return self._call_sync(self._relay.status)

    def relay_connect(self, peer_id, timeout=30.0):
        """
        Abre uma conexão de transferência com `peer_id` PELA PONTE de um vizinho que ofereça relay
        (ponta a ponta cifrada). Bloqueia: nunca chame no thread da interface. True se o link abriu.
        """
        if not is_content_hash(peer_id):
            raise ShareError("Identificador de nó inválido.")
        if not self.config.relay.enabled:
            raise ShareError("O uso de relay está desligado.")
        if self._relay is None:
            raise ShareError("O nó P2P não está em execução.")
        return bool(self._call(self._relay.connect(peer_id), timeout))

    def relay_candidates(self, peer_id):
        """Vizinhos que se declararam relay e podem servir de ponte até `peer_id`."""
        if self._relay is None:
            return []
        return list(self._call_sync(self._relay.candidates, peer_id))

    def add_seed(self, node_id, host, port):
        """Fase 12: entrega uma semente (identidade esperada + endereço) ao livro de endereços; a topologia a disca
        quando precisar de vizinhos. Pode ser chamada de qualquer thread."""
        if not is_content_hash(node_id) or not isinstance(host, str) or not host or not self._valid_port(port):
            raise ValueError("semente inválida")
        if node_id == self.node_id:
            return
        if self._loop is not None and self._loop.is_running() and threading.current_thread() is not self._thread:
            self._call_sync(self.learn_address, node_id, host, port, "seed")
        else:
            self.learn_address(node_id, host, port, "seed")

    def add_bootstrap(self, host, port):
        """Entrega um endereço de bootstrap (sem identidade) ao livro de endereços. Qualquer thread."""
        if not isinstance(host, str) or not host or not self._valid_port(port):
            raise ValueError("bootstrap inválido")
        if self._loop is not None and self._loop.is_running() and threading.current_thread() is not self._thread:
            self._call_sync(self.learn_address, None, host, port, "bootstrap")
        else:
            self.learn_address(None, host, port, "bootstrap")

    def invite(self):
        """Convite `ucd://host:porta/node_id` com o primeiro endereço público do nó, ou None."""
        for host, port in self.own_addresses():
            if is_public_ip(host):
                return make_invite(self.node_id, host, port)
        return None

    def join_invite(self, text):
        """Conecta (e mantém) ao nó do convite, exigindo a identidade nele. Devolve o node_id."""
        try:
            node_id, host, port = parse_invite(text)
        except ValueError as exc:
            raise ShareError(str(exc)) from exc
        if node_id == self.node_id:
            raise ShareError("Este convite é do seu próprio nó.")
        self.connect(host, port, expected_id=node_id)
        return node_id

    def links(self):
        """node_ids com conexão de transferência direta aberta (separada da malha)."""
        return [pid for pid, c in list(self._links.items()) if not c.closed]

    # ------------------------------------------- armazenamento distribuído (Fase 3)

    @property
    def store(self):
        return self._store

    @property
    def transfer_config(self):
        """TransferConfig em uso; os campos podem ser alterados a qualquer momento."""
        return self.config.transfer

    def _require_store(self):
        if self._store is None:
            raise ShareError("Este nó foi criado sem armazenamento local.")

    def _require_transfer(self):
        """Pedidos e consultas de transferência só existem com o nó iniciado (um nó adormecido só lê o disco)."""
        self._require_store()
        if self._tm is None:
            raise ShareError("O nó P2P não está em execução.")

    @staticmethod
    def _require_hash(h):
        if not is_content_hash(h):
            raise ValueError("Hash inválido.")

    def _call_sync(self, fn, *args, timeout=5.0):
        async def _wrapper():
            return fn(*args)
        return self._call(_wrapper(), timeout)

    def publish(self, data: bytes):
        """
        Valida e guarda `data` (bytes de um pacote `ucd_share`) no armazenamento
        local e o anuncia aos pares. Retorna o hash. A gravação acontece no
        thread de quem chama; o aviso aos pares é feito se o nó estiver ativo.
        """
        self._require_store()
        h = self._store.put(data)
        if self._tm is not None:
            try:
                self._call(self._announce(h))
            except ShareError:
                pass  # nó parado: o pacote fica salvo e será anunciado ao reconectar
        return h

    async def _announce(self, h):
        await self._tm.announce([h])
        if self._cm is not None:
            await self._cm.announce([h])

    def forget(self, h):
        """Remove a cópia LOCAL de `h` e avisa os pares que deixou de tê-la."""
        self._require_store()
        self._require_hash(h)
        self._store.remove(h)
        if self._tm is not None:
            try:
                self._call(self._tm.unannounce([h]))
            except ShareError:
                pass

    def enforce_quota(self):
        """Fase 9: aplica a cota de disco AGORA (por exemplo, depois de reduzi-la). Remove, dos menos
        para os mais usados, pacotes de OUTROS autores que não estejam fixados, até caber (ou até
        não restar nada removível). Retorna a lista de {"hash","size","title"} removidos.
        Pode ler muitos arquivos: não chame do thread da interface."""
        self._require_store()
        limit = self.config.transfer.max_store_bytes
        if not limit or limit <= 0:
            return []
        excess = self._store.user_bytes() - limit      # Fase 18: o banco temporário não conta na cota do usuário
        evicted = self._store.evict_for(excess, keep_author=self.identity.author_uuid, partial=True)
        if evicted and self._tm is not None:
            try:
                self._call(self._tm.after_evict(evicted))
            except ShareError:
                pass  # nó parado: nada foi anunciado ainda
        return evicted

    def after_evict(self, entries, timeout=5.0):
        """Fase 18: avisa os pares/interface que estes pacotes (já removidos do disco) saíram."""
        if self._tm is None or not entries:
            return
        try:
            self._call(self._tm.after_evict(entries), timeout)
        except ShareError:
            pass

    def request(self, h):
        """
        Registra interesse em `h` sem bloquear. Baixa assim que algum par
        conectado anunciar o hash; acompanhe pelos eventos `content_received`
        e `transfer_failed`. Retorna "local" ou "queued".
        """
        self._require_transfer()
        self._require_hash(h)
        return self._call_sync(self._request_with_seeds, h)

    def _request_with_seeds(self, h):
        """Pede `h` usando as sementes já conhecidas; sem nenhuma fonte, dispara uma pesquisa por hash."""
        seeds = self._ns.seeds_for(h) if self._ns is not None else None
        res = self._tm.request(h, **({"seeds": seeds["seeds"], "expected_root": seeds["root"]} if seeds else {}))
        if res == "queued" and self._known_sources(h, seeds) < self.config.transfer.max_sources:
            self._search_seeds_later(h)        # poucas fontes conhecidas: procura mais, até o limite de sementes
        return res

    def _known_sources(self, h, seeds=None):
        """Quantas fontes (provedores da malha + sementes da pesquisa) já se conhece para `h`."""
        ids = set(self._tm.providers(h))
        if seeds:
            ids.update(s["id"] for s in seeds["seeds"])
        return len(ids)

    def _search_seeds_later(self, h):
        """Pesquisa em segundo plano as sementes de `h` e as entrega ao pedido em andamento."""
        if self._ns is None or not self._ns.cfg.enabled:
            return

        async def run():
            try:
                await self._ns.find_seeds(h)
            except (ShareError, ChannelError, OSError):
                pass
        asyncio.get_running_loop().create_task(run())

    def fetch(self, h, timeout=30.0):
        """
        Pede `h` e BLOQUEIA até chegar (não chame do thread da interface).
        Retorna True; levanta ShareError se falhar, for recusado ou expirar.
        """
        self._require_transfer()
        self._require_hash(h)

        async def go():
            seeds = self._ns.seeds_for(h) if self._ns is not None else None
            if (self._ns is not None and self._ns.cfg.enabled
                    and self._known_sources(h, seeds) < self.config.transfer.max_sources):
                self._search_seeds_later(h)
            kw = {"seeds": seeds["seeds"], "expected_root": seeds["root"]} if seeds else {}
            return await self._tm.fetch(h, float(timeout), **kw)
        return bool(self._call(go(), float(timeout) + 3.0))

    def network_search(self, query="", *, brand=None, model=None, tag=None, relation=None, hash=None,
                       window=None, limit=50):
        """
        Pesquisa NA REDE (arquitetura v1.1 §2.4.1): propaga uma consulta assinada pelos vizinhos;
        quem tem o arquivo responde direto a este nó. BLOQUEIA ~`window` s (não chame do thread
        da interface). Retorna {"responders","total","results":[entrada + "seeds","root",...]}.
        Cada resultado é uma ALEGAÇÃO autenticada pelo respondente; é validada ao baixar
        (`node.request(hash)` já usa as sementes encontradas).
        """
        if self._ns is None:
            raise ShareError("O nó P2P não está em execução.")
        wait = self._ns.cfg.window if window is None else float(window)
        return self._call(self._ns.search(query, brand=brand, model=model, tag=tag, relation=relation,
                                          hash=hash, window=window, limit=limit), wait + 5.0)

    def seed_sets(self, hashes):
        """{hash: {ids}} das SEMENTES conhecidas agora — nós distintos que têm o arquivo e o servem: vizinhos da malha
        que anunciaram o hash, quem respondeu a pesquisas na rede (ainda dentro da validade) e este nó, se tem o
        arquivo e está servindo. O tamanho do conjunto é o que a janela da Comunidade mostra como "Sementes".
        Não usa a rede."""
        hashes = [h for h in dict.fromkeys(hashes) if is_content_hash(h)]
        if not hashes or self._tm is None:
            return {}

        def work():
            out = {}
            for h in hashes:
                ids = set(self._tm.providers(h))
                if self._ns is not None:
                    ids |= self._ns.seed_ids(h)
                if self._store is not None and self.config.transfer.serve_enabled and self._store.has(h):
                    ids.add(self.node_id)
                out[h] = ids
            return out
        return self._call_sync(work)

    def refresh_seeds(self, hashes, window=1.6):
        """Pergunta à rede quem tem cada hash (consulta por hash, em paralelo) e guarda as respostas para
        `seed_sets`. BLOQUEIA até ~`window` s (chame fora do thread da interface)."""
        if self._ns is None:
            raise ShareError("O nó P2P não está em execução.")
        return self._call(self._ns.count_seeds(list(hashes), window=window), float(window) + 8.0)

    def is_hash_blocked(self, h):
        try:
            return bool(self._is_blocked(h)) if self._is_blocked is not None else False
        except Exception:  # pragma: no cover
            return False

    def search_status(self):
        if self._ns is None:
            return {}
        return self._call_sync(lambda: dict(self._ns.stats))

    def cancel_request(self, h):
        self._require_transfer()
        self._require_hash(h)
        return bool(self._call_sync(self._tm.cancel, h))

    def providers(self, h):
        """Pares CONECTADOS que anunciaram ter `h` (lista de node_id)."""
        self._require_transfer()
        self._require_hash(h)
        return list(self._call_sync(self._tm.providers, h))

    def neighbor_view(self, h):
        """
        Fase 20: segundo a tabela dos vizinhos, quem tem `h` e quem não tem.
        {"me": node_id, "holders": [node_id, ...], "others": [node_id, ...]}  (só vizinhos da malha, conectados)
        """
        self._require_transfer()
        self._require_hash(h)
        view = dict(self._call_sync(self._tm.neighbor_view, h))
        view["me"] = self.node_id
        return view

    def verify_holders(self, h, peers, root=None, timeout=15.0):
        """
        Fase 20: prova de posse de vários vizinhos em paralelo (BLOQUEIA até `timeout` s; não chame do thread da
        interface). {node_id: True | False | None} — True tem, False não tem/mentiu, None não deu para saber.
        `root`: raiz do manifesto vinda de metadados autenticados; sem ela só há uma sondagem `has` simples.
        """
        self._require_transfer()
        self._require_hash(h)
        peers = [p for p in dict.fromkeys(peers) if isinstance(p, str)]
        if not peers:
            return {}

        async def go():
            res = await asyncio.gather(*(self._tm.verify_holder(p, h, root, float(timeout)) for p in peers))
            return dict(zip(peers, res))
        return self._call(go(), float(timeout) + 3.0)

    def availability(self, h):
        """{"state": "local" | "available" | "unavailable", "providers": n, ...}"""
        self._require_transfer()
        self._require_hash(h)
        return self._call_sync(self._tm.availability, h)

    def transfer_status(self):
        self._require_transfer()
        return self._call_sync(self._tm.status)

    # ------------------------------------------------ catálogo e busca (Fase 4)

    @property
    def catalog(self):
        """`CatalogIndex` (local + conhecido). Pode ser consultado direto, mesmo com o nó parado."""
        self._require_store()
        return self._index

    @property
    def catalog_config(self):
        """CatalogConfig em uso; os campos podem ser alterados a qualquer momento."""
        return self.config.catalog

    def _index_call(self, name, *args, **kwargs):
        """
        Consulta o índice. Com o nó ativo, roda no loop do nó para saber quantos
        pares servem cada resultado; com o nó parado, responde só com o que está
        no disco (resultados `local` ou `unavailable`), então a busca nunca
        depende da rede.
        """
        self._require_store()
        kwargs.pop("providers_of", None)
        method = getattr(self._index, name)
        if self._tm is not None and self._loop is not None and self._loop.is_running():
            try:
                return self._call_sync(
                    lambda: method(*args, providers_of=self._tm.provider_count, **kwargs),
                    timeout=10.0,
                )
            except ShareError:
                pass  # o nó parou no meio: cai para a consulta local
        return method(*args, **kwargs)

    def search(self, query="", **filters):
        """
        Busca no catálogo, sem baixar nada. Filtros (todos opcionais): brand, model,
        tag, relation, author_id, project_id, states, latest_only, limit, offset.
        Retorna {"total", "offset", "limit", "results"}; cada resultado traz os
        metadados mais `state` (local | available | unavailable), `providers`,
        `verified` (False = alegação de um par, ainda não conferida) e `disputed`.
        Pode ser chamada do thread da interface (é rápida e não usa a rede).
        Para baixar um resultado: `node.request(result["hash"])`.
        """
        return self._index_call("search", query, **filters)

    def project_history(self, project_id, **kw):
        """Versões conhecidas de um projeto (mais antiga primeiro), com a mesma forma dos resultados.
        `hidden="include"` também lista as versões ocultas (Fase 6)."""
        return self._index_call("history", project_id, **kw)

    def catalog_entry(self, h):
        """Entrada de catálogo de `h` (local ou alegada) ou None."""
        self._require_hash(h)
        self._require_store()
        return self._index.get(h)

    def catalog_facets(self, field_name):
        """[(valor, quantidade)] de 'brand', 'model', 'tag' ou 'relation' — para filtros da interface."""
        self._require_store()
        return self._index.facets(field_name)

    # ------------------------------------------------ denúncias e ocultação (Fase 6)

    @property
    def moderation(self):
        """`ModerationState` (ou None se o nó foi criado sem moderação)."""
        return self._moderation

    def sync_visibility(self, hashes):
        """
        Depois de ocultar/mostrar `hashes`: avisa os pares de que deixamos de ter o que ficou oculto
        e anuncia de novo o que voltou a ser visível. Sem nó ativo (ou sem armazenamento): não faz nada.
        """
        if self._tm is None or self._store is None:
            return
        hashes = [h for h in hashes if is_content_hash(h)]
        hide = [h for h in hashes if self._is_blocked is not None and self._is_blocked(h)]
        show = [h for h in hashes if h not in hide and self._store.has(h)]

        async def work():
            if hide:
                await self._tm.unannounce(hide)
            if show:
                await self._tm.announce(show)
                if self._cm is not None:
                    await self._cm.announce(show)

        try:
            self._call(work(), timeout=10.0)
        except ShareError:
            pass  # nó parado: o inventário é refeito ao conectar, já respeitando o que está oculto

    def announce_reports(self, reports):
        """Repassa denúncias assinadas (dicts de `sign_report`) aos pares conectados. Sem nó ativo: não faz nada."""
        if self._mm is None:
            return
        try:
            self._call(self._mm.announce(list(reports)), timeout=10.0)
        except ShareError:
            pass  # nó parado: as denúncias ficam guardadas e vão junto na próxima conexão

    def announce_ratings(self, ratings):
        """Fase 7: repassa avaliações assinadas (dicts de `sign_rating`) aos pares. Sem nó ativo: não faz nada."""
        if self._rm is None:
            return
        try:
            self._call(self._rm.announce(list(ratings)), timeout=10.0)
        except ShareError:
            pass  # nó parado: ficam guardadas e vão junto na próxima conexão

    # ------------------------------------------------------------- internos

    def _tm_emit(self, event):
        """Eventos do TransferManager: o catálogo também precisa saber (confere alegações)."""
        if self._cm is not None:
            try:
                self._cm.on_transfer_event(event)
            except Exception:  # pragma: no cover
                log.exception("erro no catálogo ao tratar %r", event.get("type"))
        self._emit(event)

    @staticmethod
    def _encode_text(text):
        if not isinstance(text, str) or not text or len(text) > MAX_TEXT:
            raise ValueError(f"A mensagem deve ter de 1 a {MAX_TEXT} caracteres.")
        return json.dumps({"type": "msg", "text": text}, ensure_ascii=False).encode("utf-8")

    def _call(self, coro, timeout=5.0):
        if self._loop is None or not self._loop.is_running():
            coro.close()
            raise ShareError("O nó P2P não está em execução.")
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    def _emit(self, event):
        self._note_interaction(event)
        if self._on_event is None:
            return
        try:
            self._on_event(event)
        except Exception:
            log.exception("erro no callback de eventos")

    def _note_interaction(self, event):
        """Fase 25: transferência concluída com um nó vira histórico dele (reputação)."""
        try:
            kind = event.get("type")
            pid = event.get("peer") if kind == "upload_completed" else (
                event.get("from") if kind == "content_received" else None)
            if isinstance(pid, str) and len(pid) == 64 and pid != self.node_id:
                self.reputation.interaction(pid)
        except Exception:  # pragma: no cover - reputação nunca atrapalha eventos
            log.debug("falha ao registrar interação", exc_info=True)

    def _publish_peers(self):
        snapshot = []
        for pid, conn in self._peers.items():
            addr = conn.channel.remote_address()
            snapshot.append({
                "node_id": pid,
                "short_id": pid[:12],
                "address": f"{addr[0]}:{addr[1]}" if addr else "?",
                "outbound": conn.channel.outbound,
                "since": conn.since,
                "listen_port": conn.listen_port,
            })
        with self._public_lock:
            self._public_peers = snapshot

    def _run(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        # Pool próprio para o trabalho de disco/JSON/hash (leitura de pacotes, manifestos, gravações, catálogo):
        # maior que o padrão do asyncio, para várias transferências não esperarem umas pelas outras.
        executor = ThreadPoolExecutor(max_workers=blocking_pool_size(), thread_name_prefix="ucd-p2p-io")
        loop.set_default_executor(executor)
        try:
            loop.run_until_complete(self._startup())
        except Exception as exc:
            self._start_error = exc
            self._ready.set()
            loop.close()
            executor.shutdown(wait=False, cancel_futures=True)
            return
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            try:
                pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
                for t in pending:
                    t.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            finally:
                loop.close()
                executor.shutdown(wait=False, cancel_futures=True)

    async def _startup(self):
        cfg = self.config
        ports = [cfg.listen_port] if cfg.listen_port is not None else [DEFAULT_TCP_PORT, 0]
        last_exc = None
        for port in ports:
            sock = None
            try:
                sock = make_listen_socket(cfg.listen_host, port)     # Fase 22: pilha dupla (IPv6 + IPv4)
                self._server = await asyncio.start_server(self._handle_inbound, sock=sock)
                break
            except OSError as exc:
                last_exc = exc
                if sock is not None:
                    sock.close()
        if self._server is None:
            raise last_exc
        self._tcp_port = self._server.sockets[0].getsockname()[1]

        if self._store is not None:
            self._tm = TransferManager(
                self._store, self._send_payload, self._tm_emit, cfg.transfer, self._is_blocked,
                send_data=self.send_data, ensure_link=self.ensure_link,
                own_author_id=self.identity.author_uuid, gate=self.gate, governor=self.governor,
                drop_peer=self._drop_silent_peer,
            )
            self._tm.start()
            self._cm = CatalogManager(
                self._store, self._index, self._send_payload, self._emit,
                cfg.catalog, cfg.transfer, self._is_blocked, moderation=self._moderation,
            )
            self._cm.start()
        if self._moderation is not None:
            self._mm = ModerationManager(self._moderation, self._send_payload, self._emit)
            self._mm.start()
        if self._ratings is not None:
            self._rm = RatingManager(self._ratings, self._send_payload, self._emit)
            self._rm.start()
        try:
            self.reputation.load()
            self.bans.load()           # também aplica a lista azul (revoga banimentos; veja reputation.py)
            if self.bans.dirty:
                self.save_bans()
        except Exception:  # pragma: no cover - banimentos salvos nunca impedem o nó de subir
            log.warning("não foi possível ler bans.json/reputation.json", exc_info=True)
        self._accepting = True
        self._topo = TopologyManager(self)
        self._ns = NetSearch(self, self._index, self._tm, cfg.search)
        self._punch = PunchManager(self, cfg.punch)
        self._relay = RelayManager(self, cfg.relay)
        self._relay.start()
        if cfg.peer_cache_path:
            self._peer_cache = PeerCache(cfg.peer_cache_path)
            for pid, host, port in self._peer_cache.load():
                self.learn_address(pid, host, port, "cache")
        for entry in (cfg.seeds or []):
            try:
                self.add_seed(*entry)
            except (TypeError, ValueError):
                log.debug("semente ignorada: %r", entry)
        for host, port in (cfg.topology.bootstrap or []):
            self.learn_address(None, str(host), int(port), "bootstrap")
        self._topo.start()
        for mgr in (self._cm, self._mm, self._rm):
            if mgr is not None:
                mgr.governor = self.governor            # rotinas de gravação desaceleram com a rede ociosa
        self._link_janitor_task = asyncio.get_running_loop().create_task(self._link_janitor())
        self._keepalive_task = asyncio.get_running_loop().create_task(self._keepalive_loop())

        if cfg.discovery:
            try:
                self._discovery = Discovery(
                    self.identity, self._tcp_port, self._on_discovered,
                    group=cfg.discovery_group, port=cfg.discovery_port,
                    interval=cfg.announce_interval, pace=self.governor.sleep,
                )
                await self._discovery.start()
            except OSError as exc:
                self._discovery = None
                log.warning("descoberta em LAN indisponível: %s", exc)
                self._emit({"type": "discovery_unavailable", "reason": str(exc)})
        if cfg.nat.enabled:
            self._nat = NatManager(cfg.nat, on_change=self._on_nat_change)
            self._nat.start(self._tcp_port)
        self._emit({"type": "started", "node_id": self.node_id, "port": self._tcp_port})

    async def _shutdown(self):
        self._stopping = True
        self._accepting = False
        if self._server is not None:
            self._server.close()
        if self._punch is not None:
            await self._punch.close()
        if self._relay is not None:
            await self._relay.close()
        if self._peer_cache is not None:
            self._peer_cache.save(force=True)
        self.save_reputation()
        self.save_bans()
        if self._ns is not None:
            await self._ns.close()
        if self._topo is not None:
            await self._topo.close()
        janitor = getattr(self, "_link_janitor_task", None)
        if janitor is not None:
            janitor.cancel()
            await asyncio.gather(janitor, return_exceptions=True)
        if self._keepalive_task is not None:
            self._keepalive_task.cancel()
            await asyncio.gather(self._keepalive_task, return_exceptions=True)
        if self._nat is not None:
            await self._nat.close()
        if self._discovery is not None:
            await self._discovery.stop()
        tasks = [t.task for t in list(self._static_targets.values()) + list(self._discovered_targets.values())
                 if t.task is not None]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._mm is not None:
            await self._mm.close()
        if self._rm is not None:
            await self._rm.close()
        if self._cm is not None:
            await self._cm.close()
        if self._tm is not None:
            await self._tm.close()
        for conn in list(self._peers.values()):
            await self._close_conn(conn)
        for link in list(self._links.values()):
            await self._close_link(link)
        self.save_bans()
        if self._server is not None:
            try:
                await asyncio.wait_for(self._server.wait_closed(), 2.0)
            except asyncio.TimeoutError:
                pass

    # ------------------------------------------------------ conexões entrada

    async def _handle_inbound(self, reader, writer):
        cfg = self.config
        if self._stopping or self._active_handshakes >= cfg.max_handshakes:
            writer.close()
            return
        tune_writer(writer, keepalive_idle=cfg.tcp_keepalive_idle)
        self.governor.touch()                 # alguém está conectando: há trabalho de verdade
        # Fase 13: sem limite por origem, 8 conexões lentas bastavam para negar o serviço de vez.
        peername = writer.get_extra_info("peername")
        ip = canonical_host(peername[0]) if peername else None     # Fase 22: ::ffff:a.b.c.d (pilha dupla) vira a.b.c.d
        net = network_key(ip)
        ipk = source_key(ip)                                       # Fase 22: IPv6 é limitado por /64, não por endereço
        tracked = ip is not None and not is_limit_exempt(ip, cfg.allow_private_addresses)
        if tracked and (self._hs_by_ip.get(ipk, 0) >= cfg.max_handshakes_per_ip
                        or self._hs_by_net.get(net, 0) >= cfg.max_handshakes_per_subnet):
            writer.close()
            return
        self._active_handshakes += 1
        if tracked:
            self._hs_by_ip[ipk] = self._hs_by_ip.get(ipk, 0) + 1
            self._hs_by_net[net] = self._hs_by_net.get(net, 0) + 1
        try:
            channel = await asyncio.wait_for(
                SecureChannel.accept(reader, writer, self.identity, max_frame=cfg.max_frame),
                cfg.handshake_timeout,
            )
        except (ChannelError, asyncio.TimeoutError, OSError) as exc:
            log.debug("handshake de entrada recusado: %s", exc)
            writer.close()
            return
        finally:
            self._active_handshakes -= 1
            if tracked:
                for table, key in ((self._hs_by_ip, ipk), (self._hs_by_net, net)):
                    if table.get(key, 0) <= 1:
                        table.pop(key, None)
                    else:
                        table[key] -= 1
        if self.bans.is_banned(channel.peer_id):
            await self._refuse_banned(channel)    # §7.1-c: banido não conecta; Fase 25: mas fica sabendo por quê
            return
        await self._serve_channel(channel)

    async def _refuse_banned(self, channel):
        """Avisa o banido (no mesmo formato do `link_no`) e fecha. Ele só vê a SITUAÇÃO, nunca a evidência."""
        info = self.bans.refusal_info(channel.peer_id) or {"level": rep_mod.STATUS_PERM, "until": 0.0}
        try:
            await asyncio.wait_for(self._reply(channel, {"type": "link_no", "id": "", "reason": "banned",
                                                         "st": info, "alt": []}), 2.0)
        except (ChannelError, OSError, asyncio.TimeoutError):
            pass
        await channel.close()

    async def _serve_channel(self, channel):
        """Canal de ENTRADA já autenticado: admissão (`link_req`) e vida da conexão. (Fase 10: também o furo de NAT.)"""
        cfg = self.config
        # Janela de admissão: nós novos mandam `link_req` logo de cara; pares das Fases 2–6 não
        # mandam nada e são tratados como vizinhos comuns depois de `admission_wait`.
        first = asyncio.ensure_future(channel.recv())
        self._active_handshakes += 1
        try:
            done, _ = await asyncio.wait({first}, timeout=cfg.admission_wait)
        finally:
            self._active_handshakes -= 1
        msg = None
        if done:
            try:
                msg = self._parse(first.result())
            except (ChannelError, OSError):
                await channel.close()
                return
            if msg is not None and msg.get("type") == "link_req":
                await self._admit(channel, msg)
                return
        conn = _Conn(channel)
        if not self._register(conn):
            first.cancel()
            await channel.close()
            return
        await self._run_conn(conn, first_task=first)

    @staticmethod
    def _parse(data):
        try:
            msg = safejson.loads(data)
        except (UnicodeDecodeError, ValueError):
            raise ChannelError("Mensagem inválida do par.") from None
        if not isinstance(msg, dict):
            raise ChannelError("Mensagem inválida do par.")
        return msg

    async def _reply(self, channel, obj):
        await channel.send(json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))

    def _hello_fields(self, remote_host=None):
        fields = {"port": self._advertised_port(remote_host), "deg": len(self._peers),
                  "cap": self.config.max_peers, "v": 2}
        if self.config.relay.serve:
            fields["rly"] = 1                     # Fase 12: ofereço relay de dados
        return fields

    @staticmethod
    def _valid_port(port):
        return isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535

    async def _admit(self, channel, req):
        """
        §2.2-e: o candidato aceita ou rejeita conforme limite, estado e condições. Resposta:
          link_ok {"id","port","deg","cap","v","obs": host que vemos no outro, "swap": {...}?}
          link_no {"id","reason": full|banned|cooldown|busy|self|bad,"alt":[{"id","host","port"},...]}
        """
        rid = req.get("id") if isinstance(req.get("id"), str) else ""
        purpose = req.get("purpose")
        pid = channel.peer_id
        port = req.get("port") if self._valid_port(req.get("port")) else None
        addr = channel.remote_address()
        host = addr[0] if addr else None

        async def refuse(reason):
            try:
                await self._reply(channel, {"type": "link_no", "id": rid, "reason": reason,
                                            "alt": self._alternatives(pid)})
            except (ChannelError, OSError):
                pass
            await channel.close()

        if self._stopping or pid == self.node_id:
            return await refuse("self" if pid == self.node_id else "busy")
        if purpose == "probe":
            return await self._serve_probe(channel, rid, addr, refuse)
        if purpose == "xfer":
            return await self._admit_link(channel, req, rid, port, host)
        if purpose != "mesh":
            return await refuse("bad")
        topo = self._topo
        if topo is not None and topo.in_cooldown(pid) and not topo.has_reservation(pid):
            return await refuse("cooldown")
        conn = _Conn(channel)
        conn.listen_port = port
        conn.swap_capable = bool(req.get("v", 0) >= 2) if isinstance(req.get("v"), int) else False
        conn.relay_capable = req.get("rly") == 1
        if host and port:
            self.learn_address(pid, host, port, "inbound")
        swap_info = None
        if pid not in self._peers and not self._has_room(pid):
            if req.get("swap") is not None and topo is not None:
                try:
                    swap_info = await topo.serve_swap(channel, req)
                except ChannelError:
                    await channel.close()
                    return
            if swap_info is None:
                return await refuse("full")
            victim = self._peers.get(swap_info["y"])
            if victim is not None:
                await self._close_conn(victim)
            if not self._has_room(pid):
                return await refuse("full")
        if not self._register(conn):
            return await refuse("busy")
        reply = dict(self._hello_fields(host), type="link_ok", id=rid, obs=host)
        if swap_info is not None:
            reply["swap"] = swap_info
        try:
            await self._reply(channel, reply)
        except (ChannelError, OSError):
            await self._close_conn(conn)
            return
        await self._run_conn(conn)

    def _has_room(self, pid):
        """Cabe mais um vizinho (ou há vaga reservada para ESTE par)?"""
        topo = self._topo
        if topo is not None:
            return topo.free_slots() > 0 or topo.has_reservation(pid)
        return len(self._peers) < self.config.max_peers

    def _subnet_has_room(self, conn):
        """Fase 13: no máximo `max_peers_per_subnet` vizinhos por /24 (/48): um atacante com muitas chaves
        na mesma sub-rede não consegue ocupar todos os slots da malha."""
        addr = conn.channel.remote_address()
        host = addr[0] if addr else None
        if host is None or is_limit_exempt(host, self.config.allow_private_addresses):
            return True
        net = network_key(host)
        if net is None:
            return True
        same = 0
        for other in self._peers.values():
            oaddr = other.channel.remote_address()
            if oaddr and network_key(oaddr[0]) == net:
                same += 1
        return same < self.config.max_peers_per_subnet

    def _alternatives(self, exclude_id, limit=5):
        """Sugestões para quem foi recusado: vizinhos nossos que anunciam vaga (§2.2-f)."""
        out = []
        topo = self._topo
        if topo is None:
            return out
        for nid in list(self._peers):
            if nid == exclude_id or topo.map.spare_of(nid) <= 0:
                continue
            addr = self.peer_address(nid)
            if addr:
                out.append({"id": nid, "host": addr[0], "port": addr[1]})
            if len(out) >= limit:
                break
        return out

    async def _serve_probe(self, channel, rid, addr, refuse):
        """
        Fase 10: "de que endereço você me vê?" (como um STUN, mas sobre o canal autenticado do nó).
        Responde com o IP/porta de origem da conexão e a segura aberta até o outro lado fechar, para
        o roteador dele não esquecer o mapeamento enquanto o furo é coordenado.
        """
        pm = self._punch
        if pm is None or not addr or not pm.can_serve_probe(channel.peer_id):
            return await refuse("busy")
        try:
            await self._reply(channel, {"type": "link_ok", "id": rid, "obs": addr[0], "obs_port": addr[1], "v": 2})
        except (ChannelError, OSError):
            await channel.close()
            return
        await pm.hold_probe(channel)

    async def _serve_punched(self, reader, writer, expected_id, timeout):
        """
        Lado ACEITADOR de uma conexão obtida por furo de NAT: handshake e admissão como numa conexão de
        entrada, mas só vale se a identidade for a do par esperado. True quando o link de transferência existe.
        """
        tune_writer(writer, keepalive_idle=self.config.tcp_keepalive_idle)
        try:
            channel = await asyncio.wait_for(
                SecureChannel.accept(reader, writer, self.identity, max_frame=self.config.max_frame), timeout)
        except (ChannelError, asyncio.TimeoutError, OSError) as exc:
            log.debug("handshake do furo recusado: %s", exc)
            writer.close()
            return False
        if channel.peer_id != expected_id or self.bans.is_banned(channel.peer_id):
            await channel.close()
            return False
        task = asyncio.get_running_loop().create_task(self._serve_channel(channel))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            link = self._links.get(expected_id)
            if link is not None and link.channel is channel and not link.closed:
                return True
            if task.done():
                break
            await asyncio.sleep(0.03)
        await channel.close()
        return False

    def _link_subnet_has_room(self, host):
        """Fase 22: no máximo `max_links_per_subnet` conexões de transferência por /24 (IPv4) ou /48 (IPv6).
        Sem isto, 64 identidades gratuitas na mesma rede ocupavam todos os slots de transferência."""
        if not host or is_limit_exempt(host, self.config.allow_private_addresses):
            return True
        net = network_key(host)
        if net is None:
            return True
        same = 0
        for other in self._links.values():
            oaddr = other.channel.remote_address()
            if oaddr and not other.closed and network_key(oaddr[0]) == net:
                same += 1
        return same < self.config.max_links_per_subnet

    async def _evict_idle_link(self):
        """Fase 22: com os slots cheios, o link ocioso há mais tempo cede a vaga. True se liberou uma."""
        now = time.monotonic()
        idle = [c for c in self._links.values()
                if not c.closed and now - c.last_use > self.config.link_evict_idle
                and not (self._tm is not None and self._tm.link_in_use(c.peer_id))]
        if not idle:
            return False
        await self._close_link(min(idle, key=lambda c: c.last_use))
        return True

    async def _admit_link(self, channel, req, rid, port, host):
        pid = channel.peer_id
        if pid not in self._links and (
                not self._link_subnet_has_room(host)
                or (len(self._links) >= self.config.max_transfer_links and not await self._evict_idle_link())):
            try:
                await self._reply(channel, {"type": "link_no", "id": rid, "reason": "busy", "alt": []})
            except (ChannelError, OSError):
                pass
            await channel.close()
            return
        conn = _Conn(channel, kind="link")
        conn.listen_port = port
        self._register_link(conn)
        try:
            await self._reply(channel, dict(self._hello_fields(host), type="link_ok", id=rid, obs=host))
        except (ChannelError, OSError):
            await self._close_link(conn)
            return
        await self._run_link(conn)

    # -------------------------------------------------------- conexões saída

    async def _add_static_target(self, host, port, expected_id):
        key = (host, port)
        if key in self._static_targets:
            return
        self.learn_address(expected_id, host, port, "static")
        t = _Target(host, port, expected_id=expected_id)
        self._static_targets[key] = t
        t.task = asyncio.get_running_loop().create_task(self._dial_loop(t))

    def _on_discovered(self, node_id, host, port):
        if self._stopping:
            return
        if (node_id not in self._discovered_targets
                and len(self._discovered_targets) >= self.config.max_discovered_targets):
            return      # Fase 22: anúncio multicast não é autenticado; sem teto, ids falsos criavam tarefas sem fim
        cur = self._discovered_targets.get(node_id)
        if (cur is not None and self.config.prefer_ipv6 and is_ipv6(cur.host) and not is_ipv6(host)):
            host, port = cur.host, cur.port      # Fase 22: visto por IPv6 e por IPv4 -> fica o IPv6 (sem alternar)
        self.learn_address(node_id, host, port, "discovery")
        known = self._known_addr.get(node_id)
        if known != (host, port):
            self._known_addr[node_id] = (host, port)
            self._emit({"type": "discovered", "node_id": node_id, "address": f"{host}:{port}"})
        t = self._discovered_targets.get(node_id)
        if t is not None:
            t.host, t.port, t.last_seen = host, port, time.monotonic()
            return
        delay = 0.0 if self.node_id < node_id else self.config.higher_id_dial_delay
        t = _Target(host, port, expected_id=node_id, discovered=True, initial_delay=delay)
        self._discovered_targets[node_id] = t
        t.task = asyncio.get_running_loop().create_task(self._dial_loop(t))

    def _target_is_stale(self, t):
        return t.discovered and time.monotonic() - t.last_seen > self.config.discovered_ttl

    async def _dial_loop(self, t):
        cfg = self.config
        backoff = cfg.reconnect_min
        try:
            if t.initial_delay:
                await asyncio.sleep(t.initial_delay)
            while not self._stopping:
                if self._target_is_stale(t):
                    self._discovered_targets.pop(t.expected_id, None)
                    self._known_addr.pop(t.expected_id, None)
                    return
                if t.expected_id and t.expected_id in self._peers:
                    await asyncio.sleep(min(1.0, cfg.reconnect_min))
                    continue
                topo = self._topo
                if topo is not None and (topo.free_slots() <= 0
                                         or (t.expected_id and topo.in_cooldown(t.expected_id))):
                    await asyncio.sleep(0.5)        # sem vaga (ou troca recém-desfeita): não insiste
                    continue
                connected = False
                try:
                    connected = await self._dial_once(t)
                except (OSError, asyncio.TimeoutError, ChannelError) as exc:
                    log.debug("falha ao conectar em %s:%s: %s", t.host, t.port, exc)
                backoff = cfg.reconnect_min if connected else min(backoff * 2, cfg.reconnect_max)
                await asyncio.sleep(backoff * random.uniform(0.8, 1.2))
        except asyncio.CancelledError:
            raise

    async def _dial_once(self, t):
        """Conecta, serve a conexão até cair. True se chegou a conectar."""
        res = await self.dial(t.host, t.port, expected_id=t.expected_id, purpose="mesh")
        if res.peer_id and t.expected_id is None:
            t.expected_id = res.peer_id  # aprende (e passa a exigir) a identidade
        if not res.ok:
            return False
        await res.conn.done.wait()
        return True

    async def dial(self, host, port, expected_id=None, purpose="mesh", swap=None, allow_replace=True,
                   connect_timeout=None):
        """
        Disca para host:port, negocia a conexão (§2.2-d/e) e a registra. Não bloqueia até a conexão
        cair: devolve um `DialResult` assim que há resposta. `purpose`: "mesh" (vizinho de descoberta,
        conta no limite) ou "xfer" (conexão de transferência, separada do limite).
        """
        hold = []
        try:
            res = await self._dial_inner(host, port, expected_id, purpose, swap, allow_replace, hold,
                                         connect_timeout)
        except asyncio.CancelledError:
            for ch in hold:       # cancelado no meio da negociação: não deixa o socket aberto
                try:
                    ch._writer.close()
                except Exception:  # pragma: no cover
                    pass
            raise
        cache = self._peer_cache
        if cache is not None and purpose == "mesh" and expected_id:
            if res.ok:
                cache.note_ok(expected_id, host, port)
            elif res.reason == "unreachable":
                cache.note_fail(expected_id)
        return res

    async def _dial_inner(self, host, port, expected_id, purpose, swap, allow_replace, hold,
                          connect_timeout=None):
        cfg = self.config
        try:
            # Fase 22: IPv6 primeiro (Happy Eyeballs), IPv4 como plano B
            reader, writer = await open_connection_ipv6_first(host, port, connect_timeout or cfg.handshake_timeout,
                                                              he_delay=0.25 if cfg.prefer_ipv6 else 0.0,
                                                              allow_private=cfg.allow_private_addresses)
        except (OSError, asyncio.TimeoutError) as exc:
            log.debug("falha ao conectar em %s:%s: %s", host, port, exc)
            return DialResult(False, "unreachable")
        return await self._negotiate(reader, writer, host, port, expected_id, purpose, swap, allow_replace, hold)

    async def _negotiate(self, reader, writer, host, port, expected_id, purpose, swap, allow_replace, hold,
                         learn=True):
        """
        Lado INICIADOR sobre uma conexão TCP já aberta: handshake, `link_req`/`link_ok` e registro.
        `learn=False` (furo de NAT): o endereço de origem é um mapeamento temporário, não se guarda.
        """
        cfg = self.config
        tune_writer(writer, keepalive_idle=cfg.tcp_keepalive_idle)
        try:
            channel = await asyncio.wait_for(
                SecureChannel.initiate(reader, writer, self.identity,
                                       expected_peer_id=expected_id, max_frame=cfg.max_frame),
                cfg.handshake_timeout,
            )
        except (ChannelError, asyncio.TimeoutError, OSError) as exc:
            writer.close()
            log.debug("handshake com %s:%s falhou: %s", host, port, exc)
            return DialResult(False, "handshake")
        hold.append(channel)
        pid = channel.peer_id
        if self.bans.is_banned(pid) or pid == self.node_id:
            await channel.close()
            return DialResult(False, "banned" if pid != self.node_id else "self", peer_id=pid)
        if purpose == "mesh" and not allow_replace and pid in self._peers:
            await channel.close()            # já estamos ligados: não derruba a conexão boa
            return DialResult(False, "already", peer_id=pid)
        req = dict(self._hello_fields(host), type="link_req", id=str(uuid.uuid4()), purpose=purpose)
        if swap is not None:
            req["swap"] = swap
        try:
            await self._reply(channel, req)
        except (ChannelError, OSError):
            await channel.close()
            return DialResult(False, "closed", peer_id=pid)
        first = asyncio.ensure_future(channel.recv())
        done, _ = await asyncio.wait({first}, timeout=cfg.admission_timeout)
        msg, legacy = None, False
        if done:
            try:
                msg = self._parse(first.result())
            except (ChannelError, OSError):
                await channel.close()
                return DialResult(False, "closed", peer_id=pid)
        if msg is not None and msg.get("type") == "link_no":
            await channel.close()
            alt = []
            for a in (msg.get("alt") or [])[:5]:
                if (isinstance(a, dict) and isinstance(a.get("id"), str) and len(a["id"]) == 64
                        and self._valid_port(a.get("port"))
                        and is_safe_remote_address(a.get("host"), a.get("port"), self.config.allow_private_addresses)):
                    alt.append({"id": a["id"], "host": a["host"][:64], "port": a["port"]})
            reason = msg.get("reason") if isinstance(msg.get("reason"), str) else "refused"
            if reason == "banned":
                self.note_refused_by(pid, msg.get("st"))     # Fase 25: o próprio nó descobre que está banido
            return DialResult(False, reason[:20], peer_id=pid, alt=alt)
        if msg is not None and msg.get("type") == "link_ok":
            first_task = None
        else:
            legacy = True              # aceitador das Fases 2–6: sem negociação, já nos registrou
            first_task = first
        if purpose == "xfer" and legacy:
            first.cancel()
            await channel.close()
            return DialResult(False, "legacy", peer_id=pid)
        conn = _Conn(channel, kind="mesh" if purpose == "mesh" else "link")
        conn.listen_port = port        # sabemos onde discamos
        swap_info = None
        if msg is not None and msg.get("type") == "link_ok":
            if self._valid_port(msg.get("port")):
                conn.listen_port = msg["port"]
            conn.swap_capable = isinstance(msg.get("v"), int) and msg["v"] >= 2
            conn.relay_capable = msg.get("rly") == 1
            obs = msg.get("obs")
            if (isinstance(obs, str) and 0 < len(obs) <= 64
                    and is_safe_remote_host(obs, self.config.allow_private_addresses)):
                self._note_observed(obs, host, pid)
            sw = msg.get("swap")
            if isinstance(sw, dict) and isinstance(sw.get("y"), str):
                swap_info = {"y": sw["y"], "partner": sw.get("partner"), "id": sw.get("id")}
        else:
            conn.swap_capable = False
        if learn:
            self.learn_address(pid, host, conn.listen_port, "dialed")
        if purpose == "mesh":
            if not self._register(conn):
                first.cancel() if first_task is None else None
                await channel.close()
                return DialResult(False, "local", peer_id=pid)
            asyncio.get_running_loop().create_task(self._run_conn(conn, first_task=first_task))
        else:
            self._register_link(conn)
            asyncio.get_running_loop().create_task(self._run_link(conn))
        return DialResult(True, "", peer_id=pid, conn=conn, swap=swap_info)

    # ------------------------------------------------------- vida da conexão

    def _register(self, conn):
        pid = conn.peer_id
        if pid == self.node_id or self.bans.is_banned(pid):
            return False
        existing = self._peers.get(pid)
        topo = self._topo
        if existing is None:
            if self._stopping:
                return False
            reserved = topo is not None and topo.has_reservation(pid)
            if not reserved and not self._has_room(pid):
                return False
            if not self._subnet_has_room(conn):
                return False
            if reserved:
                topo.consume_reservation(pid)
            self._peers[pid] = conn
            self._publish_peers()
            self.governor.touch()
            if self._tm is not None:
                self._tm.peer_connected(pid)
            if self._cm is not None:
                self._cm.peer_connected(pid)
            if self._mm is not None:
                self._mm.peer_connected(pid)
            if self._rm is not None:
                self._rm.peer_connected(pid)
            if topo is not None:
                topo.peer_connected(pid)
            self._emit({
                "type": "peer_connected", "node_id": pid,
                "address": self._addr_text(conn), "outbound": conn.channel.outbound,
            })
            return True
        # Conexão duplicada: as duas pontas aplicam a mesma regra e mantêm a
        # conexão iniciada pelo menor node_id. Iniciadas pelo mesmo lado
        # (ex.: a antiga ficou meio-aberta) -> a nova vence.
        if conn.channel.initiator_id <= existing.channel.initiator_id:
            existing.replaced = True
            self._peers[pid] = conn
            if self._tm is not None:
                # transferências em andamento na conexão antiga morreram com ela
                self._tm.peer_disconnected(pid)
                self._tm.peer_connected(pid)
            if self._cm is not None:
                self._cm.peer_disconnected(pid)
                self._cm.peer_connected(pid)
            if self._mm is not None:
                self._mm.peer_disconnected(pid)
                self._mm.peer_connected(pid)
            if self._rm is not None:
                self._rm.peer_disconnected(pid)
                self._rm.peer_connected(pid)
            asyncio.get_running_loop().create_task(self._close_conn(existing))
            self._publish_peers()
            return True
        return False

    @staticmethod
    def _addr_text(conn):
        addr = conn.channel.remote_address()
        return format_hostport(addr[0], addr[1]) if addr else "?"

    async def _close_conn(self, conn):
        if conn.closed:
            return
        conn.closed = True
        await conn.channel.close()
        conn.done.set()
        if self._peers.get(conn.peer_id) is conn:
            del self._peers[conn.peer_id]
            if self._tm is not None:
                self._tm.peer_disconnected(conn.peer_id)
            if self._cm is not None:
                self._cm.peer_disconnected(conn.peer_id)
            if self._mm is not None:
                self._mm.peer_disconnected(conn.peer_id)
            if self._rm is not None:
                self._rm.peer_disconnected(conn.peer_id)
            if self._topo is not None:
                self._topo.peer_disconnected(conn.peer_id)
            if self._relay is not None:
                self._relay.peer_disconnected(conn.peer_id)
            self._publish_peers()
            if not conn.replaced:
                self._emit({"type": "peer_disconnected", "node_id": conn.peer_id})

    async def _run_conn(self, conn, first_task=None):
        try:
            while True:
                if first_task is not None:
                    data = await first_task
                    first_task = None
                else:
                    data = await conn.channel.recv()
                conn.last_rx = time.monotonic()
                await self._handle_frame(conn, data)
        except (ChannelError, OSError) as exc:
            log.debug("conexão com %s encerrada: %s", conn.peer_id[:12], exc)
        finally:
            if first_task is not None:
                first_task.cancel()
            await self._close_conn(conn)

    async def _keepalive_loop(self):
        """UM único temporizador para todas as conexões (malha e transferência), em vez de uma tarefa por conexão.

        A cada `ping_interval` (1 min): conexão que ficou quieta recebe um ping MINÚSCULO (`{"type":"ping"}`,
        15 bytes antes de cifrar) e o par responde `pong`; conexão que não manda NENHUM quadro por `ping_timeout`
        é considerada morta e fechada. Conexão com tráfego recente já provou que está viva e não recebe ping.
        Ping/pong não conta como atividade para o `ActivityGovernor` (não acorda as rotinas econômicas)."""
        cfg = self.config
        ping = json.dumps({"type": "ping"}, separators=(",", ":")).encode()
        try:
            while not self._stopping:
                await asyncio.sleep(cfg.ping_interval)
                self.save_reputation(only_if_dirty=True)
                if self.bans.dirty:
                    self.save_bans()
                now = time.monotonic()
                quiet_after = cfg.ping_interval * 0.5
                idle, dead = [], []
                for conn in list(self._peers.values()) + list(self._links.values()):
                    if conn.closed:
                        continue
                    quiet = now - conn.last_rx
                    if quiet > cfg.ping_timeout:
                        dead.append(conn)
                    elif quiet >= quiet_after:
                        idle.append(conn)
                for conn in dead:
                    log.debug("par %s sem resposta; derrubando", conn.peer_id[:12])
                if dead:        # Fase 22: em paralelo -- um fechamento lento não atrasa o ping dos outros
                    await asyncio.gather(*(c.channel.close() for c in dead), return_exceptions=True)
                if idle:
                    await asyncio.gather(*(self._ping(conn, ping) for conn in idle))
        except asyncio.CancelledError:
            pass

    async def _drop_silent_peer(self, peer_id):
        """Fase 20: vizinho que deixou de responder às sondagens `has` — fecha a conexão sem esperar o ping."""
        conn = self._peers.get(peer_id)
        if conn is not None and not conn.closed:
            log.debug("vizinho %s calado (sondagens sem resposta); derrubando", peer_id[:12])
            await conn.channel.close()

    async def _ping(self, conn, ping):
        try:
            await asyncio.wait_for(conn.channel.send(ping), 10.0)
        except (ChannelError, OSError, asyncio.TimeoutError):
            await conn.channel.close()          # não consegue nem mandar 15 bytes: a conexão morreu

    async def _handle_frame(self, conn, data):
        try:
            msg = safejson.loads(data)
        except (UnicodeDecodeError, ValueError):
            raise ChannelError("Mensagem inválida do par.")
        if not isinstance(msg, dict):
            raise ChannelError("Mensagem inválida do par.")
        kind = msg.get("type")
        if kind == "ping":
            if self._light_ok(conn):
                await conn.channel.send(json.dumps({"type": "pong"}).encode())
        elif kind == "msg":
            text = msg.get("text")
            if self._light_ok(conn) and isinstance(text, str) and 0 < len(text) <= MAX_TEXT:
                self._emit({
                    "type": "message", "from": conn.peer_id,
                    "text": text, "received_at": time.time(),
                })
        elif kind in TOPOLOGY_KINDS:
            if self._topo is not None and self._peers.get(conn.peer_id) is conn:
                try:
                    await self._topo.handle(conn.peer_id, msg, len(data))
                except ChannelError:
                    raise
                except Exception:
                    log.exception("erro ao tratar mensagem %r de %s", kind, conn.peer_id[:12])
        elif kind in RELAY_KINDS:
            if self._relay is not None and self._peers.get(conn.peer_id) is conn:
                try:
                    await self._relay.handle(conn.peer_id, msg)
                except ChannelError:
                    raise
                except Exception:
                    log.exception("erro ao tratar mensagem %r de %s", kind, conn.peer_id[:12])
        elif kind in TRANSFER_KINDS:
            if self._tm is not None and self._peers.get(conn.peer_id) is conn:
                try:
                    await self._tm.handle(conn.peer_id, msg)
                except ChannelError:
                    raise
                except Exception:
                    log.exception("erro ao tratar mensagem %r de %s", kind, conn.peer_id[:12])
        elif kind in CATALOG_KINDS:
            if self._cm is not None and self._peers.get(conn.peer_id) is conn:
                try:
                    await self._cm.handle(conn.peer_id, msg)
                except ChannelError:
                    raise
                except Exception:
                    log.exception("erro ao tratar mensagem %r de %s", kind, conn.peer_id[:12])
        elif kind in MODERATION_KINDS:
            if self._mm is not None and self._peers.get(conn.peer_id) is conn:
                try:
                    await self._mm.handle(conn.peer_id, msg)
                except ChannelError:
                    raise
                except Exception:
                    log.exception("erro ao tratar mensagem %r de %s", kind, conn.peer_id[:12])
        elif kind in RATING_KINDS:
            if self._rm is not None and self._peers.get(conn.peer_id) is conn:
                try:
                    await self._rm.handle(conn.peer_id, msg)
                except ChannelError:
                    raise
                except Exception:
                    log.exception("erro ao tratar mensagem %r de %s", kind, conn.peer_id[:12])
        # "pong" e tipos desconhecidos: ignorados (nunca executados).

    # ------------------------------------------- conexões de TRANSFERÊNCIA (§6)
    # Ficam num conjunto separado da malha: não contam no limite de 15 e não carregam mensagens
    # de topologia. Servem para transferir blocos e para respostas diretas de pesquisa.

    def _light_ok(self, conn):
        """Fase 22: `ping`/`msg` têm teto por conexão. Antes, um par podia mandar milhões de pings (cada um
        gerava cifragem + resposta) ou de `msg` (cada um virava evento na interface). Abuso persistente derruba."""
        if conn.light is None:
            conn.light = RateBucket(self.config.light_rate, self.config.light_burst)
        if conn.light.take():
            return True
        conn.light_drops += 1
        if conn.light_drops > 200:
            raise ChannelError("Excesso de ping/mensagens.")
        return False

    def _register_link(self, conn):
        pid = conn.peer_id
        old = self._links.get(pid)
        self._links[pid] = conn
        self.governor.touch()
        if old is not None and old is not conn:
            old.replaced = True
            asyncio.get_running_loop().create_task(self._close_link(old))
        if self._tm is not None:
            self._tm.link_connected(pid)
        self._emit({"type": "link_connected", "node_id": pid})

    async def _close_link(self, conn):
        if conn.closed:
            return
        conn.closed = True
        await conn.channel.close()
        conn.done.set()
        if self._links.get(conn.peer_id) is conn:
            del self._links[conn.peer_id]
            if self._tm is not None:
                self._tm.link_disconnected(conn.peer_id)
            if not conn.replaced:
                self._emit({"type": "link_disconnected", "node_id": conn.peer_id})

    async def _run_link(self, conn):
        try:
            while True:
                data = await conn.channel.recv()
                conn.last_rx = time.monotonic()
                await self._handle_link_frame(conn, data)
        except (ChannelError, OSError) as exc:
            log.debug("conexão de transferência com %s encerrada: %s", conn.peer_id[:12], exc)
        finally:
            await self._close_link(conn)

    async def _handle_link_frame(self, conn, data):
        msg = self._parse(data)
        kind = msg.get("type")
        if kind == "ping":
            if self._light_ok(conn):
                await conn.channel.send(json.dumps({"type": "pong"}).encode())
        elif kind in TRANSFER_KINDS:
            conn.last_use = time.monotonic()
            if self._tm is not None and self._links.get(conn.peer_id) is conn:
                try:
                    await self._tm.handle(conn.peer_id, msg)
                except ChannelError:
                    raise
                except Exception:
                    log.exception("erro ao tratar %r de %s", kind, conn.peer_id[:12])
        elif kind == "env":
            conn.last_use = time.monotonic()
            if self._ns is not None and self._links.get(conn.peer_id) is conn:
                try:
                    await self._ns.handle_direct(conn.peer_id, msg, len(data))
                except ChannelError:
                    raise
                except Exception:
                    log.exception("erro ao tratar envelope direto de %s", conn.peer_id[:12])
        # demais tipos: ignorados

    async def ensure_link(self, peer_id, hints=()):
        """
        Garante um canal para transferir com `peer_id`. Retorna "link" (conexão direta separada),
        "mesh" (sem endereço discável, usa a conexão da malha) ou None. `hints` = [(host, porta)].
        Chamadas simultâneas para o mesmo par compartilham UMA discagem.
        """
        if self.bans.is_banned(peer_id):
            return None
        link = self._links.get(peer_id)
        if link is not None and not link.closed:
            return "link"
        pending = self._link_dials.get(peer_id)
        if pending is not None:
            return await asyncio.shield(pending)
        fut = asyncio.get_running_loop().create_task(self._open_link(peer_id, hints))
        self._link_dials[peer_id] = fut
        try:
            return await asyncio.shield(fut)
        finally:
            if fut.done():
                self._link_dials.pop(peer_id, None)

    async def _open_link(self, peer_id, hints):
        # Fase 22: `hints` vêm de OUTROS nós (resposta de busca). Antes eram discados sem filtro: um nó
        # mentiroso mandava 127.0.0.1:22 ou um IP da LAN e a vítima conectava lá (varredura/reflexão).
        allow = self.config.allow_private_addresses
        addrs = []
        for h in hints or ():
            try:
                host_h, port_h = h[0], h[1]
            except (TypeError, IndexError, KeyError):
                continue
            if is_safe_remote_address(host_h, port_h, allow):
                addrs.append((host_h, port_h))
        known = self.addr_of(peer_id)         # já filtrado ao entrar no livro (ou escolha local do usuário)
        if known:
            addrs.append(tuple(known))
        addrs = sort_hints(addrs)             # canônico, sem repetidos, IPv6 antes de IPv4
        if not self.config.prefer_ipv6:
            addrs.sort(key=lambda hp: -family_rank(hp[0]))   # IPv4 primeiro, só se o usuário desligou a preferência
        pm = self._punch
        try:
            can_punch = pm is not None and pm.available_for(peer_id)
            dial_timeout = self.config.punch.direct_timeout if can_punch else None
            for host, port in addrs[:3]:
                res = await self.dial(host, port, expected_id=peer_id, purpose="xfer",
                                      connect_timeout=dial_timeout)
                if res.ok:
                    return "link"
            mesh_ok = self.config.allow_mesh_fallback and peer_id in self._peers
            if can_punch and pm.available_for(peer_id):
                # Fase 10: sem endereço discável (NAT), tenta o furo coordenado pela malha. Se há conexão da
                # malha para usar, a transferência começa por ela e o link direto a substitui quando abrir.
                if mesh_ok:
                    pm.start_background(peer_id)
                    return "mesh"
                if await pm.connect(peer_id):
                    return "link"
            if mesh_ok:
                return "mesh"
            rm = self._relay            # Fase 12: último recurso, ponte por um vizinho em comum
            if rm is not None and rm.cfg.enabled and await rm.connect(peer_id):
                return "link"
            return None
        finally:
            self._link_dials.pop(peer_id, None)

    def has_channel(self, peer_id):
        return peer_id in self._links or peer_id in self._peers

    async def send_data(self, peer_id, payload):
        """Envia mensagem de transferência: conexão direta se existir; senão a da malha (fallback)."""
        link = self._links.get(peer_id)
        if link is not None and not link.closed:
            link.last_use = time.monotonic()
            try:
                await link.channel.send(payload)
                return True
            except (ChannelError, OSError):
                pass            # a conexão de transferência caiu: tenta o último recurso abaixo
        if self.config.allow_mesh_fallback:
            return await self._send_payload(peer_id, payload)
        return False

    async def _link_janitor(self):
        try:
            while True:
                await self.governor.sleep(max(0.5, min(10.0, self.config.link_idle_timeout / 3)))
                now = time.monotonic()
                for conn in list(self._links.values()):
                    busy = self._tm is not None and self._tm.link_in_use(conn.peer_id)
                    if not busy and now - conn.last_use > self.config.link_idle_timeout:
                        await self._close_link(conn)
        except asyncio.CancelledError:
            pass

    # ------------------------------------------------------------- envio

    async def _send_payload(self, peer_id, payload):
        conn = self._peers.get(peer_id)
        if conn is None:
            return False
        try:
            await conn.channel.send(payload)
            return True
        except (ChannelError, OSError):
            return False

    async def _broadcast_payload(self, payload):
        # Fase 22: em paralelo. Antes era um por vez: um vizinho que para de ler atrasava o envio a todos os demais.
        results = await asyncio.gather(*(self._send_payload(pid, payload) for pid in list(self._peers)),
                                       return_exceptions=True)
        return sum(1 for r in results if r is True)
