"""
Avaliações assinadas (Fase 7).

Cada pessoa pode dar de 1 a 5 estrelas (e um comentário curto) a uma versão de
projeto, identificada pelo hash. A avaliação é um registro ASSINADO com a chave
Ed25519 do nó de quem avalia, repassado aos pares como as denúncias da Fase 6.

  Avaliação (`ucd_rating` v1)  assinatura sobre os bytes canônicos dos demais
                               campos, precedidos de `b"ucd-rating-v1\\n"`:

  {"schema":"ucd_rating","schema_version":1,"target":HASH,"stars":0..5,
   "comment":TEXTO(≤200),"timestamp":"AAAA-MM-DDTHH:MM:SSZ",
   "rater_key":HEX(32 bytes),"signature":HEX(64 bytes)}

  `stars` = 0 retira a avaliação anterior. Vale uma avaliação por (quem, alvo): a de
  maior (timestamp, assinatura) vence, igual em todos os nós. Quem avalia = `node_id`
  (SHA-256 de `rater_key`).

  RatingState     dados puros e thread-safe (sem Qt/asyncio); persiste em `ratings.json`.
  RatingManager   protocolo `rat` (mensagem {"type":"rat","ratings":[R,...]}, ≤ 64 por
                  mensagem e ≤ 40 KiB), roda no loop do nó (sharing/node.py).

Modelo de confiança (importante):
  - A assinatura prova a CHAVE, não a pessoa. Quem cria chaves à vontade (Sybil) fabrica
    "usuários diferentes" e pode inflar ou derrubar a média. Por isso o resumo traz
    também a média só dos avaliadores de CONFIANÇA escolhidos pelo usuário (os mesmos
    moderadores da Fase 6) e uma nota suavizada (`score`) que não deixa 1 voto decidir.
  - O autor não avalia o próprio projeto: a avaliação cuja chave gera o mesmo `author_id`
    do pacote é ignorada na média (e contada em `self_excluded`).
  - Avaliações nunca mudam um pacote nem apagam nada; comentários são TEXTO PURO.
"""

import asyncio
import json
import logging
import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass

from sharing import package as pkg
from sharing.errors import ShareError
from sharing.identity import author_uuid_from_public_bytes, node_id_from_public_bytes, verify_signature
from sharing.ids import is_content_hash
from sharing.moderation import MAX_CLOCK_SKEW, _clean_text, _parse_ts, utc_string
from sharing.secure_channel import ChannelError
from sharing.transfer import _Bucket

log = logging.getLogger("ucd.sharing.ratings")

RATING_KINDS = frozenset({"rat"})
STATE_FILENAME = "ratings.json"
STATE_FILE_VERSION = 1
RATING_SCHEMA = "ucd_rating"
RATING_VERSION = 1
SIGN_PREFIX = b"ucd-rating-v1\n"
MAX_COMMENT = 200
WITHDRAWN_STARS = 0

_RATING_FIELDS = frozenset({
    "schema", "schema_version", "target", "stars", "comment", "timestamp",
    "rater_key", "signature",
})
_HEX_RE = re.compile(r"^[0-9a-f]+$")


@dataclass
class RatingConfig:
    accept_ratings: bool = True       # receber avaliações dos pares
    share_ratings: bool = True        # repassar as que conheço
    max_ratings: int = 20000
    max_per_rater: int = 500
    max_per_target: int = 500
    rating_ttl: float = 365 * 24 * 3600.0
    max_per_msg: int = 64
    max_payload_bytes: int = 40 * 1024
    max_per_peer: int = 20000
    msgs_per_sec: float = 20.0
    msg_burst: int = 50
    send_interval: float = 0.06
    max_violations: int = 30
    flush_interval: float = 5.0
    prune_interval: float = 300.0
    prior_mean: float = 3.0           # nota suavizada: (soma + prior_mean*prior_weight) / (n + prior_weight)
    prior_weight: float = 3.0


_POLICY_FIELDS = ("accept_ratings", "share_ratings")


# --------------------------------------------------------------------------
# Registro assinado
# --------------------------------------------------------------------------

