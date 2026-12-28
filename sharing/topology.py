"""
Topologia da rede de descoberta (arquitetura v1.1, §2.1–2.5 e §7.1).

Roda DENTRO do loop asyncio do nó (sharing/node.py). Não importa Qt.

REGRA DE PRIORIDADE — "esgotamento de conexões"
-----------------------------------------------
Cada nó deve SEMPRE perseguir `max_peers` (15) vizinhos de descoberta. O objetivo da rede é que
NUNCA haja mais de 1 nó com menos de 15 conexões. Como isso se realiza:

  1. Quem tem vaga procura quem também tem vaga (o mapa de rotas anuncia `deg`/`cap` de cada nó) e
     liga direto: dois nós com vaga acabam se achando e se conectando.
  2. Quando todos os candidatos conhecidos estão cheios, o novato NÃO desiste: usa a TROCA DE ARESTA
     ("swap"). Ele pede a um nó cheio X; X escolhe um vizinho seu Y, desfaz a ligação X–Y e aceita o
     novato; Y, que perdeu a vaga, liga-se ao parceiro (o próprio novato, ou outro nó com 1 vaga
     sobrando). X e Y continuam com 15; o novato ganha 2. É o procedimento clássico para manter um
     grafo regular sem coordenador central.
  3. Uma vaga só é recusada quando realmente não há (ou está reservada para uma troca em curso).
     Conexões de transferência NÃO ocupam essas vagas (§6): ficam num conjunto separado.
  4. Queda de vizinho abre vaga imediatamente: o nó tenta reaproveitar o vizinho que sumiu (dentro da
     tolerância de falha) e, em paralelo, qualquer candidato com vaga.

LIMITES MATEMÁTICOS (não são falhas do protocolo):
  - Com N ≤ 15 nós, cada um só pode ter N-1 vizinhos: forma-se uma malha completa (o máximo possível).
  - A soma dos graus é sempre par. Com 15 (ímpar), se N é ímpar, UM nó fica obrigatoriamente com 14.
    Esse é o "no máximo 1 nó sem 15" que a regra admite.
  - É um estado para o qual a rede CONVERGE (consistência eventual, §8-4), não uma garantia
    instantânea: durante entradas, saídas, falhas e partições existem nós com vaga por alguns
    instantes, e nós maliciosos ou atrás de NAT que recusam conexões podem impedir a convergência.

Mensagens entre vizinhos (JSON no canal cifrado). Além dos envelopes (sharing/envelope.py):

  map_req   {"type":"map_req","have":{node_id:versão,...}}      pede registros que não tenho
  map       {"type":"map","envs":[envelope "rec",...]}           resposta (resumo se a rede é grande)
  swap_drop {"type":"swap_drop","id":uuid,"partner":{"id","host","port"}}
                                      X -> Y: "desfiz nossa ligação; conecte-se ao parceiro"
  swap_expect {"type":"swap_expect","id":uuid,"y":node_id}      novato -> parceiro: "Y vai ligar em você"
  bans_end  {"type":"bans_end"}                                 terminei de enviar os banimentos ativos
  perm_sync {"type":"perm_sync","env":envelope "ban"}           banimento ETERNO com a evidência original
                                                                (um por mensagem; o receptor reverifica tudo)

Envelopes tratados aqui: "rec" (registro do nó), "down" (falha observada), "ban" (banimento).
"""

import asyncio
import logging
import random
import time
import uuid
from collections import deque
from dataclasses import dataclass, field

from sharing import bans as bans_mod
from sharing import reputation as rep_mod
from sharing.envelope import (
    BucketTable, EnvelopeError, SeenCache, RateBucket, check_clock, encode, make_envelope,
    validate_shape, with_ttl,
)
from sharing.punch import HP_KIND
from sharing.addrpolicy import is_safe_remote_address
from sharing.refsweep import ReferenceSweep
from sharing.routemap import REC_KIND, RouteMap, validate_record_data
from sharing.secure_channel import ChannelError

log = logging.getLogger("ucd.sharing.topology")

DISCOVERY_LIMIT = 15      # §2.1: parâmetro conhecido por toda a rede
DOWN_KIND = "down"
TOPOLOGY_KINDS = frozenset({"env", "map_req", "map", "swap_drop", "swap_expect", "bans_end", "perm_sync"})
MAX_MAP_HAVE = 400
PERM_SYNC_BATCH = 100       # banimentos eternos repassados a um vizinho que acabou de entrar


