"""
Fase 20 — vizinhança inteligente: quem guarda o quê, sem repetir cópias e sem ping às cegas.

O que já existia (Fase 3): cada vizinho da malha anuncia o que tem (`inv`/`gone`) e o `TransferManager` guarda essa
TABELA por vizinho (`providers(h)`). Este módulo acrescenta a lógica que faltava para USAR a tabela, sem rede nem
asyncio (por isso é fácil de testar):

1. REPLICAÇÃO COORDENADA (`plan_fetch`). O banco temporário (Fase 18) baixa os arquivos populares. Se todo nó fizesse
   isso, a vizinhança inteira guardaria a mesma cópia (desperdício). Agora, antes de baixar, o nó olha quantos
   vizinhos JÁ têm o arquivo. Se há cópias suficientes (`replicas`, contando a dele), não baixa. Se faltam cópias,
   quem baixa é decidido por *rendezvous hashing*: cada candidato (ele e os vizinhos que não têm o arquivo) ganha uma
   nota `sha256(dia : id : hash)` e os `faltam` melhores notas baixam. Todos calculam a MESMA ordem sem trocar uma
   mensagem, então dois nós não baixam o mesmo arquivo ao mesmo tempo por azar. O dia entra na nota: se o primeiro da
   fila não estiver guardando nada (banco desligado, disco cheio), amanhã a ordem muda e outro assume.

2. SONDAGEM (`ProbeBook`). A tabela também serve de prova de vida. Periodicamente, em sequência, o nó pergunta a cada
   vizinho "você ainda tem H?" (mensagem `has`, ~80 bytes). A resposta (`hasr`) faz três coisas ao mesmo tempo:
   prova que o vizinho está online (qualquer quadro recebido já renova o relógio da conexão, então o ping do `Node`
   deixa de ser necessário em conexões sondadas), CONFIRMA a linha da tabela e CORRIGE a tabela se a resposta for
   "não" (o vizinho apagou e a mensagem `gone` se perdeu). Vizinho que não responde várias vezes seguidas é dado como
   calado: sai da tabela e a conexão é derrubada, bem antes do tempo limite do ping.

Uma linha da tabela é uma ALEGAÇÃO do vizinho, nunca uma garantia. Quem decide algo importante com ela (deixar de
guardar um arquivo) pede antes a prova de posse (`TransferManager.verify_holder`): um bloco aleatório conferido contra
o manifesto autenticado. Mentir só custa tempo, porque todo download continua conferido pelo hash do conteúdo.
"""

import hashlib
import random
import time

MIN_REPLICAS = 0       # 0 = desligado (todo nó baixa o que quiser, como antes da Fase 20)
MAX_REPLICAS = 5
DEFAULT_REPLICAS = 2

# Fase 21 — piso de disponibilidade: com menos de `min_online` nós ONLINE servindo o arquivo, a regra de não repetir
# cópias (acima) é suspensa e o nó baixa. Evita que, em redes pequenas, a única cópia fique em um só nó.
MIN_ONLINE = 0         # 0 = sem piso (só a regra de vizinhança decide)
MAX_ONLINE = 50
DEFAULT_MIN_ONLINE = 5


