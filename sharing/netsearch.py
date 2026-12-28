"""
Pesquisa na rede de descoberta (arquitetura v1.1, §2.4.1, §3 e §4).

Fluxo (a) a (g) do documento:
  a) o nó de origem cria uma consulta ("q", envelope ASSINADO com id, origem, TTL, tempo, versão);
  b) envia a TODOS os seus vizinhos, que repassam sem esperar resposta (inundação com TTL e
     cache de duplicatas, em sharing/topology.py);
  c) cada nó que recebe consulta nova confere o catálogo LOCAL (só o que tem em disco, nunca
     alegações de terceiros);
  d) quem possui o arquivo RESPONDE e NÃO repassa a consulta adiante; quem não possui repassa;
  e) a resposta ("sr", também assinada pelo respondente) vai DIRETO ao originador: conexão de
     transferência/direta quando há endereço; senão, RELAY pela malha seguindo o caminho mais curto
     do mapa de rotas (cada salto repassa o envelope intacto; só o `ttl` muda);
  f) a resposta traz os metadados autenticados (hash, título, tamanho, tamanho do bloco, raiz do
     manifesto, marca/modelo/tags, validade) e a SEMENTE (id do nó + endereços), que o originador
     junta numa lista por arquivo;
  g) o originador agrega por hash, remove duplicatas e atualiza a lista de sementes (com validade).

Autenticidade e limites do que isto prova:
  - a assinatura do envelope prova que a CHAVE do respondente disse aquilo; não prova que o arquivo
    existe nem que é seguro. Cada semente é validada ao iniciar a transferência (o manifesto precisa
    bater com a raiz anunciada e o hash final com o pedido). Semente que mentiu é penalizada.
  - a assinatura do PUBLICADOR dos pacotes (quando aplicável, §4.2) é da Fase 7 (assinaturas de
    autoria); aqui o respondente atesta o que ele mesmo tem.
  - a raiz do manifesto de respostas diferentes é comparada: vence a maioria, e só ela é aceita
    pelo download (`expected_root`).

Velocidade (Fase 16):
  - a pesquisa NÃO espera a janela inteira: termina quando chegou ao menos uma resposta e ninguém mais respondeu
    por `quiet_gap` s (e passou `min_wait`). A janela só é gasta por inteiro quando ninguém responde;
  - consulta por HASH: as sementes que respondem vão para o download NA HORA (não só no fim da janela), e
    quem tem o arquivo responde E repassa, para contar as sementes ao todo (a consulta por texto continua
    como no §2.4.1-d: quem tem responde e não repassa);
  - a resposta reaproveita a conexão que já existe com o originador (vizinho ou link) antes de abrir outra;
  - a inundação sai para todos os vizinhos em paralelo e a busca tem prioridade sobre o envio de blocos
    (`sharing/power.py`).

Abuso: consultas passam por limite de taxa por origem (topology.py) e por um balde de respostas
local; respostas por um balde global do respondente. Consulta com conteúdo assinado inválido gera
banimento verificável (sharing/bans.py).
"""

import asyncio
import hashlib
import logging
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass

from sharing import bans as bans_mod
from sharing.addrpolicy import is_safe_remote_address
from sharing.catalog import validate_entry
from sharing.envelope import (
    BucketTable, EnvelopeError, MAX_ENVELOPE_BYTES, RateBucket, encode, make_envelope, with_ttl,
)
from sharing.errors import ShareError
from sharing.ids import is_content_hash
from sharing.package import MAX_PACKAGE_BYTES, RELATIONS
from sharing.power import SearchPriority
from sharing.secure_channel import ChannelError
from sharing.transfer import BLOCK_SIZE, MIN_BLOCK_SIZE

log = logging.getLogger("ucd.sharing.netsearch")

QUERY_KIND = "q"
REPLY_KIND = "sr"
MAX_QUERY_TEXT = 64
MAX_FILTER = 80