def _signed_bytes(rating):
    body = {k: v for k, v in rating.items() if k != "signature"}
    return SIGN_PREFIX + pkg.canonical_bytes(body)


def rater_id_of(rating):
    """node_id de quem assinou."""
    return node_id_from_public_bytes(bytes.fromhex(rating["rater_key"]))


def rater_author_uuid(rating):
    """author_id equivalente à chave de quem avaliou (para detectar autoavaliação)."""
    return author_uuid_from_public_bytes(bytes.fromhex(rating["rater_key"]))


def sign_rating(identity, target, stars, comment="", now=None):
    """Cria e assina uma avaliação (stars 1–5) ou a retirada (stars 0). Levanta ShareError."""
    if not is_content_hash(target):
        raise ShareError("Hash do projeto avaliado inválido.")
    if isinstance(stars, bool) or not isinstance(stars, int) or not 0 <= stars <= 5:
        raise ShareError("A nota deve ser um número inteiro de 1 a 5.")
    rating = {
        "schema": RATING_SCHEMA,
        "schema_version": RATING_VERSION,
        "target": target,
        "stars": stars,
        "comment": _clean_text(comment, MAX_COMMENT) if stars else "",
        "timestamp": utc_string(now),
        "rater_key": identity.public_bytes.hex(),
    }
    rating["signature"] = identity.sign(_signed_bytes(rating)).hex()
    return rating


def validate_rating(obj, *, now=None, ttl=None, verify=True):
    """Confere uma avaliação da rede/disco; devolve cópia só com os campos conhecidos. Levanta ShareError."""
    if not isinstance(obj, dict) or set(obj) != _RATING_FIELDS:
        raise ShareError("Avaliação malformada.")
    if obj["schema"] != RATING_SCHEMA or obj["schema_version"] != RATING_VERSION \
            or isinstance(obj["schema_version"], bool):
        raise ShareError("Esquema de avaliação desconhecido.")
    if not is_content_hash(obj["target"]):
        raise ShareError("Hash do projeto avaliado inválido.")
    stars = obj["stars"]
    if isinstance(stars, bool) or not isinstance(stars, int) or not 0 <= stars <= 5:
        raise ShareError("Nota inválida.")
    comment = obj["comment"]
    if not isinstance(comment, str) or comment != _clean_text(comment, MAX_COMMENT) \
            or (stars == 0 and comment):
        raise ShareError("Comentário da avaliação inválido.")
    try:
        when = _parse_ts(obj["timestamp"])
    except ShareError:
        raise ShareError("Data da avaliação inválida.")
    if now is not None:
        if when > now + MAX_CLOCK_SKEW:
            raise ShareError("Avaliação com data no futuro.")
        if ttl is not None and when < now - ttl:
            raise ShareError("Avaliação expirada.")
    key, sig = obj["rater_key"], obj["signature"]
    if not (isinstance(key, str) and len(key) == 64 and _HEX_RE.match(key)):
        raise ShareError("Chave do avaliador inválida.")
    if not (isinstance(sig, str) and len(sig) == 128 and _HEX_RE.match(sig)):
        raise ShareError("Assinatura da avaliação inválida.")
    rating = {k: obj[k] for k in _RATING_FIELDS}
    if verify and not verify_signature(bytes.fromhex(key), bytes.fromhex(sig), _signed_bytes(rating)):
        raise ShareError("Assinatura da avaliação não confere.")
    return rating


def rating_time(rating):
    return _parse_ts(rating["timestamp"])


def rating_order(rating):
    """Ordem total e igual em todos os nós: a maior vence (data, assinatura)."""
    return (rating["timestamp"], rating["signature"])


# --------------------------------------------------------------------------
# Estado
# --------------------------------------------------------------------------