def day_salt(now=None):
    """Número do dia (UTC). Troca a ordem do rendezvous 1 vez por dia."""
    return int((time.time() if now is None else now) // 86400)


def rendezvous_score(node_id, h, salt=0):
    """Nota determinística de `node_id` para o arquivo `h`: quanto MAIOR, mais cedo na fila para guardá-lo."""
    digest = hashlib.sha256(f"{int(salt)}:{node_id}:{h}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big")


def is_scarce(online, minimum=DEFAULT_MIN_ONLINE):
    """
    Fase 21: True se `h` está pouco disponível e, por isso, deve ser baixado MESMO que a vizinhança já tenha cópias
    suficientes. `online` = nº de nós online que servem o arquivo agora (respondentes da busca na rede).
    Menos que `minimum` -> escasso. `minimum` <= 0 desliga o piso. Contagem desconhecida (None, texto, negativo,
    bool) é tratada como escassa: na dúvida, baixa (sobra uma cópia em vez de faltar).
    """
    if isinstance(minimum, bool) or not isinstance(minimum, int) or minimum <= 0:
        return False
    if isinstance(online, bool) or not isinstance(online, int) or online < 0:
        return True
    return online < minimum


def plan_fetch(h, me, holders, others, replicas=DEFAULT_REPLICAS, salt=0):
    """
    Decide se `me` deve baixar `h` para o próprio cache.

    `holders`  vizinhos que (verificadamente) já têm `h`; `others`  vizinhos conectados que NÃO têm;
    `replicas` quantas cópias a vizinhança deve ter no total, contando a de `me`.
    Retorna (baixar: bool, motivo: str) com motivo em {"desligado", "replicado", "minha vez", "outro vizinho"}.
    """
    if replicas <= 0:
        return True, "desligado"
    held = set(holders)
    held.discard(me)
    missing = replicas - len(held)
    if missing <= 0:
        return False, "replicado"
    pool = (set(others) - held) | {me}
    ranked = sorted(pool, key=lambda p: (-rendezvous_score(p, h, salt), p))
    if me in ranked[:missing]:
        return True, "minha vez"
    return False, "outro vizinho"


class ProbeBook:
    """
    Agenda e contabilidade das sondagens `has`/`hasr` (sem E/S; o relógio é sempre passado de fora).

    Por vizinho: quando é a próxima sondagem, a que está no ar (nonce -> (hash, instante)), quantas falharam em
    sequência e quando foi a última resposta. No máximo UMA sondagem no ar por vizinho, e as sondagens dos vizinhos
    começam espalhadas no tempo (nunca todas no mesmo instante).
    """

    def __init__(self, interval=20.0, timeout=10.0, max_misses=3, rng=None):
        self.interval = max(0.01, float(interval))
        self.timeout = max(0.01, float(timeout))
        self.max_misses = max(1, int(max_misses))
        self._rng = rng or random.Random()
        self._peers = {}

    def _get(self, pid, now):
        st = self._peers.get(pid)
        if st is None:
            st = self._peers[pid] = {"next": now + self._rng.uniform(0.0, self.interval), "out": {},
                                     "misses": 0, "last_ok": None, "cursor": 0}
        return st

    def forget(self, pid):
        self._peers.pop(pid, None)

    def peers(self):
        return list(self._peers)

    def due(self, now, pids):
        """Vizinhos (de `pids`) que devem ser sondados agora: chegou a hora e não há sondagem no ar."""
        out = []
        for pid in pids:
            st = self._get(pid, now)
            if not st["out"] and st["next"] <= now:
                out.append(pid)
        return out

    def pick(self, pid, inventory):
        """Próximo hash da tabela de `pid` a perguntar, em rodízio (todos os hashes são conferidos com o tempo)."""
        if not inventory:
            return None
        ordered = sorted(inventory)
        st = self._peers.get(pid)
        if st is None:
            return ordered[0]
        h = ordered[st["cursor"] % len(ordered)]
        st["cursor"] += 1
        return h

    def sent(self, pid, nonce, h, now):
        st = self._get(pid, now)
        st["out"][nonce] = (h, now)
        st["next"] = now + self.interval

    def answered(self, pid, nonce, now):
        """Registra a resposta. Retorna o hash perguntado, ou None se o nonce não é de nenhuma sondagem no ar."""
        st = self._peers.get(pid)
        if st is None or nonce not in st["out"]:
            return None
        h, _ = st["out"].pop(nonce)
        st["misses"] = 0
        st["last_ok"] = now
        return h

    def expired(self, now):
        """Sondagens sem resposta no prazo: [(pid, hash)]. Cada uma conta uma falha seguida para o vizinho."""
        out = []
        for pid, st in self._peers.items():
            for nonce, (h, t0) in list(st["out"].items()):
                if now - t0 >= self.timeout:
                    del st["out"][nonce]
                    st["misses"] += 1
                    out.append((pid, h))
        return out

    def misses(self, pid):
        st = self._peers.get(pid)
        return st["misses"] if st else 0

    def is_silent(self, pid):
        return self.misses(pid) >= self.max_misses

    def last_ok(self, pid):
        st = self._peers.get(pid)
        return st["last_ok"] if st else None

    def reset(self, pid, now):
        """Recomeça a contagem de `pid` (depois de tratá-lo como calado)."""
        st = self._peers.get(pid)
        if st is not None:
            st["misses"] = 0
            st["out"].clear()
            st["next"] = now + self.interval