@dataclass
class TopologyConfig:
    """Parâmetros da topologia. Podem ser alterados em tempo de execução."""
    auto: bool = True                  # False = só conexões manuais (connect/descoberta em LAN)
    swap_enabled: bool = True          # troca de aresta quando todos os candidatos estão cheios
    maintain_interval: float = 1.0     # com vaga sobrando, tenta preencher a cada tanto
    idle_interval: float = 4.0         # sem vaga, só confere de vez em quando
    fill_parallel: int = 3             # tentativas simultâneas de conexão
    dial_cooldown: float = 4.0         # espera após falhar com um candidato (dobra até dial_cooldown_max)
    dial_cooldown_max: float = 60.0
    swap_cooldown: float = 30.0        # não religa com quem acabou de ser desfeito numa troca
    swap_min_interval: float = 0.3     # um nó cheio atende uma troca por vez, com este espaçamento
    reservation_ttl: float = 10.0      # vaga reservada para uma troca em curso
    record_interval: float = 60.0      # renovação periódica do registro do nó
    record_validity: float = 240.0
    record_min_interval: float = 0.3   # agrupa mudanças de topologia
    record_ttl: int = 3                # saltos do registro (mapa parcial: raio de 3 saltos)
    down_ttl: int = 4
    fail_grace: float = 15.0           # tolerância antes de anunciar falha (§2.3-a)
    map_sync_interval: float = 45.0    # sincronização incremental com um vizinho
    map_batch: int = 12
    map_limit: int = 100               # máximo de registros por resposta a map_req
    integrate_timeout: float = 5.0     # sem `bans_end` de ninguém: considera-se integrado após isso
    msgs_per_sec: float = 80.0         # por vizinho
    msg_burst: int = 160
    origin_rate: float = 6.0           # envelopes por segundo aceitos de uma mesma origem
    origin_burst: int = 24
    down_rate: float = 1.0             # avisos de falha ("down") que ESTE nó assina por segundo (Fase 25)
    down_burst: int = 8
    max_violations: int = 50
    flood_watch: bool = True           # gera banimento verificável contra inundação assinada
    bootstrap: list = field(default_factory=list)   # [(host, porta), ...] (§2.2-a)
    # Fase 26: varredura ordenada dos nós de referência (sementes + bootstrap) na chegada de um nó novo
    sweep_enabled: bool = True
    sweep_limit: int = 8               # máximo de referências consultadas por rodada
    sweep_reply_timeout: float = 6.0   # espera pela resposta (mapa) de cada referência
    sweep_min_useful: int = 1          # outros nós que a referência precisa mostrar para a rede não ser "vazia"
    sweep_retry_min: float = 10.0      # espera entre rodadas sem sucesso (dobra até sweep_retry_max)
    sweep_retry_max: float = 120.0
    sweep_lost_grace: float = 20.0     # sem nenhum vizinho por este tempo: recomeça a varredura


class _Reservation:
    __slots__ = ("peer_id", "until", "ref")

    def __init__(self, peer_id, until, ref):
        self.peer_id, self.until, self.ref = peer_id, until, ref


