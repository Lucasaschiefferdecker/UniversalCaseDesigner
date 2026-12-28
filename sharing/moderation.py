"""
Denúncias e ocultação (Fase 6).

Ninguém pode apagar um projeto da rede (princípio permanente), mas cada pessoa
decide o que quer ver e o que quer oferecer aos outros. Este módulo reúne:

  Denúncia (`ucd_report` v1)   registro ASSINADO com a chave Ed25519 do nó de
                               quem denuncia. Imutável: mudar de ideia é publicar
                               uma denúncia mais nova (`withdrawn` a retira).
  ModerationState              dados puros e thread-safe (sem Qt, sem asyncio):
                               decisões locais (ocultar, bloquear autor, confiar
                               em moderadores), denúncias conhecidas, nós
                               desconfiados e a política. Persiste em
                               `moderation.json`. Dá para usar sem nó algum.
  ModerationManager            protocolo `rep`: troca denúncias entre pares
                               (roda no loop asyncio do nó; sharing/node.py).

Denúncia (JSON; a assinatura cobre os bytes canônicos dos demais campos,
precedidos de `b"ucd-report-v1\\n"` para que a assinatura não valha em outro
contexto):

  {"schema":"ucd_report","schema_version":1,"target":HASH,"reason":MOTIVO,
   "note":TEXTO(≤200),"timestamp":"AAAA-MM-DDTHH:MM:SSZ",
   "reporter_key":HEX(32 bytes),"signature":HEX(64 bytes)}

  MOTIVO ∈ illegal | copyright | malicious | misleading | spam | offensive |
           broken | other   (ou `withdrawn`, que retira a denúncia anterior)
  Quem denuncia = `node_id` derivado de `reporter_key` (SHA-256 da chave
  pública). Vale uma denúncia por (quem, alvo): a de maior (timestamp,
  withdrawn, assinatura) substitui as demais, igual em todos os nós.

Mensagem de rede (dentro do canal cifrado; quadro ≤ 64 KiB):

  rep  {"type":"rep","reports":[R,...]}     (≤ 64 denúncias e ≤ 40 KiB por msg)

Ocultar (o que `is_blocked(hash)` responde): um hash oculto nunca é listado,
anunciado, servido nem pedido (ganchos das Fases 3–4). Ocultar NÃO apaga a
cópia local e é reversível. Os motivos, em ordem de precedência:

  manual    o usuário ocultou (vale até ele mostrar de novo)
  —         o usuário mandou "mostrar mesmo assim": vence os motivos abaixo
  —         projeto do próprio usuário: nunca é ocultado por terceiros
  author    o autor foi bloqueado
  trusted   um moderador de confiança (escolhido pelo usuário) denunciou
  reports   ≥ `auto_hide_threshold` usuários DIFERENTES denunciaram (0 = nunca)

Modelo de confiança (importante):
  - A assinatura prova QUEM denunciou (a chave), não que a pessoa é real nem
    que a denúncia é justa. Quem cria chaves à vontade (Sybil) consegue
    fabricar "usuários diferentes": por isso a ocultação por contagem é só uma
    política local, ajustável e REVERSÍVEL (`unhide`), e os moderadores de
    confiança escolhidos pelo usuário valem mais que desconhecidos.
    Reputação/limites contra Sybil ficam para as Fases 7–8.
  - Denúncias de terceiros nunca apagam nada nem mudam um pacote: só alteram o
    que ESTE computador lista e oferece.
  - Textos (notas) vêm da rede: a interface deve exibi-los como TEXTO PURO.

Só dados circulam; nada recebido é executado. Limites (ModerationConfig):
denúncias no total, por denunciante e por par; validade; taxa de mensagens por
par e violações toleradas antes de derrubar a conexão.
"""

import asyncio
import calendar
import json
import logging
import os
import re
import tempfile
import threading
import time
import unicodedata
from dataclasses import dataclass

from sharing import package as pkg
from sharing.errors import ShareError
from sharing.identity import node_id_from_public_bytes, verify_signature
from sharing.ids import is_content_hash, is_uuid
from sharing.secure_channel import ChannelError
from sharing.transfer import _Bucket

log = logging.getLogger("ucd.sharing.moderation")

MODERATION_KINDS = frozenset({"rep"})
STATE_FILENAME = "moderation.json"
STATE_FILE_VERSION = 1

