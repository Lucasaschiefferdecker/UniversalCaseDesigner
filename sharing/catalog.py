"""
Catálogo e busca (Fase 4).

Responde "o que existe na rede?" SEM baixar nada: cada nó anuncia, além dos
hashes (Fase 3), os metadados leves dos pacotes que guarda (título, marca,
modelo, tags, versão, autor, tamanho). Cada nó junta o que ouviu num índice
local e a busca roda inteira nesse índice (rápida e funciona sem rede).

Duas partes:

  CatalogIndex    dados puros e thread-safe (sem asyncio, sem Qt): entradas
                  locais (vêm do `ContentStore`, VERIFICADAS) + entradas
                  conhecidas de outros pares (ALEGAÇÕES, não verificadas),
                  busca, filtros, histórico por projeto e persistência em
                  `<store>/known_catalog.json`. Dá para usar sem nó algum.
  CatalogManager  protocolo: anuncia as entradas locais e recebe as dos
                  pares. Roda no loop asyncio do nó (sharing/node.py).

Mensagem (JSON dentro do canal cifrado; quadro ≤ 64 KiB):

  cat  {"type":"cat","entries":[E,...]}      (≤ 128 entradas e ≤ 40 KiB por msg)
  E =  {"hash","project_id","version_id","parent_version","relation",
        "author_id","timestamp","title","brand","model","tags":[...],"size"}

Modelo de confiança (importante):
  - O hash prova os BYTES de um pacote, não os metadados que um par alega
    sobre ele. Por isso uma entrada vinda da rede é só uma alegação
    (`verified: False`) até o pacote ser baixado e validado.
  - Ao baixar, a alegação é comparada com o que o pacote realmente diz. Se
    diferir, quem alegou é marcado como mentiroso NESTA execução: suas
    entradas somem e seus próximos anúncios de catálogo são ignorados
    (os pacotes dele continuam servíveis: a transferência é verificada por
    hash). Punição permanente/denúncia é da Fase 6.
  - Duas alegações diferentes para o mesmo hash: vale a primeira que tiver
    um par conectado por trás; a entrada fica `disputed: True`.
  - Existência ≠ disponibilidade: uma entrada conhecida sem nenhum par
    servindo aparece como `unavailable` (e continua pesquisável).
  - Textos vêm da rede: a interface deve exibi-los como TEXTO PURO.

Só dados circulam; nada recebido é executado. Limites (CatalogConfig):
entradas por par, total conhecido, validade das alegações antigas, taxa de
mensagens por par e violações toleradas antes de derrubar a conexão.
"""

import asyncio
import functools
import json
import logging
import os
import re
import tempfile
import threading
import time
import unicodedata
from dataclasses import dataclass

from sharing.errors import ShareError
from sharing.ids import is_content_hash, is_uuid
from sharing.package import MAX_PACKAGE_BYTES, MAX_TAGS, RELATIONS
from sharing.secure_channel import ChannelError
from sharing.transfer import _Bucket

log = logging.getLogger("ucd.sharing.catalog")

CATALOG_KINDS = frozenset({"cat"})
KNOWN_FILENAME = "known_catalog.json"
KNOWN_FILE_VERSION = 1

ENTRY_FIELDS = (
    "hash", "project_id", "version_id", "parent_version", "relation",
    "author_id", "timestamp", "title", "brand", "model", "tags", "size",
)
_TEXT_LIMITS = {"title": 120, "brand": 80, "model": 80}
_TAG_LIMIT = 40
MAX_QUERY_TOKENS = 8


@dataclass
class CatalogConfig:
    """Limites e interruptores do catálogo. Podem ser alterados em tempo de execução."""
    share_catalog: bool = True        # anunciar o catálogo local aos pares
    accept_catalog: bool = True       # aceitar catálogos anunciados por pares
    persist: bool = True              # guardar o que se conhece em known_catalog.json
    max_entries_per_msg: int = 128
    max_payload_bytes: int = 40 * 1024
    max_per_peer: int = 5000          # alegações aceitas de um mesmo par
    max_known: int = 20000            # alegações lembradas no total
    known_ttl: float = 14 * 24 * 3600.0   # alegação sem par por trás expira
    flush_interval: float = 5.0
    prune_interval: float = 300.0
    msgs_per_sec: float = 20.0
    msg_burst: int = 50
    max_violations: int = 30
    max_query_length: int = 200


