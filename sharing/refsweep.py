"""
Fase 26 — varredura dos nós de referência (sementes + bootstrap) na chegada de um nó novo.

Problema: um nó de referência pode estar ruim ou com defeito — responde ao handshake mas devolve uma rede
VAZIA (não conhece ninguém além de si). Antes desta fase as referências eram discadas em ordem aleatória e
ninguém avaliava a resposta: se a primeira que atendesse fosse a defeituosa, o nó novo ficava "conectado"
a uma ilha e não procurava as outras.

O que este módulo faz:
  - consulta as referências NA ORDEM EM QUE FORAM REGISTRADAS (embutidas primeiro, depois as do usuário da
    mais antiga para a mais nova, depois o bootstrap) até achar a rede de verdade;
  - cada consulta termina em um veredito: "useful" (a referência mostrou outros nós), "empty" (conectou,
    mas a rede dela está vazia), "full" (lotada, mas indicou alternativas) ou uma falha (inalcançável,
    identidade errada, banida...). Só "useful" e "full-com-alternativas" encerram a varredura;
  - LIMITE por rodada (`sweep_limit`): no máximo N referências consultadas, para não gastar tempo nem
    conexões à toa; referências que falharam entram em espera exponencial e são puladas nas rodadas
    seguintes, então a "janela" avança e as últimas da lista também são alcançadas;
  - se uma rodada inteira não achar nada, espera (`sweep_retry_min` dobrando até `sweep_retry_max`) e
    recomeça pela PRIMEIRA referência;
  - quando a rede é achada a varredura fica quieta; se ficar sem nenhum vizinho por `sweep_lost_grace`
    segundos, recomeça.

O que NÃO faz: não ganha confiança extra para as referências (elas entram na malha como qualquer vizinho,
sujeitas a banimento/moderação) e não baixa listas da internet.
"""

import asyncio
import logging
import random
import time

log = logging.getLogger("ucd.sharing.refsweep")

_IDLE_POLL = 2.0           # sem trabalho: reavalia a cada tanto (ou quando acordado por `nudge`)
_POLL_STEP = 0.2           # passo da espera pela resposta de uma referência
_FAIL_BACKOFF_MAX = 600.0  # teto da espera de uma referência que só falha


