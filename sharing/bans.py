"""
Bloqueio e banimento distribuído (arquitetura v1.1, §7.1) + reputação (Fase 25).

PROBLEMA CENTRAL (§7.1, último parágrafo): numa rede sem autoridade, "quem pode banir?" Se bastasse
um nó anunciar um banimento, um nó malicioso baniria qualquer um. A resposta aqui é NÃO HAVER
AUTORIDADE: um banimento só vale se vier com EVIDÊNCIA que qualquer nó consegue verificar sozinho,
sem confiar em quem acusa. A evidência é sempre algo ASSINADO PELO PRÓPRIO ACUSADO:

  equivocation  dois registros de topologia diferentes, ambos assinados pelo acusado, com a mesma
                versão (ele "disse duas coisas" para a mesma versão);
  malformed     um envelope assinado pelo acusado cujo CONTEÚDO viola o protocolo (campos
                inválidos, números fora do limite). Só campos assinados contam: o `ttl`, que os
                intermediários alteram, nunca incrimina a origem. Tipos que este nó não conhece NÃO
                são "malformados" (uma versão mais nova do programa pode ter tipos novos);
  flood         ≥ FLOOD_COUNT consultas ("q") distintas e válidas do acusado com marcas temporais
                dentro de FLOOD_WINDOW segundos (acima de qualquer taxa legítima do protocolo).

FASE 25 — por que o flood só vale com consultas "q": um nó honesto assina envelopes que TERCEIROS conseguem
provocar (aviso de falha "down" a cada vizinho que cai, respostas "sr" a quem pergunta, avisos de banimento,
registros de topologia a cada mudança). Um atacante com muitas identidades podia fazer a vítima "gerar a
própria evidência de inundação" e bani-la. A consulta "q" só nasce da pesquisa do próprio usuário e passa
pelo balde `own_rate` (netsearch.py), que JAMAIS chega a FLOOD_COUNT em FLOOD_WINDOW (invariante conferida no
código e nos testes). Os demais tipos continuam limitados por taxa na recepção, mas não geram banimento.

Quem acusa assina o aviso (envelope tipo "ban"), mas a decisão não depende dele: os demais nós
reexecutam `verify_evidence`. Nada de "porque eu disse": acusador malicioso não consegue forjar
evidência sem a chave privada do acusado.

O QUE UMA DENÚNCIA VERIFICADA CAUSA (Fase 25, decidido LOCALMENTE por cada nó; veja sharing/reputation.py):

  alvo sem reputação  -> banimento ETERNO (`perm`);
  alvo confiável      -> LISTA AMARELA (`yellow`): continua conectando, fica sinalizado. No 3.º incidente
                         distinto (evidências a ≥ INCIDENT_GAP uma da outra) -> banimento de 24 h (`temp`),
                         com PERDA TOTAL da confiança;
  fim das 24 h        -> `probation`: sem confiança. Nova evidência POSTERIOR ao fim do banimento ->
                         `perm`. Sem reincidência em PROBATION_SECONDS volta a ser "sem reputação";
  `perm`              -> só sai por ATUALIZAÇÃO do programa com o nó na LISTA AZUL (uso único; ela cobre as
                         evidências até a data da emissão, não as futuras).

Os avisos continuam com validade de 24 h (`BAN_SECONDS`): é a janela em que são propagados e aceitos como
"novos". O estado de longo prazo (amarela, eterno...) é guardado por cada nó em bans.json; banimentos eternos
são repassados a nós que acabam de entrar (`perm_envelopes`), com a evidência original, que o receptor
verifica sozinho (idade máxima PERM_SYNC_MAX_AGE).

Abusos que NÃO são verificáveis por terceiros (conexões em excesso, handshakes em enxurrada,
mensagens malformadas dentro do canal cifrado) geram só um BLOQUEIO LOCAL de 24 h (`local_block`),
que NÃO é propagado: não há como provar a outro nó que aconteceu.

Política original (§7.1-a a f), ainda valendo para o aviso:
  a) duração FIXA de 24 h (`BAN_SECONDS`), conhecida de antemão e escrita no código; o aviso
     carrega `start` e `until = start + BAN_SECONDS` e `until` diferente disso é rejeitado;
  b) a entrada guarda identidade, código do motivo, início, expiração e a evidência (a referência
     à decisão é a própria evidência assinada);
  c) o aviso é propagado e CADA nó o valida; enquanto o banimento vale, conexões, pedidos e mensagens
     da identidade banida são recusados;
  d) o relógio local não é a única fonte: `start` vem assinado; há tolerância de ±CLOCK_SKEW;
     o "agora" usado nas comparações nunca anda para trás (marca-d'água persistida junto com a
     lista e atualizada pelas marcas temporais de envelopes válidos), então voltar o relógio do PC
     ou reiniciar o app não encurta um banimento;
  e) sem evidência MAIS NOVA, um aviso repetido não renova nada;
  f) a propagação é deduplicada e limitada por taxa (feito em sharing/topology.py).

Para impedir reaproveitar evidência velha: `start` precisa estar entre `ev_ts - CLOCK_SKEW` e
`ev_ts + EVIDENCE_MAX_AGE` (1 h). Um aviso antigo só entra pelo caminho de sincronização de banimentos
eternos (idade limitada) ou pelo arquivo local.

Sincronização: ao conectar (e periodicamente) os nós trocam a lista de avisos ativos e um nó
que volta de offline só é considerado integrado depois de receber essa lista (topology.py).
"""