REPORT_SCHEMA = "ucd_report"
REPORT_VERSION = 1
SIGN_PREFIX = b"ucd-report-v1\n"
WITHDRAWN = "withdrawn"
REASONS = ("illegal", "copyright", "malicious", "misleading", "spam", "offensive", "broken", "other")
REASON_LABELS = {
    "illegal": "Conteúdo ilegal",
    "copyright": "Violação de direitos autorais",
    "malicious": "Dados adulterados ou perigosos",
    "misleading": "Título ou descrição enganosos",
    "spam": "Spam ou propaganda",
    "offensive": "Conteúdo ofensivo",
    "broken": "Projeto quebrado ou inutilizável",
    "other": "Outro motivo",
    WITHDRAWN: "Denúncia retirada",
}
HIDE_REASON_LABELS = {
    "manual": "Oculto por você",
    "author": "Autor bloqueado por você",
    "trusted": "Denunciado por um moderador de confiança",
    "reports": "Ocultado automaticamente por denúncias",
}
MAX_NOTE = 200
MAX_CLOCK_SKEW = 24 * 3600.0   # relógio adiantado tolerado numa denúncia recebida

_REPORT_FIELDS = frozenset({
    "schema", "schema_version", "target", "reason", "note", "timestamp",
    "reporter_key", "signature",
})
_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_HEX_RE = re.compile(r"^[0-9a-f]+$")


@dataclass
class ModerationConfig:
    """Política e limites. Podem ser alterados em tempo de execução."""
    # --- política do usuário (salva em moderation.json)
    auto_hide_threshold: int = 3      # usuários diferentes que denunciam => oculta (0 = nunca)
    accept_reports: bool = True       # receber denúncias dos pares
    share_reports: bool = True        # repassar as denúncias que conheço
    # --- limites
    max_reports: int = 5000
    max_per_reporter: int = 200
    max_per_target: int = 100
    report_ttl: float = 180 * 24 * 3600.0
    max_reports_per_msg: int = 64
    max_payload_bytes: int = 40 * 1024
    max_per_peer: int = 5000          # denúncias novas aceitas de um mesmo par (por conexão)
    msgs_per_sec: float = 20.0
    msg_burst: int = 50
    send_interval: float = 0.06       # pausa entre lotes enviados (abaixo de msgs_per_sec)
    max_violations: int = 30
    flush_interval: float = 5.0
    prune_interval: float = 300.0
    max_hidden: int = 20000
    max_blocked_authors: int = 5000
    max_trusted: int = 100
    max_distrusted: int = 1000
    max_authors_cache: int = 50000


_POLICY_FIELDS = ("auto_hide_threshold", "accept_reports", "share_reports")
MAX_THRESHOLD = 50


# --------------------------------------------------------------------------
# Denúncias
# --------------------------------------------------------------------------

def _clean_text(value, limit):
    """Texto de uma linha, sem caracteres de controle, ≤ `limit` caracteres."""
    text = str(value or "").replace("\r", " ").replace("\n", " ").replace("\t", " ")
    text = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C")
    return text.strip()[:limit]


def utc_string(epoch=None):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if epoch is None else epoch))


def _parse_ts(value):
    if not isinstance(value, str) or not _TS_RE.match(value):
        raise ShareError("Data da denúncia inválida.")
    try:
        return float(calendar.timegm(time.strptime(value, "%Y-%m-%dT%H:%M:%SZ")))
    except (ValueError, OverflowError):
        raise ShareError("Data da denúncia inválida.")


def _signed_bytes(report):
    body = {k: v for k, v in report.items() if k != "signature"}
    return SIGN_PREFIX + pkg.canonical_bytes(body)


def reporter_id_of(report):
    """node_id de quem assinou (SHA-256 da chave pública do campo `reporter_key`)."""
    return node_id_from_public_bytes(bytes.fromhex(report["reporter_key"]))


def sign_report(identity, target, reason, note="", now=None):
    """Cria e assina uma denúncia (ou a retirada, com reason=`withdrawn`). Levanta ShareError."""
    if not is_content_hash(target):
        raise ShareError("Hash do projeto denunciado inválido.")
    if reason != WITHDRAWN and reason not in REASONS:
        raise ShareError(f"Motivo inválido: {reason!r}.")
    report = {
        "schema": REPORT_SCHEMA,
        "schema_version": REPORT_VERSION,
        "target": target,
        "reason": reason,
        "note": _clean_text(note, MAX_NOTE),
        "timestamp": utc_string(now),
        "reporter_key": identity.public_bytes.hex(),
    }
    report["signature"] = identity.sign(_signed_bytes(report)).hex()
    return report