class ReferenceSweep:
    """Gerenciada por `TopologyManager` (`topo.sweep`). Toda a lógica roda no laço de eventos do nó."""

    def __init__(self, topo):
        self.topo = topo
        self.node = topo.node
        self.cfg = topo.cfg
        self.found = False                 # a rede de verdade já foi achada?
        self._running = False
        self._task = None
        self._wake = None
        self._reset_delay = False
        self._empty_ids = set()            # referências que conectaram mas tinham rede vazia
        self._fails = {}                   # chave -> (nº de falhas, não consultar antes de)
        self._lost_since = None
        self.stats = {"rounds": 0, "consulted": 0, "useful": 0, "empty": 0, "failed": 0, "full": 0}
        self.last_verdicts = []            # [(chave, veredito)] da última rodada (para a interface/diagnóstico)

    # ------------------------------------------------------------------ ciclo

    @property
    def active(self):
        """Verdadeiro enquanto a varredura é quem cuida de discar as referências (a manutenção as ignora)."""
        return self._running and not self.found and bool(self.node._ref_nodes)

    def start(self):
        self._wake = asyncio.Event()
        self._running = True
        self._task = asyncio.get_running_loop().create_task(self._run())

    async def close(self):
        self._running = False
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    def nudge(self, reset=False):
        """Referência nova (ou rede perdida): acorda a varredura; `reset` zera a espera entre rodadas."""
        if reset:
            self._reset_delay = True
        if self._wake is not None:
            self._wake.set()

    async def _sleep(self, seconds):
        self._wake.clear()
        try:
            await asyncio.wait_for(self._wake.wait(), seconds)
        except asyncio.TimeoutError:
            pass

    def _closed(self):
        return not self._running or self.topo._closed

    # ------------------------------------------------------------------ laço

    async def _run(self):
        delay = self.cfg.sweep_retry_min
        try:
            while not self._closed():
                if not self.cfg.auto or not self.node._accepting or not self.node._ref_nodes:
                    await self._sleep(_IDLE_POLL)
                    continue
                if self._reset_delay:
                    self._reset_delay = False
                    delay = self.cfg.sweep_retry_min
                if self.found:
                    self._watch_for_loss()
                    await self._sleep(_IDLE_POLL)
                    continue
                if self._network_ids():
                    self._mark_found()           # outro caminho (LAN, cache de vizinhos) já achou a rede
                    continue
                try:
                    ok = await self._round()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("erro na varredura de referências")
                    ok = False
                if ok:
                    delay = self.cfg.sweep_retry_min
                    self._mark_found()
                    continue
                await self._sleep(delay * random.uniform(0.8, 1.2))
                delay = min(delay * 2, self.cfg.sweep_retry_max)
        except asyncio.CancelledError:
            pass

    def _mark_found(self):
        self.found = True
        self._lost_since = None
        self.topo.nudge()                        # agora a manutenção normal enche as 15 vagas

    def _watch_for_loss(self):
        if self.node._peers:
            self._lost_since = None
            return
        now = time.monotonic()
        if self._lost_since is None:
            self._lost_since = now
        elif now - self._lost_since >= self.cfg.sweep_lost_grace:
            self.found = False
            self._lost_since = None
            self._empty_ids.clear()
            self._fails.clear()
            self.node._emit({"type": "reference_sweep_restart"})

    # ------------------------------------------------------------------ rodada

    def ordered_references(self):
        """[(node_id|None, host, porta)] na ordem de registro."""
        return list(self.node._ref_nodes)

    @staticmethod
    def _key(ref):
        return ref[0] or f"{ref[1]}:{ref[2]}"

    def _waiting(self, ref, now):
        rec = self._fails.get(self._key(ref))
        return rec is not None and rec[1] > now

    def _note_failure(self, ref):
        key = self._key(ref)
        n = self._fails.get(key, (0, 0.0))[0]
        # sempre MAIOR que a espera entre rodadas: assim a janela avança para as referências seguintes
        wait = min(self.cfg.sweep_retry_min * (2 ** (n + 1)), _FAIL_BACKOFF_MAX)
        self._fails[key] = (n + 1, time.monotonic() + wait)

    async def _round(self):
        """Consulta até `sweep_limit` referências, da mais antiga para a mais nova. True se achou a rede."""
        self.stats["rounds"] += 1
        refs = self.ordered_references()
        now = time.monotonic()
        eligible = [r for r in refs if not self._waiting(r, now)]
        if not eligible:
            eligible = refs          # todas em espera: tenta de novo mesmo assim, recomeçando pela primeira
        self.last_verdicts = []
        consulted = 0
        for ref in eligible:
            if self._closed() or consulted >= self.cfg.sweep_limit:
                break
            consulted += 1
            verdict = await self._consult(ref)
            self.last_verdicts.append((self._key(ref), verdict))
            self.stats["consulted"] += 1
            if verdict in ("useful", "full"):
                self.stats["useful" if verdict == "useful" else "full"] += 1
                self._fails.pop(self._key(ref), None)
                return True
            self.stats["empty" if verdict == "empty" else "failed"] += 1
            self._note_failure(ref)
            self.node._emit({"type": "reference_checked", "node_id": ref[0], "host": ref[1],
                             "port": ref[2], "result": verdict})
        return False

    # ----------------------------------------------------------- uma consulta

    def _network_ids(self, ref_id=None):
        """Nós de verdade conhecidos: registros do mapa (e vizinhos da referência), sem este nó, sem a
        referência e sem as referências já julgadas vazias (elas só enxergam a si mesmas)."""
        me = self.node.node_id
        ids = set(self.topo.map.known_nodes())
        if ref_id:
            ids |= self.topo.map.neighbors_of(ref_id)
        ids.discard(me)
        if ref_id:
            ids.discard(ref_id)
        ids -= self._empty_ids
        return ids

    async def _consult(self, ref):
        """Disca `ref`, espera a resposta do mapa e dá o veredito."""
        nid, host, port = ref
        try:
            res = await self.node.dial(host, port, expected_id=nid, purpose="mesh", allow_replace=False)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("falha inesperada ao consultar referência")
            return "error"
        if res.reason == "full":
            learned = 0
            for a in res.alt:
                self.node.learn_address(a["id"], a["host"], a["port"], "alt")
                learned += 1
            return "full" if learned else "empty"
        if not res.ok and res.reason != "already":
            return res.reason or "error"
        pid = res.peer_id or nid
        end = time.monotonic() + self.cfg.sweep_reply_timeout
        while True:
            if len(self._network_ids(pid)) >= self.cfg.sweep_min_useful:
                return "useful"
            if time.monotonic() >= end or self._closed():
                break
            if pid is not None and pid not in self.node._peers and not res.ok:
                break                        # já estávamos ligados, mas a conexão caiu durante a espera
            await asyncio.sleep(_POLL_STEP)
        if pid:
            self._empty_ids.add(pid)         # conectou, mas não mostrou ninguém: rede vazia (ou defeituosa)
        return "empty"

    # ------------------------------------------------------------ diagnóstico

    def status(self):
        return dict(self.stats, found=self.found, references=len(self.node._ref_nodes),
                    waiting=sum(1 for v in self._fails.values() if v[1] > time.monotonic()))
