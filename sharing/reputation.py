"""
Reputação dos nós, lista amarela e lista azul (Fase 25).

Este módulo NÃO decide banimentos sozinho: guarda o histórico que `sharing/bans.py` consulta para decidir o
que fazer com uma denúncia VERIFICADA (evidência assinada pelo próprio acusado). Quem é "confiável" é uma
conclusão LOCAL de cada nó, tirada do que ELE mesmo viu — nunca algo que outro nó afirma sobre si.

Estados de um nó, do ponto de vista de quem olha (`STATUS_*`):

  new        sem reputação: não há histórico suficiente. Uma denúncia verificada = banimento ETERNO;
  trusted    confiável: há histórico (veja "Como se ganha confiança"). Uma denúncia verificada o coloca na
             LISTA AMARELA, ele continua conectando, mas fica sinalizado;
  yellow     lista amarela. Mais denúncias (incidentes distintos) => banimento de 24 h e PERDA TOTAL da
             confiança (o histórico é zerado);
  temp       banimento temporário de 24 h;
  probation  cumpriu as 24 h e voltou SEM confiança. Se persistir (nova evidência posterior ao banimento)
             => banimento ETERNO. Sem reincidência em `PROBATION_SECONDS`, volta a ser "sem reputação";
  perm       banimento eterno. Só sai por ATUALIZAÇÃO do programa que traga o nó na LISTA AZUL;
  blue       lista azul: o administrador revogou o banimento (uma única vez) numa atualização. Volta sem
             confiança; qualquer reincidência (evidência posterior à data da lista) => banimento eterno e a
             lista azul NÃO vale de novo (só se o administrador publicar outra entrada em nova atualização).

Como se ganha confiança (tudo medido por este nó, por relógio que não anda para trás):
  - ≥ `TRUST_MIN_AGE`  desde a primeira vez que o vimos (ou desde que perdeu a confiança);
  - ≥ `TRUST_MIN_INTERACTIONS` interações (sessões e transferências concluídas; no máximo
    `MAX_PER_DAY` por dia, para não dar para "comprar" confiança em uma tarde);
  - em ≥ `TRUST_MIN_DAYS` dias diferentes;
  - ≥ `TRUST_MIN_WITNESSES` outros nós diferentes, do nosso mapa de rotas, que o listam como vizinho.

Limite honesto: identidades são gratuitas (Sybil, FASE22 S5). O que encarece o ataque é o TEMPO: um atacante
precisa manter a identidade "bem-comportada" por dias antes de ganhar a faixa amarela, e perde tudo na primeira
reincidência. Não há prova de trabalho.

Lista azul (`blue_list.json`, dentro do programa): assinada com a MESMA chave Ed25519 das atualizações
(`app_version.UPDATE_PUBLIC_KEY_HEX`). Quem edita o arquivo à mão invalida a assinatura e a lista inteira é
ignorada. Cada entrada tem `n` (número único, nunca reaproveitado), `issued` (data de emissão) e `note`.
Uma entrada cobre as evidências com `ev_ts <= issued`: elas deixam de contar (inclusive se alguma cópia
antiga delas reaparecer pela rede). Evidência POSTERIOR a `issued` conta normalmente. Ou seja: o perdão é de
uma única vez, não é um salvo-conduto.
"""

import json
import logging
import os
import tempfile
import threading
import time

log = logging.getLogger("ucd.sharing.reputation")

# --------------------------------------------------------------------------- contato

CONTACT_EMAIL = "lucassaschiefferdecker@gmail.com"      # contato dos administradores (revisão de banimento)

# --------------------------------------------------------------------------- estados

STATUS_NEW = "new"
STATUS_TRUSTED = "trusted"
STATUS_YELLOW = "yellow"
STATUS_TEMP = "temp"
STATUS_PROBATION = "probation"
STATUS_PERM = "perm"
STATUS_BLUE = "blue"