def validate_report(obj, *, now=None, ttl=None, verify=True):
    """
    Confere uma denúncia vinda da rede/disco e devolve uma cópia só com os campos
    conhecidos. Levanta ShareError. `now`/`ttl` conferem data no futuro (> 24 h) e
    validade; `verify=False` pula a assinatura (arquivo local, já conferido ao entrar).
    """
    if not isinstance(obj, dict) or set(obj) != _REPORT_FIELDS:
        raise ShareError("Denúncia malformada.")
    if obj["schema"] != REPORT_SCHEMA or obj["schema_version"] != REPORT_VERSION \
            or isinstance(obj["schema_version"], bool):
        raise ShareError("Esquema de denúncia desconhecido.")
    if not is_content_hash(obj["target"]):
        raise ShareError("Hash do projeto denunciado inválido.")
    reason = obj["reason"]
    if not isinstance(reason, str) or (reason != WITHDRAWN and reason not in REASONS):
        raise ShareError("Motivo de denúncia inválido.")
    note = obj["note"]
    if not isinstance(note, str) or note != _clean_text(note, MAX_NOTE):
        raise ShareError("Nota da denúncia inválida.")
    when = _parse_ts(obj["timestamp"])
    if now is not None:
        if when > now + MAX_CLOCK_SKEW:
            raise ShareError("Denúncia com data no futuro.")
        if ttl is not None and when < now - ttl:
            raise ShareError("Denúncia expirada.")
    key, sig = obj["reporter_key"], obj["signature"]
    if not (isinstance(key, str) and len(key) == 64 and _HEX_RE.match(key)):
        raise ShareError("Chave do denunciante inválida.")
    if not (isinstance(sig, str) and len(sig) == 128 and _HEX_RE.match(sig)):
        raise ShareError("Assinatura da denúncia inválida.")
    report = {k: obj[k] for k in _REPORT_FIELDS}
    if verify and not verify_signature(bytes.fromhex(key), bytes.fromhex(sig), _signed_bytes(report)):
        raise ShareError("Assinatura da denúncia não confere.")
    return report


def report_time(report):
    """Instante (epoch, UTC) em que a denúncia foi assinada."""
    return _parse_ts(report["timestamp"])


def report_order(report):
    """Ordem total e igual em todos os nós: a maior vence (data, retirada, assinatura)."""
    return (report["timestamp"], report["reason"] == WITHDRAWN, report["signature"])


# --------------------------------------------------------------------------
# Estado
# --------------------------------------------------------------------------

