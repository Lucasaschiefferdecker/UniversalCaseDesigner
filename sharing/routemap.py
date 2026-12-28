"""
Mapa de rotas (arquitetura v1.1, §2.5).

É um registro LÓGICO da rede, não uma garantia de que as conexões anunciadas estejam
ativas. Cada nó publica apenas o PRÓPRIO registro (envelope assinado, tipo "rec"):

  data = {"nbrs": {node_id_do_vizinho: [host, porta] ou None, ...},   # ≤ 15
          "deg": quantos vizinhos tem, "cap": limite de conexões (15),
          "port": porta TCP em que escuta,
          "st": "up" | "joining" (ainda sincronizando banimentos) | "leaving"}
  ver  = versão do registro (cresce sempre; baseada no relógio em ms e no último valor)
  exp  = validade em segundos (renovada periodicamente)

Como cada nó só assina o próprio registro, ninguém consegue fabricar a lista de vizinhos de
outro. Um nó pode mentir sobre si mesmo; por isso o mapa é só uma dica: capacidade e
disponibilidade precisam ser confirmadas na negociação da conexão (§2.2).

Regras:
  - versão maior vence; igual e idêntica = duplicata; MENOR = antiga (descartada);
  - mesma versão com conteúdo diferente, ambas assinadas pelo mesmo nó = EQUIVOCAÇÃO, prova
    verificável de adulteração (alimenta o banimento distribuído, sharing/bans.py);
  - um registro vale até `ts + exp`; depois some do mapa (validade das informações);
  - falhas anunciadas por vizinhos marcam o nó como SUSPEITO (não removem): a ausência de
    resposta não é falha definitiva (§2.3). Um registro mais novo do próprio nó limpa a suspeita;
  - para redes grandes o mapa é parcial: há teto de registros e `snapshot` devolve só um resumo.
"""

from sharing.addrpolicy import is_safe_remote_address
import random
import threading
import time
from collections import deque

from sharing.envelope import CLOCK_SKEW

REC_KIND = "rec"
MAX_NEIGHBORS_IN_RECORD = 32


def validate_record_data(data, allow_private=False):
    """Confere o conteúdo de um registro. Devolve uma cópia normalizada ou levanta ValueError."""
    if not isinstance(data, dict):
        raise ValueError("Registro inválido.")
    nbrs = data.get("nbrs")
    if not isinstance(nbrs, dict) or len(nbrs) > MAX_NEIGHBORS_IN_RECORD:
        raise ValueError("Lista de vizinhos inválida.")
    clean = {}
    for nid, addr in nbrs.items():
        if not (isinstance(nid, str) and len(nid) == 64 and all(c in "0123456789abcdef" for c in nid)):
            raise ValueError("Vizinho inválido.")
        if addr is None:
            clean[nid] = None
            continue
        if (not isinstance(addr, list) or len(addr) != 2 or not isinstance(addr[0], str)
                or not 0 < len(addr[0]) <= 64 or isinstance(addr[1], bool)
                or not isinstance(addr[1], int) or not 1 <= addr[1] <= 65535):
            raise ValueError("Endereço de vizinho inválido.")
        # endereço inseguro (loopback, LAN, hostname, porta de serviço) não derruba o
        # registro, mas também nunca vira destino de discagem: vira "sem endereço".
        clean[nid] = ([addr[0], addr[1]]
                      if is_safe_remote_address(addr[0], addr[1], allow_private) else None)
    deg, cap, port = data.get("deg"), data.get("cap"), data.get("port")
    for v in (deg, cap, port):
        if isinstance(v, bool) or not isinstance(v, int):
            raise ValueError("Registro com número inválido.")
    if not (0 <= deg <= 1024 and 1 <= cap <= 1024 and 1 <= port <= 65535):
        raise ValueError("Registro com número fora do limite.")
    if data.get("st") not in ("up", "joining", "leaving"):
        raise ValueError("Estado inválido.")
    return {"nbrs": clean, "deg": deg, "cap": cap, "port": port, "st": data["st"]}