class TopologyManager:

    def __init__(self, node):
        self.node = node
        self.cfg = node.config.topology
        self.map = RouteMap(node.node_id)
        self.seen = SeenCache()
        self.bans = node.bans
        self._peer_buckets = BucketTable(self.cfg.msgs_per_sec, self.cfg.msg_burst, max_keys=256)
        self._origin_buckets = BucketTable(self.cfg.origin_rate, self.cfg.origin_burst)
        # Fase 25: o que ESTE nó assina e terceiros conseguem provocar tem teto próprio (nunca vira "evidência")
        self._down_budget = RateBucket(self.cfg.down_rate, self.cfg.down_burst)
        self._accused_at = {}            # (alvo, código) -> instante da última acusação (evita assinar em enxurrada)
        self._recent_by_origin = {}      # origin -> deque de envelopes recentes (prova de inundação)
        self._violations = {}
        self._tasks = set()
        self._closed = False
        self._pending = set()            # chaves de tentativas de conexão em andamento
        self._cool = {}                  # chave -> (até quando, espera atual)
        self._known_full = {}            # node_id -> instante em que recusou por lotação
        self._reservations = {}          # ref -> _Reservation
        self._no_redial = {}             # node_id -> até quando (troca desfeita)
        self._watch = {}                 # node_id -> {"since", "ver", "announced"}
        self._intentional = set()        # quedas combinadas (troca de aresta)
        self._last_swap = 0.0
        self._seen_swaps = SeenCache(max_entries=512, keep_seconds=120.0)
        self._record_ver = 0
        self._record_dirty = False
        self._record_last = 0.0
        self._record_task = None
        self._maintainer = None
        self._nudge = None               # acorda a manutenção quando algo muda (endereço novo, vizinho entrou/saiu)
        self._started = time.monotonic()
        self._first_peer_at = None
        self.sweep = ReferenceSweep(self) if self.cfg.sweep_enabled else None
        self.integrated = False
        self._down_seen = {}             # (alvo, relator) -> instante
        self.stats = {"swaps_done": 0, "swaps_served": 0, "joins": 0, "fills": 0, "refused_full": 0}

    # ------------------------------------------------------------------ ciclo

    def start(self):
        loop = asyncio.get_running_loop()
        self._maintainer = loop.create_task(self._maintain_loop())
        self._schedule_record(force=True)
        if self.sweep is not None:
            self.sweep.start()

    async def close(self):
        self._closed = True
        if self.sweep is not None:
            await self.sweep.close()
        tasks = list(self._tasks)
        for t in (self._maintainer, self._record_task):
            if t is not None:
                tasks.append(t)
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _spawn(self, coro):
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # ------------------------------------------------------------- capacidade

    def live_reservations(self):
        now = time.monotonic()
        for ref in [r for r, v in self._reservations.items() if v.until < now]:
            del self._reservations[ref]
        return list(self._reservations.values())

    def reserve(self, peer_id, ref):
        self._reservations[ref] = _Reservation(peer_id, time.monotonic() + self.cfg.reservation_ttl, ref)

    def consume_reservation(self, peer_id):
        for ref, r in list(self._reservations.items()):
            if r.peer_id == peer_id:
                del self._reservations[ref]
                return True
        return False

    def has_reservation(self, peer_id):
        return any(r.peer_id == peer_id for r in self.live_reservations())

    def free_slots(self):
        """Vagas livres: limite - vizinhos - vagas reservadas."""
        return self.node.config.max_peers - len(self.node._peers) - len(self.live_reservations())

    def deficit(self):
        return self.node.config.max_peers - len(self.node._peers)

    def in_cooldown(self, node_id):
        until = self._no_redial.get(node_id, 0.0)
        if until > time.monotonic():
            return True
        self._no_redial.pop(node_id, None)
        return False

    # ---------------------------------------------------------- eventos do nó

    def peer_connected(self, pid):
        self.nudge()
        self.node.bans.observe_time(time.time())
        if self._first_peer_at is None:
            self._first_peer_at = time.monotonic()
        self._watch.pop(pid, None)
        self._cool.pop(pid, None)
        self._record_changed()
        # §2.2-b: pede o mapa e manda os banimentos que conhece
        self.node.reputation.observe(pid)
        self._spawn(self._send_json(pid, {"type": "map_req", "have": self.map.digest(MAX_MAP_HAVE)}))
        self._spawn(self._send_bans(pid))

    def peer_disconnected(self, pid):
        self.nudge()
        self._record_changed()
        if pid in self._intentional:
            self._intentional.discard(pid)
            return
        if self._closed or self.bans.is_banned(pid):
            return
        # §2.3-a: não é falha definitiva; espera a tolerância antes de anunciar
        self._watch[pid] = {"since": time.monotonic(), "ver": self.map.version_of(pid), "announced": False}
        self._spawn(self._confirm_failure(pid))

    def mark_intentional(self, pid):
        self._intentional.add(pid)

    async def _confirm_failure(self, pid):
        try:
            await asyncio.sleep(self.cfg.fail_grace)
        except asyncio.CancelledError:
            return
        w = self._watch.get(pid)
        if w is None or w["announced"] or self._closed or pid in self.node._peers:
            return
        if self.map.version_of(pid) > w["ver"]:
            return      # o próprio nó publicou algo novo: está vivo
        w["announced"] = True
        self.map.mark_suspect(pid, self.node.node_id, w["ver"])
        if not self._down_budget.take():
            # Fase 25: uma enxurrada de vizinhos caindo de uma vez (provocada de fora) não faz este nó assinar
            # centenas de avisos. A suspeita local já foi marcada; os outros descobrem pelo próprio registro.
            self.node._emit({"type": "node_down", "node_id": pid})
            return
        env = make_envelope(self.node.identity, DOWN_KIND, {"target": pid, "ver": w["ver"]},
                            ttl=self.cfg.down_ttl, validity=self.cfg.record_validity)
        self.seen.add_env(env)
        await self._flood(env, exclude=None)
        self.node._emit({"type": "node_down", "node_id": pid})

    # --------------------------------------------------------------- registro

    def _next_version(self):
        self._record_ver = max(self._record_ver + 1, int(time.time() * 1000))
        return self._record_ver

    def own_record_data(self):
        nbrs = {}
        for pid, conn in self.node._peers.items():
            addr = self.node.peer_address(pid)
            nbrs[pid] = list(addr) if addr else None
        return {"nbrs": nbrs, "deg": len(nbrs), "cap": self.node.config.max_peers,
                "port": int(self.node.tcp_port or 1),
                "st": "up" if self.integrated else "joining"}

    def _record_changed(self):
        self._schedule_record()

    def _schedule_record(self, force=False):
        self._record_dirty = True
        if self._closed or self._record_task is not None and not self._record_task.done():
            return
        self._record_task = asyncio.get_running_loop().create_task(self._record_worker())

    async def _record_worker(self):
        try:
            wait = self.cfg.record_min_interval - (time.monotonic() - self._record_last)
            if wait > 0:
                await asyncio.sleep(wait)
            while self._record_dirty and not self._closed:
                self._record_dirty = False
                await self.publish_record()
                self._record_last = time.monotonic()
                await asyncio.sleep(self.cfg.record_min_interval)
        except asyncio.CancelledError:
            pass

    async def publish_record(self):
        data = self.own_record_data()
        clean = validate_record_data(data, self.node.config.allow_private_addresses)   # nunca assina o que seria "malformed"
        if bans_mod.content_error(REC_KIND, data) is not None:
            log.warning("registro próprio inválido; não publicado")
            return
        env = make_envelope(self.node.identity, REC_KIND, data, ttl=self.cfg.record_ttl,
                            validity=self.cfg.record_validity, ver=self._next_version())
        self.seen.add_env(env)
        self.map.update(env, clean)
        await self._flood(env, exclude=None)

    # ------------------------------------------------------------------ envio

    async def _send_json(self, pid, obj):
        import json
        payload = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        return await self.node._send_payload(pid, payload)

    async def _flood(self, env, exclude):
        """Repassa a TODOS os vizinhos, menos `exclude`, com ttl-1 (§2.4). Os envios saem em PARALELO e um
        vizinho lento (buffer cheio por causa de uma transferência) não atrasa os outros."""
        if env["ttl"] < 1:
            return 0
        payload = encode(env)
        targets = [pid for pid in list(self.node._peers) if pid != exclude]
        if not targets:
            return 0
        if len(targets) == 1:
            return 1 if await self._send_quick(targets[0], payload) else 0
        results = await asyncio.gather(*(self._send_quick(pid, payload) for pid in targets))
        return sum(1 for ok in results if ok)

    async def _send_quick(self, pid, payload, timeout=2.0):
        try:
            return await asyncio.wait_for(self.node._send_payload(pid, payload), timeout)
        except asyncio.TimeoutError:
            return False

    async def relay_to(self, to, env, exclude=None):
        """
        Entrega um envelope a `to` pelo caminho mais curto do mapa (cada salto repassa o envelope intacto,
        só o `ttl` muda). Direto se `to` é vizinho. True se saiu para algum vizinho.
        """
        node = self.node
        if env["ttl"] < 1:
            return False
        payload = encode(env)
        if to in node._peers and to != exclude:
            return await node._send_payload(to, payload)
        path = self.map.shortest_path(node.node_id, to, avoid={exclude} if exclude else ())
        nxt = None
        if path and len(path) >= 2 and path[1] in node._peers:
            nxt = path[1]
        else:
            for pid in list(node._peers):             # sem rota no mapa: um vizinho que já enxergue o destino
                if pid != exclude and to in self.map.neighbors_of(pid):
                    nxt = pid
                    break
        if nxt is None:
            return False
        return await node._send_payload(nxt, payload)

    async def forward(self, env, from_pid):
        """Repassa um envelope recebido (ttl-1) a todos menos a quem enviou. Só se ainda há saltos."""
        if env["ttl"] <= 1:
            return 0
        return await self._flood(with_ttl(env, env["ttl"] - 1), exclude=from_pid)

    # ------------------------------------------------------- violações (vizinho)

    def violation(self, pid, why):
        n = self._violations.get(pid, 0) + 1
        self._violations[pid] = n
        log.debug("violação de topologia de %s: %s", pid[:12], why)
        if n >= self.cfg.max_violations:
            self.node.bans.local_block(pid, "protocolo")
            raise ChannelError("Par enviou mensagens de topologia indevidas demais.")

    # ------------------------------------------------ pipeline de envelopes

    async def handle(self, pid, msg, nbytes=0):
        """Trata uma mensagem de topologia vinda do vizinho `pid`. ChannelError derruba o vizinho."""
        kind = msg.get("type")
        if not self._peer_buckets.take(pid):
            self.violation(pid, "excesso de mensagens")
            return
        if kind == "env":
            await self._on_envelope(pid, msg, nbytes)
        elif kind == "map_req":
            await self._on_map_req(pid, msg)
        elif kind == "map":
            await self._on_map(pid, msg)
        elif kind == "swap_drop":
            await self._on_swap_drop(pid, msg)
        elif kind == "swap_expect":
            self._on_swap_expect(pid, msg)
        elif kind == "bans_end":
            self._on_bans_end()
        elif kind == "perm_sync":
            await self._on_perm_sync(pid, msg)

    async def _on_envelope(self, pid, env, nbytes, *, live=True):
        """
        Valida e despacha um envelope (§2.4, §7). `live=False` = veio de resposta a map_req
        (histórico): aplica sem repassar.
        """
        from sharing.envelope import max_bytes_for
        try:
            validate_shape(env)
        except EnvelopeError as exc:
            self.violation(pid, f"envelope: {exc}")
            return
        if nbytes and nbytes > max_bytes_for(env["kind"]):
            self.violation(pid, "envelope grande demais")
            return
        origin = env["org"]
        if self.bans.is_banned(origin):
            return                                  # §7.1-c: nada que venha da identidade banida
        try:
            check_clock(env)
        except EnvelopeError:
            return                                  # diferença de relógio não é abuso (§7.1-d)
        if not self.seen.add_env(env):
            return                                  # duplicata / repetição
        self.bans.observe_time(env["ts"])
        kind = env["kind"]
        if origin != self.node.node_id:
            self._note_recent(env)
            if not self._origin_buckets.take(origin):
                await self._maybe_flood_ban(origin)
                return
        err = self._content_problem(env)
        if err is not None:
            await self._accuse(origin, "malformed", [env])
            self.violation(pid, "conteúdo assinado inválido repassado")
            return
        if kind == REC_KIND:
            await self._on_record(pid, env, live)
        elif kind == DOWN_KIND:
            await self._on_down(pid, env, live)
        elif kind == bans_mod.BAN_KIND:
            await self._on_ban(pid, env, live)
        elif kind == HP_KIND:
            pm = self.node._punch
            if pm is not None:
                await pm.handle_envelope(pid, env, live)
        else:
            ns = self.node._ns
            if ns is not None:
                await ns.handle_envelope(pid, env, live)

    @staticmethod
    def _content_problem(env):
        fn = bans_mod.CONTENT_VALIDATORS.get(env["kind"])
        if fn is None:
            return None
        try:
            fn(env["data"])
        except (ValueError, TypeError, KeyError) as exc:
            return str(exc) or "inválido"
        return None

    # ----------------------------------------------------------- registros

    async def _on_record(self, pid, env, live):
        if env["org"] == self.node.node_id:
            return
        data = validate_record_data(env["data"], self.node.config.allow_private_addresses)
        for nbr in data["nbrs"]:                    # Fase 25: quem o lista como vizinho "o conhece" (testemunha)
            self.node.reputation.witness(nbr, env["org"])
        status, extra = self.map.update(env, data)
        if status == "equivocation":
            await self._accuse(env["org"], "equivocation", list(extra))
            return
        if status in ("new", "newer"):
            self.node._emit({"type": "route_map_updated", "node_id": env["org"], "records": len(self.map)})
            if live:
                await self.forward(env, pid)

    async def _on_down(self, pid, env, live):
        d = env["data"]
        target, reporter = d["target"], env["org"]
        if target == self.node.node_id:
            # alguém acha que caímos: publica um registro novo (a prova de vida)
            self._schedule_record()
            return
        key = (target, reporter)
        now = time.monotonic()
        if now - self._down_seen.get(key, -1e9) < self.cfg.fail_grace:
            return
        self._down_seen[key] = now
        if len(self._down_seen) > 4096:
            for k in sorted(self._down_seen, key=self._down_seen.get)[:2048]:
                del self._down_seen[k]
        self.map.mark_suspect(target, reporter, d["ver"])
        if live:
            await self.forward(env, pid)

    # ------------------------------------------------------------ banimento

    # Fase 25: só consultas servem de evidência de inundação (o resto, terceiros conseguem provocar; veja bans.py)
    _FLOOD_KINDS = bans_mod.FLOOD_EVIDENCE_KINDS

    def _note_recent(self, env):
        if env["kind"] not in self._FLOOD_KINDS:
            return
        dq = self._recent_by_origin.get(env["org"])
        if dq is None:
            if len(self._recent_by_origin) > 512:
                self._recent_by_origin.pop(next(iter(self._recent_by_origin)))
            dq = self._recent_by_origin[env["org"]] = deque(maxlen=bans_mod.MAX_EVIDENCE_ITEMS)
        dq.append(env)

    async def _maybe_flood_ban(self, origin):
        """A origem estourou a taxa. Se há provas suficientes (assinadas), gera banimento verificável."""
        if not self.cfg.flood_watch:
            return
        dq = self._recent_by_origin.get(origin)
        if not dq or len(dq) < bans_mod.FLOOD_COUNT:
            return
        envs = list(dq)
        best = None
        for i in range(len(envs) - bans_mod.FLOOD_COUNT + 1):
            window = envs[i:i + bans_mod.FLOOD_COUNT]
            stamps = [e["ts"] for e in window]
            if max(stamps) - min(stamps) <= bans_mod.FLOOD_WINDOW:
                best = window
                break
        if best is not None:
            await self._accuse(origin, "flood", best)

    async def _accuse(self, target, code, evidence):
        """Gera, aplica e propaga um aviso de banimento com a evidência (verificável por todos)."""
        if self.bans.is_banned(target) or target == self.node.node_id:
            return
        # Fase 25: alvo na lista amarela continua conectado e continua errando; verificar 60 assinaturas e assinar
        # um aviso a cada mensagem seria um ataque contra NÓS. Uma acusação por incidente (INCIDENT_GAP).
        now = time.monotonic()
        if now - self._accused_at.get((target, code), -1e9) < rep_mod.INCIDENT_GAP:
            return
        if len(self._accused_at) > 2048:
            self._accused_at.clear()
        self._accused_at[(target, code)] = now
        try:
            env = bans_mod.build_ban(self.node.identity, target, code, evidence)
            status = self.bans.apply(env)
        except (bans_mod.BanError, EnvelopeError) as exc:
            log.debug("acusação descartada: %s", exc)
            return
        if status in ("new", "extended"):
            self.seen.add_env(env)
            await self._after_ban(target, env, from_pid=None)

    async def _on_ban(self, pid, env, live):
        try:
            status = self.bans.apply(env)
        except bans_mod.BanError as exc:
            if getattr(exc, "code", "") in ("expired", "clock"):
                return
            self.violation(pid, f"banimento inválido: {exc}")
            return
        if status in ("new", "extended"):
            await self._after_ban(env["data"]["target"], env, from_pid=pid if live else None,
                                  propagate=live)

    async def _after_ban(self, target, env, from_pid, propagate=True):
        code = env["data"]["code"]
        if target == self.node.node_id:
            # denúncia contra NÓS: só informa o usuário (a rede decide por conta própria; veja reputation.py)
            self.node._emit({"type": "self_reported", "code": code, "accuser": env["org"]})
        else:
            st = self.bans.status(target)
            self.node._emit({"type": "peer_standing", "node_id": target, "status": st["status"], "code": code,
                             "until": st["until"], "accuser": env["org"]})
            if self.bans.is_banned(target):
                self.map.forget(target)
                self._watch.pop(target, None)
                self.node._emit({"type": "peer_banned", "node_id": target, "code": code,
                                 "until": st["until"], "accuser": env["org"], "status": st["status"]})
                await self.node.drop_banned(target)
        if self.bans.dirty:
            self.node.save_bans()
        if propagate:
            if from_pid is None:
                await self._flood(env, exclude=None)
            else:
                await self.forward(env, from_pid)
        self._record_changed()

    async def _send_bans(self, pid):
        for env in self.bans.active():
            await self.node._send_payload(pid, encode(with_ttl(env, min(env["ttl"], 2))))
        await self._send_json(pid, {"type": "bans_end"})
        # Fase 25: banimentos ETERNOS (a evidência original fica provando; o receptor reverifica e aplica a SUA
        # política de reputação: para ele o alvo pode ser confiável e cair só na lista amarela)
        for i, env in enumerate(self.bans.perm_envelopes(PERM_SYNC_BATCH)):
            if not await self._send_json(pid, {"type": "perm_sync", "env": with_ttl(env, 0)}):
                break
            if i % 10 == 9:
                await asyncio.sleep(0.05)       # não estoura o balde de mensagens do vizinho

    async def _on_perm_sync(self, pid, msg):
        env = msg.get("env")
        if not isinstance(env, dict):
            self.violation(pid, "perm_sync inválido")
            return
        try:
            status = self.bans.apply(env, mode=bans_mod.MODE_SYNC)
        except bans_mod.BanError as exc:
            if getattr(exc, "code", "") in ("expired", "clock"):
                return
            self.violation(pid, f"perm_sync inválido: {exc}")
            return
        if status in ("new", "extended"):
            await self._after_ban(env["data"]["target"], env, from_pid=pid, propagate=False)

    def _on_bans_end(self):
        if not self.integrated:
            self._set_integrated()

    def _set_integrated(self):
        if self.integrated:
            return
        self.integrated = True
        self.node._emit({"type": "integrated"})
        self._record_changed()

    # ---------------------------------------------------------------- mapa

    async def _on_map_req(self, pid, msg):
        have = msg.get("have")
        if not isinstance(have, dict) or len(have) > MAX_MAP_HAVE:
            self.violation(pid, "map_req inválido")
            return
        clean = {k: v for k, v in have.items()
                 if isinstance(k, str) and len(k) == 64 and isinstance(v, int) and not isinstance(v, bool)}
        envs = self.map.snapshot(clean, limit=self.cfg.map_limit)
        step = max(1, self.cfg.map_batch)
        for i in range(0, len(envs), step):
            await self._send_json(pid, {"type": "map", "envs": envs[i:i + step]})

    async def _on_map(self, pid, msg):
        envs = msg.get("envs")
        if not isinstance(envs, list) or len(envs) > max(self.cfg.map_batch, self.cfg.map_limit):
            self.violation(pid, "map inválido")
            return
        for env in envs:
            await self._on_envelope(pid, env, 0, live=False)

    # ---------------------------------------------------- endereços/candidatos

    def candidate_addresses(self, exclude, include_looped=False):
        """
        Endereços conhecidos fora do mapa: bootstrap, sugestões, trocas. [(id|None, host, port, origem)].
        Os de descoberta em LAN e os de `connect()` já têm laço próprio de rediscagem (`include_looped`
        os inclui, para escolher alvo de troca de aresta).
        """
        out = []
        sweeping = self.sweep is not None and self.sweep.active
        for key, e in list(self.node.addr_book.items()):
            nid = e["id"]
            if not include_looped and e["src"] in ("discovery", "static"):
                continue
            if sweeping and e["src"] in ("seed", "bootstrap"):
                continue         # Fase 26: enquanto a rede não é achada, quem disca as referências é a varredura (em ordem)
            if nid is not None and (nid in exclude or self.in_cooldown(nid) or self.bans.is_banned(nid)):
                continue
            if self._cooling(key):
                continue
            out.append((nid, e["host"], e["port"], e["src"]))
        random.shuffle(out)
        return out

    def _cooling(self, key):
        c = self._cool.get(key)
        return c is not None and c[0] > time.monotonic()

    def _cooldown(self, key, reset=False):
        if reset:
            self._cool.pop(key, None)
            return
        prev = self._cool.get(key)
        wait = self.cfg.dial_cooldown if prev is None else min(prev[1] * 2, self.cfg.dial_cooldown_max)
        self._cool[key] = (time.monotonic() + wait * random.uniform(0.8, 1.2), wait)
        if len(self._cool) > 4096:
            for k in sorted(self._cool, key=lambda k: self._cool[k][0])[:2048]:
                del self._cool[k]

    # --------------------------------------------------- manutenção (preencher)

    def nudge(self):
        """Algo mudou (endereço novo, vizinho entrou ou saiu): a manutenção olha agora, sem esperar o intervalo."""
        if self._nudge is not None:
            self._nudge.set()

    def _has_candidates(self):
        """Há alguém para tentar ligar (mapa de rotas, agenda de endereços ou tentativas em curso)?"""
        node = self.node
        if self._pending:
            return True
        connected = set(node._peers)
        connected.add(node.node_id)
        for nid in self.map.known_nodes():
            if nid not in connected:
                return True
        for e in node.addr_book.values():
            if e["id"] is None or e["id"] not in connected:
                return True
        return False

    async def _maintain_sleep(self):
        """Ritmo da manutenção. Com vaga E alguém para tentar: a cada `maintain_interval` (esgotar as 15
        conexões é prioridade). Sem vaga, ou sem ninguém para tentar: a cada `idle_interval`, acordando na hora
        quando algo mudar (`nudge`). Não usa o governador de atividade: a troca de arestas que garante as 15
        conexões depende desse ritmo, e a rotina custa microssegundos."""
        cfg = self.cfg
        if self.deficit() > 0 and self._has_candidates():
            await asyncio.sleep(cfg.maintain_interval)
            return
        if self._nudge is None:
            self._nudge = asyncio.Event()
        timeout = cfg.idle_interval       # sem escala do governador: a manutenção da malha custa microssegundos
        self._nudge.clear()
        try:
            await asyncio.wait_for(self._nudge.wait(), timeout)
        except asyncio.TimeoutError:
            pass

    async def _maintain_loop(self):
        try:
            tick = 0
            while not self._closed:
                await self._maintain_sleep()
                if self._closed:
                    return
                tick += 1
                self._housekeeping()
                if self.cfg.auto and self.node._accepting:
                    try:
                        await self._fill()
                    except Exception:
                        log.exception("erro ao preencher conexões")
        except asyncio.CancelledError:
            pass

    def _housekeeping(self):
        now = time.monotonic()
        for pid in self.map.prune():
            self._watch.pop(pid, None)
        if (not self.integrated and (now - self._started) >= self.cfg.integrate_timeout
                and (self._first_peer_at is None or now - self._first_peer_at >= self.cfg.integrate_timeout)):
            self._set_integrated()           # primeiro nó da rede, ou vizinhos antigos sem `bans_end`
        for pid in [p for p, w in self._watch.items() if now - w["since"] > 4 * self.cfg.fail_grace]:
            del self._watch[pid]
        for k in [k for k, t in self._known_full.items() if now - t > 30.0]:
            del self._known_full[k]
        self._record_age_check(now)
        if self.bans.dirty:
            self.node.save_bans()

    def _record_age_check(self, now):
        if now - self._record_last >= self.cfg.record_interval:
            self._schedule_record()
            # sincronização incremental com um vizinho aleatório (§2.5)
            peers = list(self.node._peers)
            if peers:
                self._spawn(self._send_json(random.choice(peers),
                                            {"type": "map_req", "have": self.map.digest(MAX_MAP_HAVE)}))

    async def _fill(self):
        node = self.node
        deficit = self.deficit() - len(self._pending)
        if deficit <= 0 or self.free_slots() - len(self._pending) <= 0:
            return
        connected = set(node._peers)
        launched = 0
        room = max(0, self.cfg.fill_parallel - len(self._pending))

        # 1) quem anuncia vaga no mapa (fila: vizinho que acabou de cair primeiro)
        order = []
        for pid, w in list(self._watch.items()):
            addr = node.addr_of(pid)
            if addr and pid not in connected and not self.in_cooldown(pid) and not self._cooling(pid):
                order.append((pid, addr))
        for nid, addr, _spare in self.map.candidates(exclude=connected | {node.node_id}):
            if (nid in self._pending or self.in_cooldown(nid) or self._cooling(nid)
                    or self.bans.is_banned(nid) or nid in self._known_full):
                continue
            if (nid, addr) not in order:
                order.append((nid, addr))
        for nid, addr in order:
            if launched >= room:
                return
            self._launch(nid, addr, None)
            launched += 1

        # 2) endereços sem informação de capacidade (descoberta, bootstrap, sugestões de recusa)
        for nid, host, port, _src in self.candidate_addresses(connected | {node.node_id}):
            if launched >= room:
                return
            key = nid or f"{host}:{port}"
            if key in self._pending or (nid is not None and nid in self._known_full):
                continue
            self._launch(nid, (host, port), None)
            launched += 1
        if launched or self._pending:
            return

        # 3) todos os candidatos conhecidos estão cheios: troca de aresta (esgotamento garantido)
        if not self.cfg.swap_enabled or not self.integrated:
            return
        await self._try_swap(connected)

    def _launch(self, node_id, addr, swap):
        key = node_id or f"{addr[0]}:{addr[1]}"
        if key in self._pending:
            return
        self._pending.add(key)
        self._spawn(self._attempt(key, node_id, addr, swap))

    async def _attempt(self, key, node_id, addr, swap):
        try:
            res = await self.node.dial(addr[0], addr[1], expected_id=node_id, purpose="mesh", swap=swap,
                                       allow_replace=False)
        except Exception:
            log.exception("falha inesperada ao conectar")
            res = None
        finally:
            self._pending.discard(key)
        if res is None or not res.ok:
            self._cooldown(key)
            if node_id is not None:
                self._cooldown(node_id)
            if res is not None and res.reason == "full":
                if node_id is not None:
                    self._known_full[node_id] = time.monotonic()
                self.stats["refused_full"] += 1
                for a in res.alt:
                    self.node.learn_address(a["id"], a["host"], a["port"], "alt")
            return
        self._cooldown(key, reset=True)
        self.stats["fills" if swap is None else "swaps_done"] += 1
        if swap is not None and res.swap:
            await self._after_swap(res)

    async def _try_swap(self, connected):
        node = self.node
        deficit = self.deficit()
        if deficit <= 0:
            return
        partner = None
        if deficit >= 2:
            partner = {"id": node.node_id}
        else:
            # deficit == 1: precisa de um parceiro vizinho que também tenha 1 vaga (e só o menor id age)
            for pid in sorted(connected):
                conn = node._peers.get(pid)
                if (conn is not None and conn.swap_capable and self.map.spare_of(pid) > 0
                        and node.node_id < pid):
                    addr = node.peer_address(pid)
                    if addr:
                        partner = {"id": pid, "host": addr[0], "port": addr[1]}
                        break
            if partner is None:
                return           # único nó com vaga: permitido (a soma dos graus é par)
        cands = []
        adjacent = set(connected)       # X precisa ser alguém a quem ainda NÃO estou ligado
        for nid in self.map.known_nodes():
            if nid == node.node_id or nid in adjacent or self.in_cooldown(nid) or self.bans.is_banned(nid):
                continue
            addr = self.map.address_of(nid)
            if addr and not self._cooling(nid) and nid not in self._pending:
                cands.append((nid, addr))
        for nid, host, port, _src in self.candidate_addresses(adjacent | {node.node_id}, include_looped=True):
            if nid is None or nid not in {c[0] for c in cands}:
                if not self._cooling(nid or f"{host}:{port}"):
                    cands.append((nid, (host, port)))
        if not cands:
            return
        nid, addr = random.choice(cands)
        swap = {"partner": partner, "id": str(uuid.uuid4())}
        self._launch(nid, addr, swap)

    async def _after_swap(self, res):
        """O nó cheio X aceitou o novato e escolheu Y; combina quem liga em quem."""
        info = res.swap
        y, partner = info.get("y"), info.get("partner") or {}
        if not y:
            return
        ref = info.get("id") or str(uuid.uuid4())
        if partner.get("id") == self.node.node_id:
            self.reserve(y, ref)               # Y vai ligar em mim: guarda a vaga
        else:
            pid = partner.get("id")
            if pid in self.node._peers:
                await self._send_json(pid, {"type": "swap_expect", "id": ref, "y": y})

    # -------------------------------------------------- troca de aresta (lado X)

    async def serve_swap(self, channel, req):
        """
        Chamado pelo nó quando um candidato pede troca e estamos cheios. Escolhe Y, avisa Y e devolve
        {"y", "partner", "id"} ou None. O nó então responde link_ok, desfaz X–Y e registra o novato.
        """
        node = self.node
        now = time.monotonic()
        sw = req.get("swap")
        if (not self.cfg.swap_enabled or not self.cfg.auto or not self.integrated or not isinstance(sw, dict)
                or now - self._last_swap < self.cfg.swap_min_interval):
            return None
        partner = sw.get("partner")
        sid = sw.get("id")
        if not isinstance(sid, str) or not (8 <= len(sid) <= 64) or not isinstance(partner, dict):
            return None
        pid_partner = partner.get("id")
        if not isinstance(pid_partner, str) or len(pid_partner) != 64:
            return None
        requester = channel.peer_id
        if pid_partner != requester:
            host, port = partner.get("host"), partner.get("port")
            if not is_safe_remote_address(host, port, node.config.allow_private_addresses):
                return None
        else:
            addr = channel.remote_address()
            lp = req.get("port")
            if not addr or isinstance(lp, bool) or not isinstance(lp, int) or not 1 <= lp <= 65535:
                return None
            partner = {"id": requester, "host": addr[0], "port": lp}
        if not self._seen_swaps.add(sid):
            return None
        options = []
        for pid, conn in node._peers.items():
            if pid in (requester, pid_partner) or not conn.swap_capable or self.bans.is_banned(pid):
                continue
            if self.map.adjacent(pid, pid_partner):
                continue
            options.append(pid)
        if not options:
            return None
        y = random.choice(options)
        self._last_swap = now
        self.stats["swaps_served"] += 1
        self._no_redial[y] = now + self.cfg.swap_cooldown
        self.mark_intentional(y)
        await self._send_json(y, {"type": "swap_drop", "id": sid,
                                  "partner": {"id": partner["id"], "host": partner["host"],
                                              "port": partner["port"]}})
        return {"y": y, "partner": partner, "id": sid}

    # -------------------------------------------------- troca de aresta (lado Y)

    async def _on_swap_drop(self, pid, msg):
        """X desfez a ligação conosco; ligue-se ao parceiro indicado."""
        sid, partner = msg.get("id"), msg.get("partner")
        if (not isinstance(sid, str) or not (8 <= len(sid) <= 64) or not isinstance(partner, dict)):
            self.violation(pid, "swap_drop inválido")
            return
        pid_p, host, port = partner.get("id"), partner.get("host"), partner.get("port")
        if (not isinstance(pid_p, str) or len(pid_p) != 64
                or not is_safe_remote_address(host, port, self.node.config.allow_private_addresses)):
            self.violation(pid, "swap_drop com parceiro inválido")
            return
        if not self._seen_swaps.add(sid) or not self.cfg.swap_enabled:
            return
        self.mark_intentional(pid)
        self._no_redial[pid] = time.monotonic() + self.cfg.swap_cooldown
        if pid_p == self.node.node_id or pid_p in self.node._peers or self.bans.is_banned(pid_p):
            return
        self.node.learn_address(pid_p, host, port, "swap")
        self._launch(pid_p, (host, port), None)

    def _on_swap_expect(self, pid, msg):
        sid, y = msg.get("id"), msg.get("y")
        if not isinstance(sid, str) or not (8 <= len(sid) <= 64) or not isinstance(y, str) or len(y) != 64:
            self.violation(pid, "swap_expect inválido")
            return
        if self.free_slots() > 0 and not self.bans.is_banned(y):
            self.reserve(y, sid)

    # ----------------------------------------------------------- consultas

    def status(self):
        s = self.map.stats()
        s.update({
            "degree": len(self.node._peers), "limit": self.node.config.max_peers,
            "deficit": self.deficit(), "integrated": self.integrated,
            "reservations": len(self.live_reservations()), "pending": len(self._pending),
            "bans": len(self.bans.active_entries()),
        })
        s.update(self.stats)
        if self.sweep is not None:
            s["sweep"] = self.sweep.status()
        return s


# ----------------------------------------------------------------------------
# Validadores de conteúdo assinado (alimentam o banimento por "malformed")
# ----------------------------------------------------------------------------

def _validate_down(data):
    if not isinstance(data, dict):
        raise ValueError("down inválido")
    t, v = data.get("target"), data.get("ver")
    if not isinstance(t, str) or len(t) != 64 or any(c not in "0123456789abcdef" for c in t):
        raise ValueError("alvo inválido")
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        raise ValueError("versão inválida")


def _validate_ban_shape(data):
    if not isinstance(data, dict) or not isinstance(data.get("ev"), list):
        raise ValueError("ban inválido")


bans_mod.register_content_validator(REC_KIND, validate_record_data)
bans_mod.register_content_validator(DOWN_KIND, _validate_down)
bans_mod.register_content_validator(bans_mod.BAN_KIND, _validate_ban_shape)