# --------------------------------------------------------------------------
# Entradas
# --------------------------------------------------------------------------

def entry_from_meta(h, meta, size):
    """Entrada a partir do catálogo local do `ContentStore` (confiável, já validado)."""
    return {
        "hash": h,
        "project_id": meta.get("project_id"),
        "version_id": meta.get("version_id"),
        "parent_version": meta.get("parent_version"),
        "relation": meta.get("relation"),
        "author_id": meta.get("author_id"),
        "timestamp": meta.get("timestamp") or "",
        "title": meta.get("title") or "",
        "brand": meta.get("brand") or "",
        "model": meta.get("model") or "",
        "tags": list(meta.get("tags") or []),
        "size": int(size or 0),
    }


def validate_entry(obj):
    """
    Valida uma entrada vinda da rede. Devolve uma cópia normalizada (só os
    campos conhecidos; campos extras são ignorados por compatibilidade
    futura). Levanta ShareError.
    """
    if not isinstance(obj, dict):
        raise ShareError("Entrada de catálogo inválida.")
    out = {}
    for key in ENTRY_FIELDS:
        if key not in obj:
            raise ShareError(f"Entrada de catálogo sem o campo {key}.")
        out[key] = obj[key]
    if not is_content_hash(out["hash"]):
        raise ShareError("Hash inválido na entrada.")
    for key in ("project_id", "version_id", "author_id"):
        if not is_uuid(out[key]):
            raise ShareError(f"Campo {key} inválido na entrada.")
    parent = out["parent_version"]
    if parent is not None and not is_uuid(parent):
        raise ShareError("parent_version inválido na entrada.")
    if out["relation"] not in RELATIONS:
        raise ShareError("relation inválido na entrada.")
    if (out["relation"] == "original") != (parent is None):
        raise ShareError("Combinação relation/parent_version inconsistente.")
    if parent == out["version_id"]:
        raise ShareError("Uma versão não pode ser pai de si mesma.")
    try:
        time.strptime(out["timestamp"], "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        raise ShareError("timestamp inválido na entrada.")
    for key, limit in _TEXT_LIMITS.items():
        if not isinstance(out[key], str) or len(out[key]) > limit:
            raise ShareError(f"Campo {key} inválido ou grande demais.")
    tags = out["tags"]
    if (not isinstance(tags, list) or len(tags) > MAX_TAGS
            or not all(isinstance(t, str) and len(t) <= _TAG_LIMIT for t in tags)):
        raise ShareError("Campo tags inválido.")
    out["tags"] = list(tags)
    size = out["size"]
    if isinstance(size, bool) or not isinstance(size, int) or not (1 <= size <= MAX_PACKAGE_BYTES):
        raise ShareError("Campo size inválido.")
    return out


def _same_claim(a, b):
    return all(a[k] == b[k] for k in ENTRY_FIELDS)


# --------------------------------------------------------------------------
# Texto / busca
# --------------------------------------------------------------------------

@functools.lru_cache(maxsize=16384)
def _fold(text):
    """Minúsculas e sem acentos: 'Câmera' -> 'camera'."""
    decomposed = unicodedata.normalize("NFKD", str(text or "").casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


_WORD_RE = re.compile(r"\w+", re.UNICODE)


@functools.lru_cache(maxsize=16384)
def _words(folded):
    return tuple(_WORD_RE.findall(folded))


def _tokens(query, max_length):
    return list(_words(_fold(str(query or "")[:max_length])))[:MAX_QUERY_TOKENS]


def _field_score(token, folded_field, weight):
    """0 = não casa; exato > prefixo > trecho."""
    words = _words(folded_field)
    if token in words:
        return weight * 3
    if any(w.startswith(token) for w in words):
        return weight * 2
    if len(token) >= 3 and token in folded_field:
        return weight
    return 0


def _match_score(tokens, entry):
    """Soma, por termo da consulta, a melhor pontuação entre os campos. 0 = não casa."""
    if not tokens:
        return 1
    fields = (
        (_fold(entry["title"]), 3),
        (_fold(entry["brand"]), 3),
        (_fold(entry["model"]), 3),
    ) + tuple((_fold(t), 2) for t in entry["tags"])
    total = 0
    for token in tokens:
        best = max((_field_score(token, f, w) for f, w in fields), default=0)
        if best == 0:
            return 0
        total += best
    return total


def _eq_fold(a, b):
    return _fold(a).strip() == _fold(b).strip()


def _check_hidden_mode(hidden):
    if hidden not in ("exclude", "include", "only"):
        raise ValueError("hidden inválido (exclude, include ou only).")


# --------------------------------------------------------------------------
# Índice
# --------------------------------------------------------------------------

class CatalogIndex:
    """
    Entradas locais (do `store`, verificadas) + alegações de pares (não
    verificadas). Thread-safe: a interface pode buscar enquanto a rede atualiza.
    """

    def __init__(self, store, path=None, config=None, is_blocked=None, moderation=None):
        self.store = store
        self.path = path if path is not None else os.path.join(store.root, KNOWN_FILENAME)
        self.cfg = config or CatalogConfig()
        self.is_blocked = is_blocked
        self.moderation = moderation          # Fase 6: ModerationState (ocultar, bloquear autor)
        self._now = time.time                 # trocável em testes
        self._lock = threading.RLock()
        self._save_lock = threading.Lock()
        self._remote = {}                     # hash -> {"entry", "last_seen", "disputed"}
        self._claimer = {}                    # hash -> peer_id conectado que alegou (só nesta execução)
        self._by_peer = {}                    # peer_id -> {hash}
        self._dirty = False
        self.load()

    # ------------------------------------------------------- persistência

    @property
    def dirty(self):
        return self._dirty

    def load(self):
        """Lê known_catalog.json. Arquivo ausente/corrompido -> índice vazio (nunca levanta)."""
        loaded = {}
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            entries = raw.get("entries") if isinstance(raw, dict) else None
            if isinstance(entries, dict):
                for h, rec in entries.items():
                    try:
                        entry = validate_entry(rec["entry"])
                        last_seen = float(rec["last_seen"])
                    except (ShareError, KeyError, TypeError, ValueError):
                        continue
                    if entry["hash"] != h or last_seen != last_seen:  # NaN
                        continue
                    loaded[h] = {"entry": entry, "last_seen": last_seen,
                                 "disputed": bool(rec.get("disputed", False))}
        except (OSError, ValueError, AttributeError):
            pass
        with self._lock:
            self._remote = loaded
            self._claimer.clear()
            self._by_peer.clear()
            self._dirty = False
            self._prune_locked()
            self._evict_locked()

    def save(self):
        """Grava known_catalog.json de forma atômica. Retorna True se gravou."""
        if not self.cfg.persist or not self.path:
            return False
        with self._save_lock:
            with self._lock:
                snapshot = {h: dict(rec) for h, rec in self._remote.items()}
                self._dirty = False
            payload = json.dumps(
                {"version": KNOWN_FILE_VERSION, "saved": self._now(), "entries": snapshot},
                ensure_ascii=False, separators=(",", ":"),
            ).encode("utf-8")
            try:
                os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
                fd, tmp = tempfile.mkstemp(dir=os.path.dirname(self.path) or ".",
                                           prefix=".tmp_", suffix=".part")
                try:
                    with os.fdopen(fd, "wb") as f:
                        f.write(payload)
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

    # ------------------------------------------------- alegações de pares

    def add_claims(self, peer_id, entries):
        """
        Registra entradas JÁ validadas alegadas por `peer_id`. Retorna
        {"added": novas, "updated": já conhecidas, "skipped": ignoradas}.
        Ignora: hashes que já temos localmente, bloqueados e o que passar do
        limite por par.
        """
        added = updated = skipped = 0
        now = self._now()
        mine = self.store.hashes()
        with self._lock:
            claimed = self._by_peer.setdefault(peer_id, set())
            for entry in entries:
                h = entry["hash"]
                if h in mine or self._blocked(h, entry["author_id"]):
                    skipped += 1
                    continue
                if h not in claimed and len(claimed) >= self.cfg.max_per_peer:
                    skipped += 1
                    continue
                rec = self._remote.get(h)
                if rec is None:
                    self._remote[h] = {"entry": entry, "last_seen": now, "disputed": False}
                    self._claimer[h] = peer_id
                    added += 1
                elif _same_claim(rec["entry"], entry):
                    rec["last_seen"] = now
                    self._claimer.setdefault(h, peer_id)
                    updated += 1
                elif h not in self._claimer:
                    # a alegação anterior não tem ninguém conectado por trás: esta a substitui
                    rec.update(entry=entry, last_seen=now, disputed=False)
                    self._claimer[h] = peer_id
                    updated += 1
                else:
                    if self._claimer[h] != peer_id:
                        rec["disputed"] = True
                    skipped += 1
                claimed.add(h)
            self._evict_locked()
            self._dirty = True
        return {"added": added, "updated": updated, "skipped": skipped}

    def peer_gone(self, peer_id):
        """O par desconectou: as alegações ficam (como 'indisponíveis'), sem par por trás."""
        now = self._now()
        with self._lock:
            for h in self._by_peer.pop(peer_id, set()):
                if self._claimer.get(h) == peer_id:
                    del self._claimer[h]
                    rec = self._remote.get(h)
                    if rec is not None:
                        rec["last_seen"] = now
            self._dirty = True

    def drop_peer_claims(self, peer_id):
        """Apaga todas as alegações feitas por `peer_id` (par flagrado mentindo)."""
        with self._lock:
            for h in self._by_peer.pop(peer_id, set()):
                if self._claimer.get(h) == peer_id:
                    del self._claimer[h]
                    self._remote.pop(h, None)
            self._dirty = True

    def reconcile_local(self, h):
        """
        Chamado quando `h` passou a existir localmente (baixado e verificado).
        Compara a alegação que tínhamos com o pacote real e a descarta (agora
        vale a entrada local). Retorna o peer_id de quem alegou algo
        DIFERENTE do verdadeiro, ou None.
        """
        with self._lock:
            rec = self._remote.pop(h, None)
            claimer = self._claimer.pop(h, None)
            if claimer is not None:
                self._by_peer.get(claimer, set()).discard(h)
            self._dirty = True
        if rec is None:
            return None
        truth = self._local_entry(h, require_tags=True)
        if truth is None or _same_claim(rec["entry"], truth):
            return None
        return claimer

    # ------------------------------------------------------ manutenção

    def prune(self):
        with self._lock:
            n = self._prune_locked()
            if n:
                self._dirty = True
            return n

    def _prune_locked(self):
        cutoff = self._now() - self.cfg.known_ttl
        drop = [h for h, rec in self._remote.items()
                if rec["last_seen"] < cutoff and h not in self._claimer]
        for h in drop:
            del self._remote[h]
        return len(drop)

    def _evict_locked(self):
        extra = len(self._remote) - self.cfg.max_known
        if extra <= 0:
            return
        # primeiro as sem par por trás, mais antigas primeiro
        order = sorted(self._remote, key=lambda h: (h in self._claimer, self._remote[h]["last_seen"]))
        for h in order[:extra]:
            del self._remote[h]
            claimer = self._claimer.pop(h, None)
            if claimer is not None:
                self._by_peer.get(claimer, set()).discard(h)

    def _hidden_reason(self, h, author_id=None):
        """None (visível) ou o motivo: manual/author/trusted/reports (moderação) ou policy (is_blocked)."""
        if self.moderation is not None:
            self.moderation.learn(h, author_id)
            reason = self.moderation.hidden_reason(h, author_id)
            if reason:
                return reason
        if self.is_blocked is None:
            return None
        try:
            return "policy" if self.is_blocked(h) else None
        except Exception:  # pragma: no cover
            log.exception("is_blocked falhou")
            return None

    def _blocked(self, h, author_id=None):
        return self._hidden_reason(h, author_id) is not None

    def is_entry_blocked(self, entry):
        """True se a entrada (com `hash` e `author_id`) está oculta por política local ou moderação."""
        return self._blocked(entry["hash"], entry.get("author_id"))

    # ------------------------------------------------------- consulta

    def _local_entry(self, h, require_tags=False):
        meta = self.store._catalog().get(h)
        size = self.store.size_of(h)
        if not isinstance(meta, dict) or not size:
            return None
        if require_tags and "tags" not in meta:
            return None  # catálogo antigo (fases 1–3): sem como comparar as tags
        return entry_from_meta(h, meta, size)

    def local_entries(self):
        """Entradas do que está neste disco (verificadas), mais novas primeiro."""
        out = []
        for meta in self.store.list_entries():
            h = meta["content_hash"]
            size = self.store.size_of(h)
            if size:
                out.append(entry_from_meta(h, meta, size))
        return out

    def _merged(self, hidden="exclude"):
        """
        [(entrada, verificada, disputada)]; o local vence o alegado.
        hidden: "exclude" (padrão: sem os ocultos), "include" (todos) ou "only" (só os ocultos).
        """
        merged = {}
        with self._lock:
            for h, rec in self._remote.items():
                merged[h] = (rec["entry"], False, rec["disputed"])
        for entry in self.local_entries():
            merged[entry["hash"]] = (entry, True, False)
        if hidden == "include" and self.moderation is None and self.is_blocked is None:
            return list(merged.values())
        out = []
        for h, value in merged.items():
            is_hidden = self._hidden_reason(h, value[0]["author_id"]) is not None
            if (hidden == "exclude" and is_hidden) or (hidden == "only" and not is_hidden):
                continue
            out.append(value)
        return out

    def get(self, h):
        """Entrada de `h` (local ou alegada) com `verified`/`disputed`, ou None."""
        if not is_content_hash(h):
            return None
        local = self._local_entry(h) if self.store.has(h) else None
        if local is not None:
            return dict(local, verified=True, disputed=False)
        with self._lock:
            rec = self._remote.get(h)
            if rec is None:
                return None
            return dict(rec["entry"], verified=False, disputed=rec["disputed"])

    def find_by_prefix(self, prefix, limit=5):
        """Hashes (locais ou conhecidos) que começam por `prefix` (≥ 4 caracteres)."""
        prefix = str(prefix or "").lower()
        if len(prefix) < 4:
            return []
        found = {h for h in self.store.hashes() if h.startswith(prefix)}
        with self._lock:
            found.update(h for h in self._remote if h.startswith(prefix))
        return sorted(found)[:limit]

    def stats(self):
        with self._lock:
            known = len(self._remote)
        return {"local": len(self.store.hashes()), "known_remote": known}

    def history(self, project_id, providers_of=None, hidden="exclude"):
        """Versões conhecidas de um projeto, da mais antiga para a mais nova."""
        _check_hidden_mode(hidden)
        rows = [self._result(e, v, d, providers_of,
                             hidden_reason=self._hidden_reason(e["hash"], e["author_id"]))
                for e, v, d in self._merged(hidden) if e["project_id"] == project_id]
        return sorted(rows, key=lambda r: (r["timestamp"], r["hash"]))

    def facets(self, field):
        """Contagem de valores conhecidos de 'brand', 'model', 'tag' ou 'relation' (mais comuns primeiro)."""
        if field not in ("brand", "model", "tag", "relation"):
            raise ValueError("Campo de facetas inválido.")
        counts = {}
        spellings = {}
        for entry, _, _ in self._merged():
            values = entry["tags"] if field == "tag" else [entry[field]]
            for value in values:
                key = _fold(value).strip()
                if not key:
                    continue
                counts[key] = counts.get(key, 0) + 1
                spell = spellings.setdefault(key, {})
                spell[value.strip()] = spell.get(value.strip(), 0) + 1
        ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        # grafia exibida: a mais usada (empate: ordem alfabética, determinística)
        return [(min(spellings[k].items(), key=lambda kv: (-kv[1], kv[0]))[0], n) for k, n in ordered]

    @staticmethod
    def _result(entry, verified, disputed, providers_of, **extra):
        h = entry["hash"]
        providers = 0
        if providers_of is not None:
            try:
                providers = int(providers_of(h))
            except Exception:  # pragma: no cover
                providers = 0
        state = "local" if verified else ("available" if providers > 0 else "unavailable")
        out = dict(entry, state=state, providers=providers, verified=verified, disputed=disputed)
        out.update(extra)
        out["hidden"] = bool(out.get("hidden_reason"))
        return out

    def search(self, query="", *, brand=None, model=None, tag=None, relation=None,
               author_id=None, project_id=None, states=None, latest_only=False,
               limit=50, offset=0, providers_of=None, hidden="exclude"):
        """
        Busca no catálogo (local + conhecido).

        query        termos separados por espaço; TODOS precisam casar (sem acento,
                     sem diferença de maiúsculas; por palavra inteira, prefixo ou trecho)
                     em título, marca, modelo ou tags. Vazio = tudo.
        brand/model/tag/relation/author_id/project_id   filtros exatos (marca/modelo/tag
                     sem acento nem maiúsculas)
        states       conjunto/lista de "local", "available", "unavailable"
        latest_only  uma linha por projeto: a versão mais recente encontrada
                     (`versions` = quantas versões do projeto são conhecidas)
        providers_of função `h -> n` de pares que servem o hash (o nó fornece)
        hidden       Fase 6: "exclude" (padrão), "include" ou "only" — projetos ocultos por política
                     local/moderação; cada resultado traz `hidden` e `hidden_reason`

        Ordem: relevância, depois mais novo. Retorna
        {"total", "offset", "limit", "results": [entrada + state/providers/verified/disputed/score]}.
        """
        try:
            limit = max(1, min(int(limit), 200))
            offset = max(0, int(offset))
        except (TypeError, ValueError):
            raise ValueError("limit/offset inválidos.")
        if states is not None:
            states = set(states)
            if not states <= {"local", "available", "unavailable"}:
                raise ValueError("states inválido.")
        if relation is not None and relation not in RELATIONS:
            raise ValueError("relation inválido.")
        _check_hidden_mode(hidden)
        tokens = _tokens(query, self.cfg.max_query_length)
        if str(query or "").strip() and not tokens:
            return {"total": 0, "offset": offset, "limit": limit, "results": []}

        merged = self._merged(hidden)
        versions = {}
        for entry, _, _ in merged:
            versions[entry["project_id"]] = versions.get(entry["project_id"], 0) + 1

        rows = []
        for entry, verified, disputed in merged:
            if project_id is not None and entry["project_id"] != project_id:
                continue
            if relation is not None and entry["relation"] != relation:
                continue
            if author_id is not None and entry["author_id"] != author_id:
                continue
            if brand is not None and not _eq_fold(entry["brand"], brand):
                continue
            if model is not None and not _eq_fold(entry["model"], model):
                continue
            if tag is not None and not any(_eq_fold(t, tag) for t in entry["tags"]):
                continue
            score = _match_score(tokens, entry)
            if score == 0:
                continue
            row = self._result(entry, verified, disputed, providers_of, score=score + (1 if verified else 0),
                               hidden_reason=self._hidden_reason(entry["hash"], entry["author_id"]))
            if states is not None and row["state"] not in states:
                continue
            rows.append(row)

        if latest_only:
            best = {}
            for row in rows:
                cur = best.get(row["project_id"])
                if cur is None or (row["timestamp"], row["score"]) > (cur["timestamp"], cur["score"]):
                    best[row["project_id"]] = row
            rows = list(best.values())
            for row in rows:
                row["versions"] = versions.get(row["project_id"], 1)

        rows.sort(key=lambda r: r["hash"])
        rows.sort(key=lambda r: (r["score"], r["timestamp"]), reverse=True)
        return {"total": len(rows), "offset": offset, "limit": limit,
                "results": rows[offset:offset + limit]}


# --------------------------------------------------------------------------
# Protocolo
# --------------------------------------------------------------------------

class _CatPeer:
    def __init__(self, cfg):
        self.bucket = _Bucket(cfg.msgs_per_sec, cfg.msg_burst)
        self.violations = 0


class CatalogManager:
    """
    Parâmetros:
      store, index   ContentStore e CatalogIndex locais
      send           corrotina `send(peer_id, bytes) -> bool` (o nó fornece)
      emit           função `emit(dict)` para eventos (o nó fornece)
      config         CatalogConfig (mutável em tempo de execução)
      transfer_cfg   TransferConfig do nó: `serve_enabled=False` também cala o catálogo;
                     `reshare_downloaded` vale para as entradas do que se baixa
      is_blocked     política local opcional: hash oculto nunca é anunciado nem aceito

    Eventos: `catalog_updated` {from, added, total} e `catalog_mismatch` {peer, hash}.
    """

    def __init__(self, store, index, send, emit, config=None, transfer_cfg=None, is_blocked=None,
                 moderation=None):
        self.store = store
        self.index = index
        self._send = send
        self._emit_cb = emit
        self.cfg = config or CatalogConfig()
        self.transfer_cfg = transfer_cfg
        self.is_blocked = is_blocked
        self.moderation = moderation   # Fase 6: lembra mentirosos entre execuções
        self._peers = {}
        self._liars = set()
        self._tasks = set()
        self._ticker = None
        self._closed = False

    # ---------------------------------------------------------------- ciclo

    def start(self):
        loop = asyncio.get_running_loop()
        self._ticker = loop.create_task(self._tick_loop())
        # catálogos das fases 1–3 não tinham tags: atualiza uma vez, em segundo plano
        self._spawn(self._reindex())

    async def _reindex(self):
        try:
            await self._run_blocking(self.store.reindex, True)
        except Exception:  # pragma: no cover
            log.exception("falha ao atualizar o catálogo local")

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
            self.index.save()
        except Exception:  # pragma: no cover
            log.exception("erro ao gravar o catálogo conhecido")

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
                    self.index.prune()
                if self.index.dirty:
                    await self._run_blocking(self.index.save)
        except asyncio.CancelledError:
            pass

    # ------------------------------------------------------------ pares

    def peer_connected(self, peer_id):
        if self._closed:
            return
        self._peers[peer_id] = _CatPeer(self.cfg)
        self._spawn(self._send_catalog(peer_id))

    def peer_disconnected(self, peer_id):
        if self._peers.pop(peer_id, None) is not None:
            self.index.peer_gone(peer_id)

    # ----------------------------------------------------------- envio

    def _may_share(self):
        if not self.cfg.share_catalog:
            return False
        return self.transfer_cfg is None or bool(self.transfer_cfg.serve_enabled)

    def _blocked(self, h):
        if self.is_blocked is None:
            return False
        try:
            return bool(self.is_blocked(h))
        except Exception:  # pragma: no cover
            return False

    def _wire_entries(self, hashes=None):
        """Entradas locais enviáveis (válidas e não bloqueadas); `hashes` limita o conjunto."""
        wanted = None if hashes is None else set(hashes)
        out = []
        for entry in self.index.local_entries():
            h = entry["hash"]
            if wanted is not None and h not in wanted:
                continue
            if self._blocked(h) or self.index.is_entry_blocked(entry):
                continue
            try:
                out.append(validate_entry(entry))
            except ShareError:
                continue  # nunca enviamos o que nós mesmos rejeitaríamos
        return out

    def _batches(self, entries):
        batch, size = [], 2
        for entry in entries:
            piece = len(json.dumps(entry, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1
            if batch and (len(batch) >= self.cfg.max_entries_per_msg
                          or size + piece > self.cfg.max_payload_bytes):
                yield batch
                batch, size = [], 2
            batch.append(entry)
            size += piece
        if batch:
            yield batch

    async def _send_entries(self, peer_ids, entries):
        for batch in self._batches(entries):
            payload = json.dumps({"type": "cat", "entries": batch}, ensure_ascii=False,
                                 separators=(",", ":")).encode("utf-8")
            for pid in peer_ids:
                try:
                    await self._send(pid, payload)
                except (ChannelError, OSError):
                    pass

    async def _send_catalog(self, peer_id):
        if not self._may_share():
            return
        entries = await self._run_blocking(self._wire_entries)
        await self._send_entries([peer_id], entries)

    async def announce(self, hashes):
        """Avisa os pares conectados dos metadados de `hashes` (recém-guardados)."""
        if not self._may_share() or not self._peers:
            return
        entries = await self._run_blocking(self._wire_entries, list(hashes))
        await self._send_entries(list(self._peers), entries)

    # --------------------------------------------------------- recepção

    async def handle(self, peer_id, msg):
        """Trata uma mensagem de catálogo. ChannelError derruba o par."""
        state = self._peers.get(peer_id)
        if state is None or self._closed or msg.get("type") != "cat":
            return
        if not self.cfg.accept_catalog or peer_id in self._liars:
            return
        if self.moderation is not None and self.moderation.is_distrusted(peer_id):
            return
        if not state.bucket.take():
            self._violation(peer_id, state, "excesso de mensagens de catálogo")
            return
        entries = msg.get("entries")
        if not isinstance(entries, list) or len(entries) > self.cfg.max_entries_per_msg:
            self._violation(peer_id, state, "lista de entradas inválida")
            return
        valid, bad = [], 0
        for raw in entries:
            try:
                entry = validate_entry(raw)
            except ShareError:
                bad += 1
                continue
            if not self._blocked(entry["hash"]) and not self.index.is_entry_blocked(entry):
                valid.append(entry)
        if bad:
            self._violation(peer_id, state, f"{bad} entrada(s) malformada(s)")
        if not valid:
            return
        result = self.index.add_claims(peer_id, valid)
        if result["added"]:
            self._emit({"type": "catalog_updated", "from": peer_id, "added": result["added"],
                        "total": self.index.stats()["known_remote"]})

    def _violation(self, peer_id, state, why):
        state.violations += 1
        log.debug("violação de catálogo de %s: %s", peer_id[:12], why)
        if state.violations >= self.cfg.max_violations:
            raise ChannelError("Par enviou mensagens de catálogo indevidas demais.")

    # ------------------------------------------- eventos de transferência

    def on_transfer_event(self, event):
        """O nó repassa aqui os eventos do TransferManager (síncrono, no loop)."""
        if self._closed or event.get("type") != "content_received":
            return
        h = event.get("hash")
        if is_content_hash(h):
            self._spawn(self._after_download(h))

    async def _after_download(self, h):
        liar = await self._run_blocking(self.index.reconcile_local, h)
        if liar is not None:
            if len(self._liars) < 1000:
                self._liars.add(liar)
            self.index.drop_peer_claims(liar)
            if self.moderation is not None:
                self.moderation.mark_distrusted(liar, f"metadados falsos para {h[:12]}")
            log.warning("par %s alegou metadados falsos para %s", liar[:12], h[:12])
            self._emit({"type": "catalog_mismatch", "peer": liar, "hash": h})
        if self.transfer_cfg is None or self.transfer_cfg.reshare_downloaded:
            await self.announce([h])
