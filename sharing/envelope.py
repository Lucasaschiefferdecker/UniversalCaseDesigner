"""
Envelope de mensagens propagadas pela rede de descoberta (arquitetura v1.1, §2.4 e §7).

Toda mensagem que atravessa intermediários (registro do mapa de rotas, pesquisa,
resposta de pesquisa, aviso de falha, aviso de banimento) viaja dentro de um envelope:

  {"type":"env",
   "id":   identificador único da mensagem (UUID),
   "org":  node_id do nó de origem,
   "pub":  chave pública Ed25519 da origem (hex; node_id = SHA-256 dela),
   "kind": tipo da mensagem ("rec", "q", "sr", "down", "ban", "rly"...),
   "ts":   marca temporal UTC da origem (segundos, float),
   "exp":  validade em segundos a partir de `ts`,
   "ver":  versão/evento (inteiro, opcional; 0 se não se aplica),
   "ttl":  saltos restantes (NÃO assinado: cada nó o decrementa ao repassar),
   "data": dados da operação (objeto JSON),
   "sig":  assinatura Ed25519 da origem sobre os campos acima, exceto `ttl`}

Por que assinar: sem assinatura, qualquer nó poderia forjar uma pesquisa "vinda" de
outro e fazer a rede inteira responder à vítima (ataque de reflexão), ou fabricar
registros de topologia. A assinatura prova a CHAVE de origem, não a pessoa.

Regras de aceitação (`EnvelopeChecker.check`):
  1. tamanho do envelope serializado ≤ `max_bytes_for(kind)` (12 KiB; 48 KiB para banimentos);
  2. campos com tipo/forma válidos; `node_id` confere com a chave pública;
  3. `ttl` entre 0 e MAX_TTL;
  4. `ts` não pode estar mais de CLOCK_SKEW no futuro e `ts + exp` não pode ter passado
     (tolerância a diferença de relógio, §7.1-d);
  5. assinatura válida;
  6. identificador ainda não visto (descarta duplicata e repetição).
"""

import json
import logging
import heapq
import threading
import time
import uuid
from collections import OrderedDict

from sharing.identity import NodeIdentity, node_id_from_public_bytes, verify_signature

log = logging.getLogger("ucd.sharing.envelope")

ENVELOPE_TYPE = "env"
MAX_ENVELOPE_BYTES = 12 * 1024
KIND_MAX_BYTES = {"ban": 48 * 1024}   # avisos de banimento levam evidências; o quadro do canal é de 64 KiB
MAX_TTL = 8
DEFAULT_TTL = 6
CLOCK_SKEW = 600.0            # tolerância de relógio: 10 min
MAX_VALIDITY = 24 * 3600.0
SIGN_PREFIX = b"ucd-env-v1\x00"

_KINDS_MAX = 16


class EnvelopeError(ValueError):
    """Envelope malformado, forjado, expirado ou repetido. `code` classifica o motivo."""

    def __init__(self, message, code="invalid"):
        super().__init__(message)
        self.code = code


def _signed_bytes(env):
    body = {k: env[k] for k in ("id", "org", "pub", "kind", "ts", "exp", "ver", "data")}
    return SIGN_PREFIX + json.dumps(body, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=False).encode("utf-8")


def make_envelope(identity: NodeIdentity, kind, data, *, ttl=DEFAULT_TTL, validity=300.0,
                  ver=0, msg_id=None, now=None):
    """Cria e assina um envelope. `data` precisa ser serializável em JSON."""
    if not isinstance(kind, str) or not kind or len(kind) > _KINDS_MAX:
        raise EnvelopeError("Tipo de mensagem inválido.")
    env = {
        "type": ENVELOPE_TYPE,
        "id": msg_id or str(uuid.uuid4()),
        "org": identity.node_id,
        "pub": identity.public_bytes.hex(),
        "kind": kind,
        "ts": float(time.time() if now is None else now),
        "exp": float(validity),
        "ver": int(ver),
        "ttl": int(ttl),
        "data": data,
    }
    env["sig"] = identity.sign(_signed_bytes(env)).hex()
    if len(encode(env)) > max_bytes_for(kind):
        raise EnvelopeError("Envelope grande demais.", code="size")
    return env


def max_bytes_for(kind):
    return KIND_MAX_BYTES.get(kind, MAX_ENVELOPE_BYTES)