import hashlib
import json
import logging
import os
import tempfile
import threading
import time

from sharing.envelope import (
    CLOCK_SKEW, EnvelopeError, make_envelope, validate_shape,
)
from sharing.errors import ShareError
from sharing import reputation as rep

log = logging.getLogger("ucd.sharing.bans")

BAN_KIND = "ban"
BAN_SECONDS = 24 * 3600.0          # §7.1-a: período fixo de 24 horas (validade do aviso e do banimento temporário)
EVIDENCE_MAX_AGE = 3600.0
FLOOD_COUNT = 60
FLOOD_WINDOW = 10.0
FLOOD_EVIDENCE_KINDS = frozenset({"q"})     # Fase 25: só o que o próprio usuário origina (terceiros não provocam)
MAX_EVIDENCE_ITEMS = 100
CODES = ("equivocation", "malformed", "flood")
MAX_STANDING = 3000
MAX_LOCAL_BLOCKS = 5000
MAX_INCIDENTS_KEPT = 12
MAX_ACCUSERS_KEPT = 8
MAX_SELF_REPORTS = 20
BANS_FILENAME = "bans.json"
BANS_FILE_VERSION = 2

MODE_FRESH = "fresh"      # aviso recebido ao vivo: tem de estar dentro da validade de 24 h
MODE_SYNC = "sync"        # banimento eterno repassado por vizinho: evidência com idade limitada
MODE_STORED = "stored"    # lido do nosso próprio arquivo: só a evidência é reconferida

# kind -> função(data) que levanta ValueError se o conteúdo assinado viola o protocolo.
CONTENT_VALIDATORS = {}


def register_content_validator(kind, fn):
    CONTENT_VALIDATORS[kind] = fn


class BanError(ShareError):
    """Aviso de banimento inválido (sem evidência verificável, malformado, expirado...)."""

    def __init__(self, message, code="invalid"):
        super().__init__(message)
        self.code = code


def _is_node_id(v):
    return isinstance(v, str) and len(v) == 64 and all(c in "0123456789abcdef" for c in v)


def _normalized(env):
    """Cópia com ttl neutro: o ttl não é assinado e não pode incriminar a origem."""
    out = dict(env) if isinstance(env, dict) else env
    if isinstance(out, dict):
        out["ttl"] = 0
    return out


def evidence_digest(evidence):
    ids = sorted(str(e.get("id")) for e in evidence if isinstance(e, dict))
    return hashlib.sha256(json.dumps(ids).encode()).hexdigest()