@dataclass
class SearchConfig:
    enabled: bool = True
    ttl: int = 6                       # saltos da consulta
    window: float = 2.0                # tempo MÁXIMO esperando respostas
    min_wait: float = 0.35             # nunca termina antes disto (respostas de vizinhos diretos)
    quiet_gap: float = 0.55            # com respostas, termina quando ninguém responde por este tempo
    max_results_per_reply: int = 10
    max_active: int = 16               # pesquisas simultâneas do próprio nó
    max_results: int = 200             # resultados agregados por pesquisa
    seed_validity: float = 600.0       # a lista de sementes expira (§4.2: validade)
    max_seeds_per_hash: int = 16
    max_known_hashes: int = 4000
    own_rate: float = 2.0              # pesquisas por segundo que ESTE nó dispara
    own_burst: int = 12
    query_budget_rate: float = 4.0     # consultas de cada origem que viram busca local por segundo
    query_budget_burst: int = 8
    reply_rate: float = 3.0            # respostas por segundo (global do respondente)
    reply_burst: int = 10
    relay_ttl: int = 8


# --------------------------------------------------------------------------
# Validação de conteúdo assinado (também usada como prova de "malformed")
# --------------------------------------------------------------------------

def _text(v, limit):
    return isinstance(v, str) and len(v) <= limit


def validate_query_data(data):
    if not isinstance(data, dict):
        raise ValueError("consulta inválida")
    if not _text(data.get("text", ""), MAX_QUERY_TEXT):
        raise ValueError("texto inválido")
    for key in ("brand", "model", "tag"):
        if key in data and data[key] is not None and not _text(data[key], MAX_FILTER):
            raise ValueError(f"filtro {key} inválido")
    if data.get("relation") is not None and data.get("relation") not in RELATIONS and "relation" in data:
        raise ValueError("relation inválido")
    if data.get("hash") is not None and "hash" in data and not is_content_hash(data["hash"]):
        raise ValueError("hash inválido")
    mx = data.get("max", 10)
    if isinstance(mx, bool) or not isinstance(mx, int) or not 1 <= mx <= 20:
        raise ValueError("max inválido")


def _valid_hint(a):
    return (isinstance(a, list) and len(a) == 2 and isinstance(a[0], str) and 0 < len(a[0]) <= 64
            and isinstance(a[1], int) and not isinstance(a[1], bool) and 1 <= a[1] <= 65535)


def _validate_result(r):
    entry = validate_entry({k: r.get(k) for k in (
        "hash", "project_id", "version_id", "parent_version", "relation", "author_id", "timestamp",
        "title", "brand", "model", "tags", "size")} if isinstance(r, dict) else r)
    bs, root = r.get("bs"), r.get("root")
    if isinstance(bs, bool) or not isinstance(bs, int) or not MIN_BLOCK_SIZE <= bs <= BLOCK_SIZE:
        raise ValueError("bs inválido")
    if not (isinstance(root, str) and len(root) == 64 and all(c in "0123456789abcdef" for c in root)):
        raise ValueError("root inválida")
    return entry, bs, root


def validate_reply_data(data):
    if not isinstance(data, dict):
        raise ValueError("resposta inválida")
    for key in ("qid", "to"):
        if not isinstance(data.get(key), str) or not 0 < len(data[key]) <= 64:
            raise ValueError(f"campo {key} inválido")
    seed = data.get("seed")
    if not isinstance(seed, dict) or not isinstance(seed.get("id"), str) or len(seed["id"]) != 64:
        raise ValueError("semente inválida")
    addrs = seed.get("addrs", [])
    if not isinstance(addrs, list) or len(addrs) > 3 or not all(_valid_hint(a) for a in addrs):
        raise ValueError("endereços inválidos")
    results = data.get("results")
    if not isinstance(results, list) or len(results) > 20:
        raise ValueError("resultados inválidos")
    for r in results:
        try:
            _validate_result(r)
        except ShareError as exc:
            raise ValueError(str(exc)) from None


bans_mod.register_content_validator(QUERY_KIND, validate_query_data)
bans_mod.register_content_validator(REPLY_KIND, validate_reply_data)


# --------------------------------------------------------------------------

