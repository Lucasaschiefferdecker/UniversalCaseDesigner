"""
Fase 18 — Banco de dados temporário (cache por popularidade). Sem Qt.

Ideia: o computador guarda, de antemão, os melhores arquivos do que a rede mais procura, para entregá-los na
hora (e servi-los a outros). Ele só usa uma fatia configurável do disco e esquece o que deixou de ser popular.

Três partes:

1. `SearchLog` — registro PERSISTENTE e BINÁRIO do que passa por este nó. Guarda o TIPO procurado (por exemplo
   "a06 samsung"), nunca o arquivo, e a data. Tamanho máximo variável (padrão 50 MB): ao passar do limite ele se
   compacta sozinho (eventos antigos viram contagens por dia; termos esquecidos saem).

2. `TempDbSettings` — parâmetros (`<config>/tempdb.json`): percentual do disco (mínimo 5%), tamanho máximo do
   registro, quantos melhores resultados por busca (3), meia-vida da popularidade etc.

3. `TempDb` — o banco em si:
   - Tamanho = percentual × (espaço livre do disco + o que o próprio banco já ocupa). Somar o que o banco já usa
     é "descontá-lo" do consumo: sem isso o tamanho encolheria a cada conferência só porque o banco cresceu.
     Há ainda uma reserva (`reserve_free_bytes`) que o disco nunca deixa de ter livre.
     Conferido quando a rede liga e 1 vez por dia.
   - Popularidade de um tipo = nº de pedidos de nós DISTINTOS por dia, com decaimento exponencial (meia-vida
     configurável): o que foi popular há muito tempo e hoje não é perde a vez e é descartado.
   - 1 vez por dia, do tipo mais popular para o menos, pesquisa na rede e deixa baixados os 3 melhores resultados
     de cada tipo. O que já está neste computador (baixado pelo usuário ou já no banco) não é baixado de novo.
     Faz isso até esgotar a cota; com a cota cheia, só desaloja o que é MENOS popular que o novo.
   - Os pacotes ficam na mesma pasta de downloads do programa, marcados como "do banco": são anunciados e
     servidos como os demais, mas não contam na cota do usuário. Quando o usuário baixa/abre/fixa um deles,
     ele é ADOTADO: passa a ser do usuário e sai do banco.

Segurança: um nó que repete a mesma busca conta UMA vez por dia; cada origem registra no máximo
`MAX_TERMS_PER_SRC_DAY` tipos por dia; a lista de tipos é limitada. Só dados circulam; nada é executado.
"""

import json
import logging
import os
import shutil
import struct
import tempfile
import threading
import time
import zlib
from collections import OrderedDict
from dataclasses import asdict, dataclass

from sharing.errors import ShareError
from sharing.ids import is_content_hash
from sharing.neighborindex import (DEFAULT_MIN_ONLINE, DEFAULT_REPLICAS, MAX_ONLINE, MAX_REPLICAS, MIN_ONLINE, MIN_REPLICAS,
                                   day_salt, is_scarce, plan_fetch)
from sharing.package import MAX_PACKAGE_BYTES

log = logging.getLogger("ucd.sharing.tempdb")

SETTINGS_FILENAME = "tempdb.json"
LOG_FILENAME = "searchlog.bin"
INDEX_FILENAME = "tempdb_index.json"

KIB = 1024
MIB = 1024 * KIB
GIB = 1024 * MIB
DAY = 86400.0

MIN_PERCENT = 5.0                 # regra do projeto: nunca menos de 5% do disco
MAX_PERCENT = 50.0
DEFAULT_LOG_BYTES = 50 * MIB
MIN_LOG_BYTES = 64 * KIB
MAX_LOG_BYTES = 4 * GIB

MAX_TERMS = 20_000                # tipos distintos no registro
MAX_TERM_TOKENS = 6
MAX_TERMS_PER_SRC_DAY = 30        # contra quem tenta "plantar" popularidade
QID_MEMORY = 4096


# --------------------------------------------------------------------------
# Tipo procurado
# --------------------------------------------------------------------------

def normalize_term(text="", brand=None, model=None):
    """'Samsung A06' / 'a06  SAMSUNG' / marca='Samsung', modelo='A06' -> 'a06 samsung'. None = nada útil.
    Minúsculas, sem acentos, palavras únicas em ordem alfabética: a mesma coisa vira sempre o mesmo tipo."""
    from sharing.catalog import _tokens
    words = set()
    for part in (brand, model, text):
        if isinstance(part, str) and part:
            words.update(_tokens(part, 64))
    words = sorted(w for w in words if w)
    if not words or len(words) > MAX_TERM_TOKENS or sum(len(w) for w in words) < 2:
        return None
    return " ".join(words)[:80]


