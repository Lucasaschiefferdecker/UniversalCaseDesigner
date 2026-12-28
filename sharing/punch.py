"""
Fase 10 — furo de NAT coordenado ("hole punching") entre dois nós atrás de roteadores.

Problema: a Fase 8 abre uma porta no roteador (NAT-PMP/UPnP), mas isso falha com CGNAT, roteador
sem suporte ou UPnP desligado. Sem porta aberta, dois nós atrás de NAT não conseguem discar um para
o outro e a transferência cai na conexão da malha de descoberta (`allow_mesh_fallback`), que deveria
levar só controle (arquitetura §6). Este módulo faz os dois lados abrirem a conexão ao mesmo tempo,
coordenados pela malha que já existe; o roteador de cada um interpreta as saídas como "respostas"
esperadas e deixa a conexão passar. Só stdlib; nenhum servidor central.

Fluxo (A quer um canal de transferência com B; os dois alcançam a malha, não um ao outro):

  1. SONDAGEM. A cria um socket de furo na porta local P (SO_REUSEADDR/SO_REUSEPORT: ESCUTA em P e
     também origina conexões a partir de P). Para saber qual (IP, porta) o roteador mostra para P,
     A disca a até 3 vizinhos da malha A PARTIR de P e envia `link_req purpose=probe`; o vizinho
     responde `link_ok` com `obs`/`obs_port` (o endereço de origem que ele viu). É um "STUN" sobre o
     canal autenticado do próprio nó. As conexões de sondagem ficam abertas até o fim da tentativa
     para o roteador não esquecer o mapeamento.
  2. CLASSIFICAÇÃO. Com dois vizinhos: mesma porta externa nos dois = `cone` (mapeamento independente
     do destino: dá para furar); portas diferentes = `symmetric` (o roteador escolhe porta nova por
     destino: o furo não funciona e a tentativa termina na hora). Com um vizinho só: `unknown`
     (tenta mesmo assim). Se o endereço visto é o nosso próprio (sem NAT): `open`.
  3. COORDENAÇÃO. A manda a B um envelope ASSINADO `hp` (op `req`: sid, endpoints, tipo de NAT),
     repassado pela malha pelo caminho do mapa de rotas. B confere, faz a própria sondagem e
     responde `ack` (seus endpoints) ou `no` (motivo). A resposta também é assinada e só vale se a
     origem for o par esperado.
  4. FURO. Os dois, ao mesmo tempo, passam até `punch_window` s conectando um ao endpoint do outro a
     partir de P (retentativas curtas) enquanto o listener de P aceita o que chegar. Entre as duas
     direções só pode existir UMA conexão TCP (mesmo par de endpoints), então não há duplicata.
  5. PAPÉIS. A conexão obtida pode ter nascido como "conectei" nos dois lados (abertura simultânea) ou
     como "conectei"/"aceitei". Por isso os dois trocam um preâmbulo fixo (magia + sid) e o papel do
     handshake sai do node_id: o MAIOR faz `SecureChannel.initiate`, o MENOR faz `accept`. O aceitador
     exige que a identidade seja a do par esperado. Depois disso é uma conexão de TRANSFERÊNCIA comum
     (`link_req`/`link_ok`, purpose xfer), fora do limite de 15 da malha.

Segurança e limites do que isto prova:
  - Os endpoints viajam em envelope assinado pela origem, mas SEM cifra de ponta a ponta: os nós que
    repassam enxergam o IP/porta externos dos dois lados (a malha já conhece vizinhos; isto expõe mais
    um pouco). O handshake autentica a identidade do par ao fim; um endpoint falso só gasta tentativas.
  - Abuso: um nó malicioso poderia pedir a B que "fure" na direção de uma vítima. Mitigação: só IPs
    públicos (e portas >= 1024) salvo `allow_private`; no máximo `origin_burst` pedidos por origem com
    reposição lenta; `max_sessions` simultâneas; janela de `punch_window` s com retentativa >= 0,3 s
    (dezenas de SYN por pedido, sem amplificação); cooldown depois de falhar com um par.
  - O serviço de sondagem (`purpose=probe`) exige handshake autenticado, tem limite por par, teto de
    conexões abertas e prazo; identidades são gratuitas, então o teto global é o que protege.
  - NÃO funciona com NAT simétrico nos dois lados (nem de um lado só, na prática), nem com CGNAT que
    filtre de forma agressiva; sem porta aberta e sem furo, o nó segue sendo alcançado só pelo que ele
    mesmo disca (a transferência continua usando a malha como último recurso).
  - Fase 22: aceita endpoints IPv6 (o socket do furo é de pilha dupla: `::` com IPV6_V6ONLY=0; IPv4 vai como
    `::ffff:a.b.c.d`). Em IPv6 não há NAT, mas há firewall com estado: a abertura simultânea cria o "buraco" do mesmo
    jeito. Endpoints IPv6 vêm antes dos IPv4 na lista que se tenta. Em Windows o comportamento de SO_REUSEADDR é
    diferente; não foi testado lá.
  - Provado aqui só em localhost (sem NAT real) e com filtros de NAT SIMULADOS pelos ganchos
    `gate_out`/`gate_in`. Nunca foi testado com roteadores de verdade.
"""