def _safe_own_bucket(rate, burst):
    """
    Fase 25: balde das consultas que ESTE nó assina. Consulta é o único tipo que vale como evidência de
    inundação (bans.py), então este balde TEM de nunca deixar passar `FLOOD_COUNT` consultas em
    `FLOOD_WINDOW` s: em qualquer janela de T s saem no máximo `burst + rate*T`. Configuração acima disso é
    reduzida (margem de 10), para que nenhum ajuste de configuração torne o nó "provocável" ou banível.
    """
    limit = bans_mod.FLOOD_COUNT - 10
    burst = max(1.0, min(float(burst), limit / 2.0))
    rate = max(0.1, min(float(rate), (limit - burst) / bans_mod.FLOOD_WINDOW))
    return RateBucket(rate, burst)


class _Active:
    def __init__(self, qid, query):
        self.qid = qid
        self.query = query
        self.results = OrderedDict()      # hash -> {"entry","bs","roots":{root:set(ids)},"seeds":{id:hints}}
        self.responders = set()
        self.started = time.monotonic()
        self.last_reply = None
        self.event = asyncio.Event()


class NetSearch:
    """Roda no loop do nó. Dependências: nó (envio, bans, mapa), catálogo, gerente de transferência."""

    def __init__(self, node, index, tm, cfg):
        self.node = node
        self.index = index
        self.tm = tm
        self.cfg = cfg
        self._active = {}
        self._own = _safe_own_bucket(cfg.own_rate, cfg.own_burst)
        self._query_budget = BucketTable(cfg.query_budget_rate, cfg.query_budget_burst, max_keys=1024)
        self._reply_bucket = RateBucket(cfg.reply_rate, cfg.reply_burst)
        self._seed_book = OrderedDict()   # hash -> {"roots":{root:set},"seeds":{id:{"hints","until"}}}
        self._tasks = set()
        self.gate = getattr(node, "gate", None) or SearchPriority()
        self.stats = {"queries_seen": 0, "answered": 0, "forwarded": 0, "relayed": 0, "dropped": 0}

    def _spawn(self, coro):
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def close(self):
        for t in list(self._tasks):
            t.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    # ------------------------------------------------------------ origem

    def _observe(self, data, origin, qid=None):
        """Fase 18: avisa o banco temporário do TIPO que está sendo procurado (nunca atrapalha a busca)."""
        observer = getattr(self.node, "search_observer", None)
        if observer is None:
            return
        try:
            observer(data, origin, qid)
        except Exception:  # pragma: no cover
            log.debug("observador de pesquisas falhou", exc_info=True)

    async def search(self, text="", *, brand=None, model=None, tag=None, relation=None, hash=None,
                     window=None, limit=50, settle=True, record=True):
        """Dispara uma consulta e agrega as respostas (no máximo `window` s; antes, se pararem de chegar)."""
        cfg = self.cfg
        if not cfg.enabled:
            raise ShareError("A pesquisa na rede está desligada.")
        topo = self.node.topology
        if topo is None:
            raise ShareError("O nó P2P não está em execução.")
        if len(self._active) >= cfg.max_active:
            raise ShareError("Há pesquisas demais em andamento.")
        if not self._own.take():
            raise ShareError("Pesquisas rápidas demais; aguarde um instante.")
        data = {"text": str(text or "")}
        for key, val in (("brand", brand), ("model", model), ("tag", tag), ("relation", relation), ("hash", hash)):
            if val is not None:
                data[key] = val
        data["max"] = cfg.max_results_per_reply
        try:
            validate_query_data(data)
        except ValueError as exc:
            raise ShareError(f"Pesquisa inválida: {exc}") from None
        qid = str(uuid.uuid4())
        if record:
            self._observe(data, None, qid)
        env = make_envelope(self.node.identity, QUERY_KIND, data, ttl=cfg.ttl, validity=60.0, msg_id=qid)
        topo.seen.add(qid)
        act = self._active[qid] = _Active(qid, data)
        wait = cfg.window if window is None else max(0.0, float(window))
        gov = getattr(self.node, "governor", None)
        if gov is not None:
            gov.touch()
        self.gate.hold(min(wait, 1.0))          # a busca vem antes de mandar blocos de arquivo
        try:
            sent = await topo._flood(env, exclude=None)
            if sent:
                await self._collect(act, wait, settle)
        finally:
            self._active.pop(qid, None)
        return self._summarize(act, limit, sent)

    async def _collect(self, act, wait, settle=True):
        """Espera respostas até `wait` s, mas termina antes quando elas pararam de chegar."""
        cfg = self.cfg
        deadline = act.started + wait
        loop = asyncio.get_running_loop()
        while True:
            now = time.monotonic()
            if now >= deadline:
                return
            if settle and act.last_reply is not None:
                ready = max(act.last_reply + cfg.quiet_gap, act.started + cfg.min_wait)
                if now >= ready:
                    return
                timeout = min(deadline, ready) - now
            else:
                timeout = deadline - now
            act.event.clear()
            try:
                await asyncio.wait_for(act.event.wait(), max(0.005, timeout))
            except asyncio.TimeoutError:
                pass

    def _summarize(self, act, limit, sent):
        rows = []
        for h, rec in act.results.items():
            roots = rec["roots"]
            best = max(roots, key=lambda r: len(roots[r])) if roots else None
            seeds = [{"id": sid, "hints": [list(x) for x in hints]}
                     for sid, hints in rec["seeds"].items() if best is None or sid in roots[best]]
            rows.append(dict(rec["entry"], bs=rec["bs"], root=best, seeds=seeds, seed_count=len(seeds),
                             verified=False, state="available",
                             root_conflict=len(roots) > 1))
        rows.sort(key=lambda r: (-r["seed_count"], r["title"].casefold(), r["hash"]))
        return {"qid": act.qid, "reached": sent, "responders": len(act.responders),
                "total": len(rows), "results": rows[:max(1, min(int(limit), 200))],
                "elapsed": round(time.monotonic() - act.started, 3)}

    async def find_seeds(self, h, window=None):
        """Procura sementes de um hash específico e as entrega ao gerente de transferência. As que respondem
        primeiro já entram no download durante a pesquisa (`_on_reply_env`); no fim vale a raiz da maioria."""
        res = await self.search("", hash=h, window=window)
        seeds = self.seeds_for(h)
        if seeds and self.tm is not None:
            self.tm.add_seeds(h, seeds["seeds"], seeds["root"])
        return res

    async def count_seeds(self, hashes, window=None, parallel=6):
        """Atualiza, por consulta de hash, quem tem cada arquivo. Devolve {hash: sementes conhecidas}.
        As respostas ficam na lista de sementes (`seed_ids`); chamar de novo antes de vencer é barato."""
        hashes = list(dict.fromkeys(h for h in hashes if is_content_hash(h)))[:24]
        sem = asyncio.Semaphore(max(1, parallel))

        async def one(h):
            async with sem:
                try:
                    await self.search("", hash=h, window=window, limit=1, record=False)
                except ShareError:
                    pass
        await asyncio.gather(*(one(h) for h in hashes))
        return {h: len(self.seed_ids(h)) for h in hashes}

    def seed_ids(self, h):
        """Ids dos nós conhecidos (e ainda válidos) que têm `h` — só o que a pesquisa na rede encontrou."""
        rec = self._seed_book.get(h)
        if rec is None:
            return set()
        now = time.monotonic()
        return {sid for sid, v in rec["seeds"].items() if v["until"] > now}

    def seeds_for(self, h):
        """{"seeds":[{"id","hints"}], "root"} conhecidos (e ainda válidos) para `h`, ou None."""
        rec = self._seed_book.get(h)
        if rec is None:
            return None
        now = time.monotonic()
        live = {sid: v for sid, v in rec["seeds"].items() if v["until"] > now}
        rec["seeds"] = live
        if not live:
            return None
        roots = rec["roots"]
        best = max(roots, key=lambda r: len(roots[r] & set(live))) if roots else None
        seeds = [{"id": sid, "hints": v["hints"]} for sid, v in live.items()
                 if best is None or sid in roots.get(best, ())]
        return {"seeds": seeds, "root": best}

    def forget_seed(self, h, peer_id):
        rec = self._seed_book.get(h)
        if rec is not None:
            rec["seeds"].pop(peer_id, None)

    # --------------------------------------------------- recebendo envelopes

    async def handle_direct(self, pid, msg, nbytes):
        """Envelope chegado por conexão direta: segue o mesmo funil de validação da malha."""
        topo = self.node.topology
        if topo is not None:
            await topo.handle(pid, msg, nbytes)

    async def handle_envelope(self, from_pid, env, live):
        kind = env["kind"]
        if kind == QUERY_KIND:
            await self._on_query(from_pid, env, live)
        elif kind == REPLY_KIND:
            await self._on_reply_env(from_pid, env)

    # ---- consulta recebida

    async def _on_query(self, from_pid, env, live):
        gov = getattr(self.node, "governor", None)
        if gov is not None:
            gov.touch()
        self.gate.hold(0.12)            # tratar a consulta de outro nó vem antes de mandar blocos
        self.stats["queries_seen"] += 1
        origin = env["org"]
        if origin == self.node.node_id or not live:
            return
        data = env["data"]
        self._observe(data, origin, env["id"])
        answered = False
        if self.cfg.enabled and self.index is not None and self._query_budget.take(origin):
            try:
                results = await self._local_results(data)
            except Exception:
                log.exception("erro ao consultar o catálogo local")
                results = []
            if results:
                answered = True
                self._spawn(self._reply(origin, env["id"], results))
        if answered and not data.get("hash"):
            return                      # §2.4.1-d: quem tem o arquivo responde e NÃO repassa
        # (consulta por hash: quem tem responde E repassa, para as outras sementes também serem contadas)
        self.stats["forwarded"] += 1
        await self.node.topology.forward(env, from_pid)

    async def _local_results(self, data):
        """Resultados do catálogo LOCAL (arquivos em disco, verificados), com `bs`/`root`."""
        tm = self.tm
        if tm is None or not tm.cfg.serve_enabled:
            return []
        mx = min(int(data.get("max", 10)), self.cfg.max_results_per_reply)
        if data.get("hash"):
            h = data["hash"]
            entry = self.index.get(h) if self.node.store.has(h) else None
            entries = [entry] if entry and entry.get("verified") and not self.index.is_entry_blocked(entry) else []
        else:
            res = await asyncio.get_running_loop().run_in_executor(None, lambda: self.index.search(
                data.get("text", ""), brand=data.get("brand"), model=data.get("model"), tag=data.get("tag"),
                relation=data.get("relation"), states={"local"}, limit=mx))
            entries = res["results"]
        out = []
        for e in entries[:mx]:
            man = await tm.manifest_meta(e["hash"])
            if man is None:
                continue
            row = {k: e[k] for k in (
                "hash", "project_id", "version_id", "parent_version", "relation", "author_id",
                "timestamp", "title", "brand", "model", "tags", "size")}
            row["bs"], row["root"] = man["bs"], man["root"]
            out.append(row)
        return out

    async def _reply(self, origin, qid, results):
        if not self._reply_bucket.take():
            self.stats["dropped"] += 1
            return
        node = self.node
        addrs = [list(a) for a in node.own_addresses()][:3]
        # Fase 25: este nó NUNCA assina uma resposta que os outros considerariam "malformada" (o catálogo local
        # pode ter sido alimentado por um terceiro): resultado inválido é descartado antes de assinar.
        results = [r for r in results if self._result_ok(r)]
        if not all(_valid_hint(a) for a in addrs):
            addrs = [a for a in addrs if _valid_hint(a)]
        while results:
            data = {"qid": qid, "to": origin, "seed": {"id": node.node_id, "addrs": addrs},
                    "results": results}
            if bans_mod.content_error(REPLY_KIND, data) is not None:
                log.warning("resposta própria inválida; não enviada")
                return
            try:
                env = make_envelope(node.identity, REPLY_KIND, data, ttl=self.cfg.relay_ttl,
                                    validity=self.cfg.seed_validity)
                break
            except EnvelopeError:
                results = results[:-1]      # não coube em 12 KiB: manda menos resultados
        else:
            return
        node.topology.seen.add_env(env)
        self.stats["answered"] += 1
        await self._deliver(origin, env)

    @staticmethod
    def _result_ok(r):
        try:
            _validate_result(r)
        except (ShareError, ValueError, TypeError, AttributeError):
            return False
        return True

    # ---- entrega direta / relay

    async def _deliver(self, to, env):
        """Resposta ao originador (§2.4.1-e): vizinho ou conexão que já existe; com endereço, conexão direta
        (ensure_link reaproveita a que houver); sem endereço, relay pelo caminho mais curto do mapa."""
        node = self.node
        payload = encode(env)
        if to in node._peers:
            if await node._send_payload(to, payload):
                return True
        if node.addr_of(to) is not None or to in node._links:
            how = await node.ensure_link(to, ())
            if how == "link" and await node.send_data(to, payload):
                return True
        return await self._relay(to, env, exclude=None)

    async def _relay(self, to, env, exclude):
        node = self.node
        topo = node.topology
        if env["ttl"] < 1:
            return False
        path = topo.map.shortest_path(node.node_id, to, avoid={exclude} if exclude else ())
        nxt = None
        if path and len(path) >= 2 and path[1] in node._peers:
            nxt = path[1]
        else:
            for pid in node._peers:           # sem rota no mapa: tenta um vizinho que já enxergue o destino
                if pid != exclude and to in topo.map.neighbors_of(pid):
                    nxt = pid
                    break
        if nxt is None:
            self.stats["dropped"] += 1
            return False
        self.stats["relayed"] += 1
        return await node._send_payload(nxt, encode(env))

    # ---- resposta recebida

    async def _on_reply_env(self, from_pid, env):
        data = env["data"]
        to = data["to"]
        if to != self.node.node_id:
            # sou um salto do relay: repasso o envelope INTACTO (só o ttl muda)
            if env["ttl"] > 1:
                await self._relay(to, with_ttl(env, env["ttl"] - 1), exclude=from_pid)
            return
        act = self._active.get(data["qid"])
        if act is None:
            return                              # ninguém pediu (ou a janela já fechou)
        responder = env["org"]
        if data["seed"]["id"] != responder:
            return                              # a semente tem de ser o próprio respondente
        if len(act.results) >= self.cfg.max_results and not any(
                (r["hash"] in act.results) for r in data["results"]):
            return
        allow = self.node.config.allow_private_addresses
        # Fase 22: endereço de semente é alegação do respondente; só fica o que passa na política de endereços
        hints = [tuple(a) for a in data["seed"]["addrs"] if is_safe_remote_address(a[0], a[1], allow)]
        known = self.node.addr_of(responder)
        if known and tuple(known) not in hints:
            hints.append(tuple(known))
        act.responders.add(responder)
        now = time.monotonic()
        act.last_reply = now
        for raw in data["results"][:self.cfg.max_results_per_reply]:
            try:
                entry, bs, root = _validate_result(raw)
            except (ShareError, ValueError):
                continue
            if self.node.is_hash_blocked(entry["hash"]):
                continue
            rec = act.results.get(entry["hash"])
            if rec is None:
                if len(act.results) >= self.cfg.max_results:
                    continue
                rec = act.results[entry["hash"]] = {"entry": entry, "bs": bs, "roots": {}, "seeds": {}}
            rec["roots"].setdefault(root, set()).add(responder)
            rec["seeds"][responder] = hints[:3]
            self._remember(entry["hash"], responder, hints[:3], root, now)
            if act.query.get("hash") and self.tm is not None:
                # quem pediu este arquivo já começa a baixar da primeira semente (sem raiz: a raiz da maioria
                # só vale no fim, e o hash do arquivo inteiro é conferido de qualquer forma)
                self.tm.add_seeds(entry["hash"], [{"id": responder, "hints": hints[:3]}], None)
        act.event.set()

    def _remember(self, h, sid, hints, root, now):
        rec = self._seed_book.get(h)
        if rec is None:
            if len(self._seed_book) >= self.cfg.max_known_hashes:
                self._seed_book.popitem(last=False)
            rec = self._seed_book[h] = {"roots": {}, "seeds": {}}
        else:
            self._seed_book.move_to_end(h)
        if len(rec["seeds"]) >= self.cfg.max_seeds_per_hash and sid not in rec["seeds"]:
            return
        rec["seeds"][sid] = {"hints": hints, "until": now + self.cfg.seed_validity}
        rec["roots"].setdefault(root, set()).add(sid)