STATUS_LABELS = {
    STATUS_NEW: "Sem reputação",
    STATUS_TRUSTED: "Confiável",
    STATUS_YELLOW: "Lista amarela (denunciado)",
    STATUS_TEMP: "Banido por 24 h",
    STATUS_PROBATION: "Em observação (sem confiança)",
    STATUS_PERM: "Banido para sempre",
    STATUS_BLUE: "Lista azul (banimento revogado)",
}
STATUS_COLORS = {
    STATUS_NEW: "#6b7280",        # cinza
    STATUS_TRUSTED: "#1e8e3e",    # verde
    STATUS_YELLOW: "#FFFF00",     # amarelo
    STATUS_TEMP: "#e8710a",       # laranja
    STATUS_PROBATION: "#b45309",  # marrom
    STATUS_PERM: "#FF0000",       # vermelho
    STATUS_BLUE: "#1a73e8",       # azul
}
# Estados em que o nó NÃO consegue conectar a quem o baniu.
BANNED_STATUSES = frozenset({STATUS_TEMP, STATUS_PERM})

# Estados do PRÓPRIO nó (como a rede o trata). "ok" = nada contra ele.
SELF_OK = "ok"
SELF_REPORTED = "reported"
SELF_LABELS = {
    SELF_OK: "Sem restrições",
    SELF_REPORTED: "Denunciado na rede (lista amarela)",
    STATUS_TEMP: STATUS_LABELS[STATUS_TEMP],
    STATUS_PERM: STATUS_LABELS[STATUS_PERM],
    STATUS_BLUE: STATUS_LABELS[STATUS_BLUE],
}
SELF_COLORS = {
    SELF_OK: STATUS_COLORS[STATUS_TRUSTED],
    SELF_REPORTED: STATUS_COLORS[STATUS_YELLOW],
    STATUS_TEMP: STATUS_COLORS[STATUS_TEMP],
    STATUS_PERM: STATUS_COLORS[STATUS_PERM],
    STATUS_BLUE: STATUS_COLORS[STATUS_BLUE],
}

# --------------------------------------------------------------------------- política

DAY = 86400.0
TRUST_MIN_AGE = 7 * DAY
TRUST_MIN_INTERACTIONS = 20
TRUST_MIN_DAYS = 3
TRUST_MIN_WITNESSES = 2
MAX_PER_DAY = 25               # interações contadas por dia, por nó
SESSION_GAP = 3600.0           # uma conexão só conta como nova sessão se a anterior foi há mais que isto
MAX_DAYS_KEPT = 90
MAX_WITNESSES = 16
MAX_RECORDS = 5000
MAX_REFUSALS = 64
REFUSAL_KEEP = 7 * DAY
SELF_MIN_REFUSERS = 2          # quantos nós DIFERENTES precisam recusar para o usuário ver "banido"

YELLOW_MAX_INCIDENTS = 3       # o 3.º incidente de um nó amarelo => banimento de 24 h
INCIDENT_GAP = 300.0           # evidências a menos de 5 min uma da outra são o MESMO incidente
YELLOW_DECAY = 30 * DAY        # sem novo incidente por 30 dias a lista amarela esvazia
PROBATION_SECONDS = 30 * DAY   # depois do banimento de 24 h, tempo de observação
PERM_SYNC_MAX_AGE = 180 * DAY  # banimentos eternos mais velhos que isto não são repassados a nós novos

REPUTATION_FILENAME = "reputation.json"
REPUTATION_FILE_VERSION = 1
BLUE_LIST_FILENAME = "blue_list.json"
BLUE_LIST_VERSION = 1
MAX_BLUE_ENTRIES = 5000


def _is_node_id(v):
    return isinstance(v, str) and len(v) == 64 and all(c in "0123456789abcdef" for c in v)


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf")


# =========================================================================== histórico