class ModerationState:
    """
    Decisões locais + denúncias conhecidas. Thread-safe: a interface decide enquanto a
    rede entrega denúncias. `is_blocked(h)` é rápido (só dicionários) e nunca levanta.
    """

    def __init__(self, path=None, config=None, *, own_author_id=None, own_reporter_id=None):
        self.path = path
        self.cfg = config or ModerationConfig()
        self.own_author_id = own_author_id
        self.own_reporter_id = own_reporter_id
        self._now = time.time                    # trocável em testes
        self._lock = threading.RLock()
        self._save_lock = threading.Lock()
        self._dirty = False
        self._reports = {}                       # alvo -> {reporter_id: denúncia}
        self._by_reporter = {}                   # reporter_id -> quantidade
        self._total = 0
        self._hidden = {}                        # hash -> {"at", "note"}
        self._shown = {}                         # hash -> instante ("mostrar mesmo assim")
        self._blocked_authors = {}               # author_id -> {"at", "note"}
        self._trusted = {}                       # node_id -> {"at", "label"}
        self._distrusted = {}                    # node_id -> {"at", "why"}
        self._authors = {}                       # hash -> author_id (aprendido do catálogo)
        self.load()

    def set_identity(self, author_id, reporter_id):
        with self._lock:
            self.own_author_id = author_id
            self.own_reporter_id = reporter_id

    # --------------------------------------------------------- persistência

    @property
    def dirty(self):
        return self._dirty

    def load(self):
        """Lê moderation.json. Ausente -> vazio. Corrompido -> guarda cópia `.corrompido` e começa vazio."""
        raw = None
        if self.path:
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if not isinstance(raw, dict):
                    raise ValueError("raiz inesperada")
            except FileNotFoundError:
                raw = None
            except (OSError, ValueError):
                raw = None
                try:
                    os.replace(self.path, self.path + ".corrompido")
                    log.warning("%s ilegível; cópia guardada em .corrompido", self.path)
                except OSError:
                    pass
        with self._lock:
            self._reports, self._by_reporter, self._total = {}, {}, 0
            self._hidden, self._shown, self._blocked_authors = {}, {}, {}
            self._trusted, self._distrusted = {}, {}
            self._dirty = False
            if raw is None:
                return
            self._load_settings(raw.get("settings"))
            self._hidden = self._load_map(raw.get("hidden"), is_content_hash, "note", self.cfg.max_hidden)
            self._shown = {h: float(t) for h, t in self._safe_items(raw.get("shown"), is_content_hash)
                           if isinstance(t, (int, float)) and not isinstance(t, bool)}
            self._blocked_authors = self._load_map(raw.get("blocked_authors"), is_uuid, "note",
                                                   self.cfg.max_blocked_authors)
            self._trusted = self._load_map(raw.get("trusted"), _is_node_id, "label", self.cfg.max_trusted)
            self._distrusted = self._load_map(raw.get("distrusted_peers"), _is_node_id, "why",
                                              self.cfg.max_distrusted)
            reports = raw.get("reports")
            if isinstance(reports, list):
                for rep in reports:
                    try:
                        self._insert_locked(validate_report(rep, verify=False))
                    except ShareError:
                        continue
            self._prune_locked()

    @staticmethod
    def _safe_items(value, key_ok):
        if not isinstance(value, dict):
            return []
        return [(k, v) for k, v in value.items() if key_ok(k)]

    def _load_map(self, value, key_ok, text_field, limit):
        out = {}
        for key, rec in self._safe_items(value, key_ok):
            if not isinstance(rec, dict):
                continue
            at = rec.get("at")
            if not isinstance(at, (int, float)) or isinstance(at, bool) or at != at:
                at = 0.0
            out[key] = {"at": float(at), text_field: _clean_text(rec.get(text_field), MAX_NOTE)}
            if len(out) >= limit:
                break
        return out

    def _load_settings(self, settings):
        if not isinstance(settings, dict):
            return
        thr = settings.get("auto_hide_threshold")
        if isinstance(thr, int) and not isinstance(thr, bool) and 0 <= thr <= MAX_THRESHOLD:
            self.cfg.auto_hide_threshold = thr
        for key in ("accept_reports", "share_reports"):
            if isinstance(settings.get(key), bool):
                setattr(self.cfg, key, settings[key])

    def save(self):
        """Grava moderation.json de forma atômica. Retorna True se gravou."""
        if not self.path:
            return False
        with self._save_lock:
            with self._lock:
                payload = {
                    "version": STATE_FILE_VERSION,
                    "settings": {k: getattr(self.cfg, k) for k in _POLICY_FIELDS},
                    "hidden": {h: dict(v) for h, v in self._hidden.items()},
                    "shown": dict(self._shown),
                    "blocked_authors": {a: dict(v) for a, v in self._blocked_authors.items()},
                    "trusted": {n: dict(v) for n, v in self._trusted.items()},
                    "distrusted_peers": {n: dict(v) for n, v in self._distrusted.items()},
                    "reports": [r for recs in self._reports.values() for r in recs.values()],
                }
                self._dirty = False
            data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            directory = os.path.dirname(os.path.abspath(self.path))
            try:
                os.makedirs(directory, exist_ok=True)
                fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp_", suffix=".part")
                try:
                    with os.fdopen(fd, "wb") as f:
                        f.write(data)
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(tmp, self.path)
                except Exception:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                    raise
            except OSError:
                log.warning("não foi possível gravar %s", self.path, exc_info=True)
                with self._lock:
                    self._dirty = True
                return False
        return True

    def _touch(self):
        """Marca como alterado (chamar com `_lock`). Quem muda por decisão do usuário chama `save()`
        DEPOIS de soltar o lock: `save()` pega `_save_lock` e depois `_lock`, nunca o contrário."""
        self._dirty = True

    # --------------------------------------------------------------- política

    def update_policy(self, *, auto_hide_threshold=None, accept_reports=None, share_reports=None):
        if auto_hide_threshold is not None:
            if isinstance(auto_hide_threshold, bool) or not isinstance(auto_hide_threshold, int) \
                    or not 0 <= auto_hide_threshold <= MAX_THRESHOLD:
                raise ValueError(f"O limite de denúncias deve estar entre 0 e {MAX_THRESHOLD}.")
            self.cfg.auto_hide_threshold = auto_hide_threshold
        if accept_reports is not None:
            self.cfg.accept_reports = bool(accept_reports)
        if share_reports is not None:
            self.cfg.share_reports = bool(share_reports)
        with self._lock:
            self._touch()
        self.save()

    # ----------------------------------------------------------------- autores

    def learn(self, h, author_id):
        """Guarda de quem é `h` (do catálogo) para a ocultação por autor funcionar só pelo hash."""
        if not is_content_hash(h) or not is_uuid(author_id):
            return
        with self._lock:
            if self._authors.get(h) == author_id:
                return
            if len(self._authors) >= self.cfg.max_authors_cache:
                for old in list(self._authors)[: self.cfg.max_authors_cache // 10 + 1]:
                    del self._authors[old]
            self._authors[h] = author_id

    def learn_entries(self, entries):
        for entry in entries:
            self.learn(entry.get("hash"), entry.get("author_id"))

    def author_of(self, h):
        with self._lock:
            return self._authors.get(h)

    # ---------------------------------------------------------------- denúncias

    def _insert_locked(self, report):
        """Insere já validada. Retorna new | updated | duplicate | stale | rejected."""
        target, rid = report["target"], reporter_id_of(report)
        recs = self._reports.get(target)
        existing = recs.get(rid) if recs else None
        if existing is not None:
            old, new = report_order(existing), report_order(report)
            if new == old:
                return "duplicate"
            if new < old:
                return "stale"
            recs[rid] = report
            return "updated"
        privileged = rid == self.own_reporter_id or rid in self._trusted
        if not privileged:
            if self._by_reporter.get(rid, 0) >= self.cfg.max_per_reporter:
                return "rejected"
            if recs is not None and len(recs) >= self.cfg.max_per_target:
                return "rejected"
        if self._total >= self.cfg.max_reports:
            if not privileged or not self._evict_one_locked():
                return "rejected"
        self._reports.setdefault(target, {})[rid] = report
        self._by_reporter[rid] = self._by_reporter.get(rid, 0) + 1
        self._total += 1
        return "new"

    def _evict_one_locked(self):
        """Abre espaço apagando a denúncia mais antiga de quem não é você nem moderador de confiança."""
        oldest = None
        for target, recs in self._reports.items():
            for rid, rep in recs.items():
                if rid == self.own_reporter_id or rid in self._trusted:
                    continue
                if oldest is None or report_order(rep) < oldest[0]:
                    oldest = (report_order(rep), target, rid)
        if oldest is None:
            return False
        self._remove_locked(oldest[1], oldest[2])
        return True

    def _remove_locked(self, target, rid):
        recs = self._reports.get(target)
        if recs is None or rid not in recs:
            return
        del recs[rid]
        if not recs:
            del self._reports[target]
        self._by_reporter[rid] = self._by_reporter.get(rid, 1) - 1
        if self._by_reporter[rid] <= 0:
            del self._by_reporter[rid]
        self._total -= 1

    def add_report(self, report, *, persist=False, validated=False):
        """
        Valida (inclusive a assinatura) e registra uma denúncia. Retorna
        "new" | "updated" | "duplicate" | "stale" | "rejected". Levanta ShareError se inválida.
        `validated=True`: o chamador já passou por `validate_report` (evita conferir a assinatura de novo).
        `persist=True` grava o arquivo na hora (senão o nó grava em segundo plano).
        """
        clean = report if validated else validate_report(
            report, now=self._now(), ttl=self.cfg.report_ttl)
        with self._lock:
            status = self._insert_locked(clean)
            if status in ("new", "updated"):
                self._touch()
        if persist and status in ("new", "updated"):
            self.save()
        return status

    def report_summary(self, h):
        """None se ninguém denunciou; senão {count, reasons: {motivo: n}, trusted, mine}."""
        with self._lock:
            recs = self._reports.get(h)
            if not recs:
                return None
            reasons, trusted, mine, count = {}, False, False, 0
            for rid, rep in recs.items():
                if rep["reason"] == WITHDRAWN:
                    continue
                count += 1
                reasons[rep["reason"]] = reasons.get(rep["reason"], 0) + 1
                trusted = trusted or rid in self._trusted
                mine = mine or rid == self.own_reporter_id
            if not count:
                return None
            return {"count": count, "reasons": reasons, "trusted": trusted, "mine": mine}

    def reports_for(self, h):
        """Denúncias ativas contra `h`, mais novas primeiro (notas são texto da rede)."""
        with self._lock:
            recs = self._reports.get(h) or {}
            rows = [{
                "reporter_id": rid, "short_id": rid[:12], "reason": rep["reason"],
                "note": rep["note"], "timestamp": rep["timestamp"],
                "trusted": rid in self._trusted, "mine": rid == self.own_reporter_id,
            } for rid, rep in recs.items() if rep["reason"] != WITHDRAWN]
        rows.sort(key=lambda r: r["timestamp"], reverse=True)
        return rows

    def own_record(self, h):
        """A denúncia mais recente que ESTE usuário assinou contra `h` (inclusive a retirada), ou None."""
        with self._lock:
            rep = (self._reports.get(h) or {}).get(self.own_reporter_id)
            return dict(rep) if rep else None

    def my_report(self, h):
        """Denúncia ativa deste usuário contra `h` (None se não houve ou foi retirada)."""
        rep = self.own_record(h)
        return rep if rep and rep["reason"] != WITHDRAWN else None

    def export_reports(self, limit=None):
        """Denúncias conhecidas (inclusive retiradas), mais novas primeiro — o que se repassa aos pares."""
        with self._lock:
            rows = [dict(r) for recs in self._reports.values() for r in recs.values()]
        rows.sort(key=report_order, reverse=True)
        return rows if limit is None else rows[:limit]

    def reports_for_targets(self, hashes):
        wanted = set(hashes)
        with self._lock:
            return [dict(r) for h in wanted for r in (self._reports.get(h) or {}).values()]

    # ---------------------------------------------------------------- ocultação

    def _hidden_reason_locked(self, h, author_id=None, ignore_shown=False):
        if h in self._hidden:
            return "manual"
        if not ignore_shown and h in self._shown:
            return None
        if author_id is None:
            author_id = self._authors.get(h)
        if author_id is not None and author_id == self.own_author_id:
            return None
        if author_id is not None and author_id in self._blocked_authors:
            return "author"
        recs = self._reports.get(h)
        if recs:
            active = [rid for rid, rep in recs.items() if rep["reason"] != WITHDRAWN]
            if any(rid in self._trusted for rid in active):
                return "trusted"
            threshold = self.cfg.auto_hide_threshold
            if threshold > 0 and len(active) >= threshold:
                return "reports"
        return None

    def hidden_reason(self, h, author_id=None):
        """None (visível) | "manual" | "author" | "trusted" | "reports"."""
        try:
            with self._lock:
                return self._hidden_reason_locked(h, author_id)
        except Exception:  # pragma: no cover - ocultar nunca pode derrubar a rede
            log.exception("hidden_reason falhou")
            return None

    def is_blocked(self, h, author_id=None):
        return self.hidden_reason(h, author_id) is not None

    def hide(self, h, note=""):
        if not is_content_hash(h):
            raise ShareError("Hash inválido.")
        with self._lock:
            if h not in self._hidden and len(self._hidden) >= self.cfg.max_hidden:
                raise ShareError("Há projetos ocultos demais; mostre alguns antes de ocultar mais.")
            self._hidden[h] = {"at": self._now(), "note": _clean_text(note, MAX_NOTE)}
            self._shown.pop(h, None)
            self._touch()
        self.save()

    def unhide(self, h):
        """
        Volta a mostrar `h`. Se ele continuar oculto por outro motivo (autor bloqueado,
        denúncias), vira "mostrar mesmo assim" para este projeto. Retorna True se algo mudou.
        """
        if not is_content_hash(h):
            raise ShareError("Hash inválido.")
        with self._lock:
            was_hidden = self._hidden.pop(h, None) is not None
            still_hidden = self._hidden_reason_locked(h, ignore_shown=True) is not None
            newly_shown = still_hidden and h not in self._shown
            if newly_shown:
                self._shown[h] = self._now()
            changed = was_hidden or newly_shown
            if changed:
                self._touch()
        if changed:
            self.save()
        return changed

    def block_author(self, author_id, note=""):
        if not is_uuid(author_id):
            raise ShareError("Identificador de autor inválido.")
        with self._lock:
            if author_id == self.own_author_id:
                raise ShareError("Você não pode bloquear a si mesmo.")
            if author_id not in self._blocked_authors \
                    and len(self._blocked_authors) >= self.cfg.max_blocked_authors:
                raise ShareError("Autores bloqueados demais.")
            self._blocked_authors[author_id] = {"at": self._now(), "note": _clean_text(note, MAX_NOTE)}
            self._touch()
        self.save()

    def unblock_author(self, author_id):
        with self._lock:
            removed = self._blocked_authors.pop(author_id, None) is not None
            if removed:
                self._touch()
        if removed:
            self.save()
        return removed

    def is_author_blocked(self, author_id):
        with self._lock:
            return author_id in self._blocked_authors

    def hidden_items(self):
        """[{hash, note, at}] ocultos manualmente, mais novos primeiro."""
        with self._lock:
            rows = [dict(v, hash=h) for h, v in self._hidden.items()]
        return sorted(rows, key=lambda r: r["at"], reverse=True)

    def blocked_authors(self):
        with self._lock:
            rows = [dict(v, author_id=a) for a, v in self._blocked_authors.items()]
        return sorted(rows, key=lambda r: r["at"], reverse=True)

    # --------------------------------------------------- moderadores e pares

    def trust(self, node_id, label=""):
        if not _is_node_id(node_id):
            raise ShareError("Identificador de usuário inválido (64 caracteres hexadecimais).")
        with self._lock:
            if node_id not in self._trusted and len(self._trusted) >= self.cfg.max_trusted:
                raise ShareError("Moderadores de confiança demais.")
            self._trusted[node_id] = {"at": self._now(), "label": _clean_text(label, 60)}
            self._touch()
        self.save()

    def untrust(self, node_id):
        with self._lock:
            removed = self._trusted.pop(node_id, None) is not None
            if removed:
                self._touch()
        if removed:
            self.save()
        return removed

    def trusted_moderators(self):
        with self._lock:
            rows = [dict(v, node_id=n) for n, v in self._trusted.items()]
        return sorted(rows, key=lambda r: r["at"])

    def mark_distrusted(self, peer_id, why=""):
        """Par flagrado mentindo no catálogo: suas alegações passam a ser ignoradas, também depois de reiniciar."""
        if not _is_node_id(peer_id):
            return
        with self._lock:
            if peer_id not in self._distrusted and len(self._distrusted) >= self.cfg.max_distrusted:
                return
            self._distrusted[peer_id] = {"at": self._now(), "why": _clean_text(why, MAX_NOTE)}
            self._touch()
        self.save()

    def forgive_peer(self, peer_id):
        with self._lock:
            removed = self._distrusted.pop(peer_id, None) is not None
            if removed:
                self._touch()
        if removed:
            self.save()
        return removed

    def is_distrusted(self, peer_id):
        with self._lock:
            return peer_id in self._distrusted

    def distrusted_peers(self):
        with self._lock:
            rows = [dict(v, node_id=n) for n, v in self._distrusted.items()]
        return sorted(rows, key=lambda r: r["at"], reverse=True)

    # ------------------------------------------------------------- manutenção

    def prune(self):
        with self._lock:
            n = self._prune_locked()
            if n:
                self._dirty = True
            return n

    def _prune_locked(self):
        cutoff = self._now() - self.cfg.report_ttl
        drop = [(t, rid) for t, recs in self._reports.items() for rid, rep in recs.items()
                if _parse_ts(rep["timestamp"]) < cutoff]
        for target, rid in drop:
            self._remove_locked(target, rid)
        return len(drop)

    def stats(self):
        with self._lock:
            return {"reports": self._total, "targets": len(self._reports),
                    "hidden": len(self._hidden), "blocked_authors": len(self._blocked_authors),
                    "trusted": len(self._trusted), "distrusted_peers": len(self._distrusted)}


def _is_node_id(value):
    return isinstance(value, str) and len(value) == 64 and bool(_HEX_RE.match(value))


# --------------------------------------------------------------------------
# Protocolo
# --------------------------------------------------------------------------

class _ModPeer:
    def __init__(self, cfg):
        self.bucket = _Bucket(cfg.msgs_per_sec, cfg.msg_burst)
        self.violations = 0
        self.accepted = 0


class ModerationManager:
    """
    Parâmetros:
      state   ModerationState (dono da política em `state.cfg`)
      send    corrotina `send(peer_id, bytes) -> bool` (o nó fornece)
      emit    função `emit(dict)` para eventos (o nó fornece)

    Eventos: `reports_updated` {from, added, total} e `moderation_changed` {hashes, ...}
    (algum projeto passou a ficar oculto ou visível por causa de denúncias recebidas).
    """

    def __init__(self, state, send, emit):
        self.state = state
        self._send = send
        self._emit_cb = emit
        self._peers = {}
        self._tasks = set()
        self._ticker = None
        self._closed = False

    @property
    def cfg(self):
        return self.state.cfg

    # ---------------------------------------------------------------- ciclo

    def start(self):
        self._ticker = asyncio.get_running_loop().create_task(self._tick_loop())

    async def close(self):
        self._closed = True
        tasks = list(self._tasks)
        if self._ticker is not None:
            tasks.append(self._ticker)
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        try:
            self.state.save()
        except Exception:  # pragma: no cover
            log.exception("erro ao gravar a moderação")

    def _spawn(self, coro):
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _emit(self, event):
        try:
            self._emit_cb(event)
        except Exception:  # pragma: no cover
            log.exception("erro ao emitir evento")

    async def _run_blocking(self, fn, *args):
        return await asyncio.get_running_loop().run_in_executor(None, fn, *args)

    governor = None      # ActivityGovernor do nó (definido por Node._startup); None = ritmo fixo

    async def _nap(self, seconds):
        if self.governor is not None:
            await self.governor.sleep(seconds)
        else:
            await asyncio.sleep(seconds)

    async def _tick_loop(self):
        last_prune = time.monotonic()
        try:
            while not self._closed:
                await self._nap(max(0.05, self.cfg.flush_interval))
                if time.monotonic() - last_prune >= self.cfg.prune_interval:
                    last_prune = time.monotonic()
                    self.state.prune()
                if self.state.dirty:
                    await self._run_blocking(self.state.save)
        except asyncio.CancelledError:
            pass

    # ----------------------------------------------------------------- pares

    def peer_connected(self, peer_id):
        if self._closed:
            return
        self._peers[peer_id] = _ModPeer(self.cfg)
        self._spawn(self._send_all(peer_id))

    def peer_disconnected(self, peer_id):
        self._peers.pop(peer_id, None)

    # ------------------------------------------------------------------ envio

    def _batches(self, reports):
        batch, size = [], 2
        for rep in reports:
            piece = len(json.dumps(rep, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1
            if batch and (len(batch) >= self.cfg.max_reports_per_msg
                          or size + piece > self.cfg.max_payload_bytes):
                yield batch
                batch, size = [], 2
            batch.append(rep)
            size += piece
        if batch:
            yield batch

    async def _send_reports(self, peer_ids, reports):
        first = True
        for batch in self._batches(reports):
            if not first and self.cfg.send_interval > 0:
                await asyncio.sleep(self.cfg.send_interval)   # não estoura o limite de taxa do receptor
            first = False
            payload = json.dumps({"type": "rep", "reports": batch}, ensure_ascii=False,
                                 separators=(",", ":")).encode("utf-8")
            for pid in peer_ids:
                try:
                    await self._send(pid, payload)
                except (ChannelError, OSError):
                    pass

    async def _send_all(self, peer_id):
        if not self.cfg.share_reports:
            return
        reports = await self._run_blocking(self.state.export_reports)
        await self._send_reports([peer_id], reports)

    async def announce(self, reports, exclude=None):
        """Repassa `reports` (já válidas) aos pares conectados, menos `exclude`."""
        if not self.cfg.share_reports or not reports:
            return
        targets = [p for p in self._peers if p != exclude]
        if targets:
            await self._send_reports(targets, list(reports))

    # --------------------------------------------------------------- recepção

    async def handle(self, peer_id, msg):
        """Trata uma mensagem `rep`. ChannelError derruba o par."""
        state = self._peers.get(peer_id)
        if state is None or self._closed or msg.get("type") != "rep":
            return
        if not self.cfg.accept_reports:
            return
        if not state.bucket.take():
            self._violation(peer_id, state, "excesso de mensagens de denúncia")
            return
        raw = msg.get("reports")
        if not isinstance(raw, list) or len(raw) > self.cfg.max_reports_per_msg:
            self._violation(peer_id, state, "lista de denúncias inválida")
            return
        budget = max(0, self.cfg.max_per_peer - state.accepted)
        result = await self._run_blocking(self._process, raw, budget)
        state.accepted += len(result["fresh"])
        if result["bad"]:
            self._violation(peer_id, state, f"{result['bad']} denúncia(s) inválida(s)")
        if result["fresh"]:
            self._emit({"type": "reports_updated", "from": peer_id,
                        "added": len(result["fresh"]), "total": self.state.stats()["reports"]})
            if result["flipped"]:
                self._emit({"type": "moderation_changed", "hashes": result["flipped"][:50]})
            await self.announce(result["fresh"], exclude=peer_id)

    def _process(self, raw, budget):
        """No executor: confere assinaturas e registra. {fresh, bad, flipped}."""
        fresh, bad, before = [], 0, {}
        for obj in raw:
            try:
                rep = validate_report(obj, now=self.state._now(), ttl=self.cfg.report_ttl)
            except ShareError:
                bad += 1
                continue
            target = rep["target"]
            if target not in before:
                before[target] = self.state.is_blocked(target)
            if len(fresh) >= budget:
                continue
            if self.state.add_report(rep, validated=True) in ("new", "updated"):
                fresh.append(rep)
        flipped = [t for t, was in before.items() if self.state.is_blocked(t) != was]
        return {"fresh": fresh, "bad": bad, "flipped": flipped}

    def _violation(self, peer_id, state, why):
        state.violations += 1
        log.debug("violação de moderação de %s: %s", peer_id[:12], why)
        if state.violations >= self.cfg.max_violations:
            raise ChannelError("Par enviou mensagens de denúncia indevidas demais.")