import asyncio
import ipaddress
import logging
import secrets
import socket
import time
import uuid
from dataclasses import dataclass

from sharing import bans as bans_mod
from sharing.envelope import BucketTable, RateBucket, SeenCache, make_envelope, with_ttl
from sharing.ids import is_content_hash as is_node_id   # node_id e hash: ambos SHA-256 em hex minúsculo
from sharing.addrpolicy import is_safe_remote_host
from sharing.nat import is_public_ip, local_ip_for
from sharing.netaddr import canonical_host, family_rank, ipv6_available, parse_ip, strip_brackets
from sharing.secure_channel import ChannelError, SecureChannel

log = logging.getLogger("ucd.sharing.punch")

HP_KIND = "hp"
OPS = ("req", "ack", "no")
NAT_TYPES = ("open", "cone", "symmetric", "unknown")
MAX_EPS = 3
PREAMBLE_MAGIC = b"UCDP1"
SID_BYTES = 8
_HP_KEYS = {"op", "to", "sid", "eps", "nat", "reason"}


class PunchFail(Exception):
    """A tentativa de furo terminou sem conexão. `reason` é um código curto (vai para o status)."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


@dataclass
class PunchConfig:
    enabled: bool = False            # o ShareService liga conforme a preferência; NodeConfig puro não toca na rede
    relay: bool = True               # repassa `hp` de terceiros (vale mesmo com `enabled=False`)
    ttl: int = 6
    validity: float = 40.0           # validade dos envelopes `hp`
    probe_timeout: float = 3.0       # por sondagem (conexão + handshake + resposta)
    probe_candidates: int = 3        # vizinhos sondados em paralelo
    probe_count: int = 2             # respostas usadas para classificar o NAT
    probe_hold: float = 45.0         # quanto o vizinho segura a conexão de sondagem
    max_probes: int = 16             # conexões de sondagem abertas servidas ao mesmo tempo
    probe_rate: float = 0.5          # sondagens por segundo aceitas de um mesmo par
    probe_burst: int = 6
    coord_timeout: float = 8.0       # espera pelo `ack`
    punch_window: float = 10.0       # duração da fase de conexões simultâneas
    attempt_timeout: float = 1.5     # uma tentativa de conexão
    retry_interval: float = 0.4
    preamble_timeout: float = 3.0
    link_timeout: float = 5.0        # handshake + admissão depois do furo
    max_sessions: int = 4
    origin_rate: float = 0.2         # pedidos `req` por segundo aceitos de uma origem
    origin_burst: int = 3
    relay_rate: float = 20.0         # `hp` de terceiros repassados por segundo
    relay_burst: int = 40
    fail_cooldown: float = 60.0      # depois de falhar com um par, não insiste por isso
    symmetric_memory: float = 300.0  # quanto tempo lembrar que o nosso NAT é simétrico
    direct_timeout: float = 3.0      # tentativa de discagem direta antes de partir para o furo
    allow_private: bool = False      # aceita endpoints não públicos e portas < 1024 (laboratório/testes)
    share_lan: bool = True           # oferece também o endereço da LAN (útil se os dois estão atrás do MESMO roteador)
    try_symmetric: bool = False      # insiste mesmo com NAT simétrico (quase nunca funciona)
    # Ganchos SÓ para testes (simulam o filtro de um NAT; sem eles nada muda):
    gate_out: object = None          # (sessão, (ip, porta)) -> bool|awaitable: False = o SYN "se perde"
    gate_in: object = None           # (sessão, (ip, porta)) -> bool|awaitable: False = conexão de entrada "filtrada"
    obs_hook: object = None          # (índice da sondagem, porta observada) -> porta (simula NAT simétrico)


# --------------------------------------------------------------------------
# Validação (envelope `hp`)
# --------------------------------------------------------------------------

def _valid_ip(text):
    """IPv4 ou IPv6 literal (Fase 22), sem colchetes nem `%escopo`."""
    if not isinstance(text, str) or not text or len(text) > 45 or "%" in text or text != strip_brackets(text):
        return False
    return parse_ip(text) is not None


def _valid_port(port):
    return isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535


def _valid_sid(sid):
    return (isinstance(sid, str) and len(sid) == SID_BYTES * 2
            and all(c in "0123456789abcdef" for c in sid))


def validate_hp_data(data):
    """Confere a forma dos dados assinados de um envelope `hp`. Levanta ValueError."""
    if not isinstance(data, dict) or set(data) - _HP_KEYS:
        raise ValueError("dados de furo inválidos")
    op = data.get("op")
    if op not in OPS:
        raise ValueError("operação de furo inválida")
    if not is_node_id(data.get("to")):
        raise ValueError("destino do furo inválido")
    if not _valid_sid(data.get("sid")):
        raise ValueError("sessão de furo inválida")
    if op in ("req", "ack"):
        eps = data.get("eps")
        if not isinstance(eps, list) or not (1 <= len(eps) <= MAX_EPS):
            raise ValueError("endpoints inválidos")
        for ep in eps:
            if (not isinstance(ep, list) or len(ep) != 2 or not _valid_ip(ep[0])
                    or not _valid_port(ep[1])):
                raise ValueError("endpoint inválido")
        if data.get("nat") not in NAT_TYPES:
            raise ValueError("tipo de NAT inválido")
        if "reason" in data:
            raise ValueError("campo inesperado")
    else:
        reason = data.get("reason")
        if not isinstance(reason, str) or not (0 < len(reason) <= 24):
            raise ValueError("motivo inválido")
        if "eps" in data or "nat" in data:
            raise ValueError("campo inesperado")


bans_mod.register_content_validator(HP_KIND, validate_hp_data)


def classify_nat(obs, lan_ip):
    """
    Tipo do NAT a partir do que vizinhos DIFERENTES viram para a MESMA porta local.
    obs = [(ip, porta), ...]; lan_ip = IP local usado para falar com eles.
      symmetric  porta externa diferente por destino (o furo não funciona)
      open       o endereço visto é o nosso: nenhum NAT no caminho
      cone       mesma porta externa para destinos diferentes (dá para furar)
      unknown    só uma visão (ou visões discordantes): tenta mesmo assim
    """
    if not obs:
        return "unknown"
    hosts = {h for h, _ in obs}
    ports = [p for _, p in obs]
    if len(hosts) > 1:
        return "unknown"
    if len(ports) >= 2 and len(set(ports)) > 1:
        return "symmetric"
    if lan_ip and lan_ip == obs[0][0]:
        return "open"
    if len(ports) >= 2:
        return "cone"
    return "unknown"


# --------------------------------------------------------------------------
# Sockets de furo
# --------------------------------------------------------------------------

def reuse_socket(port=0, host="0.0.0.0"):
    """
    Socket TCP não bloqueante com SO_REUSEADDR (+ SO_REUSEPORT onde existe), ligado a host:port.
    Fase 22: `host` None ou "::" = pilha dupla (IPv6 + IPv4; sem IPv6 no sistema, 0.0.0.0); um IPv6 literal liga
    em IPv6; o resto, IPv4 (como antes).
    """
    if host in (None, "::"):
        host = "::" if ipv6_available() else "0.0.0.0"
    v6 = host == "::" or ":" in str(host)
    sock = socket.socket(socket.AF_INET6 if v6 else socket.AF_INET, socket.SOCK_STREAM)
    try:
        if v6:
            try:
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0 if host == "::" else 1)
            except (OSError, AttributeError):   # pragma: no cover - sistema sem pilha dupla
                pass
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:           # pragma: no cover - sistema sem suporte
                pass
        sock.bind((host, port))
        sock.setblocking(False)
    except OSError:
        sock.close()
        raise
    return sock


class PunchSocket:
    """Porta local P que ESCUTA e também origina conexões (mesma porta = mesmo mapeamento no roteador)."""

    def __init__(self, bind_host=None):
        self._listener = reuse_socket(0, bind_host)
        self._family = self._listener.family
        self.port = self._listener.getsockname()[1]
        self._bind_host = bind_host
        self._server = None

    async def start(self, handler):
        self._server = await asyncio.start_server(handler, sock=self._listener, backlog=8)

    async def connect(self, host, port, timeout):
        """Conecta a host:port A PARTIR da porta P. Levanta OSError/TimeoutError."""
        loop = asyncio.get_running_loop()
        sock = reuse_socket(self.port, self._bind_host)
        try:
            host = canonical_host(host)
            ip = parse_ip(host)
            if ip is not None and ip.version == 4 and self._family == socket.AF_INET6:
                host = "::ffff:" + host              # socket de pilha dupla fala com IPv4 por endereço mapeado
            elif ip is not None and ip.version == 6 and self._family == socket.AF_INET:
                raise OSError("sem IPv6 neste socket")
            await asyncio.wait_for(loop.sock_connect(sock, (host, port)), timeout)
            return await asyncio.open_connection(sock=sock)
        except BaseException:
            sock.close()
            raise

    def close(self):
        # Não espera `wait_closed()`: no Python 3.12 ele espera as conexões aceitas (o link!) terminarem.
        if self._server is not None:
            self._server.close()
            self._server = None
        else:
            try:
                self._listener.close()
            except OSError:       # pragma: no cover
                pass


async def _maybe_await(value):
    if asyncio.iscoroutine(value) or isinstance(value, asyncio.Future):
        return await value
    return value


def _close_writer(writer):
    try:
        writer.close()
    except Exception:             # pragma: no cover
        pass


# --------------------------------------------------------------------------
# Sessão e gerente
# --------------------------------------------------------------------------

class _Session:
    def __init__(self, sid, peer_id, role):
        self.sid = sid
        self.peer_id = peer_id
        self.role = role                      # "initiator" | "responder"
        self.psock = None
        self.keepers = []                     # canais de sondagem mantidos abertos
        self.obs = []                         # [(host, porta)] vistos pelos vizinhos
        self.obs_host = None
        self.eps = []                         # nossos endpoints [[ip, porta], ...]
        self.nat = "unknown"
        self.remote_raw = []                  # endpoints do par como recebidos
        self.remote_eps = []                  # os que vamos tentar
        self.remote_nat = "unknown"
        self.ack = asyncio.get_running_loop().create_future()   # resposta do par (initiator)
        self.done = asyncio.get_running_loop().create_future()  # bool: virou link?
        self.won = asyncio.Event()
        self.stream = None
        self.deadline = 0.0
        self.started = time.monotonic()
        self.reason = ""
        self.aborted = False
        self.task = None

    def short(self):
        return {"sid": self.sid, "peer": self.peer_id, "role": self.role}


class PunchManager:

    def __init__(self, node, cfg):
        self.node = node
        self.cfg = cfg
        self._sessions = {}                   # sid -> _Session
        self._by_peer = {}                    # peer_id -> sid
        self._bg = {}                         # peer_id -> tarefa em segundo plano
        self._cool = {}                       # peer_id -> até quando (monotonic)
        self._origin_budget = BucketTable(cfg.origin_rate, cfg.origin_burst, max_keys=512)
        self._probe_budget = BucketTable(cfg.probe_rate, cfg.probe_burst, max_keys=512)
        self._relay_budget = RateBucket(cfg.relay_rate, cfg.relay_burst)
        self._seen = SeenCache(max_entries=1024, keep_seconds=300.0)
        self._probes_open = 0
        self._tasks = set()
        self._closed = False
        self.nat_type = None
        self.external = []
        self._symmetric_until = 0.0
        self.last = None
        self.stats = {"started": 0, "ok": 0, "failed": 0, "answered": 0, "refused": 0, "relayed": 0,
                      "probes_served": 0, "limited": 0}
        self.fail_reasons = {}

    # ------------------------------------------------------------------ ciclo

    @property
    def enabled(self):
        return bool(self.cfg.enabled) and not self._closed

    async def close(self):
        self._closed = True
        tasks = list(self._tasks) + [t for t in self._bg.values() if not t.done()]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for sess in list(self._sessions.values()):
            self._cleanup(sess)

    def _spawn(self, coro):
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # ------------------------------------------------------------- consultas

    def status(self):
        """Estado para a interface/ferramentas (qualquer thread)."""
        return {"enabled": bool(self.cfg.enabled), "nat_type": self.nat_type,
                "external": [list(e) for e in self.external], "active": len(self._sessions),
                "stats": dict(self.stats), "reasons": dict(self.fail_reasons), "last": self.last}

    def has_route(self, peer_id):
        node = self.node
        if peer_id in node._peers:
            return True
        topo = node.topology
        if topo is None:
            return False
        if topo.map.shortest_path(node.node_id, peer_id):
            return True
        return any(peer_id in topo.map.neighbors_of(pid) for pid in node._peers)

    def available_for(self, peer_id):
        """Vale tentar o furo com `peer_id` agora?"""
        if not self.enabled or peer_id == self.node.node_id or self.node.bans.is_banned(peer_id):
            return False
        now = time.monotonic()
        if self._cool.get(peer_id, 0.0) > now:
            return False
        if self.nat_type == "symmetric" and not self.cfg.try_symmetric and self._symmetric_until > now:
            return False
        return self.has_route(peer_id)

    # ------------------------------------------------------ chamadas do nó

    def start_background(self, peer_id):
        """Tenta o furo sem bloquear quem chamou (a transferência segue pela malha e melhora depois)."""
        task = self._bg.get(peer_id)
        if task is not None and not task.done():
            return
        self._bg[peer_id] = asyncio.get_running_loop().create_task(self._bg_run(peer_id))

    async def _bg_run(self, peer_id):
        try:
            await self.connect(peer_id)
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover
            log.exception("falha inesperada no furo em segundo plano")
        finally:
            self._bg.pop(peer_id, None)

    async def connect(self, peer_id):
        """Abre uma conexão de transferência com `peer_id` por furo de NAT. True se o link existe."""
        link = self.node._links.get(peer_id)
        if link is not None and not link.closed:
            return True
        if not self.available_for(peer_id):
            return False
        sid = self._by_peer.get(peer_id)
        existing = self._sessions.get(sid) if sid else None
        if existing is not None:
            return bool(await asyncio.shield(existing.done))
        if len(self._sessions) >= self.cfg.max_sessions:
            self.stats["refused"] += 1
            return False
        sess = self._new_session(peer_id, "initiator")
        ok = False
        try:
            ok = await self._run_initiator(sess)
        except asyncio.CancelledError:
            sess.reason = sess.reason or "cancelled"
            raise
        finally:
            self._finish(sess, ok)
        return ok

    # ----------------------------------------------------- sessões (comum)

    def _new_session(self, peer_id, role, sid=None):
        sess = _Session(sid or secrets.token_hex(SID_BYTES), peer_id, role)
        self._sessions[sess.sid] = sess
        self._by_peer[peer_id] = sess.sid
        self.stats["started"] += 1
        self._emit(sess, "started")
        return sess

    def _cleanup(self, sess):
        for ch in sess.keepers:
            self._spawn(ch.close())
        sess.keepers = []
        if sess.psock is not None:
            sess.psock.close()
            sess.psock = None
        self._sessions.pop(sess.sid, None)
        if self._by_peer.get(sess.peer_id) == sess.sid:
            del self._by_peer[sess.peer_id]

    def _finish(self, sess, ok):
        self._cleanup(sess)
        seconds = time.monotonic() - sess.started
        if ok:
            self.stats["ok"] += 1
            self._cool.pop(sess.peer_id, None)
        else:
            reason = sess.reason or "failed"
            self.stats["failed"] += 1
            self.fail_reasons[reason.split(":")[0]] = self.fail_reasons.get(reason.split(":")[0], 0) + 1
            if reason not in ("cancelled", "crossed", "already"):
                self._cool[sess.peer_id] = time.monotonic() + self.cfg.fail_cooldown
                if len(self._cool) > 512:
                    self._cool.pop(next(iter(self._cool)))
        self.last = {"peer": sess.peer_id, "role": sess.role, "ok": bool(ok),
                     "reason": "" if ok else (sess.reason or "failed"), "seconds": round(seconds, 2),
                     "nat": sess.nat}
        self._emit(sess, "ok" if ok else "failed", reason=self.last["reason"], seconds=self.last["seconds"])
        if not sess.done.done():
            sess.done.set_result(bool(ok))

    def _emit(self, sess, state, **extra):
        self.node._emit({"type": "punch", "state": state, "peer": sess.peer_id, "role": sess.role,
                         "nat": sess.nat, **extra})

    def _abort(self, sess, reason):
        sess.aborted = True
        sess.reason = reason
        if not sess.ack.done():
            sess.ack.set_result({"op": "no", "reason": reason})
        sess.won.set()                       # solta quem espera pelo furo

    # ----------------------------------------------------------- iniciador

    async def _run_initiator(self, sess):
        cfg = self.cfg
        node = self.node
        try:
            await self._open_socket(sess)
            await self._probe(sess)
            if sess.aborted:
                raise PunchFail(sess.reason or "aborted")
            req = {"op": "req", "to": sess.peer_id, "sid": sess.sid, "eps": sess.eps, "nat": sess.nat}
            if not await self._send(sess.peer_id, req):
                raise PunchFail("no_route")
            try:
                reply = await asyncio.wait_for(asyncio.shield(sess.ack), cfg.coord_timeout)
            except asyncio.TimeoutError:
                raise PunchFail("no_answer") from None
            if sess.aborted:
                raise PunchFail(sess.reason or "aborted")
            if reply.get("op") == "no":
                raise PunchFail("refused:" + str(reply.get("reason", ""))[:16])
            sess.remote_raw = reply["eps"]
            sess.remote_nat = reply["nat"]
            sess.remote_eps = self._pick_remote(sess.remote_raw, sess.obs_host)
            if not sess.remote_eps:
                raise PunchFail("bad_endpoints")
            if not await self._punch(sess):
                raise PunchFail("aborted" if sess.aborted else "timeout")
            if not await self._finish_link(sess):
                raise PunchFail("link")
            return True
        except PunchFail as exc:
            sess.reason = sess.reason or exc.reason
        except (OSError, ChannelError) as exc:
            log.debug("furo com %s falhou: %s", sess.peer_id[:12], exc)
            sess.reason = sess.reason or "error"
        return False

    # ----------------------------------------------------------- respondente

    async def _run_responder(self, sess):
        acked = False
        try:
            await self._open_socket(sess)
            await self._probe(sess)
            sess.remote_eps = self._pick_remote(sess.remote_raw, sess.obs_host)
            if not sess.remote_eps:
                await self._refuse(sess.peer_id, sess.sid, "bad_endpoints")
                raise PunchFail("bad_endpoints")
            # Começa a conectar ANTES de avisar: abre o filtro do nosso roteador na direção do par.
            punch = asyncio.get_running_loop().create_task(self._punch(sess))
            ack = {"op": "ack", "to": sess.peer_id, "sid": sess.sid, "eps": sess.eps, "nat": sess.nat}
            if not await self._send(sess.peer_id, ack):
                punch.cancel()
                await asyncio.gather(punch, return_exceptions=True)
                raise PunchFail("no_route")
            acked = True
            self.stats["answered"] += 1
            try:
                won = await punch
            except asyncio.CancelledError:
                punch.cancel()
                raise
            if not won:
                raise PunchFail("aborted" if sess.aborted else "timeout")
            if not await self._finish_link(sess):
                raise PunchFail("link")
            return True
        except PunchFail as exc:
            sess.reason = sess.reason or exc.reason
            if not acked and exc.reason not in ("bad_endpoints", "crossed"):
                await self._refuse(sess.peer_id, sess.sid, exc.reason)
        except (OSError, ChannelError) as exc:
            log.debug("furo (resposta) com %s falhou: %s", sess.peer_id[:12], exc)
            sess.reason = sess.reason or "error"
            if not acked:
                await self._refuse(sess.peer_id, sess.sid, "error")
        return False

    async def _guard_responder(self, sess):
        ok = False
        try:
            ok = await self._run_responder(sess)
        except asyncio.CancelledError:
            sess.reason = sess.reason or "cancelled"
        except Exception:  # pragma: no cover
            log.exception("erro inesperado no furo (respondente)")
            sess.reason = sess.reason or "error"
        finally:
            self._finish(sess, ok)

    # --------------------------------------------------------------- socket

    async def _open_socket(self, sess):
        try:
            sess.psock = PunchSocket()
            await sess.psock.start(lambda r, w, s=sess: self._on_accept(s, r, w))
        except OSError as exc:
            log.debug("não foi possível abrir o socket de furo: %s", exc)
            raise PunchFail("bind") from exc

    # ------------------------------------------------------------- sondagem

    def _probe_candidates(self, sess):
        node = self.node
        out = []
        for pid, conn in list(node._peers.items()):
            addr = node.peer_address(pid)
            if not addr:
                continue
            out.append((pid != sess.peer_id, bool(conn.channel.outbound), pid, addr[0], addr[1]))
        out.sort(key=lambda t: (not t[0], not t[1]))        # outros que não o alvo; os que NÓS discamos antes
        return [(pid, host, port) for _, _, pid, host, port in out[:self.cfg.probe_candidates]]

    async def _probe(self, sess):
        cands = self._probe_candidates(sess)
        if not cands:
            raise PunchFail("no_probe")
        results = await asyncio.gather(*[self._probe_one(sess, c, i) for i, c in enumerate(cands)])
        good = [r for r in results if r][:self.cfg.probe_count]
        if not good:
            raise PunchFail("probe_failed")
        ports = [p for _, _, p in good]
        sess.obs = [(h, p) for _, h, p in good]
        sess.obs_host = good[0][1]
        lan_ip = local_ip_for(cands[0][1])
        nat = classify_nat(sess.obs, lan_ip)
        sess.nat = nat
        self.nat_type = nat
        if nat == "symmetric":
            self._symmetric_until = time.monotonic() + self.cfg.symmetric_memory
        eps = [[sess.obs_host, ports[0]]]
        lan_ip = canonical_host(lan_ip) if lan_ip else lan_ip
        lan_parsed = parse_ip(lan_ip) if lan_ip else None
        if (self.cfg.share_lan and lan_ip and lan_ip != sess.obs_host
                and lan_parsed is not None and not lan_parsed.is_loopback and not lan_parsed.is_link_local):
            eps.append([lan_ip, sess.psock.port])
        sess.eps = eps
        self.external = [tuple(e) for e in eps]
        if nat == "symmetric" and not self.cfg.try_symmetric:
            raise PunchFail("symmetric")

    async def _probe_one(self, sess, cand, index):
        node = self.node
        pid, host, port = cand
        channel = None
        try:
            reader, writer = await sess.psock.connect(host, port, self.cfg.probe_timeout)
            channel = await asyncio.wait_for(
                SecureChannel.initiate(reader, writer, node.identity, expected_peer_id=pid,
                                       max_frame=node.config.max_frame), self.cfg.probe_timeout)
            await node._reply(channel, {"type": "link_req", "id": str(uuid.uuid4()), "purpose": "probe", "v": 2})
            msg = node._parse(await asyncio.wait_for(channel.recv(), self.cfg.probe_timeout))
            obs, obs_port = msg.get("obs"), msg.get("obs_port")
            if msg.get("type") != "link_ok" or not _valid_ip(obs) or not _valid_port(obs_port):
                raise ChannelError("resposta de sondagem inválida")
            obs = canonical_host(obs)
            if self.cfg.obs_hook is not None:
                obs_port = self.cfg.obs_hook(index, obs_port)
            sess.keepers.append(channel)
            return (pid, obs, obs_port)
        except (OSError, asyncio.TimeoutError, ChannelError) as exc:
            log.debug("sondagem via %s falhou: %s", pid[:12], exc)
            if channel is not None:
                await channel.close()
            return None

    # ---- lado que atende sondagens (chamado por Node._admit)

    def can_serve_probe(self, peer_id):
        if not self.enabled or self._probes_open >= self.cfg.max_probes:
            return False
        if not self._probe_budget.take(peer_id):
            self.stats["limited"] += 1
            return False
        return True

    async def hold_probe(self, channel):
        """Segura a conexão de sondagem até o outro lado fechar (mantém o mapeamento do roteador dele)."""
        self._probes_open += 1
        self.stats["probes_served"] += 1
        try:
            async def drain():
                for _ in range(8):
                    await channel.recv()
            await asyncio.wait_for(drain(), self.cfg.probe_hold)
        except (ChannelError, OSError, asyncio.TimeoutError):
            pass
        finally:
            self._probes_open -= 1
            await channel.close()

    # ------------------------------------------------------------ endpoints

    def _pick_remote(self, raw, our_obs_host):
        """Endpoints do par que vale tentar (no máximo 2). Regras na docstring do módulo."""
        cfg = self.cfg
        eps = []
        for ip, port in raw:
            if (ip, port) not in eps:
                eps.append((ip, port))
        eps = [(canonical_host(ip), port) for ip, port in eps]
        public = [e for e in eps if is_public_ip(e[0])]
        private = [e for e in eps if not is_public_ip(e[0])]
        public.sort(key=lambda e: family_rank(e[0]))       # Fase 22: IPv6 primeiro
        if cfg.allow_private:
            return (public + private)[:2]
        usable_public = [e for e in public if e[1] >= 1024 and is_safe_remote_host(e[0])]
        same_nat = bool(our_obs_host) and any(e[0] == our_obs_host for e in public)
        if same_nat:
            lan = []
            for ip, port in private:
                try:
                    a = ipaddress.IPv4Address(ip)
                except ValueError:
                    continue
                if a.is_private and not (a.is_loopback or a.is_link_local or a.is_unspecified
                                         or a.is_multicast) and port >= 1024:
                    lan.append((ip, port))
            return lan[:2]
        return usable_public[:2]

    # ----------------------------------------------------------------- furo

    async def _punch(self, sess):
        """Conecta aos endpoints do par (retentativas) e aceita o que chegar, por até `punch_window`."""
        if sess.aborted:
            return False
        sess.deadline = time.monotonic() + self.cfg.punch_window
        self._emit(sess, "punching")
        workers = [asyncio.get_running_loop().create_task(self._connector(sess, ep))
                   for ep in sess.remote_eps]
        try:
            try:
                await asyncio.wait_for(sess.won.wait(), self.cfg.punch_window)
            except asyncio.TimeoutError:
                pass
        finally:
            for w in workers:
                w.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
        return sess.stream is not None and not sess.aborted

    async def _connector(self, sess, ep):
        cfg = self.cfg
        while not sess.won.is_set() and not self._closed and time.monotonic() < sess.deadline:
            if cfg.gate_out is not None and not await _maybe_await(cfg.gate_out(sess, ep)):
                await asyncio.sleep(cfg.retry_interval)         # o SYN "se perdeu" no NAT simulado
                continue
            try:
                reader, writer = await sess.psock.connect(ep[0], ep[1], cfg.attempt_timeout)
            except (OSError, asyncio.TimeoutError):
                await asyncio.sleep(cfg.retry_interval)
                continue
            if await self._offer(sess, reader, writer):
                return
            await asyncio.sleep(cfg.retry_interval)

    async def _on_accept(self, sess, reader, writer):
        """Conexão chegou no listener da porta P."""
        try:
            peer = writer.get_extra_info("peername")
            if sess.won.is_set() or self._closed or sess.aborted:
                _close_writer(writer)
                return
            if self.cfg.gate_in is not None and not await _maybe_await(self.cfg.gate_in(sess, peer)):
                _close_writer(writer)                            # filtrada pelo NAT simulado
                return
            if sess.remote_eps and not any(peer and peer[0] == ip for ip, _ in sess.remote_eps):
                _close_writer(writer)                            # não é de onde o par disse que viria
                return
            await self._offer(sess, reader, writer)
        except asyncio.CancelledError:
            _close_writer(writer)
            raise
        except Exception:  # pragma: no cover
            log.debug("erro ao aceitar conexão de furo", exc_info=True)
            _close_writer(writer)

    async def _offer(self, sess, reader, writer):
        """Troca o preâmbulo; a primeira conexão válida vira a vencedora da sessão."""
        if sess.won.is_set():
            _close_writer(writer)
            return False
        sid_raw = bytes.fromhex(sess.sid)
        try:
            writer.write(PREAMBLE_MAGIC + sid_raw)
            await writer.drain()
            head = await asyncio.wait_for(reader.readexactly(len(PREAMBLE_MAGIC) + SID_BYTES),
                                          self.cfg.preamble_timeout)
        except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError):
            _close_writer(writer)
            return False
        if head != PREAMBLE_MAGIC + sid_raw or sess.won.is_set():
            _close_writer(writer)
            return False
        sess.stream = (reader, writer)
        sess.won.set()
        return True

    async def _finish_link(self, sess):
        """Com a conexão pronta: handshake (maior id inicia) e admissão como conexão de transferência."""
        node = self.node
        reader, writer = sess.stream
        peer = writer.get_extra_info("peername") or ("?", 0)
        try:
            if node.node_id > sess.peer_id:
                res = await asyncio.wait_for(
                    node._negotiate(reader, writer, peer[0], peer[1], sess.peer_id, "xfer",
                                    None, True, [], learn=False), self.cfg.link_timeout + 2.0)
                return bool(res.ok)
            return await node._serve_punched(reader, writer, sess.peer_id, self.cfg.link_timeout)
        except asyncio.TimeoutError:
            _close_writer(writer)
            return False

    # ------------------------------------------------------------ mensagens

    async def _send(self, to, data):
        env = make_envelope(self.node.identity, HP_KIND, data, ttl=self.cfg.ttl, validity=self.cfg.validity)
        topo = self.node.topology
        if topo is None:
            return False
        topo.seen.add_env(env)
        return await topo.relay_to(to, env, exclude=None)

    async def _refuse(self, to, sid, reason):
        self.stats["refused"] += 1
        try:
            await self._send(to, {"op": "no", "to": to, "sid": sid, "reason": reason[:24]})
        except Exception:  # pragma: no cover
            log.debug("falha ao responder recusa de furo", exc_info=True)

    async def handle_envelope(self, from_pid, env, live):
        """Envelope `hp` já validado pela topologia (forma, assinatura, relógio, duplicata)."""
        if not live:
            return
        data = env["data"]
        to = data["to"]
        if to != self.node.node_id:
            if not self.cfg.relay or env["ttl"] <= 1:
                return
            if not self._relay_budget.take():
                self.stats["limited"] += 1
                return
            self.stats["relayed"] += 1
            topo = self.node.topology
            await topo.relay_to(to, with_ttl(env, env["ttl"] - 1), exclude=from_pid)
            return
        if env["org"] == self.node.node_id:
            return
        if data["op"] == "req":
            await self._on_req(env)
        else:
            self._on_reply(env)

    def _on_reply(self, env):
        data = env["data"]
        sess = self._sessions.get(data["sid"])
        if (sess is None or sess.role != "initiator" or env["org"] != sess.peer_id
                or sess.ack.done()):
            return
        sess.ack.set_result(data)

    async def _on_req(self, env):
        cfg = self.cfg
        node = self.node
        data = env["data"]
        origin, sid = env["org"], data["sid"]
        if node.bans.is_banned(origin):
            return
        if not self._seen.add(f"{origin}:{sid}"):
            return
        if not self._origin_budget.take(origin):
            self.stats["limited"] += 1
            return
        if not self.enabled:
            return await self._refuse(origin, sid, "disabled")
        link = node._links.get(origin)
        if link is not None and not link.closed:
            return await self._refuse(origin, sid, "already")
        if data["nat"] == "symmetric" and not cfg.try_symmetric:
            return await self._refuse(origin, sid, "symmetric")
        mine = self._sessions.get(self._by_peer.get(origin))
        if mine is not None:
            if mine.role == "responder":
                return                                           # o mesmo pedido já está em andamento
            if node.node_id < origin:
                return await self._refuse(origin, sid, "crossed")  # pedidos cruzados: vale o do MENOR id
            self._abort(mine, "crossed")
            try:
                await asyncio.wait_for(asyncio.shield(mine.done), 3.0)
            except asyncio.TimeoutError:
                return await self._refuse(origin, sid, "busy")
        if len(self._sessions) >= cfg.max_sessions:
            return await self._refuse(origin, sid, "busy")
        sess = self._new_session(origin, "responder", sid=sid)
        sess.remote_raw = [tuple(e) for e in data["eps"]]
        sess.remote_nat = data["nat"]
        sess.task = self._spawn(self._guard_responder(sess))