def src_id(origin):
    """Identificador curto (32 bits) de quem pediu; 0 = este computador."""
    if not origin:
        return 0
    return zlib.crc32(str(origin).encode("utf-8")) or 1


# --------------------------------------------------------------------------
# Parâmetros
# --------------------------------------------------------------------------

def _num(value, lo, hi, default, integer=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return default
    if value in (float("inf"), float("-inf")):
        return default
    value = max(lo, min(hi, value))
    return int(value) if integer else float(value)


@dataclass
class TempDbSettings:
    enabled: bool = True
    disk_percent: float = MIN_PERCENT         # % do espaço livre do disco (mínimo 5)
    max_log_bytes: int = DEFAULT_LOG_BYTES    # tamanho máximo do registro de buscas
    top_per_search: int = 3                   # melhores resultados guardados por tipo procurado
    half_life_days: float = 14.0              # popularidade cai pela metade a cada tanto
    min_score: float = 0.3                    # abaixo disto o tipo (e o que só ele sustentava) é descartado
    max_terms_per_cycle: int = 60             # tipos pesquisados por ciclo diário
    reserve_free_bytes: int = 1 * GIB         # espaço que o disco nunca deixa de ter livre por causa do banco
    fetch_timeout: float = 60.0
    neighbor_replicas: int = DEFAULT_REPLICAS  # Fase 20: cópias que a VIZINHANÇA deve ter (contando a minha); 0 = sempre baixa
    min_online_copies: int = DEFAULT_MIN_ONLINE  # Fase 21: com MENOS que isto de nós online servindo o arquivo, baixa sempre; 0 = sem piso

    def normalize(self):
        self.enabled = bool(self.enabled)
        self.disk_percent = _num(self.disk_percent, MIN_PERCENT, MAX_PERCENT, MIN_PERCENT)
        self.max_log_bytes = _num(self.max_log_bytes, MIN_LOG_BYTES, MAX_LOG_BYTES, DEFAULT_LOG_BYTES, True)
        self.top_per_search = _num(self.top_per_search, 1, 10, 3, True)
        self.half_life_days = _num(self.half_life_days, 1.0, 365.0, 14.0)
        self.min_score = _num(self.min_score, 0.01, 100.0, 0.3)
        self.max_terms_per_cycle = _num(self.max_terms_per_cycle, 1, 1000, 60, True)
        self.reserve_free_bytes = _num(self.reserve_free_bytes, 0, 1024 * GIB, 1 * GIB, True)
        self.fetch_timeout = _num(self.fetch_timeout, 5.0, 600.0, 60.0)
        self.neighbor_replicas = _num(self.neighbor_replicas, MIN_REPLICAS, MAX_REPLICAS, DEFAULT_REPLICAS, True)
        self.min_online_copies = _num(self.min_online_copies, MIN_ONLINE, MAX_ONLINE, DEFAULT_MIN_ONLINE, True)
        return self

    @classmethod
    def load(cls, path):
        settings = cls()
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            return settings
        if isinstance(raw, dict):
            for key in asdict(settings):
                if key in raw:
                    setattr(settings, key, raw[key])
        return settings.normalize()

    def save(self, path):
        self.normalize()
        _write_atomic(path, json.dumps(asdict(self), indent=2).encode("utf-8"))

    def update(self, **fields):
        """Valores fora da faixa vão para o limite mais próximo (percentual < 5 vira 5); campo desconhecido
        levanta ShareError e nada muda."""
        known = asdict(self)
        for name in fields:
            if name not in known:
                raise ShareError(f"Parâmetro desconhecido do banco temporário: {name!r}.")
        for name, value in fields.items():
            setattr(self, name, value)
        return self.normalize()


def _write_atomic(path, data: bytes):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp_", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


# --------------------------------------------------------------------------
# Registro de buscas (binário, persistente, de tamanho limitado)
# --------------------------------------------------------------------------

_MAGIC = b"UCDSLOG1"
_HEADER = _MAGIC + struct.pack("<H", 1)
_TAG_TERM, _TAG_EVENT, _TAG_COUNT = b"T", b"E", b"C"
_CRC = struct.Struct("<I")
_TERM_HEAD = struct.Struct("<IH")
_TRIPLE = struct.Struct("<III")


def _pack(tag, payload):
    body = tag + payload
    return body + _CRC.pack(zlib.crc32(body) & 0xFFFFFFFF)


class SearchLog:
    """
    Arquivo `searchlog.bin`:  cabeçalho `UCDSLOG1`+versão, depois registros `tag | dados | crc32`:

        T  id u32, tamanho u16, texto UTF-8     define um tipo procurado
        E  instante u32, id u32, origem u32     um pedido (instante em segundos)
        C  dia u32, id u32, quantidade u32      pedidos já somados de um dia (resultado da compactação)

    Lido em fluxo (sem carregar o arquivo inteiro de uma vez). Um registro truncado/corrompido no fim (queda de
    luz) é cortado ao carregar; o que veio antes continua valendo. Escritas são juntadas num buffer e gravadas
    por `flush()` (o nó nunca espera o disco).
    """

    def __init__(self, path, max_bytes=DEFAULT_LOG_BYTES, now=time.time):
        self.path = path
        self.max_bytes = int(max_bytes)
        self._now = now
        self._lock = threading.RLock()
        self._terms = {}                # id -> texto
        self._ids = {}                  # texto -> id
        self._next_id = 1
        self._counts = {}               # id -> {dia: pedidos distintos}
        self._last = {}                 # id -> último instante
        self._recent = {}               # (id, dia) -> {origens}   (só hoje e ontem)
        self._src_terms = {}            # (origem, dia) -> {ids}   (só hoje)
        self._buffer = []
        self._buffered = 0
        self._file_bytes = 0
        self.dirty_since_compact = False
        self._load()

    # ------------------------------------------------------------ leitura

    def _load(self):
        try:
            f = open(self.path, "rb", buffering=1024 * 1024)
        except OSError:
            return
        good = 0
        with f:
            head = f.read(len(_HEADER))
            if head != _HEADER:
                if head:
                    log.warning("registro de buscas ilegível (cabeçalho); recomeçando")
                good = None
            else:
                good = len(_HEADER)
                while True:
                    size = self._read_record(f)
                    if size is None:
                        break
                    good += size
            total = os.fstat(f.fileno()).st_size
        if good is None:
            self._reset_file()
        else:
            self._file_bytes = good
            if good < total:
                log.warning("registro de buscas: %d bytes finais descartados (incompletos/corrompidos)", total - good)
                try:
                    with open(self.path, "r+b") as w:
                        w.truncate(good)
                except OSError:  # pragma: no cover
                    pass
        self._prune_recent(self._now())

    def _reset_file(self):
        try:
            os.remove(self.path)
        except OSError:
            pass
        self._file_bytes = 0

    def _read_record(self, f):
        tag = f.read(1)
        if not tag:
            return None
        try:
            if tag == _TAG_TERM:
                head = f.read(_TERM_HEAD.size)
                if len(head) != _TERM_HEAD.size:
                    return None
                tid, n = _TERM_HEAD.unpack(head)
                text = f.read(n)
                payload = head + text
                if len(text) != n:
                    return None
            elif tag in (_TAG_EVENT, _TAG_COUNT):
                payload = f.read(_TRIPLE.size)
                if len(payload) != _TRIPLE.size:
                    return None
            else:
                return None
            crc = f.read(_CRC.size)
            if len(crc) != _CRC.size or _CRC.unpack(crc)[0] != zlib.crc32(tag + payload) & 0xFFFFFFFF:
                return None
            if tag == _TAG_TERM:
                self._define(tid, text.decode("utf-8"))
            elif tag == _TAG_EVENT:
                ts, tid, src = _TRIPLE.unpack(payload)
                if tid in self._terms:
                    self._count_event(tid, ts, src)
            else:
                day, tid, n = _TRIPLE.unpack(payload)
                if tid in self._terms:
                    days = self._counts.setdefault(tid, {})
                    days[day] = days.get(day, 0) + n
                    self._last[tid] = max(self._last.get(tid, 0), (day + 1) * DAY - 1)
        except (UnicodeDecodeError, struct.error):
            return None
        return 1 + len(payload) + _CRC.size

    def _define(self, tid, text):
        self._terms[tid] = text
        self._ids[text] = tid
        self._next_id = max(self._next_id, tid + 1)

    def _count_event(self, tid, ts, src):
        """Soma um pedido se essa origem ainda não pediu esse tipo nesse dia. True se contou."""
        day = int(ts // DAY)
        who = self._recent.setdefault((tid, day), set())
        if src in who:
            return False
        who.add(src)
        days = self._counts.setdefault(tid, {})
        days[day] = days.get(day, 0) + 1
        self._last[tid] = max(self._last.get(tid, 0), ts)
        return True

    def _prune_recent(self, now):
        today = int(now // DAY)
        for key in [k for k in self._recent if k[1] < today - 1]:
            del self._recent[key]
        for key in [k for k in self._src_terms if k[1] < today]:
            del self._src_terms[key]

    # ----------------------------------------------------------- gravação

    def record(self, term, src=0, ts=None):
        """Registra um pedido do tipo `term` feito por `src`. False = ignorado (repetido no dia, limite de
        abuso, lista de tipos cheia ou instante absurdo)."""
        if not term:
            return False
        now = self._now()
        ts = now if ts is None else float(ts)
        if ts > now + DAY or ts < now - 90 * DAY:
            return False
        with self._lock:
            tid = self._ids.get(term)
            day = int(ts // DAY)
            if tid is None:
                if len(self._terms) >= MAX_TERMS:
                    return False
            seen = self._src_terms.setdefault((src, day), set())
            if tid is not None and tid in seen:
                return False                        # mesma origem, mesmo tipo, mesmo dia
            if tid is None or tid not in seen:
                if len(seen) >= MAX_TERMS_PER_SRC_DAY:
                    return False
            new_term = tid is None
            if new_term:
                tid = self._next_id
                self._define(tid, term)
                raw = term.encode("utf-8")
                self._append(_pack(_TAG_TERM, _TERM_HEAD.pack(tid, len(raw)) + raw))
            if not self._count_event(tid, ts, src):
                return False
            seen.add(tid)
            self._append(_pack(_TAG_EVENT, _TRIPLE.pack(int(ts), tid, src)))
            self.dirty_since_compact = True
            return True

    def _append(self, blob):
        self._buffer.append(blob)
        self._buffered += len(blob)

    def flush(self):
        """Grava o buffer. Se o arquivo passou do limite, compacta. Retorna True se gravou algo."""
        with self._lock:
            if not self._buffer:
                return False
            blob = b"".join(self._buffer)
            self._buffer, self._buffered = [], 0
            try:
                os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
                fresh = not os.path.isfile(self.path) or os.path.getsize(self.path) == 0
                with open(self.path, "ab") as f:
                    if fresh:
                        f.write(_HEADER)
                        self._file_bytes = len(_HEADER)
                    f.write(blob)
                    f.flush()
                self._file_bytes += len(blob)
            except OSError:
                log.warning("não foi possível gravar o registro de buscas", exc_info=True)
                self._buffer.insert(0, blob)
                self._buffered += len(blob)
                return False
            return True

    # --------------------------------------------------------- consultas

    def size_bytes(self):
        """Tamanho no disco mais o que espera no buffer."""
        with self._lock:
            return self._file_bytes + self._buffered

    def term_count(self):
        return len(self._terms)

    def event_count(self):
        with self._lock:
            return sum(sum(d.values()) for d in self._counts.values())

    def scores(self, now=None, half_life_days=14.0):
        """{tipo: popularidade}: Σ pedidos de cada dia × 0,5^(idade/meia-vida)."""
        now = self._now() if now is None else now
        today = now / DAY
        out = {}
        with self._lock:
            for tid, days in self._counts.items():
                total = 0.0
                for day, n in days.items():
                    age = max(0.0, today - (day + 0.5))
                    total += n * 0.5 ** (age / half_life_days)
                if total > 0.0:
                    out[self._terms[tid]] = total
        return out

    def last_seen(self, term):
        with self._lock:
            tid = self._ids.get(term)
            return self._last.get(tid)

    # --------------------------------------------------------- compactar

    def compact(self, now=None, *, min_score=0.3, half_life_days=14.0, max_age_days=90):
        """
        Reescreve o arquivo só com o que ainda importa:
          1. pedidos mais velhos que `max_age_days` saem;
          2. tipos com popularidade abaixo de `min_score` saem;
          3. dias antigos viram uma contagem (`C`); só hoje e ontem guardam quem pediu (`E`);
          4. se ainda passar de 80% do limite, saem os tipos menos populares até caber.
        Retorna quantos tipos foram esquecidos.
        """
        now = self._now() if now is None else now
        with self._lock:
            self.flush()
            today = int(now // DAY)
            scores = self.scores(now, half_life_days)
            keep = {t for t, s in scores.items() if s >= min_score}
            for tid, days in self._counts.items():
                for day in [d for d in days if d < today - max_age_days]:
                    del days[day]
            blobs = self._rebuild_blobs(keep, today)
            budget = int(self.max_bytes * 0.8)
            if sum(len(b) for b in blobs) + len(_HEADER) > budget:
                ordered = sorted(keep, key=lambda t: scores.get(t, 0.0), reverse=True)
                lo, hi = 0, len(ordered)
                while lo < hi:                       # maior prefixo (mais populares) que cabe
                    mid = (lo + hi + 1) // 2
                    size = sum(len(b) for b in self._rebuild_blobs(set(ordered[:mid]), today)) + len(_HEADER)
                    if size <= budget:
                        lo = mid
                    else:
                        hi = mid - 1
                keep = set(ordered[:lo])
                blobs = self._rebuild_blobs(keep, today)
            forgotten = len(self._terms) - len(keep)
            data = _HEADER + b"".join(blobs)
            _write_atomic(self.path, data)
            self._file_bytes = len(data)
            for tid in [t for t, text in self._terms.items() if text not in keep]:
                text = self._terms.pop(tid)
                self._ids.pop(text, None)
                self._counts.pop(tid, None)
                self._last.pop(tid, None)
            alive = set(self._terms)
            self._recent = {k: v for k, v in self._recent.items() if k[0] in alive}
            self._src_terms = {k: {t for t in v if t in alive} for k, v in self._src_terms.items()}
            self._prune_recent(now)
            self.dirty_since_compact = False
            return forgotten

    def _rebuild_blobs(self, keep, today):
        blobs = []
        for tid, text in sorted(self._terms.items()):
            if text not in keep:
                continue
            raw = text.encode("utf-8")
            blobs.append(_pack(_TAG_TERM, _TERM_HEAD.pack(tid, len(raw)) + raw))
            for day, n in sorted(self._counts.get(tid, {}).items()):
                who = self._recent.get((tid, day))
                if day >= today - 1 and who:
                    for src in sorted(who):
                        blobs.append(_pack(_TAG_EVENT, _TRIPLE.pack(int(day * DAY), tid, src)))
                elif n > 0:
                    blobs.append(_pack(_TAG_COUNT, _TRIPLE.pack(day, tid, n)))
        return blobs

    def needs_compaction(self):
        return self.size_bytes() > self.max_bytes


# --------------------------------------------------------------------------
# Banco temporário
# --------------------------------------------------------------------------

@dataclass
class TempDbHost:
    """O que o banco precisa do resto do programa (o serviço preenche; os testes usam dublês)."""
    network_running: object = None     # () -> bool
    search_top: object = None          # (tipo, n) -> [linhas ordenadas melhor->pior, só as disponíveis]; ShareError se falhar
    fetch: object = None               # (hash, timeout) -> bool   (bloqueia)
    after_evict: object = None         # ([{"hash","size","title"}]) -> None  (avisa a rede que saiu)
    describe: object = None            # (hash) -> entrada do catálogo ({"brand","model","title",...}) ou None
    is_blocked: object = None          # (hash) -> bool
    neighbors: object = None           # Fase 20: (hash) -> {"me", "holders": [id], "others": [id]} (tabela dos vizinhos)
    verify_holders: object = None      # Fase 20: (hash, [id], raiz|None) -> {id: True|False|None} (prova de posse)


class TempDb:

    def __init__(self, config_dir, store, *, settings=None, host=None, now=time.time,
                 disk_usage=shutil.disk_usage, startup_delay=45.0, tick=30.0, pace=1.0):
        self.dir = os.path.join(config_dir, "tempdb")
        os.makedirs(self.dir, exist_ok=True)
        self.store = store
        self.settings_path = os.path.join(config_dir, SETTINGS_FILENAME)
        self.settings = settings or TempDbSettings.load(self.settings_path)
        self.host = host or TempDbHost()
        self._now = now
        self._disk_usage = disk_usage
        self.startup_delay, self.tick, self.pace = startup_delay, tick, pace
        self.log = SearchLog(os.path.join(self.dir, LOG_FILENAME), self.settings.max_log_bytes, now=now)
        self.index_path = os.path.join(self.dir, INDEX_FILENAME)
        self._lock = threading.RLock()
        self._pending = set()
        self._qids = OrderedDict()
        self._stop = threading.Event()
        self._thread = None
        self._busy = threading.Lock()
        self.items = {}             # hash -> {"terms": {tipo: posição}, "size", "added"}
        self.state = {"capacity": 0, "capacity_at": 0.0, "last_cycle": 0.0, "last_report": None}
        self._load_index()
        self.store.set_cache_view(self.hashes)

    # ------------------------------------------------------------ índice

    def _load_index(self):
        try:
            with open(self.index_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        for h, item in (raw.get("items") or {}).items():
            if is_content_hash(h) and isinstance(item, dict) and isinstance(item.get("terms"), dict):
                self.items[h] = {"terms": {str(k): int(v) for k, v in item["terms"].items()
                                           if isinstance(v, int) and not isinstance(v, bool)},
                                 "size": int(item.get("size") or 0), "added": float(item.get("added") or 0.0)}
        for key in ("capacity", "capacity_at", "last_cycle"):
            value = raw.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                self.state[key] = value
        if isinstance(raw.get("last_report"), dict):
            self.state["last_report"] = raw["last_report"]

    def _save_index(self):
        with self._lock:
            data = dict(self.state, version=1, items=self.items)
            try:
                _write_atomic(self.index_path, json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8"))
            except OSError:
                log.warning("não foi possível gravar o índice do banco temporário", exc_info=True)

    def hashes(self):
        """Hashes que pertencem ao banco (inclui o que está sendo baixado para ele agora)."""
        with self._lock:
            return set(self.items) | set(self._pending)

    def is_cached(self, h):
        with self._lock:
            return h in self.items

    def cache_bytes(self):
        with self._lock:
            return sum(self.store.disk_size_of(h) or 0 for h in self.items)

    def reconcile(self):
        """Esquece o que sumiu do disco (apagado por fora, 'apagar dados da rede'...)."""
        with self._lock:
            gone = [h for h in self.items if not self.store.has(h)]
            for h in gone:
                del self.items[h]
        if gone:
            self._save_index()
        return len(gone)

    # ------------------------------------------------------------ adoção

    def adopt(self, h):
        """O usuário baixou/abriu/fixou `h`: passa a ser dele (conta na cota dele, não é mais removido pelo
        banco). True se estava no banco."""
        with self._lock:
            if self.items.pop(h, None) is None:
                return False
        self._save_index()
        return True

    # ------------------------------------------------- o que passa pelo nó

    def observe(self, data, origin=None, qid=None):
        """Chamado pelo nó para cada pesquisa (própria: origin None; de outros: node_id). Nunca levanta."""
        try:
            if not self.settings.enabled or not isinstance(data, dict):
                return False
            if qid is not None:
                with self._lock:
                    if qid in self._qids:
                        return False
                    self._qids[qid] = None
                    while len(self._qids) > QID_MEMORY:
                        self._qids.popitem(last=False)
            h = data.get("hash")
            if h:
                if origin is not None:      # a consulta por hash de OUTROS nós também serve para contar presença
                    return False
                return self.record_hash(h, None)
            term = normalize_term(data.get("text", ""), data.get("brand"), data.get("model"))
            return self.log.record(term, src_id(origin))
        except Exception:  # pragma: no cover - o registro nunca atrapalha a rede
            log.debug("falha ao registrar pesquisa", exc_info=True)
            return False

    def record_hash(self, h, origin):
        """Um arquivo (por hash) foi pedido/baixado: registra o TIPO dele (marca + modelo ou título)."""
        try:
            if not self.settings.enabled or not is_content_hash(h) or self.host.describe is None:
                return False
            entry = self.host.describe(h)
            if not entry:
                return False
            term = normalize_term("", entry.get("brand"), entry.get("model")) or normalize_term(entry.get("title", ""))
            return self.log.record(term, src_id(origin))
        except Exception:  # pragma: no cover
            log.debug("falha ao registrar download", exc_info=True)
            return False

    # ----------------------------------------------------------- tamanho

    def compute_capacity(self):
        """Tamanho do banco agora: percentual × (livre + o que o banco já ocupa), respeitando a reserva."""
        st = self.settings
        os.makedirs(self.store.root, exist_ok=True)
        free = int(self._disk_usage(self.store.root).free)
        own = self.cache_bytes()
        base = free + own                   # o que haveria livre se o banco não existisse
        cap = int(base * st.disk_percent / 100.0)
        cap = min(cap, max(0, base - st.reserve_free_bytes))
        return max(0, cap)

    def resize(self, now=None):
        """Confere o disco, grava o novo tamanho e, se o banco ficou maior que ele, remove o menos popular."""
        now = self._now() if now is None else now
        with self._lock:
            self.state["capacity"] = self.compute_capacity()
            self.state["capacity_at"] = now
            scores = self.log.scores(now, self.settings.half_life_days)
            self._shrink_to(self.state["capacity"], scores)
        self._save_index()
        return self.state["capacity"]

    def _item_score(self, h, scores):
        terms = self.items.get(h, {}).get("terms", {})
        return max((scores.get(t, 0.0) for t in terms), default=0.0)

    def _shrink_to(self, limit, scores, protect=()):
        victims, used = [], self.cache_bytes()
        if used <= limit:
            return []
        order = sorted((h for h in self.items if h not in protect),
                       key=lambda h: (self._item_score(h, scores), self.items[h].get("added", 0.0)))
        for h in order:
            if used <= limit:
                break
            victims.append(h)
            used -= self.store.disk_size_of(h) or 0
        return self._evict(victims)

    def _evict(self, hashes):
        entries = []
        for h in hashes:
            size = self.store.disk_size_of(h) or 0
            title = ""
            try:
                title = (self.host.describe(h) or {}).get("title", "") if self.host.describe else ""
            except Exception:  # pragma: no cover
                pass
            self.store.remove(h)
            self.items.pop(h, None)
            entries.append({"hash": h, "size": size, "title": title})
        if entries and self.host.after_evict is not None:
            try:
                self.host.after_evict(entries)
            except Exception:  # pragma: no cover - avisar a rede é um extra
                log.debug("não foi possível avisar a rede da remoção", exc_info=True)
        return entries

    # ------------------------------------------------------------- ciclo

    def _make_room(self, size, term_score, scores, protect):
        """Cabe `size`? Se não, desaloja SÓ itens menos populares que `term_score` (tudo ou nada)."""
        free = self.state["capacity"] - self.cache_bytes()
        if free >= size:
            return True
        need = size - free
        order = sorted((h for h in self.items if h not in protect and self._item_score(h, scores) < term_score),
                       key=lambda h: (self._item_score(h, scores), self.items[h].get("added", 0.0)))
        chosen, freed = [], 0
        for h in order:
            chosen.append(h)
            freed += self.store.disk_size_of(h) or 0
            if freed >= need:
                self._evict(chosen)
                return True
        return False

    def run_cycle(self, now=None, stop_event=None):
        """
        Ciclo diário (bloqueia; rode fora do thread da interface):
        confere o disco -> esquece o impopular -> pesquisa os tipos do mais ao menos popular e baixa os melhores.
        Retorna um relatório {"terms","searched","downloaded","evicted","skipped","error",...}.
        """
        if not self._busy.acquire(blocking=False):
            return {"skipped": "ciclo já em andamento"}
        try:
            return self._cycle(self._now() if now is None else now, stop_event or self._stop)
        finally:
            self._busy.release()

    def _cycle(self, now, stop_event):
        stop = stop_event.is_set
        st = self.settings
        report = {"at": now, "terms": 0, "searched": 0, "downloaded": 0, "evicted": 0, "bytes": 0,
                  "deduped": 0, "scarce": 0, "skipped": None, "error": None}
        if not st.enabled:
            report["skipped"] = "desligado"
            return self._finish(report)
        if self.host.network_running is None or not self.host.network_running():
            report["skipped"] = "rede desligada"
            return self._finish(report, remember=False)
        self.reconcile()
        self.log.flush()
        self.resize(now)
        if self.log.needs_compaction() or self.log.dirty_since_compact and self.log.size_bytes() > st.max_log_bytes:
            self.log.compact(now, min_score=st.min_score, half_life_days=st.half_life_days)
        scores = self.log.scores(now, st.half_life_days)
        with self._lock:                                   # descarta o que deixou de ser popular
            stale = [h for h in self.items if self._item_score(h, scores) < st.min_score]
            report["evicted"] += len(self._evict(stale))
        ranked = [t for t, s in sorted(scores.items(), key=lambda kv: (-kv[1], kv[0])) if s >= st.min_score]
        ranked = ranked[:st.max_terms_per_cycle]
        report["terms"] = len(ranked)
        for term in ranked:
            if stop() or not self.host.network_running():
                report["skipped"] = "interrompido"
                break
            try:
                rows = self.host.search_top(term, st.top_per_search)
            except ShareError as exc:
                report["error"] = str(exc)
                continue
            report["searched"] += 1
            self._apply_term(term, rows or [], scores, report, stop)
            if self.pace and not stop():
                stop_event.wait(self.pace)
        self._save_index()
        return self._finish(report)

    def _apply_term(self, term, rows, scores, report, stop):
        st = self.settings
        top = [r for r in rows if isinstance(r, dict) and is_content_hash(r.get("hash", ""))][:st.top_per_search]
        if not top:
            return                                  # nada encontrado: mantém o que já havia
        wanted = [r["hash"] for r in top]
        with self._lock:                            # quem deixou de estar entre os melhores deste tipo sai dele
            lost = [h for h, it in self.items.items() if term in it["terms"] and h not in wanted]
            orphans = []
            for h in lost:
                del self.items[h]["terms"][term]
                if not self.items[h]["terms"]:
                    orphans.append(h)
            report["evicted"] += len(self._evict(orphans))
        for rank, row in enumerate(top):
            if stop():
                return
            h = row["hash"]
            if self.store.has(h):                   # já está aqui (do usuário ou do banco): não baixa de novo
                with self._lock:
                    if h in self.items:
                        self.items[h]["terms"][term] = rank
                continue
            if self.host.is_blocked is not None and self.host.is_blocked(h):
                continue
            size = row.get("size")
            if isinstance(size, bool) or not isinstance(size, int) or not 0 < size <= MAX_PACKAGE_BYTES:
                continue
            if st.neighbor_replicas > 0 and is_scarce(row.get("seeds"), st.min_online_copies):
                report["scarce"] += 1               # Fase 21: pouca gente online serve este arquivo: baixa, sem consultar a vizinhança
            elif self._covered_by_neighbors(h, row):  # Fase 20: a vizinhança já guarda (ou é a vez de outro guardar)
                report["deduped"] += 1
                continue
            with self._lock:
                if not self._make_room(size, scores.get(term, 0.0), scores, set(wanted)):
                    report["skipped"] = report["skipped"] or "cota cheia"
                    continue
                self._pending.add(h)
            try:
                ok = bool(self.host.fetch(h, st.fetch_timeout))
            except (ShareError, OSError, ValueError) as exc:
                ok = False
                report["error"] = str(exc)
            with self._lock:
                self._pending.discard(h)
                if ok and self.store.has(h):
                    got = self.store.disk_size_of(h) or size
                    self.items[h] = {"terms": {term: rank}, "size": got, "added": self._now()}
                    report["downloaded"] += 1
                    report["bytes"] += got
            if ok:
                self._save_index()

    def _covered_by_neighbors(self, h, row):
        """
        Fase 20: True se NÃO vale a pena guardar `h` aqui porque os vizinhos já têm cópias suficientes. Só conta como
        cópia quem passa na prova de posse (um bloco aleatório conferido contra a raiz do manifesto da busca); vizinho
        que falha na prova, não responde ou não pôde ser verificado NÃO conta (na dúvida, baixa: sobra uma cópia em vez
        de faltar). Se faltam cópias, quem baixa é decidido pelo rendezvous (`plan_fetch`), igual para todos os nós.
        """
        n, host = self.settings.neighbor_replicas, self.host
        if n <= 0 or host.neighbors is None:
            return False
        try:
            view = host.neighbors(h) or {}
        except (ShareError, OSError, ValueError):
            return False
        me = view.get("me")
        if not isinstance(me, str):
            return False
        holders = [p for p in view.get("holders") or [] if isinstance(p, str)]
        others = [p for p in view.get("others") or [] if isinstance(p, str)]
        verified = []
        if holders:
            if host.verify_holders is None:
                verified = holders
            else:
                try:
                    res = host.verify_holders(h, holders[:n + 2], row.get("root")) or {}
                except (ShareError, OSError, ValueError):
                    res = {}
                verified = [p for p in holders if res.get(p) is True]
            # Quem alegou ter e falhou na prova (ou não respondeu) não conta como cópia NEM como candidato a
            # guardar: um vizinho que mente não pode tomar a vez de quem de fato vai baixar.
        fetch, _why = plan_fetch(h, me, verified, others, n, day_salt(self._now()))
        return not fetch

    def _finish(self, report, remember=True):
        if remember:
            self.state["last_cycle"] = report["at"]
            self.state["last_report"] = {k: v for k, v in report.items() if k != "at"}
        self._save_index()
        return report

    # ---------------------------------------------------------- segundo plano

    def start(self):
        """Chamado quando a rede liga: confere o disco já e agenda o ciclo diário. Idempotente."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop = threading.Event()          # um evento por execução: uma parada nunca "vaza" para a próxima
            self._thread = threading.Thread(target=self._run, args=(self._stop,), name="ucd-tempdb", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5.0)
        self._thread = None
        self.log.flush()
        self._save_index()

    def _run(self, stop):
        try:
            if self.settings.enabled:
                self.resize()                               # rede ativada: confere o espaço do disco
        except Exception:  # pragma: no cover
            log.warning("falha ao conferir o disco", exc_info=True)
        if stop.wait(self.startup_delay):
            return
        while not stop.is_set():
            try:
                now = self._now()
                self.log.flush()
                if self.log.needs_compaction():
                    self.log.compact(now, min_score=self.settings.min_score,
                                     half_life_days=self.settings.half_life_days)
                if self.settings.enabled and now - self.state.get("last_cycle", 0.0) >= DAY:
                    self.run_cycle(now, stop)
                elif self.settings.enabled and now - self.state.get("capacity_at", 0.0) >= DAY:
                    self.resize(now)
            except Exception:  # pragma: no cover - o banco nunca derruba a rede
                log.warning("erro no banco temporário", exc_info=True)
            stop.wait(self.tick)

    # --------------------------------------------------------------- estado

    def update_settings(self, **fields):
        self.settings.update(**fields)
        try:
            self.settings.save(self.settings_path)
        except OSError:
            log.warning("não foi possível salvar %s", self.settings_path, exc_info=True)
        self.log.max_bytes = self.settings.max_log_bytes
        return asdict(self.settings)

    def status(self):
        with self._lock:
            used = self.cache_bytes()
            return {
                "enabled": self.settings.enabled,
                "capacity_bytes": int(self.state["capacity"]),
                "used_bytes": used,
                "items": len(self.items),
                "disk_percent": self.settings.disk_percent,
                "terms": self.log.term_count(),
                "log_bytes": self.log.size_bytes(),
                "max_log_bytes": self.settings.max_log_bytes,
                "last_cycle": self.state.get("last_cycle", 0.0),
                "capacity_at": self.state.get("capacity_at", 0.0),
                "last_report": self.state.get("last_report"),
            }

    def clear(self):
        """Apaga o banco (os pacotes que são só dele). O registro de buscas é mantido."""
        with self._lock:
            removed = self._evict(list(self.items))
        self._save_index()
        return removed