def content_error(kind, data):
    """Texto do problema se `data` viola o protocolo para o tipo `kind`; None se vale OU se o tipo é desconhecido
    (uma versão mais nova pode ter tipos novos: desconhecido nunca é prova de má-fé)."""
    fn = CONTENT_VALIDATORS.get(kind)
    if fn is None:
        return None
    try:
        fn(data)
    except (ValueError, TypeError, KeyError) as exc:
        return str(exc) or "conteúdo inválido"
    return None


def _content_error(env):
    return content_error(env["kind"], env["data"])


def verify_evidence(code, target, evidence):
    """
    Confere a evidência de um banimento. Devolve a marca temporal mais recente dela (`ev_ts`)
    ou levanta BanError. Não depende de relógio local nem de quem acusa.
    """
    if code not in CODES:
        raise BanError("Código de motivo desconhecido.")
    if not isinstance(evidence, list) or not evidence or len(evidence) > MAX_EVIDENCE_ITEMS:
        raise BanError("Evidência ausente ou grande demais.")
    envs = []
    for raw in evidence:
        env = _normalized(raw)
        try:
            validate_shape(env)
        except EnvelopeError as exc:
            raise BanError(f"Evidência inválida: {exc}", code="evidence") from None
        if env["org"] != target:
            raise BanError("A evidência não é assinada pelo acusado.", code="evidence")
        envs.append(env)
    if len({e["id"] for e in envs}) != len(envs):
        raise BanError("Evidência com itens repetidos.", code="evidence")
    ev_ts = max(e["ts"] for e in envs)

    if code == "equivocation":
        if len(envs) != 2:
            raise BanError("Equivocação exige exatamente dois registros.", code="evidence")
        a, b = envs
        if a["kind"] != "rec" or b["kind"] != "rec" or a["ver"] != b["ver"]:
            raise BanError("Os registros não são da mesma versão.", code="evidence")
        if {k: a[k] for k in ("data", "ts", "exp")} == {k: b[k] for k in ("data", "ts", "exp")}:
            raise BanError("Os registros são iguais.", code="evidence")
    elif code == "malformed":
        if len(envs) != 1:
            raise BanError("Exige um único envelope.", code="evidence")
        if _content_error(envs[0]) is None:
            raise BanError("O conteúdo do envelope é válido.", code="evidence")
    elif code == "flood":
        if len(envs) < FLOOD_COUNT:
            raise BanError("Poucos envelopes para configurar inundação.", code="evidence")
        if any(e["kind"] not in FLOOD_EVIDENCE_KINDS for e in envs):
            raise BanError("Só consultas contam como inundação.", code="evidence")
        stamps = [e["ts"] for e in envs]
        if max(stamps) - min(stamps) > FLOOD_WINDOW:
            raise BanError("Os envelopes não cabem na janela de inundação.", code="evidence")
    return ev_ts


def build_ban(identity, target, code, evidence, now=None, ttl=6):
    """Monta o aviso (envelope assinado) com a evidência. Levanta BanError se ela não vale."""
    now = time.time() if now is None else now
    if not _is_node_id(target):
        raise BanError("Alvo inválido.")
    ev_ts = verify_evidence(code, target, evidence)
    start = max(now, ev_ts)
    data = {"target": target, "code": code, "start": start, "until": start + BAN_SECONDS,
            "ev": [dict(e, ttl=0) for e in evidence]}
    return make_envelope(identity, BAN_KIND, data, ttl=ttl, validity=BAN_SECONDS, now=now)


_RANK = {rep.STATUS_YELLOW: 0, rep.STATUS_PROBATION: 1, rep.STATUS_TEMP: 2, rep.STATUS_PERM: 3}
_LEVELS = ("yellow", "temp", "perm")