class RouteMap:
    """Registros conhecidos, indexados pelo node_id de origem. Seguro entre threads."""

    def __init__(self, self_id, max_records=5000):
        self.self_id = self_id
        self.max_records = int(max_records)
        self._recs = {}            # org -> {"env", "data", "ver", "until"}
        self._suspect = {}         # org -> {"by", "at", "ver"}
        self._lock = threading.RLock()

    # ---------------------------------------------------------- atualização

    def update(self, env, data, now=None):
        """
        Aplica um registro já validado (envelope + `validate_record_data`).
        Retorna ("new" | "newer" | "same" | "stale" | "equivocation", extra).
        Em "equivocation", `extra` = (envelope_antigo, envelope_novo).
        """
        now = time.time() if now is None else now
        org, ver = env["org"], env["ver"]
        until = env["ts"] + env["exp"]
        with self._lock:
            cur = self._recs.get(org)
            if cur is not None:
                if ver < cur["ver"]:
                    return "stale", None
                if ver == cur["ver"]:
                    old = cur["env"]
                    if old["sig"] == env["sig"] or all(old[k] == env[k] for k in ("data", "ts", "exp")):
                        return "same", None
                    return "equivocation", (old, env)
            if until < now - CLOCK_SKEW:
                return "stale", None
            status = "new" if cur is None else "newer"
            self._recs[org] = {"env": env, "data": data, "ver": ver, "until": until}
            sus = self._suspect.get(org)
            if sus is not None and ver > sus["ver"]:
                del self._suspect[org]
            self._evict_locked(now)
            return status, None

    def _evict_locked(self, now):
        if len(self._recs) <= self.max_records:
            return
        # primeiro os vencidos; depois os que vencem antes (nunca o próprio registro)
        for org in [o for o, r in self._recs.items() if r["until"] < now and o != self.self_id]:
            del self._recs[org]
        while len(self._recs) > self.max_records:
            victim = min((o for o in self._recs if o != self.self_id),
                         key=lambda o: self._recs[o]["until"], default=None)
            if victim is None:
                break
            del self._recs[victim]
            self._suspect.pop(victim, None)

    def prune(self, now=None):
        """Remove registros vencidos. Retorna os node_id removidos."""
        now = time.time() if now is None else now
        with self._lock:
            gone = [o for o, r in self._recs.items() if r["until"] < now and o != self.self_id]
            for o in gone:
                del self._recs[o]
                self._suspect.pop(o, None)
            return gone

    def forget(self, org):
        with self._lock:
            self._recs.pop(org, None)
            self._suspect.pop(org, None)

    # ------------------------------------------------------------- suspeitas

    def mark_suspect(self, target, reporter, ver, now=None):
        """Um vizinho relatou que `target` não responde. Só marca (não remove)."""
        now = time.time() if now is None else now
        with self._lock:
            cur = self._recs.get(target)
            if cur is not None and cur["ver"] > ver:
                return False   # o próprio nó já publicou algo mais novo que o relato
            self._suspect[target] = {"by": reporter, "at": now, "ver": ver}
            if len(self._suspect) > self.max_records:
                oldest = min(self._suspect, key=lambda k: self._suspect[k]["at"])
                del self._suspect[oldest]
            return True

    def is_suspect(self, org):
        with self._lock:
            return org in self._suspect

    def clear_suspect(self, org):
        with self._lock:
            self._suspect.pop(org, None)

    # -------------------------------------------------------------- consulta

    def get(self, org):
        with self._lock:
            r = self._recs.get(org)
            return None if r is None else {"ver": r["ver"], "data": r["data"], "until": r["until"],
                                           "suspect": org in self._suspect}

    def version_of(self, org):
        with self._lock:
            r = self._recs.get(org)
            return 0 if r is None else r["ver"]

    def known_nodes(self):
        with self._lock:
            return list(self._recs)

    def __len__(self):
        with self._lock:
            return len(self._recs)

    def neighbors_of(self, org):
        with self._lock:
            r = self._recs.get(org)
            return set() if r is None else set(r["data"]["nbrs"])

    def adjacent(self, a, b):
        """Verdadeiro se o mapa indica que `a` e `b` estão ligados (qualquer um dos lados diz)."""
        with self._lock:
            ra, rb = self._recs.get(a), self._recs.get(b)
            return bool((ra and b in ra["data"]["nbrs"]) or (rb and a in rb["data"]["nbrs"]))

    def address_of(self, org):
        """Melhor endereço [host, porta] conhecido de `org` (visto por algum vizinho dele)."""
        with self._lock:
            rec = self._recs.get(org)
            for other, r in self._recs.items():
                addr = r["data"]["nbrs"].get(org)
                if addr:
                    return tuple(addr)
            return None

    def spare_of(self, org, now=None):
        """Vagas livres anunciadas por `org` (0 se desconhecido, vencido ou suspeito)."""
        now = time.time() if now is None else now
        with self._lock:
            r = self._recs.get(org)
            if r is None or r["until"] < now or org in self._suspect or r["data"]["st"] != "up":
                return 0
            return max(0, r["data"]["cap"] - r["data"]["deg"])

    def candidates(self, exclude=(), now=None, only_spare=True):
        """
        Nós conhecidos como possíveis destinos: [(node_id, (host, porta), vagas)].
        Sem suspeitos nem vencidos; `only_spare` mantém só os que anunciam vaga.
        A ordem é embaralhada (evita todos os novatos baterem no mesmo nó).
        """
        now = time.time() if now is None else now
        exclude = set(exclude)
        out = []
        with self._lock:
            for org, r in self._recs.items():
                if org == self.self_id or org in exclude or org in self._suspect:
                    continue
                if r["until"] < now or r["data"]["st"] != "up":
                    continue
                spare = max(0, r["data"]["cap"] - r["data"]["deg"])
                if only_spare and spare <= 0:
                    continue
                addr = self.address_of(org)
                if addr is None:
                    continue
                out.append((org, addr, spare))
        random.shuffle(out)
        out.sort(key=lambda t: -t[2])      # quem tem mais vagas primeiro (estável após o shuffle)
        return out

    def shortest_path(self, src, dst, avoid=()):
        """Caminho [src, ..., dst] pelos registros conhecidos (BFS), ou None."""
        avoid = set(avoid)
        with self._lock:
            graph = {}
            for org, r in self._recs.items():
                if org in self._suspect:
                    continue
                for n in r["data"]["nbrs"]:
                    graph.setdefault(org, set()).add(n)
                    graph.setdefault(n, set()).add(org)
        if src == dst:
            return [src]
        prev = {src: None}
        queue = deque([src])
        while queue:
            cur = queue.popleft()
            for nxt in graph.get(cur, ()):
                if nxt in prev or (nxt in avoid and nxt != dst):
                    continue
                prev[nxt] = cur
                if nxt == dst:
                    path = [dst]
                    while prev[path[-1]] is not None:
                        path.append(prev[path[-1]])
                    return path[::-1]
                queue.append(nxt)
        return None

    def digest(self, limit=400):
        """{org: versão} (resumo para sincronização incremental)."""
        with self._lock:
            items = list(self._recs.items())
        if len(items) > limit:
            items = random.sample(items, limit)
        return {o: r["ver"] for o, r in items}

    def snapshot(self, have=None, limit=100, now=None):
        """
        Envelopes de registros para enviar a um par. `have` ({org: versão} do par) filtra o que ele
        já tem; com mais de `limit` candidatos devolve um resumo: primeiro quem tem vaga livre.
        """
        now = time.time() if now is None else now
        have = have or {}
        with self._lock:
            rows = [(o, r) for o, r in self._recs.items()
                    if r["until"] >= now and have.get(o, -1) < r["ver"]]
        random.shuffle(rows)
        rows.sort(key=lambda t: -(t[1]["data"]["cap"] - t[1]["data"]["deg"] > 0))
        return [r["env"] for _, r in rows[:limit]]

    def stats(self):
        with self._lock:
            spare = sum(1 for r in self._recs.values() if r["data"]["deg"] < r["data"]["cap"])
            return {"records": len(self._recs), "suspects": len(self._suspect), "with_spare": spare}
