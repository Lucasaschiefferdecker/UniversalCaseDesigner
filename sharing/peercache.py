"""
Fase 10 — cache persistente de pares e convites (bootstrap sem servidor central).

Sem isto, depois de reiniciar o programa o nó só reencontra a rede se o usuário digitar de novo um
endereço (ou se houver outro nó na mesma LAN). O cache guarda os pares que EFETIVAMENTE atenderam
quando discamos (`note_ok`) e os devolve ao livro de endereços na partida; a topologia (Fase 6)
decide quando discar. Endereços que falham várias vezes ou envelhecem saem sozinhos.

Convite: texto `ucd://host:porta/node_id` que um nó passa a outro por qualquer meio. Leva a
identidade esperada, então a conexão só vale se o handshake provar a mesma chave (sem isso, quem
interceptasse o endereço se passaria pelo nó).

Limites: o cache só tem o que já funcionou deste computador; não existe lista pública de sementes
(isso exigiria alguém hospedando e mantendo uma, o que o projeto não assume).
"""

import json
import os
import re
import tempfile
import time

from sharing.ids import is_content_hash
from sharing.netaddr import canonical_host, format_hostport, parse_ip

MAX_ENTRIES = 128
MAX_AGE = 30 * 86400.0
MAX_FAILS = 5
SAVE_EVERY = 10.0
_HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.\-]{0,251}[A-Za-z0-9])?$")


def valid_host(host):
    """Fase 22: nome DNS, IPv4 ou IPv6 literal (antes só aceitava nomes/IPv4: IPv6 nunca entrava no cache nem no convite)."""
    if not isinstance(host, str) or not host:
        return False
    if ":" in host or host.startswith("["):
        ip = parse_ip(host)
        return ip is not None and len(host) <= 64 and "%" not in host
    return bool(_HOST.match(host))


class PeerCache:

    def __init__(self, path, max_entries=MAX_ENTRIES, max_age=MAX_AGE):
        self.path = path
        self.max_entries = max_entries
        self.max_age = max_age
        self._items = {}                 # node_id -> {"host", "port", "last_ok", "fails"}
        self._dirty = False
        self._last_save = 0.0

    def load(self):
        """Lê o arquivo; arquivo ausente, corrompido ou com lixo vira cache vazio (nunca derruba o nó)."""
        self._items = {}
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            raw = data.get("peers") if isinstance(data, dict) else None
            if not isinstance(raw, dict):
                raw = {}
            now = time.time()
            for pid, e in raw.items():
                if not (is_content_hash(pid) and isinstance(e, dict)):
                    continue
                host, port = e.get("host"), e.get("port")
                last, fails = e.get("last_ok"), e.get("fails", 0)
                if (not valid_host(host) or isinstance(port, bool)
                        or not isinstance(port, int) or not 1 <= port <= 65535
                        or not isinstance(last, (int, float)) or not isinstance(fails, int)):
                    continue
                if now - last > self.max_age or fails >= MAX_FAILS:
                    continue
                self._items[pid] = {"host": host, "port": port, "last_ok": float(last), "fails": fails}
        except (OSError, ValueError):
            self._items = {}
        self._trim()
        return self.entries()

    def entries(self):
        """[(node_id, host, port)] do mais recente para o mais antigo."""
        order = sorted(self._items.items(), key=lambda kv: -kv[1]["last_ok"])
        return [(pid, e["host"], e["port"]) for pid, e in order]

    def __len__(self):
        return len(self._items)

    def note_ok(self, node_id, host, port):
        if not is_content_hash(node_id) or not valid_host(host):
            return
        host = canonical_host(host)
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            return
        self._items[node_id] = {"host": host, "port": port, "last_ok": time.time(), "fails": 0}
        self._dirty = True
        self._trim()
        if time.monotonic() - self._last_save >= SAVE_EVERY:
            self.save()

    def note_fail(self, node_id):
        e = self._items.get(node_id)
        if e is None:
            return
        e["fails"] += 1
        if e["fails"] >= MAX_FAILS:
            del self._items[node_id]
        self._dirty = True

    def _trim(self):
        if len(self._items) > self.max_entries:
            keep = sorted(self._items.items(), key=lambda kv: -kv[1]["last_ok"])[:self.max_entries]
            self._items = dict(keep)

    def save(self, force=False):
        """Grava de forma atômica (arquivo temporário + rename). Falha de disco é ignorada."""
        if not (self._dirty or force):
            return
        self._last_save = time.monotonic()
        try:
            folder = os.path.dirname(self.path) or "."
            os.makedirs(folder, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".peers-", dir=folder)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"v": 1, "peers": self._items}, fh)
            os.replace(tmp, self.path)
            self._dirty = False
        except OSError:
            pass


# --------------------------------------------------------------------------
# Convites
# --------------------------------------------------------------------------

def make_invite(node_id, host, port):
    if not is_content_hash(node_id) or not valid_host(host):
        raise ValueError("convite inválido")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("porta inválida")
    return f"ucd://{format_hostport(host, port)}/{node_id}"      # IPv6 entre colchetes: ucd://[2001:db8::1]:47778/<id>


def parse_invite(text):
    """-> (node_id, host, porta). Levanta ValueError se o texto não for um convite válido."""
    m = re.match(r"^ucd://(\[[0-9A-Fa-f:.]+\]|[^/:\s\[\]]+):(\d{1,5})/([0-9a-f]{64})$", (text or "").strip())
    if not m:
        raise ValueError("Convite inválido. O formato é ucd://endereço:porta/identificador (IPv6: ucd://[endereço]:porta/identificador).")
    host, port, node_id = m.group(1), int(m.group(2)), m.group(3)
    if host.startswith("["):
        host = host[1:-1]
    if not valid_host(host) or not 1 <= port <= 65535:
        raise ValueError("Convite inválido.")
    return node_id, canonical_host(host), port