class RatingState:
    """
    Avaliações conhecidas. Thread-safe.

    `author_of(h)` (opcional): autor conhecido de `h` — para ignorar autoavaliações.
    `trusted_ids()` (opcional): node_ids de confiança — para a média dos confiáveis.
    """

    def __init__(self, path=None, config=None, *, own_rater_id=None, author_of=None, trusted_ids=None):
        self.path = path
        self.cfg = config or RatingConfig()
        self.own_rater_id = own_rater_id
        self.author_of = author_of
        self.trusted_ids = trusted_ids
        self._now = time.time
        self._lock = threading.RLock()
        self._save_lock = threading.Lock()
        self._dirty = False
        self._ratings = {}               # alvo -> {rater_id: avaliação}
        self._by_rater = {}
        self._total = 0
        self.load()

    def set_identity(self, rater_id):
        with self._lock:
            self.own_rater_id = rater_id

    @property
    def dirty(self):
        return self._dirty

    # ------------------------------------------------------ persistência

    def load(self):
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
            self._ratings, self._by_rater, self._total, self._dirty = {}, {}, 0, False
            if raw is None:
                return
            settings = raw.get("settings")
            if isinstance(settings, dict):
                for key in _POLICY_FIELDS:
                    if isinstance(settings.get(key), bool):
                        setattr(self.cfg, key, settings[key])
            items = raw.get("ratings")
            if isinstance(items, list):
                for item in items:
                    try:
                        self._insert_locked(validate_rating(item, verify=False))
                    except ShareError:
                        continue
            self._prune_locked()

    def save(self):
        if not self.path:
            return False
        with self._save_lock:
            with self._lock:
                payload = {
                    "version": STATE_FILE_VERSION,
                    "settings": {k: getattr(self.cfg, k) for k in _POLICY_FIELDS},
                    "ratings": [r for recs in self._ratings.values() for r in recs.values()],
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

    def update_policy(self, *, accept_ratings=None, share_ratings=None):
        if accept_ratings is not None:
            self.cfg.accept_ratings = bool(accept_ratings)
        if share_ratings is not None:
            self.cfg.share_ratings = bool(share_ratings)
        with self._lock:
            self._dirty = True
        self.save()

    # --------------------------------------------------------- registros

    def _is_privileged(self, rid):
        if rid == self.own_rater_id:
            return True
        try:
            return rid in (self.trusted_ids() if self.trusted_ids else ())
        except Exception:  # pragma: no cover
            return False

    def _insert_locked(self, rating):
        """Retorna new | updated | duplicate | stale | rejected."""
        target, rid = rating["target"], rater_id_of(rating)
        recs = self._ratings.get(target)
        existing = recs.get(rid) if recs else None
        if existing is not None:
            old, new = rating_order(existing), rating_order(rating)
            if new == old:
                return "duplicate"
            if new < old:
                return "stale"
            recs[rid] = rating
            return "updated"
        privileged = self._is_privileged(rid)
        if not privileged:
            if self._by_rater.get(rid, 0) >= self.cfg.max_per_rater:
                return "rejected"
            if recs is not None and len(recs) >= self.cfg.max_per_target:
                return "rejected"
        if self._total >= self.cfg.max_ratings:
            if not privileged or not self._evict_one_locked():
                return "rejected"
        self._ratings.setdefault(target, {})[rid] = rating
        self._by_rater[rid] = self._by_rater.get(rid, 0) + 1
        self._total += 1
        return "new"

    def _evict_one_locked(self):
        oldest = None
        for target, recs in self._ratings.items():
            for rid, rat in recs.items():
                if self._is_privileged(rid):
                    continue
                if oldest is None or rating_order(rat) < oldest[0]:
                    oldest = (rating_order(rat), target, rid)
        if oldest is None:
            return False
        self._remove_locked(oldest[1], oldest[2])
        return True

    def _remove_locked(self, target, rid):
        recs = self._ratings.get(target)
        if recs is None or rid not in recs:
            return
        del recs[rid]
        if not recs:
            del self._ratings[target]
        self._by_rater[rid] = self._by_rater.get(rid, 1) - 1
        if self._by_rater[rid] <= 0:
            del self._by_rater[rid]
        self._total -= 1

    def add_rating(self, rating, *, persist=False, validated=False):
        """Valida (inclusive a assinatura) e registra. Retorna new|updated|duplicate|stale|rejected."""
        clean = rating if validated else validate_rating(rating, now=self._now(), ttl=self.cfg.rating_ttl)
        with self._lock:
            status = self._insert_locked(clean)
            if status in ("new", "updated"):
                self._dirty = True
        if persist and status in ("new", "updated"):
            self.save()
        return status

    def own_record(self, h):
        """A avaliação mais recente deste usuário para `h` (inclusive retirada) ou None."""
        with self._lock:
            rat = (self._ratings.get(h) or {}).get(self.own_rater_id)
            return dict(rat) if rat else None

    def my_rating(self, h):
        rat = self.own_record(h)
        return rat if rat and rat["stars"] > 0 else None

    def _author(self, h):
        try:
            return self.author_of(h) if self.author_of else None
        except Exception:  # pragma: no cover
            return None

    def _active(self, h):
        """[(rater_id, avaliação)] ativas de `h` (sem retiradas), e quantas autoavaliações saíram."""
        author = self._author(h)
        with self._lock:
            recs = dict(self._ratings.get(h) or {})
        rows, self_excluded = [], 0
        for rid, rat in recs.items():
            if rat["stars"] == WITHDRAWN_STARS:
                continue
            if author is not None and rater_author_uuid(rat) == author:
                self_excluded += 1
                continue
            rows.append((rid, rat))
        return rows, self_excluded

    def summary(self, h):
        """
        None se não há avaliações válidas; senão
        {count, average, score, histogram{1..5}, trusted_count, trusted_average, mine, self_excluded}.
        `average` = média simples; `score` = nota suavizada (veja RatingConfig.prior_*).
        """
        rows, self_excluded = self._active(h)
        if not rows:
            return None
        try:
            trusted = set(self.trusted_ids()) if self.trusted_ids else set()
        except Exception:  # pragma: no cover
            trusted = set()
        stars = [r["stars"] for _, r in rows]
        t_stars = [r["stars"] for rid, r in rows if rid in trusted]
        hist = {n: stars.count(n) for n in range(1, 6)}
        count, total = len(stars), sum(stars)
        mine = next((r["stars"] for rid, r in rows if rid == self.own_rater_id), None)
        prior_w = self.cfg.prior_weight
        return {
            "count": count,
            "average": round(total / count, 2),
            "score": round((total + self.cfg.prior_mean * prior_w) / (count + prior_w), 2),
            "histogram": hist,
            "trusted_count": len(t_stars),
            "trusted_average": round(sum(t_stars) / len(t_stars), 2) if t_stars else None,
            "mine": mine,
            "self_excluded": self_excluded,
        }

    def ratings_for(self, h):
        """Avaliações ativas de `h`, mais novas primeiro (comentários são texto da rede)."""
        rows, _ = self._active(h)
        try:
            trusted = set(self.trusted_ids()) if self.trusted_ids else set()
        except Exception:  # pragma: no cover
            trusted = set()
        out = [{
            "rater_id": rid, "short_id": rid[:12], "stars": r["stars"], "comment": r["comment"],
            "timestamp": r["timestamp"], "trusted": rid in trusted, "mine": rid == self.own_rater_id,
        } for rid, r in rows]
        out.sort(key=lambda r: r["timestamp"], reverse=True)
        return out

    def export_ratings(self, limit=None):
        with self._lock:
            rows = [dict(r) for recs in self._ratings.values() for r in recs.values()]
        rows.sort(key=rating_order, reverse=True)
        return rows if limit is None else rows[:limit]

    # ------------------------------------------------------- manutenção

    def prune(self):
        with self._lock:
            n = self._prune_locked()
            if n:
                self._dirty = True
            return n

    def _prune_locked(self):
        cutoff = self._now() - self.cfg.rating_ttl
        drop = [(t, rid) for t, recs in self._ratings.items() for rid, r in recs.items()
                if _parse_ts(r["timestamp"]) < cutoff]
        for target, rid in drop:
            self._remove_locked(target, rid)
        return len(drop)

    def stats(self):
        with self._lock:
            return {"ratings": self._total, "targets": len(self._ratings)}


# --------------------------------------------------------------------------
# Protocolo
# --------------------------------------------------------------------------

class _RatPeer:
    def __init__(self, cfg):
        self.bucket = _Bucket(cfg.msgs_per_sec, cfg.msg_burst)
        self.violations = 0
        self.accepted = 0


class RatingManager:
    """
    Parâmetros: state (RatingState), send (corrotina `send(peer_id, bytes) -> bool`), emit (função).
    Evento: `ratings_updated` {from, added, total, hashes}.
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
            log.exception("erro ao gravar as avaliações")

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

    def peer_connected(self, peer_id):
        if self._closed:
            return
        self._peers[peer_id] = _RatPeer(self.cfg)
        self._spawn(self._send_all(peer_id))

    def peer_disconnected(self, peer_id):
        self._peers.pop(peer_id, None)

    def _batches(self, ratings):
        batch, size = [], 2
        for rat in ratings:
            piece = len(json.dumps(rat, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1
            if batch and (len(batch) >= self.cfg.max_per_msg or size + piece > self.cfg.max_payload_bytes):
                yield batch
                batch, size = [], 2
            batch.append(rat)
            size += piece
        if batch:
            yield batch

    async def _send_ratings(self, peer_ids, ratings):
        first = True
        for batch in self._batches(ratings):
            if not first and self.cfg.send_interval > 0:
                await asyncio.sleep(self.cfg.send_interval)
            first = False
            payload = json.dumps({"type": "rat", "ratings": batch}, ensure_ascii=False,
                                 separators=(",", ":")).encode("utf-8")
            for pid in peer_ids:
                try:
                    await self._send(pid, payload)
                except (ChannelError, OSError):
                    pass

    async def _send_all(self, peer_id):
        if not self.cfg.share_ratings:
            return
        ratings = await self._run_blocking(self.state.export_ratings)
        await self._send_ratings([peer_id], ratings)

    async def announce(self, ratings, exclude=None):
        if not self.cfg.share_ratings or not ratings:
            return
        targets = [p for p in self._peers if p != exclude]
        if targets:
            await self._send_ratings(targets, list(ratings))

    async def handle(self, peer_id, msg):
        """Trata uma mensagem `rat`. ChannelError derruba o par."""
        state = self._peers.get(peer_id)
        if state is None or self._closed or msg.get("type") != "rat":
            return
        if not self.cfg.accept_ratings:
            return
        if not state.bucket.take():
            self._violation(peer_id, state, "excesso de mensagens de avaliação")
            return
        raw = msg.get("ratings")
        if not isinstance(raw, list) or len(raw) > self.cfg.max_per_msg:
            self._violation(peer_id, state, "lista de avaliações inválida")
            return
        budget = max(0, self.cfg.max_per_peer - state.accepted)
        result = await self._run_blocking(self._process, raw, budget)
        state.accepted += len(result["fresh"])
        if result["bad"]:
            self._violation(peer_id, state, f"{result['bad']} avaliação(ões) inválida(s)")
        if result["fresh"]:
            self._emit({"type": "ratings_updated", "from": peer_id, "added": len(result["fresh"]),
                        "total": self.state.stats()["ratings"],
                        "hashes": sorted({r["target"] for r in result["fresh"]})[:50]})
            await self.announce(result["fresh"], exclude=peer_id)

    def _process(self, raw, budget):
        fresh, bad = [], 0
        for obj in raw:
            try:
                rat = validate_rating(obj, now=self.state._now(), ttl=self.cfg.rating_ttl)
            except ShareError:
                bad += 1
                continue
            if len(fresh) >= budget:
                continue
            if self.state.add_rating(rat, validated=True) in ("new", "updated"):
                fresh.append(rat)
        return {"fresh": fresh, "bad": bad}

    def _violation(self, peer_id, state, why):
        state.violations += 1
        log.debug("violação de avaliações de %s: %s", peer_id[:12], why)
        if state.violations >= self.cfg.max_violations:
            raise ChannelError("Par enviou mensagens de avaliação indevidas demais.")