def encode(env) -> bytes:
    return json.dumps(env, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def with_ttl(env, ttl):
    """Cópia do envelope com outro `ttl` (a assinatura continua valendo)."""
    out = dict(env)
    out["ttl"] = int(ttl)
    return out


def validate_shape(env):
    """Confere a forma e a assinatura (sem relógio nem duplicata). Levanta EnvelopeError."""
    if not isinstance(env, dict) or env.get("type") != ENVELOPE_TYPE:
        raise EnvelopeError("Não é um envelope.")
    for key in ("id", "org", "pub", "kind", "sig"):
        if not isinstance(env.get(key), str) or not env[key]:
            raise EnvelopeError(f"Envelope sem o campo {key}.")
    for key in ("ts", "exp"):
        v = env.get(key)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")):
            raise EnvelopeError(f"Campo {key} inválido.")
    for key in ("ver", "ttl"):
        v = env.get(key)
        if isinstance(v, bool) or not isinstance(v, int):
            raise EnvelopeError(f"Campo {key} inválido.")
    if not isinstance(env.get("data"), dict):
        raise EnvelopeError("Dados do envelope inválidos.")
    if len(env["id"]) > 64 or len(env["kind"]) > _KINDS_MAX:
        raise EnvelopeError("Campo grande demais.")
    if not (0 <= env["ttl"] <= MAX_TTL):
        raise EnvelopeError("TTL fora do limite.", code="ttl")
    if not (0 < env["exp"] <= MAX_VALIDITY):
        raise EnvelopeError("Validade fora do limite.")
    try:
        pub = bytes.fromhex(env["pub"])
        sig = bytes.fromhex(env["sig"])
    except ValueError:
        raise EnvelopeError("Chave ou assinatura inválida.") from None
    if len(pub) != 32 or len(sig) != 64 or node_id_from_public_bytes(pub) != env["org"]:
        raise EnvelopeError("A origem não confere com a chave pública.", code="forged")
    if not verify_signature(pub, sig, _signed_bytes(env)):
        raise EnvelopeError("Assinatura inválida.", code="forged")


def check_clock(env, now=None):
    """Confere a janela de validade com tolerância de relógio. Levanta EnvelopeError."""
    now = time.time() if now is None else now
    if env["ts"] > now + CLOCK_SKEW:
        raise EnvelopeError("Marca temporal no futuro.", code="clock")
    if env["ts"] + env["exp"] < now - CLOCK_SKEW:
        raise EnvelopeError("Mensagem expirada.", code="expired")


class SeenCache:
    """
    Memória das mensagens recentes (§2.4): descarta duplicatas e repetições. Tem teto de memória.

    Fase 13 (item 4 da análise): cada id fica guardado ATÉ O FIM DA JANELA EM QUE O ENVELOPE AINDA SERIA
    ACEITO (`ts + exp + CLOCK_SKEW`), não por um tempo fixo menor que a validade — senão o envelope voltava a
    valer depois que o id saía do cache e podia ser reinjetado. No estouro do teto, sai primeiro quem vence
    primeiro (e não o mais antigo), para que um fluxo de mensagens curtas não expulse as de validade longa.
    """

    def __init__(self, max_entries=100000, keep_seconds=None):
        self.max_entries = int(max_entries)
        self.keep = float(keep_seconds if keep_seconds is not None else (2 * CLOCK_SKEW + 60.0))
        self._items = {}          # id -> prazo (monotonic)
        self._heap = []           # (prazo, id), com remoção preguiçosa
        self._lock = threading.Lock()

    def add(self, msg_id, now=None, ttl=None):
        """True se é nova; False se já tinha sido vista. `ttl` (s): por quanto tempo lembrar (padrão: `keep`)."""
        now = time.monotonic() if now is None else now
        ttl = self.keep if ttl is None else max(float(ttl), self.keep)
        with self._lock:
            self._expire(now)
            if msg_id in self._items:
                return False
            deadline = now + ttl
            self._items[msg_id] = deadline
            heapq.heappush(self._heap, (deadline, msg_id))
            while len(self._items) > self.max_entries:
                if not self._pop_earliest():
                    break
            return True

    def add_env(self, env, now=None):
        """Como `add`, lembrando o id até o envelope deixar de ser aceito pelo relógio (`check_clock`)."""
        try:
            remaining = float(env["ts"]) + float(env["exp"]) + CLOCK_SKEW - time.time()
        except (KeyError, TypeError, ValueError):
            remaining = None
        return self.add(env["id"], now=now, ttl=remaining)

    def has(self, msg_id):
        with self._lock:
            return msg_id in self._items

    def _pop_earliest(self):
        while self._heap:
            deadline, key = heapq.heappop(self._heap)
            if self._items.get(key) == deadline:
                del self._items[key]
                return True
        return False

    def _expire(self, now):
        while self._heap and self._heap[0][0] <= now:
            deadline, key = heapq.heappop(self._heap)
            if self._items.get(key) == deadline:
                del self._items[key]
        if len(self._heap) > 4 * max(len(self._items), 1024):      # recompacta o monte
            self._heap = [(d, k) for k, d in self._items.items()]
            heapq.heapify(self._heap)

    def __len__(self):
        with self._lock:
            return len(self._items)


class RateBucket:
    """Balde de fichas simples (taxa por origem/por vizinho)."""

    def __init__(self, rate, burst):
        self.rate = float(rate)
        self.burst = float(burst)
        self.tokens = float(burst)
        self.stamp = time.monotonic()

    def take(self, n=1.0):
        now = time.monotonic()
        self.tokens = min(self.burst, self.tokens + (now - self.stamp) * self.rate)
        self.stamp = now
        if self.tokens >= n:
            self.tokens -= n
            return True
        return False


class BucketTable:
    """Baldes por chave com teto de memória (impede crescer sem limite sob inundação)."""

    def __init__(self, rate, burst, max_keys=4096):
        self.rate, self.burst, self.max_keys = rate, burst, max_keys
        self._buckets = OrderedDict()

    def take(self, key):
        b = self._buckets.get(key)
        if b is None:
            if len(self._buckets) >= self.max_keys:
                self._buckets.popitem(last=False)
            b = self._buckets[key] = RateBucket(self.rate, self.burst)
        else:
            self._buckets.move_to_end(key)
        return b.take()

    def drop(self, key):
        self._buckets.pop(key, None)