class ReputationBook:
    """Histórico LOCAL dos outros nós. Seguro entre threads. Grava em `reputation.json` (se houver caminho)."""

    def __init__(self, path=None, clock=time.time):
        self.path = path
        self._clock = clock
        self._lock = threading.RLock()
        self._recs = {}            # node_id -> registro
        self._refusals = {}        # node_id que NOS recusou -> {"at","level","until"}
        self._dirty = False

    # ----------------------------------------------------------- registros

    def _rec(self, pid, now, create=True):
        rec = self._recs.get(pid)
        if rec is None and create:
            if not _is_node_id(pid):
                return None
            if len(self._recs) >= MAX_RECORDS:
                victim = min(self._recs, key=lambda k: (self._recs[k]["inter"], self._recs[k]["last"]))
                del self._recs[victim]
            rec = self._recs[pid] = {"first": now, "last": now, "last_session": 0.0, "sessions": 0,
                                     "inter": 0, "days": [], "day": 0, "day_n": 0, "wit": []}
        return rec

    def _roll_day(self, rec, now):
        day = int(now // DAY)
        if rec["day"] != day:
            rec["day"], rec["day_n"] = day, 0
        if day not in rec["days"]:
            rec["days"].append(day)
            del rec["days"][:-MAX_DAYS_KEPT]
        return day

    def observe(self, pid, now=None):
        """O nó conectou (sessão). No máximo uma sessão por `SESSION_GAP`."""
        now = float(self._clock() if now is None else now)
        with self._lock:
            rec = self._rec(pid, now)
            if rec is None:
                return
            rec["last"] = max(rec["last"], now)
            if now - rec["last_session"] >= SESSION_GAP:
                rec["last_session"] = now
                rec["sessions"] += 1
                self._count(rec, now)
            self._dirty = True

    def interaction(self, pid, now=None, n=1):
        """Transferência concluída, resposta útil etc. (limitada por dia)."""
        now = float(self._clock() if now is None else now)
        with self._lock:
            rec = self._rec(pid, now)
            if rec is None:
                return
            rec["last"] = max(rec["last"], now)
            self._count(rec, now, n)
            self._dirty = True

    def _count(self, rec, now, n=1):
        self._roll_day(rec, now)
        room = MAX_PER_DAY - rec["day_n"]
        take = max(0, min(int(n), room))
        rec["day_n"] += take
        rec["inter"] += take

    def witness(self, pid, witness_id, now=None):
        """`witness_id` (outro nó, do nosso mapa) diz em registro assinado que `pid` é vizinho dele."""
        if pid == witness_id or not _is_node_id(witness_id):
            return
        now = float(self._clock() if now is None else now)
        with self._lock:
            rec = self._rec(pid, now)
            if rec is None or witness_id in rec["wit"]:
                return
            rec["wit"].append(witness_id)
            del rec["wit"][:-MAX_WITNESSES]
            self._dirty = True

    def wipe(self, pid, now=None):
        """Perde TODA a confiança: o histórico recomeça do zero agora."""
        now = float(self._clock() if now is None else now)
        with self._lock:
            self._recs.pop(pid, None)
            rec = self._rec(pid, now)
            if rec is not None:
                rec["wiped"] = now
            self._dirty = True

    def forget(self, pid):
        with self._lock:
            if self._recs.pop(pid, None) is not None:
                self._dirty = True

    # ------------------------------------------------------------- consulta

    def stats(self, pid, now=None):
        now = float(self._clock() if now is None else now)
        with self._lock:
            rec = self._recs.get(pid)
            if rec is None:
                return {"known": False, "age": 0.0, "interactions": 0, "days": 0, "witnesses": 0,
                        "sessions": 0, "trusted": False}
            age = max(0.0, now - rec["first"])
            out = {"known": True, "age": age, "interactions": rec["inter"], "days": len(rec["days"]),
                   "witnesses": len(rec["wit"]), "sessions": rec["sessions"]}
            out["trusted"] = (age >= TRUST_MIN_AGE and out["interactions"] >= TRUST_MIN_INTERACTIONS
                              and out["days"] >= TRUST_MIN_DAYS and out["witnesses"] >= TRUST_MIN_WITNESSES)
            return out

    def is_trusted(self, pid, now=None):
        return self.stats(pid, now)["trusted"]

    def known(self, pid):
        with self._lock:
            return pid in self._recs

    # ----------------------------------- recusas recebidas (status do PRÓPRIO nó)

    def note_refusal(self, pid, level, until, now=None):
        """Um nó `pid` nos recusou por banimento. `level`: "temp" ou "perm"."""
        if level not in (STATUS_TEMP, STATUS_PERM) or not _is_node_id(pid):
            return
        now = float(self._clock() if now is None else now)
        with self._lock:
            if len(self._refusals) >= MAX_REFUSALS and pid not in self._refusals:
                victim = min(self._refusals, key=lambda k: self._refusals[k]["at"])
                del self._refusals[victim]
            u = float(until) if _num(until) else 0.0
            self._refusals[pid] = {"at": now, "level": level, "until": u}
            self._dirty = True

    def clear_refusals(self):
        with self._lock:
            if self._refusals:
                self._refusals.clear()
                self._dirty = True

    def refusals(self, now=None):
        now = float(self._clock() if now is None else now)
        with self._lock:
            out = {}
            for pid, r in list(self._refusals.items()):
                if now - r["at"] > REFUSAL_KEEP:
                    del self._refusals[pid]
                    continue
                if r["level"] == STATUS_TEMP and r["until"] and r["until"] < now:
                    continue            # as 24 h dele já passaram
                out[pid] = dict(r)
            return out

    # ----------------------------------------------------------- persistência

    @property
    def dirty(self):
        return self._dirty

    def save(self):
        if not self.path:
            return
        with self._lock:
            doc = {"version": REPUTATION_FILE_VERSION, "recs": self._recs, "refusals": self._refusals}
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
        if not self.path or not os.path.isfile(self.path):
            return 0
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                doc = json.load(f)
            if not isinstance(doc, dict) or doc.get("version") != REPUTATION_FILE_VERSION:
                raise ValueError("versão")
        except (OSError, ValueError):
            log.warning("reputation.json ilegível; começando sem histórico", exc_info=True)
            return 0
        count = 0
        with self._lock:
            for pid, r in list((doc.get("recs") or {}).items())[:MAX_RECORDS]:
                rec = self._clean_rec(pid, r)
                if rec is not None:
                    self._recs[pid] = rec
                    count += 1
            for pid, r in list((doc.get("refusals") or {}).items())[:MAX_REFUSALS]:
                try:
                    if (_is_node_id(pid) and r["level"] in (STATUS_TEMP, STATUS_PERM)
                            and _num(r["at"]) and _num(r["until"])):
                        self._refusals[pid] = {"at": float(r["at"]), "level": r["level"],
                                               "until": float(r["until"])}
                except (TypeError, KeyError):
                    continue
            self._dirty = False
        return count

    @staticmethod
    def _clean_rec(pid, r):
        if not _is_node_id(pid) or not isinstance(r, dict):
            return None
        try:
            for key in ("first", "last", "last_session"):
                if not _num(r[key]):
                    return None
            for key in ("sessions", "inter", "day", "day_n"):
                if isinstance(r[key], bool) or not isinstance(r[key], int) or r[key] < 0:
                    return None
            days = [d for d in r["days"] if isinstance(d, int) and not isinstance(d, bool)][-MAX_DAYS_KEPT:]
            wit = [w for w in r["wit"] if _is_node_id(w)][-MAX_WITNESSES:]
        except (KeyError, TypeError):
            return None
        out = {"first": float(r["first"]), "last": float(r["last"]), "last_session": float(r["last_session"]),
               "sessions": r["sessions"], "inter": r["inter"], "days": days, "day": r["day"],
               "day_n": r["day_n"], "wit": wit}
        if _num(r.get("wiped")):
            out["wiped"] = float(r["wiped"])
        return out


# =========================================================================== lista azul

def canonical_blue_bytes(doc):
    body = {k: doc.get(k) for k in ("version", "serial", "issued", "entries")}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sign_blue_list(doc, private_key_hex):
    """Usado pela ferramenta do administrador (tools/make_blue_list.py): devolve o `doc` com `sig`."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(private_key_hex.strip()))
    out = dict(doc)
    out["sig"] = key.sign(canonical_blue_bytes(out)).hex()
    return out


def _verify_blue(doc, public_key_hex):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    sig = doc.get("sig")
    if not isinstance(sig, str) or not sig:
        return False
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex)).verify(
            bytes.fromhex(sig), canonical_blue_bytes(doc))
    except (InvalidSignature, ValueError):
        return False
    return True


class BlueList:
    """
    Lista azul empacotada com o programa. Imutável depois de criada. `entries` = {node_id: [entrada, ...]},
    cada entrada {"n": int, "issued": float, "note": str}.
    """

    def __init__(self, entries=None, serial=0, issued=0.0, signed=False):
        self.entries = {}
        for nid, lst in (entries or {}).items():
            if _is_node_id(nid):
                self.entries[nid] = sorted(lst, key=lambda e: e["n"])
        self.serial = int(serial)
        self.issued = float(issued)
        self.signed = bool(signed)

    @staticmethod
    def default_path():
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), BLUE_LIST_FILENAME)

    @classmethod
    def from_doc(cls, doc, public_key_hex=None):
        """Valida e cria. Levanta ValueError se a forma ou a assinatura não valem."""
        if not isinstance(doc, dict) or doc.get("version") != BLUE_LIST_VERSION:
            raise ValueError("versão da lista azul")
        for key in ("serial", "issued"):
            if not _num(doc.get(key)):
                raise ValueError(f"campo {key}")
        raw = doc.get("entries")
        if not isinstance(raw, list) or len(raw) > MAX_BLUE_ENTRIES:
            raise ValueError("entradas")
        signed = False
        if public_key_hex:
            if not _verify_blue(doc, public_key_hex):
                raise ValueError("assinatura da lista azul inválida")
            signed = True
        entries, seen = {}, set()
        for e in raw:
            if (not isinstance(e, dict) or not _is_node_id(e.get("id"))
                    or isinstance(e.get("n"), bool) or not isinstance(e.get("n"), int) or e["n"] < 1
                    or not _num(e.get("issued"))):
                raise ValueError("entrada inválida")
            if e["n"] in seen:
                raise ValueError("número de entrada repetido")
            seen.add(e["n"])
            note = e.get("note", "")
            entries.setdefault(e["id"], []).append(
                {"n": e["n"], "issued": float(e["issued"]), "note": note[:120] if isinstance(note, str) else ""})
        return cls(entries, doc["serial"], doc["issued"], signed)

    @classmethod
    def load(cls, path=None, public_key_hex=None):
        """Lê o arquivo; qualquer problema (ausente, ilegível, assinatura inválida) => lista VAZIA."""
        path = path or cls.default_path()
        if public_key_hex is None:
            try:
                import app_version
                public_key_hex = app_version.UPDATE_PUBLIC_KEY_HEX
            except ImportError:      # pragma: no cover
                public_key_hex = ""
        try:
            with open(path, "r", encoding="utf-8") as f:
                doc = json.load(f)
            return cls.from_doc(doc, public_key_hex or None)
        except FileNotFoundError:
            return cls()
        except (OSError, ValueError):
            log.warning("lista azul ignorada (ilegível ou com assinatura inválida)", exc_info=True)
            return cls()

    def __len__(self):
        return sum(len(v) for v in self.entries.values())

    def __contains__(self, node_id):
        return node_id in self.entries

    def latest(self, node_id):
        lst = self.entries.get(node_id)
        return lst[-1] if lst else None

    def covers(self, node_id, ev_ts):
        """A evidência (marca temporal `ev_ts`) é anterior à última emissão que perdoa este nó?"""
        lst = self.entries.get(node_id)
        return bool(lst) and float(ev_ts) <= max(e["issued"] for e in lst)


# =========================================================================== texto para o usuário

def describe_status(status, until=None, now=None):
    label = STATUS_LABELS.get(status) or SELF_LABELS.get(status) or str(status)
    if status == STATUS_TEMP and until:
        left = max(0.0, float(until) - float(time.time() if now is None else now))
        label += f" (faltam {int(left // 3600)} h {int(left % 3600 // 60)} min)"
    return label


def review_request_text(node_id, status, *, app_version="", detail="", contact=CONTACT_EMAIL):
    """Texto pronto para o usuário colar num e-mail pedindo revisão do banimento."""
    lines = [
        f"Para: {contact}",
        "Assunto: Pedido de revisão de banimento na rede do Universal Case Designer",
        "",
        "Olá! Peço a revisão da situação da minha identidade na rede.",
        "",
        f"Identidade do nó: {node_id}",
        f"Situação: {describe_status(status)}",
    ]
    if detail:
        lines.append(f"Detalhes: {detail}")
    if app_version:
        lines.append(f"Versão do programa: {app_version}")
    lines += ["", "Explique aqui o que aconteceu (por exemplo: o mesmo computador/identidade em dois lugares, "
                  "cópia da pasta de configuração, programa modificado)."]
    return "\n".join(lines)