class BanState:
    """
    Lista local de banimentos e reputação (§7.1-b + Fase 25). Seguro entre threads.

    `reputation`: `ReputationBook` (histórico local; define quem é "confiável"). `blue`: `BlueList` empacotada.
    `self_id`: identidade deste nó (denúncias contra ele não viram banimento local, só aviso na interface).
    """

    def __init__(self, path=None, clock=time.time, *, reputation=None, blue=None, self_id=None):
        self.path = path
        self._clock = clock
        self._lock = threading.RLock()
        self.reputation = reputation if reputation is not None else rep.ReputationBook(None, clock)
        self.blue = blue if blue is not None else rep.BlueList()
        self.self_id = self_id
        self._standing = {}        # alvo -> {"level","since","until","code","incidents","proof"}
        self._local = {}           # alvo -> {"until", "reason", "start"}
        self._blue_used = {}       # alvo -> maior `n` já usado da lista azul
        self._blue_flag = {}       # alvo -> {"n","at"}: foi perdoado pela lista azul
        self._self_reports = {}    # digest -> {"t","c","a"}: denúncias contra ESTE nó (só informação)
        self._watermark = 0.0
        self._dirty = False

    # --------------------------------------------------------------- tempo

    def _now(self):
        """'Agora' que nunca anda para trás (§7.1-d)."""
        t = float(self._clock())
        with self._lock:
            if t > self._watermark:
                self._watermark = t
                self._dirty = True
            return self._watermark

    def observe_time(self, ts):
        """Marca temporal de um envelope válido: adianta a marca-d'água, limitada ao relógio + tolerância."""
        with self._lock:
            ceiling = float(self._clock()) + CLOCK_SKEW
            ts = min(float(ts), ceiling)
            if ts > self._watermark:
                self._watermark = ts
                self._dirty = True

    # ------------------------------------------------------------- validação

    def validate(self, env, now=None, mode=MODE_FRESH):
        """Valida um aviso. Devolve a entrada normalizada ou levanta BanError. Não altera a lista."""
        now = self._now() if now is None else now
        try:
            validate_shape(_normalized(env))
        except EnvelopeError as exc:
            raise BanError(f"Aviso inválido: {exc}") from None
        if env["kind"] != BAN_KIND:
            raise BanError("Não é um aviso de banimento.")
        d = env["data"]
        target, code = d.get("target"), d.get("code")
        start, until = d.get("start"), d.get("until")
        if not _is_node_id(target) or target == env["org"]:
            raise BanError("Alvo inválido.")
        for v in (start, until):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
                raise BanError("Datas inválidas.")
        if abs(until - (start + BAN_SECONDS)) > 1e-6:
            raise BanError("A duração do banimento é fixa em 24 horas.")
        ev = d.get("ev")
        ev_ts = verify_evidence(code, target, ev)
        if mode == MODE_FRESH:
            if until < now - CLOCK_SKEW:
                raise BanError("Banimento já expirado.", code="expired")
            if start > now + CLOCK_SKEW:
                raise BanError("Início do banimento no futuro.", code="clock")
        elif mode == MODE_SYNC:
            if start > now + CLOCK_SKEW:
                raise BanError("Início do banimento no futuro.", code="clock")
            if ev_ts < now - rep.PERM_SYNC_MAX_AGE:
                raise BanError("Evidência antiga demais para sincronizar.", code="expired")
        if not (ev_ts - CLOCK_SKEW <= start <= ev_ts + EVIDENCE_MAX_AGE):
            raise BanError("O início do banimento não corresponde à evidência.", code="evidence")
        return {"target": target, "code": code, "start": float(start), "until": float(until),
                "ev_ts": float(ev_ts), "ev_digest": evidence_digest(ev), "accuser": env["org"],
                "env": env}

    # ---------------------------------------------------------- níveis e estado

    def _effective(self, e, now):
        """Estado de `e` agora: perm | temp | probation | yellow, ou None se já expirou."""
        lvl = e["level"]
        if lvl == "perm":
            return rep.STATUS_PERM
        if lvl == "temp":
            if now < e["until"]:
                return rep.STATUS_TEMP
            return rep.STATUS_PROBATION if now < e["until"] + rep.PROBATION_SECONDS else None
        last = max(i["t"] for i in e["incidents"])
        return rep.STATUS_YELLOW if now - last <= rep.YELLOW_DECAY else None

    def _entry_live(self, target, now):
        """(entrada, estado efetivo) ou (None, None); remove a entrada expirada."""
        e = self._standing.get(target)
        if e is None:
            return None, None
        eff = self._effective(e, now)
        if eff is None:
            del self._standing[target]
            self._dirty = True
            return None, None
        return e, eff

    @staticmethod
    def _incident(entry):
        return {"t": entry["ev_ts"], "d": entry["ev_digest"], "c": entry["code"], "a": [entry["accuser"]]}

    def apply(self, env, now=None, mode=MODE_FRESH):
        """
        Valida e aplica uma denúncia verificada. Retorna:
          "new"       o alvo não tinha situação e agora tem (amarela ou eterno)  -> propague;
          "extended"  a situação do alvo piorou/ganhou incidente                 -> propague;
          "duplicate" já conhecida (mesma evidência ou mesmo incidente);
          "older"     evidência anterior ao que já sabemos;
          "covered"   a lista azul perdoa evidências até aquela data;
          "ignored"   nada muda (já banido para sempre, ou banimento de 24 h em curso).
        Levanta BanError se inválida.
        """
        now = self._now() if now is None else now
        entry = self.validate(env, now, mode)
        target = entry["target"]
        with self._lock:
            if self.self_id is not None and target == self.self_id:
                return self._note_self_report(entry)
            if self.blue.covers(target, entry["ev_ts"]):
                return "covered"
            cur, eff = self._entry_live(target, now)
            if cur is None:
                return self._first_report(target, entry, now)
            if any(i["d"] == entry["ev_digest"] for i in cur["incidents"]):
                return "duplicate"
            if eff == rep.STATUS_PERM or eff == rep.STATUS_TEMP:
                return "ignored"
            if eff == rep.STATUS_PROBATION:
                if entry["ev_ts"] > cur["until"]:           # persistiu depois de cumprir o banimento
                    self._set_level(target, cur, "perm", now, entry)
                    return "extended"
                return "older"
            # yellow
            for inc in cur["incidents"]:
                if abs(inc["t"] - entry["ev_ts"]) <= rep.INCIDENT_GAP:      # mesmo incidente
                    if entry["accuser"] not in inc["a"] and len(inc["a"]) < MAX_ACCUSERS_KEPT:
                        inc["a"].append(entry["accuser"])
                        self._dirty = True
                    return "duplicate"
            cur["incidents"].append(self._incident(entry))
            del cur["incidents"][:-MAX_INCIDENTS_KEPT]
            cur["code"], cur["proof"] = entry["code"], entry["env"]
            self._dirty = True
            if len(cur["incidents"]) >= rep.YELLOW_MAX_INCIDENTS:
                self._set_level(target, cur, "temp", now, entry)
            return "extended"

    def _first_report(self, target, entry, now):
        trusted = self.reputation.is_trusted(target, now)
        inc = self._incident(entry)
        e = {"level": "yellow" if trusted else "perm", "since": now, "until": None,
             "code": entry["code"], "incidents": [inc], "proof": entry["env"]}
        self._standing[target] = e
        self._trim_locked(now)
        self._dirty = True
        return "new"

    def _set_level(self, target, e, level, now, entry):
        e["level"], e["since"] = level, now
        e["code"], e["proof"] = entry["code"], entry["env"]
        e["until"] = now + BAN_SECONDS if level == "temp" else None
        if level == "temp":
            self.reputation.wipe(target, now)                   # perde TODA a confiança
        self._dirty = True

    def _note_self_report(self, entry):
        if entry["ev_digest"] in self._self_reports:
            return "duplicate"
        if len(self._self_reports) >= MAX_SELF_REPORTS:
            del self._self_reports[min(self._self_reports, key=lambda k: self._self_reports[k]["t"])]
        self._self_reports[entry["ev_digest"]] = {"t": entry["ev_ts"], "c": entry["code"], "a": entry["accuser"]}
        return "new"

    def _trim_locked(self, now):
        for t in [t for t, e in self._standing.items() if self._effective(e, now) is None]:
            del self._standing[t]
        while len(self._standing) > MAX_STANDING:
            victim = min(self._standing, key=lambda t: (_RANK[self._effective(self._standing[t], now)],
                                                       self._standing[t]["since"]))
            del self._standing[victim]
        for t in [t for t, s in self._self_reports.items() if now - s["t"] > rep.YELLOW_DECAY]:
            del self._self_reports[t]

    # ------------------------------------------------------------ lista azul

    def apply_blue(self, now=None):
        """
        Aplica a lista azul empacotada: tira o banimento (e a lista amarela) de quem a lista perdoa, zera a
        confiança e marca o nó como "azul". Cada entrada só tem efeito sobre evidências até a sua emissão.
        Retorna a lista dos nós perdoados agora.
        """
        now = self._now() if now is None else now
        done = []
        with self._lock:
            for nid, entries in self.blue.entries.items():
                cur = self._standing.get(nid)
                if cur is None:
                    continue
                last = max(i["t"] for i in cur["incidents"])
                covering = [e for e in entries if e["issued"] >= last]
                if not covering:
                    continue
                n = min(e["n"] for e in covering)
                del self._standing[nid]
                self.reputation.wipe(nid, now)
                self._blue_used[nid] = max(self._blue_used.get(nid, 0), n)
                self._blue_flag[nid] = {"n": n, "at": now}
                self._dirty = True
                done.append(nid)
        return done

    # -------------------------------------------------------------- consulta

    def is_banned(self, node_id):
        now = self._now()
        with self._lock:
            e = self._standing.get(node_id)
            if e is not None and self._effective(e, now) in rep.BANNED_STATUSES:
                return True
            lb = self._local.get(node_id)
            return lb is not None and lb["until"] > now

    def status(self, node_id, now=None):
        """Situação do nó para quem olha: {"status","since","until","code","incidents","accusers","stats",...}."""
        now = self._now() if now is None else now
        with self._lock:
            e = self._standing.get(node_id)
            eff = self._effective(e, now) if e is not None else None
            stats = self.reputation.stats(node_id, now)
            out = {"node_id": node_id, "status": None, "since": None, "until": None, "code": None,
                   "incidents": 0, "accusers": 0, "stats": stats, "blue": dict(self._blue_flag[node_id])
                   if node_id in self._blue_flag else None}
            if eff is not None:
                accusers = {a for i in e["incidents"] for a in i["a"]}
                until = e["until"] + rep.PROBATION_SECONDS if eff == rep.STATUS_PROBATION else e["until"]
                out.update(status=eff, since=e["since"], until=until, code=e["code"],
                           incidents=len(e["incidents"]), accusers=len(accusers))
            elif stats["trusted"]:
                out["status"] = rep.STATUS_TRUSTED
            elif node_id in self._blue_flag:
                out["status"] = rep.STATUS_BLUE
            else:
                out["status"] = rep.STATUS_NEW
            return out

    def refusal_info(self, node_id):
        """Para dizer ao banido (no `link_no`) por que foi recusado: {"level": "temp"|"perm", "until"} ou None."""
        now = self._now()
        with self._lock:
            e = self._standing.get(node_id)
            eff = self._effective(e, now) if e is not None else None
            if eff == rep.STATUS_PERM:
                return {"level": rep.STATUS_PERM, "until": 0.0}
            if eff == rep.STATUS_TEMP:
                return {"level": rep.STATUS_TEMP, "until": e["until"]}
            lb = self._local.get(node_id)
            if lb is not None and lb["until"] > now:
                return {"level": rep.STATUS_TEMP, "until": lb["until"]}
            return None

    def reason(self, node_id):
        now = self._now()
        with self._lock:
            e = self._standing.get(node_id)
            eff = self._effective(e, now) if e is not None else None
            if eff in rep.BANNED_STATUSES:
                return {"scope": "network", "code": e["code"], "start": e["since"], "until": e["until"],
                        "accuser": e["proof"]["org"], "status": eff}
            lb = self._local.get(node_id)
            if lb is not None and lb["until"] > now:
                return {"scope": "local", "code": lb["reason"], "start": lb["start"],
                        "until": lb["until"], "accuser": None, "status": rep.STATUS_TEMP}
            return None

    def active(self):
        """Avisos de rede ainda dentro das 24 h de validade (envelopes), para sincronizar com outros nós."""
        now = self._now()
        with self._lock:
            out = []
            for e in self._standing.values():
                if self._effective(e, now) is not None and e["proof"]["data"]["until"] > now:
                    out.append(e["proof"])
            return out

    def perm_envelopes(self, limit=100):
        """Avisos que provam banimentos ETERNOS (evidência original), para quem acabou de entrar na rede."""
        now = self._now()
        with self._lock:
            out = [e["proof"] for e in self._standing.values()
                   if e["level"] == "perm" and now - max(i["t"] for i in e["incidents"]) <= rep.PERM_SYNC_MAX_AGE]
            out.sort(key=lambda env: env["data"]["start"], reverse=True)
            return out[:limit]

    def active_entries(self):
        """Banimentos em vigor (temp/perm de rede + bloqueios locais), cada um com `scope` e `status`."""
        now = self._now()
        with self._lock:
            out = []
            for t, e in self._standing.items():
                eff = self._effective(e, now)
                if eff in rep.BANNED_STATUSES:
                    out.append({"target": t, "code": e["code"], "start": e["since"], "until": e["until"],
                                "accuser": e["proof"]["org"], "scope": "network", "status": eff})
            out += [{"target": t, "code": lb["reason"], "start": lb["start"], "until": lb["until"],
                     "scope": "local", "status": rep.STATUS_TEMP}
                    for t, lb in self._local.items() if lb["until"] > now]
            return out

    def standing_entries(self):
        """Todos os nós com situação especial: amarela, 24 h, observação, eterno e azul (para a interface)."""
        now = self._now()
        with self._lock:
            ids = set(self._standing) | set(self._blue_flag)
            rows = []
            for t in ids:
                st = self.status(t, now)
                if st["status"] in (rep.STATUS_TRUSTED, rep.STATUS_NEW):
                    continue
                rows.append(st)
            order = {rep.STATUS_PERM: 0, rep.STATUS_TEMP: 1, rep.STATUS_YELLOW: 2,
                     rep.STATUS_PROBATION: 3, rep.STATUS_BLUE: 4}
            rows.sort(key=lambda r: (order.get(r["status"], 9), r["node_id"]))
            return rows

    def self_reports(self):
        """Denúncias verificadas contra ESTE nó: [{"t","c","a"}]."""
        with self._lock:
            return [dict(v) for v in self._self_reports.values()]

    def blue_flag(self, node_id):
        with self._lock:
            f = self._blue_flag.get(node_id)
            return dict(f) if f else None

    # ---------------------------------------------------------- bloqueio local

    def local_block(self, node_id, reason, seconds=BAN_SECONDS):
        """Bloqueio SÓ deste nó (abuso que não dá para provar a terceiros). Não é propagado."""
        if not _is_node_id(node_id):
            return False
        now = self._now()
        with self._lock:
            if len(self._local) >= MAX_LOCAL_BLOCKS:
                victim = min(self._local, key=lambda t: self._local[t]["until"])
                del self._local[victim]
            self._local[node_id] = {"start": now, "until": now + float(seconds), "reason": str(reason)[:40]}
            self._dirty = True
        return True

    def unblock_local(self, node_id):
        with self._lock:
            if self._local.pop(node_id, None) is not None:
                self._dirty = True
                return True
            return False

    # ------------------------------------------------------------ persistência

    @property
    def dirty(self):
        return self._dirty

    def save(self):
        if not self.path:
            return
        now = self._now()
        with self._lock:
            self._trim_locked(now)
            doc = {
                "version": BANS_FILE_VERSION,
                "watermark": self._watermark,
                "standing": dict(self._standing),
                "local": {t: lb for t, lb in self._local.items() if lb["until"] > now},
                "blue_used": dict(self._blue_used),
                "blue_flag": dict(self._blue_flag),
            }
            text = json.dumps(doc, ensure_ascii=False)
            self._dirty = False
        folder = os.path.dirname(self.path) or "."
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=folder, suffix=".part")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, self.path)
        except OSError:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise

    def load(self):
        """
        Lê bans.json, REVALIDANDO a evidência de cada entrada (arquivo adulterado não vira banimento). Aplica a
        lista azul no fim. Retorna quantas entradas voltaram. Aceita o formato antigo (versão 1).
        """
        if not self.path or not os.path.isfile(self.path):
            self.apply_blue()
            return 0
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                doc = json.load(f)
            if not isinstance(doc, dict) or doc.get("version") not in (1, BANS_FILE_VERSION):
                raise ValueError("versão")
        except (OSError, ValueError):
            log.warning("bans.json ilegível; começando sem banimentos salvos", exc_info=True)
            self.apply_blue()
            return 0
        wm = doc.get("watermark")
        if isinstance(wm, (int, float)) and not isinstance(wm, bool) and wm == wm:
            with self._lock:
                self._watermark = max(self._watermark, min(float(wm), float(self._clock()) + CLOCK_SKEW))
        count = 0
        for env in doc.get("bans") or []:                       # versão 1: avisos de 24 h
            try:
                self.apply(env)
                count += 1
            except (BanError, TypeError, KeyError):
                continue
        standing = doc.get("standing")
        if isinstance(standing, dict):
            for t, e in list(standing.items())[:MAX_STANDING]:
                if self._restore_entry(t, e):
                    count += 1
        now = self._now()
        local = doc.get("local")
        if isinstance(local, dict):
            for t, lb in list(local.items())[:MAX_LOCAL_BLOCKS]:
                try:
                    if (_is_node_id(t) and isinstance(lb, dict) and float(lb["until"]) > now
                            and float(lb["until"]) - now <= BAN_SECONDS + CLOCK_SKEW):
                        self._local[t] = {"start": float(lb["start"]), "until": float(lb["until"]),
                                          "reason": str(lb.get("reason", "local"))[:40]}
                        count += 1
                except (TypeError, ValueError, KeyError):
                    continue
        for key, store in (("blue_used", self._blue_used), ("blue_flag", self._blue_flag)):
            raw = doc.get(key)
            if isinstance(raw, dict):
                for t, v in raw.items():
                    try:
                        if key == "blue_used" and _is_node_id(t) and isinstance(v, int) and not isinstance(v, bool):
                            store[t] = v
                        elif (key == "blue_flag" and _is_node_id(t) and isinstance(v["n"], int)
                              and isinstance(v["at"], (int, float))):
                            store[t] = {"n": v["n"], "at": float(v["at"])}
                    except (TypeError, KeyError):
                        continue
        self.apply_blue()
        self._trim_locked(self._now())
        self._dirty = False
        return count

    def _restore_entry(self, target, e):
        try:
            if not _is_node_id(target) or not isinstance(e, dict) or e["level"] not in _LEVELS:
                return False
            since = e["since"]
            until = e.get("until")
            if not rep._num(since) or (e["level"] == "temp" and not rep._num(until)):
                return False
            incidents = []
            for i in e["incidents"][-MAX_INCIDENTS_KEPT:]:
                if not (rep._num(i["t"]) and isinstance(i["d"], str) and isinstance(i["c"], str)
                        and isinstance(i["a"], list)):
                    return False
                incidents.append({"t": float(i["t"]), "d": i["d"][:64], "c": i["c"][:24],
                                  "a": [a for a in i["a"] if _is_node_id(a)][:MAX_ACCUSERS_KEPT]})
            if not incidents:
                return False
            proof = e["proof"]
            checked = self.validate(proof, mode=MODE_STORED)      # a evidência assinada pelo alvo é reconferida
            if checked["target"] != target:
                return False
        except (BanError, KeyError, TypeError, ValueError, AttributeError):
            return False
        with self._lock:
            self._standing[target] = {"level": e["level"], "since": float(since),
                                      "until": float(until) if e["level"] == "temp" else None,
                                      "code": checked["code"], "incidents": incidents, "proof": proof}
        return True
