"""
Armazenamento distribuído (Fases 3 e 6.5): troca de pacotes entre pares por hash, em BLOCOS e
de VÁRIAS FONTES ao mesmo tempo (arquitetura v1.1, §5 e §6).

Roda DENTRO do loop asyncio do nó (sharing/node.py); não importa Qt.
Só dados circulam: um pacote recebido é validado por `ContentStore.put` (tamanho, SHA-256,
JSON, esquema, `validate_project_data`) e nunca é interpretado como código.

SEPARAÇÃO DE CAMADAS (§6). O que viaja na malha de descoberta (conexões limitadas a 15):
  inv   {"type":"inv","hashes":[h,...]}    "tenho estes" (anúncio, ≤ 256 por msg)
  gone  {"type":"gone","hashes":[h,...]}   "deixei de ter estes"
O CONTEÚDO viaja em conexões de transferência separadas (`Node.ensure_link`), que não contam
no limite da malha. Sem endereço discável (ex.: atrás de NAT) cai-se, como último recurso, na
conexão da malha (`allow_mesh_fallback`); a travessia de NAT de verdade é da Fase 8.
  mf    {"type":"mf","hash":h}                       pede o manifesto
  mfr   {"type":"mfr","hash":h,"size":N,"bs":B,
         "blocks":["<b64 sha256 do bloco>",...]}      manifesto: tamanho, tamanho do bloco, hashes
  getb  {"type":"getb","hash":h,"i":k[,"z":1]}        pede o bloco k (`z`:1 = aceito o bloco compactado)
  blk   {"type":"blk","hash":h,"i":k,"data":"<b64>"[,"z":1]}  o bloco k (`z`:1 = `data` é um fluxo zlib do bloco)
  nf    {"type":"nf","hash":h,"reason":r}            recusa; r = missing|busy|rate|disabled|blocked
  cancel{"type":"cancel","hash":h}                   "pare de enviar / não quero mais"
  has   {"type":"has","hash":h,"n":nonce}            Fase 20, pela malha: "você ainda tem h?" (sondagem)
  hasr  {"type":"hasr","hash":h,"n":nonce,"ok":b}    Fase 20: resposta; `ok` false = "não tenho (mais)"

VIZINHANÇA INTELIGENTE (Fase 20, ver sharing/neighborindex.py). A tabela `inventory` de cada vizinho (alimentada por
`inv`/`gone`) é conferida em rodízio por `has`/`hasr`: a resposta prova que o vizinho está online (substitui o ping
nas conexões sondadas), confirma a linha da tabela e a corrige se o vizinho já não tem o arquivo. Vizinho calado
(`probe_max_misses` falhas seguidas) sai da tabela e a conexão é derrubada. `verify_holder` pede a prova de posse:
manifesto (raiz conferida contra metadados autenticados) + UM bloco aleatório conferido contra o manifesto.

COMPACTAÇÃO NA REDE (Fase 19). O hash do arquivo e o manifesto são sempre do conteúdo SEM compactar; só o
transporte de cada bloco é compactado (zlib, sharing/squash.py), e só se quem pede avisou (`"z":1`) e o bloco
compactado for menor. Quem recebe descompacta (limitado ao tamanho do bloco) e confere o bloco contra o
manifesto como sempre. Par antigo (sem `z`) continua recebendo e mandando blocos crus. O que chega é gravado
compactado no disco (`ContentStore.put(compress=True)`) e só vira texto puro quando o usuário o abre.

DOWNLOAD MULTIFONTE (§5)
  - Fontes: pares da malha que anunciaram o hash (`inv`) e "sementes" vindas de uma pesquisa na
    rede (`add_seeds`). Cada fonte recebe um `mf` e depois pedidos `getb` (até `pipeline_depth`
    simultâneos por fonte): quem responde mais rápido recebe mais blocos, sem agendamento central.
  - Manifesto: o mapa de blocos (size, bs, hashes). Fontes que concordam (mesma raiz
    SHA-256 do manifesto) votam; vence a raiz com mais votos. Se a raiz esperada já é conhecida
    (resposta de pesquisa), só ela vale.
  - Cada bloco é conferido contra o manifesto ao chegar. Bloco ruim é descartado, o bloco volta
    para a fila e a fonte é penalizada (2 blocos ruins = fonte descartada para esse hash).
  - ENTRADA GRADUAL DE SEMENTES (Fase 19): o download começa com UMA semente — a que respondeu primeiro (quem
    mandou antes o pacote de sementes). Se em `seed_step_time` (10 s) o arquivo não terminou, entra mais uma
    (a melhor das demais), e mais uma a cada 10 s, até `max_sources` (15 por padrão). Semente que cai é
    reposta na hora (a vaga continua aberta). `seed_step_time=0` liga todas de uma vez (comportamento antigo).
  - SEMENTES (limite e velocidade): o pedido conecta a várias sementes, até `max_sources`.
    Com o limite cheio e ainda havendo sementes conhecidas, `probe_sources` candidatas extras entram "de
    teste"; depois de `probe_min_time` s medindo a velocidade real (bytes/s numa janela, não o número de
    blocos), as MAIS LENTAS saem e só ficam as mais rápidas (a poda não penaliza: a semente lenta volta a
    ser candidata depois de `slow_penalty` s). A velocidade observada de cada semente é lembrada e as mais
    rápidas são tentadas primeiro nos próximos downloads.
  - Estados de bloco: faltando -> pedido -> verificado. Fonte que cai/atrasa tem seus blocos
    pendentes redistribuídos; os verificados são mantidos (a transferência retoma, não recomeça).
  - No final, redundância deliberada: com poucos blocos restantes e fonte ociosa, o bloco
    lento é pedido também a outra fonte; vale o primeiro a chegar.
  - Ao terminar, o hash do arquivo inteiro e o esquema são conferidos (`ContentStore.put`). Se
    falhar, nada é gravado, todas as fontes que contribuíram são penalizadas para esse hash e
    tenta-se a raiz alternativa, se houver.

Regras do servidor:
  - só serve se `serve_enabled`; no máx. `max_uploads` (e `max_uploads_per_peer`) transferências
    (sessões por hash) simultâneas; taxa de saída opcional (`upload_rate_bps`);
  - pedidos limitados por balde de fichas por par; abuso persistente derruba a conexão;
  - hashes bloqueados localmente (`is_blocked`) nunca são anunciados nem servidos.

Disponibilidade != existência: `providers(h)` lista só pares CONECTADOS que anunciaram o hash.
Sem fontes o conteúdo é "indisponível" (não "inexistente").
"""

import asyncio
import base64
import binascii
import hashlib
import json
import logging
import os
import random
import time
from collections import OrderedDict
from dataclasses import dataclass

from sharing import squash
from sharing.errors import ShareError
from sharing.ids import is_content_hash
from sharing.neighborindex import ProbeBook
from sharing.package import MAX_PACKAGE_BYTES
from sharing.power import SearchPriority
from sharing.secure_channel import ChannelError

log = logging.getLogger("ucd.sharing.transfer")

CHUNK_SIZE = 32 * 1024          # tamanho de bloco padrão (mantido o nome da Fase 3)
BLOCK_SIZE = CHUNK_SIZE
MIN_BLOCK_SIZE = 4 * 1024
# base64 de 32 KiB (~43,7 KB) + cabeçalho JSON cabe com folga em 64 KiB.
MIN_FRAME_FOR_TRANSFER = 48 * 1024
TRANSFER_KINDS = frozenset({"inv", "gone", "mf", "mfr", "getb", "blk", "nf", "cancel", "has", "hasr"})
_PROOF_KINDS = frozenset({"mfr", "blk", "nf"})      # respostas que a prova de posse intercepta
DATA_KINDS = frozenset({"mf", "mfr", "getb", "blk", "nf", "cancel"})

_NF_REASONS = ("missing", "busy", "rate", "disabled", "blocked")
ZCACHE_BYTES = 4 * 1024 * 1024    # cache de blocos já compactados para servir
SESSION_IDLE = 3.0              # sessão de envio sem pedidos por tanto tempo deixa de contar


def _ceil_div(a, b):
    return -(-a // b)


def manifest_root(size, bs, digests):
    """Raiz do manifesto: SHA-256 de "size:bs:" + hashes dos blocos concatenados (hex)."""
    return hashlib.sha256(f"{size}:{bs}:".encode() + b"".join(digests)).hexdigest()


def build_manifest(data, bs=BLOCK_SIZE):
    """Manifesto de `data`: {"size","bs","digests":[bytes],"root"}."""
    size = len(data)
    digests = [hashlib.sha256(data[i:i + bs]).digest() for i in range(0, size, bs)] or [hashlib.sha256(b"").digest()]
    return {"size": size, "bs": bs, "digests": digests, "root": manifest_root(size, bs, digests)}


@dataclass
class TransferConfig:
    """Limites de recursos. Podem ser alterados em tempo de execução."""
    serve_enabled: bool = True           # servir pacotes a outros pares
    fetch_enabled: bool = True           # baixar pacotes de outros pares
    reshare_downloaded: bool = True      # anunciar o que baixou (vira provedor)
    max_downloads: int = 3               # recebimentos simultâneos (arquivos)
    max_uploads: int = 4                 # transferências servidas simultâneas (total)
    max_uploads_per_peer: int = 2
    upload_rate_bps: int = 0             # bytes/s de saída; 0 = sem limite
    download_rate_bps: int = 0           # Fase 9: bytes/s de entrada (média, vale p/ todos os downloads); 0 = sem limite
    max_store_bytes: int = 0             # cota de disco; 0 = sem limite
    auto_evict: bool = True              # Fase 9: cota cheia -> remove os pacotes de outros menos usados (nunca os seus/fixados)
    transfer_timeout: float = 15.0       # sem progresso -> abandona
    tick_interval: float = 0.5           # ritmo do agendador COM downloads em andamento
    idle_tick_interval: float = 5.0      # sem download em andamento, só pedidos esperando (vence prazos)
    max_inventory_per_msg: int = 256
    max_remote_inventory: int = 5000     # hashes lembrados por par
    requests_per_sec: float = 20.0       # pedidos de manifesto por par (balde)
    request_burst: int = 40
    blocks_per_sec: float = 400.0        # pedidos de bloco por par (balde)
    block_burst: int = 128
    max_violations: int = 50             # mensagens indevidas antes de derrubar o par
    max_wanted: int = 1000
    want_ttl: float = 3600.0             # desiste de um pedido sem provedor
    max_attempts: int = 6                # falhas (não "ocupado") por pedido
    retry_backoff: float = 1.0           # espera base após falha (dobra a cada tentativa)
    busy_backoff: float = 3.0            # espera antes de reusar par "ocupado"
    penalty_seconds: float = 120.0       # par que enviou lixo fica de fora desse hash
    max_sources: int = 15                # sementes simultâneas por arquivo (limite; só as mais rápidas ficam)
    seed_step_time: float = 10.0         # Fase 19: começa com 1 semente; +1 a cada tanto tempo sem terminar (0 = todas já)
    compress_wire: bool = True           # Fase 19: pede/envia blocos compactados (zlib) na rede
    store_compressed: bool = True        # Fase 19: grava no disco, compactado, o que baixa (abrir descompacta de vez)
    probe_sources: int = 2               # candidatas extras testadas por vez com o limite cheio
    probe_min_time: float = 2.5          # quanto tempo uma semente de teste tem para mostrar a velocidade
    rebalance_interval: float = 2.0      # de quanto em quanto tempo se mede e se poda/troca sementes
    slow_penalty: float = 45.0           # semente podada por lenta só volta a ser candidata depois disto
    speed_memory: int = 512              # velocidades de sementes lembradas (entre downloads)
    pipeline_depth: int = 4              # blocos pedidos em paralelo a cada fonte
    block_timeout: float = 5.0           # bloco pedido e não recebido -> redistribui
    mf_wait: float = 0.3                 # espera por um 2º manifesto para comparar
    endgame_after: float = 1.0           # bloco lento é pedido também a outra fonte
    endgame_blocks: int = 3              # ...quando faltam poucos
    serve_cache_bytes: int = 24 * 1024 * 1024
    probe_enabled: bool = True           # Fase 20: sonda os vizinhos (`has`) em vez de depender só do ping
    probe_interval: float = 20.0         # Fase 20: de quanto em quanto tempo cada vizinho é sondado (1 hash por vez)
    probe_timeout: float = 10.0          # Fase 20: sem `hasr` neste prazo = falha
    probe_max_misses: int = 3            # Fase 20: falhas seguidas até o vizinho ser dado como calado
    proof_timeout: float = 15.0          # Fase 20: prazo da prova de posse (manifesto + 1 bloco)


class _Bucket:
    def __init__(self, rate, burst):
        self.rate = float(rate)
        self.burst = float(burst)
        self.tokens = float(burst)
        self.stamp = time.monotonic()

    def take(self):
        now = time.monotonic()
        self.tokens = min(self.burst, self.tokens + (now - self.stamp) * self.rate)
        self.stamp = now
        if self.tokens >= 1.0:
            self.tokens -= 1.0
            return True
        return False


class _PeerState:
    def __init__(self, cfg):
        self.inventory = set()
        self.mesh = False                # há conexão da malha com este par
        self.link = False                # há conexão de transferência
        self.sessions = {}               # hash -> {"t","n","served"} (lado servidor)
        self.serving = {}                # tarefa de envio -> hash
        self.downloads = set()           # hashes que baixamos (também) deste par
        self.bucket = _Bucket(cfg.requests_per_sec, cfg.request_burst)
        self.block_bucket = _Bucket(cfg.blocks_per_sec, cfg.block_burst)
        self.violations = 0
        self.cancelled = {}              # hash -> monotonic até quando ignorar mensagens atrasadas
        self.confirmed = {}              # Fase 20: hash -> monotonic da última confirmação (`hasr` ok / prova de posse)


class _Want:
    def __init__(self, h, persistent):
        self.hash = h
        self.persistent = persistent     # request() mantém; fetch() não
        self.waiters = []
        self.created = time.monotonic()
        self.attempts = 0
        self.next_try = 0.0
        self.penalized = {}              # peer_id -> monotonic até quando evitar
        self.seeds = {}                  # peer_id -> {"hints": [(host,porta)], "until"}
        self.heard = {}                  # peer_id -> ordem em que ficamos sabendo que tem o arquivo (1ª = mais cedo)
        self._heard_seq = 0
        self.expected_root = None        # raiz do manifesto vinda de metadados autenticados
        self.resume = None               # blocos já verificados (retomada sem reiniciar)
        self.last_error = None


def _hear(want, pid):
    """Registra (uma vez) a ordem em que `pid` apareceu como quem tem o arquivo."""
    if pid not in want.heard:
        want.heard[pid] = want._heard_seq
        want._heard_seq += 1
    return want.heard[pid]


class _Source:
    def __init__(self, peer_id, hints=()):
        self.peer_id = peer_id
        self.hints = list(hints)
        self.ready = False               # canal aberto
        self.mf_sent = False
        self.inflight = {}               # i -> instante do pedido
        self.bad = 0
        self.busy_until = 0.0
        self.bytes = 0
        self.failed = False
        self.speed = 0.0                 # bytes/s (média móvel por bloco; ordena o envio de pedidos)
        self.last_rx = time.monotonic()
        self.root = None                 # raiz do manifesto que esta fonte anunciou
        self.added = time.monotonic()
        self.ready_at = None             # quando o canal abriu (começa a medir a velocidade aqui)
        self.probe = False               # entrou como candidata de teste (limite já cheio)
        self.win_start = None            # janela de medição de vazão
        self.win_bytes = 0
        self.rate = 0.0                  # vazão medida (bytes/s, média móvel das janelas)
        self.rated = False

    def sample(self, now):
        """Fecha a janela de medição (>= 0,5 s) e atualiza `rate`. Fonte que não entregou nada rende 0."""
        if self.win_start is None:
            return
        dt = now - self.win_start
        if dt < 0.5:
            return
        r = self.win_bytes / dt
        self.rate = r if not self.rated else 0.5 * self.rate + 0.5 * r
        self.rated = True
        self.win_start = now
        self.win_bytes = 0


class _Download:
    def __init__(self, h):
        self.hash = h
        self.sources = {}                # peer_id -> _Source
        self.size = None
        self.bs = None
        self.n = None
        self.digests = None
        self.root = None
        self.state = None                # bytearray: 0 falta, 1 pedido, 2 verificado
        self.blocks = {}                 # i -> bytes verificados
        self.votes = {}                  # raiz -> {"m": manifesto, "voters": [ids]}
        self.first_vote_at = None
        self.tried_roots = set()
        self.contrib = {}                # peer_id -> bytes verificados vindos dele
        self.wire = 0                    # bytes de blocos que realmente passaram pela rede (compactados ou não)
        self.started = time.monotonic()
        self.last_progress = self.started
        self.last_emit = 0.0
        self.finalizing = False
        self.announced = False
        self.last_rebalance = self.started
        self.last_probe = self.started

    def peer_ids_empty(self):
        return not self.sources

    @property
    def received(self):
        return sum(len(b) for b in self.blocks.values())

    def block_len(self, i):
        return self.bs if i < self.n - 1 else self.size - (self.n - 1) * self.bs

    def block_map(self):
        if self.state is None:
            return ""
        return "".join(".rv"[s] for s in self.state)


STALE_GRACE = 30.0  # mensagens já em trânsito após cancelar/falhar são ignoradas sem punir


class TransferManager:
    """
    Parâmetros:
      store        ContentStore local
      send         corrotina `send(peer_id, bytes) -> bool` na MALHA (anúncios `inv`/`gone`)
      emit         função `emit(dict)` para eventos (o nó fornece)
      config       TransferConfig (mutável em tempo de execução)
      is_blocked   função opcional `is_blocked(hash) -> bool` (política local)
      send_data    corrotina para mensagens de CONTEÚDO (conexão de transferência; o nó cai na malha
                   quando não há endereço discável). Padrão: o mesmo que `send`.
      ensure_link  corrotina `ensure_link(peer_id, hints) -> "link" | "mesh" | None`
    """

    def __init__(self, store, send, emit, config=None, is_blocked=None, send_data=None, ensure_link=None,
                 own_author_id=None, gate=None, governor=None, drop_peer=None):
        self.gate = gate or SearchPriority()     # a busca tem prioridade sobre servir blocos (sharing/power.py)
        self.governor = governor                 # ActivityGovernor do nó (None nos testes isolados)
        self.store = store
        self.own_author_id = own_author_id   # Fase 9: o que é deste autor nunca é removido pela cota
        self._send = send
        self._send_data_cb = send_data or send
        self._ensure_link = ensure_link
        self._emit_cb = emit
        self.cfg = config or TransferConfig()
        self.is_blocked = is_blocked
        self._peers = {}
        self._wanted = {}
        self._downloads = {}             # hash -> _Download
        self._pace_next = 0.0
        self._dl_next = 0.0              # Fase 9: instante em que o "canal" de entrada fica livre
        self._dl_timer = None
        self._blobs = OrderedDict()      # hash -> (bytes, manifesto): cache de quem serve
        self._blob_bytes = 0
        self._zcache = OrderedDict()     # (hash, i) -> bloco compactado (b"" = não compensa): Fase 19
        self._zbytes = 0
        self._roots = OrderedDict()      # hash -> {"bs","root"}: o que a busca precisa, sem reler o arquivo
        self._speeds = OrderedDict()     # peer_id -> bytes/s observados (lembrados entre downloads)
        self._tick_wake = None           # acorda o agendador quando surge trabalho (ele dorme sem trabalho)
        self._ticker = None
        self._tasks = set()
        self._closed = False
        self._drop_peer = drop_peer        # Fase 20: corrotina `drop_peer(peer_id)` que derruba a conexão de um par calado
        self._book = ProbeBook(self.cfg.probe_interval, self.cfg.probe_timeout, self.cfg.probe_max_misses)
        self._has_waiters = {}             # (peer_id, nonce) -> (hash, future): sondagem sob demanda
        self._proofs = {}                  # (peer_id, hash) -> estado da prova de posse em andamento
        self._prober = None
        self.probe_stats = {"sent": 0, "answered": 0, "corrected": 0, "silent": 0, "proofs_ok": 0,
                            "proofs_failed": 0}

    # ---------------------------------------------------------------- ciclo

    def start(self):
        loop = asyncio.get_running_loop()
        self._ticker = loop.create_task(self._tick_loop())
        self._prober = loop.create_task(self._probe_loop())

    async def close(self):
        self._closed = True
        if self._dl_timer is not None:
            self._dl_timer.cancel()
            self._dl_timer = None
        tasks = list(self._tasks)
        if self._ticker is not None:
            tasks.append(self._ticker)
        if self._prober is not None:
            tasks.append(self._prober)
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for want in list(self._wanted.values()):
            self._finish_want(want, error="O nó foi encerrado.")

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

    # ------------------------------------------------------------ pares

    def peer_connected(self, peer_id):
        """
        Conexão da MALHA com `peer_id` passou a valer. O estado do par é criado de forma SÍNCRONA
        (a primeira mensagem dele pode chegar antes de qualquer tarefa agendada); só o envio do
        inventário é assíncrono.
        """
        if self._closed:
            return
        st = self._peers.get(peer_id)
        if st is None:
            st = self._peers[peer_id] = _PeerState(self.cfg)
        st.mesh = True
        st.inventory = set()
        st.confirmed = {}
        self._spawn(self._send_inventory(peer_id))

    def peer_disconnected(self, peer_id):
        st = self._peers.get(peer_id)
        if st is None:
            return
        st.mesh = False
        st.inventory = set()
        st.confirmed = {}
        self._book.forget(peer_id)
        self._channel_changed(peer_id)

    def link_connected(self, peer_id):
        """Conexão de TRANSFERÊNCIA com `peer_id` (fora do limite da malha) passou a valer."""
        if self._closed:
            return
        st = self._peers.get(peer_id)
        if st is None:
            st = self._peers[peer_id] = _PeerState(self.cfg)
        st.link = True
        for dl in self._downloads.values():
            if peer_id in dl.sources:
                self._drive(dl)

    def link_disconnected(self, peer_id):
        st = self._peers.get(peer_id)
        if st is None:
            return
        st.link = False
        self._channel_changed(peer_id)

    def _channel_changed(self, peer_id):
        st = self._peers.get(peer_id)
        if st is None:
            return
        if not st.mesh and not st.link:
            for task in list(st.serving):
                task.cancel()
            del self._peers[peer_id]
            for dl in list(self._downloads.values()):
                if peer_id in dl.sources:
                    self._drop_source(dl, peer_id, "O par desconectou durante a transferência.",
                                      penalize=False, notify=False)
        else:
            # trocou de canal: o que estava em voo pode ter se perdido; repede
            for dl in list(self._downloads.values()):
                src = dl.sources.get(peer_id)
                if src is not None:
                    self._requeue_inflight(dl, src)
                    if src.root is None:
                        src.mf_sent = False
                    self._drive(dl)
        self._pump()

    def link_in_use(self, peer_id):
        st = self._peers.get(peer_id)
        if st is not None and (st.serving or st.sessions):
            return True
        return any(peer_id in dl.sources for dl in self._downloads.values())

    async def _send_inventory(self, peer_id):
        if not self.cfg.serve_enabled:
            return
        hashes = await self._run_blocking(self.store.hashes)
        hashes = sorted(h for h in hashes if not self._blocked(h))
        step = max(1, self.cfg.max_inventory_per_msg)
        for i in range(0, len(hashes), step):
            await self._send_json(peer_id, {"type": "inv", "hashes": hashes[i:i + step]})

    def _blocked(self, h):
        if self.is_blocked is None:
            return False
        try:
            return bool(self.is_blocked(h))
        except Exception:  # pragma: no cover
            log.exception("is_blocked falhou")
            return False

    async def _send_json(self, peer_id, obj):
        """Mensagem de ANÚNCIO, pela malha."""
        payload = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        try:
            return bool(await self._send(peer_id, payload))
        except (ChannelError, OSError):
            return False

    async def _send_data_json(self, peer_id, obj):
        """Mensagem de CONTEÚDO, pela conexão de transferência (§6)."""
        payload = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        try:
            return bool(await self._send_data_cb(peer_id, payload))
        except (ChannelError, OSError):
            return False

    async def announce(self, hashes):
        """Avisa todos os pares da malha que passamos a ter `hashes`."""
        if not self.cfg.serve_enabled:
            return
        hashes = [h for h in hashes if is_content_hash(h) and not self._blocked(h)]
        step = max(1, self.cfg.max_inventory_per_msg)
        for i in range(0, len(hashes), step):
            for pid, st in list(self._peers.items()):
                if st.mesh:
                    await self._send_json(pid, {"type": "inv", "hashes": hashes[i:i + step]})

    async def unannounce(self, hashes):
        hashes = [h for h in hashes if is_content_hash(h)]
        step = max(1, self.cfg.max_inventory_per_msg)
        for i in range(0, len(hashes), step):
            for pid, st in list(self._peers.items()):
                if st.mesh:
                    await self._send_json(pid, {"type": "gone", "hashes": hashes[i:i + step]})

    # ----------------------------------------------------- consultas (loop)

    def providers(self, h):
        """Pares conectados à malha que anunciaram `h`."""
        return sorted(pid for pid, st in self._peers.items() if st.mesh and h in st.inventory)

    def provider_count(self, h):
        """Quantos pares conectados anunciaram `h` (barato: usado pela busca da Fase 4)."""
        return sum(1 for st in self._peers.values() if st.mesh and h in st.inventory)

    def availability(self, h):
        if self.store.has(h):
            state = "local"
        elif self.providers(h):
            state = "available"
        else:
            state = "unavailable"
        want = self._wanted.get(h)
        return {
            "hash": h, "state": state, "providers": len(self.providers(h)),
            "seeds": len(want.seeds) if want is not None else 0,
            "wanted": want is not None, "downloading": h in self._downloads,
        }

    def _active_sessions(self):
        now = time.monotonic()
        total = 0
        for st in self._peers.values():
            for h in [h for h, s in st.sessions.items() if now - s["t"] > SESSION_IDLE]:
                del st.sessions[h]
            total += len(st.sessions)
        return total

    def status(self):
        downloads = []
        for d in self._downloads.values():
            top = max(d.contrib, key=d.contrib.get) if d.contrib else next(iter(d.sources), None)
            downloads.append({
                "hash": d.hash, "from": top, "size": d.size, "received": d.received,
                "sources": [p for p, s in d.sources.items() if not s.failed],
                "seed_limit": self._allowed_sources(d, time.monotonic()),
                "wire": d.wire,
                "blocks": d.block_map(),
            })
        return {
            "downloads": downloads,
            "uploads": self._active_sessions(),
            "wanted": len(self._wanted),
            "known_remote_hashes": sum(len(s.inventory) for s in self._peers.values()),
            "links": sum(1 for s in self._peers.values() if s.link),
            "neighbors": sum(1 for s in self._peers.values() if s.mesh),
            "probes": dict(self.probe_stats),
        }

    # ------------------------------------------------------ pedidos (loop)

    def request(self, h, seeds=None, expected_root=None):
        """Registra interesse em `h` (não bloqueia). Baixa quando houver fonte."""
        if not is_content_hash(h):
            raise ShareError("Hash inválido.")
        if self.store.has(h):
            return "local"
        if not self.cfg.fetch_enabled:
            raise ShareError("O download de pacotes está desligado.")
        if self._blocked(h):
            raise ShareError("Este conteúdo está oculto pela política local.")
        want = self._wanted.get(h)
        if want is None:
            if len(self._wanted) >= self.cfg.max_wanted:
                raise ShareError("Fila de pedidos cheia.")
            want = self._wanted[h] = _Want(h, persistent=True)
        else:
            want.persistent = True
        if seeds or expected_root:
            self._take_seeds(want, seeds, expected_root)
        self._poke()
        self._pump()
        return "queued"

    async def fetch(self, h, timeout, seeds=None, expected_root=None):
        """Pede `h` e espera chegar. Levanta ShareError se falhar/expirar."""
        if not is_content_hash(h):
            raise ShareError("Hash inválido.")
        if self.store.has(h):
            return True
        if not self.cfg.fetch_enabled:
            raise ShareError("O download de pacotes está desligado.")
        if self._blocked(h):
            raise ShareError("Este conteúdo está oculto pela política local.")
        want = self._wanted.get(h)
        if want is None:
            if len(self._wanted) >= self.cfg.max_wanted:
                raise ShareError("Fila de pedidos cheia.")
            want = self._wanted[h] = _Want(h, persistent=False)
        if seeds or expected_root:
            self._take_seeds(want, seeds, expected_root)
        fut = asyncio.get_running_loop().create_future()
        want.waiters.append(fut)
        self._poke()
        self._pump()
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise ShareError(
                "Tempo esgotado: nenhum par conectado entregou este conteúdo "
                "(pode estar indisponível no momento)."
            ) from None
        finally:
            if fut in want.waiters:
                want.waiters.remove(fut)
            if (self._wanted.get(h) is want and not want.waiters and not want.persistent):
                self._drop_want(want)

    def add_seeds(self, h, seeds, expected_root=None):
        """Acrescenta sementes (vindas de uma pesquisa na rede) a um pedido em andamento."""
        want = self._wanted.get(h)
        if want is None:
            return False
        self._take_seeds(want, seeds, expected_root)
        self._pump()
        return True

    def _take_seeds(self, want, seeds, expected_root):
        now = time.monotonic()
        for s in seeds or []:
            if not isinstance(s, dict) or not isinstance(s.get("id"), str) or len(s["id"]) != 64:
                continue
            hints = []
            for hint in (s.get("hints") or [])[:4]:
                if (isinstance(hint, (list, tuple)) and len(hint) == 2 and isinstance(hint[0], str)
                        and isinstance(hint[1], int) and not isinstance(hint[1], bool) and 1 <= hint[1] <= 65535):
                    hints.append((hint[0][:64], hint[1]))
            if len(want.seeds) >= 32 and s["id"] not in want.seeds:
                continue
            want.seeds[s["id"]] = {"hints": hints, "until": now + 600.0}
            _hear(want, s["id"])
        if (isinstance(expected_root, str) and len(expected_root) == 64
                and all(c in "0123456789abcdef" for c in expected_root) and want.expected_root is None):
            want.expected_root = expected_root

    def cancel(self, h):
        want = self._wanted.get(h)
        if want is None:
            return False
        self._finish_want(want, error="Cancelado.")
        return True

    def _drop_want(self, want):
        self._wanted.pop(want.hash, None)
        dl = self._downloads.get(want.hash)
        if dl is not None and not dl.finalizing:
            self._abort_download(dl, "Pedido cancelado.", penalize=False, notify=True,
                                 count_attempt=False, requeue=False)

    def _finish_want(self, want, error=None):
        self._wanted.pop(want.hash, None)
        dl = self._downloads.get(want.hash)
        if dl is not None and not dl.finalizing and error is not None:
            self._abort_download(dl, error, penalize=False, notify=True,
                                 count_attempt=False, requeue=False)
        for fut in want.waiters:
            if fut.done():
                continue
            if error is None:
                fut.set_result(True)
            else:
                fut.set_exception(ShareError(error))
        want.waiters = []

    # --------------------------------------------------------- agendador

    def _poke(self):
        """Há trabalho novo (pedido, download, fonte): acorda o agendador se ele dormia."""
        if self._tick_wake is not None:
            self._tick_wake.set()
        gov = self.governor
        if gov is not None:
            gov.touch()

    async def _tick_wait(self):
        """Dorme conforme o trabalho: 0,5 s com download em andamento; com pedidos só esperando fonte, até o
        próximo prazo (nova tentativa) ou `idle_tick_interval`; e SEM trabalho nenhum, só acorda quando alguém
        pedir algo (não gasta CPU à toa em segundo plano)."""
        if self._tick_wake is None:
            self._tick_wake = asyncio.Event()
        if self._downloads:
            await asyncio.sleep(self.cfg.tick_interval)
            return
        timeout = None
        if self._wanted:
            now = time.monotonic()
            timeout = self.cfg.idle_tick_interval
            retries = [w.next_try - now for w in self._wanted.values() if w.next_try > now]
            if retries:
                timeout = max(0.1, min(timeout, min(retries)))
        self._tick_wake.clear()
        try:
            await asyncio.wait_for(self._tick_wake.wait(), timeout)
        except asyncio.TimeoutError:
            pass

    async def _tick_loop(self):
        try:
            while not self._closed:
                await self._tick_wait()
                now = time.monotonic()
                for dl in list(self._downloads.values()):
                    if dl.finalizing:
                        continue
                    if now - dl.last_progress > self.cfg.transfer_timeout:
                        self._abort_download(dl, "Tempo esgotado esperando o par.", penalize=True, notify=True)
                        continue
                    for src in list(dl.sources.values()):
                        late = [i for i, t in src.inflight.items() if now - t > self.cfg.block_timeout]
                        if late:
                            self._drop_source(dl, src.peer_id, "O par demorou demais para entregar blocos.",
                                              penalize=True, notify=True)
                    if dl.peer_ids_empty():
                        continue
                    self._rebalance(dl, now)
                    self._drive(dl)
                for want in list(self._wanted.values()):
                    if (want.persistent and want.hash not in self._downloads
                            and now - want.created > self.cfg.want_ttl):
                        self._emit({"type": "transfer_failed", "hash": want.hash,
                                    "reason": "Nenhum par ofereceu este conteúdo a tempo.",
                                    "final": True})
                        self._finish_want(want, error="Nenhum par ofereceu este conteúdo a tempo.")
                self._pump()
        except asyncio.CancelledError:
            pass

    def _candidates(self, want, dl, now):
        """[(peer_id, hints)] que podem servir `want.hash` agora."""
        out = {}
        for pid, st in self._peers.items():
            if st.mesh and want.hash in st.inventory:
                out[pid] = []
        for pid, info in list(want.seeds.items()):
            if info["until"] < now:
                del want.seeds[pid]
                continue
            out.setdefault(pid, info["hints"])
            if pid in out and not out[pid]:
                out[pid] = info["hints"]
        return [(pid, hints) for pid, hints in out.items()
                if want.penalized.get(pid, 0.0) <= now and (dl is None or pid not in dl.sources)]

    def _pump(self):
        """Cria downloads para pedidos pendentes e acrescenta fontes aos que já existem."""
        if self._closed or not self.cfg.fetch_enabled:
            return
        now = time.monotonic()
        for want in list(self._wanted.values()):
            h = want.hash
            if self.store.has(h):
                self._finish_want(want)
                continue
            dl = self._downloads.get(h)
            if dl is None:
                if len(self._downloads) >= self.cfg.max_downloads or now < want.next_try:
                    continue
                if not self._candidates(want, None, now):
                    continue
                dl = self._new_download(want)
            if dl.finalizing:
                continue
            live = sum(1 for s in dl.sources.values() if not s.failed)
            room = self._allowed_sources(dl, now) - live
            if room > 0:
                if live == 0:
                    picks = self._first_candidates(want, dl, now)[:room]
                else:
                    picks = self._ranked_candidates(want, dl, now)[:room]
                for pid, hints in picks:
                    self._add_source(dl, pid, hints)

    def _allowed_sources(self, dl, now):
        """Fase 19: quantas sementes podem estar ligadas AGORA. Começa em 1 e sobe 1 a cada `seed_step_time` s
        de download sem terminar, até `_source_limit` (o máximo). Passo <= 0: o máximo desde o início."""
        limit = self._source_limit(dl)
        step = self.cfg.seed_step_time
        if not step or step <= 0:
            return limit
        return max(1, min(limit, 1 + int((now - dl.started) // step)))

    def _first_candidates(self, want, dl, now):
        """Primeira semente de um download: a que RESPONDEU PRIMEIRO (ordem em que ficamos sabendo que tem o
        arquivo, vinda do pacote de sementes da pesquisa ou do anúncio do vizinho); empate impossível, pois cada
        uma tem sua ordem."""
        cands = self._candidates(want, dl, now)
        for pid, _ in cands:
            _hear(want, pid)
        cands.sort(key=lambda c: want.heard[c[0]])
        return cands

    def _ranked_candidates(self, want, dl, now):
        """Candidatas em ordem de preferência: sementes de velocidade conhecida e alta primeiro; as que nunca
        foram medidas vêm logo depois (merecem teste); as conhecidamente lentas por último. Empate: quem está
        menos ocupado servindo outros downloads nossos, e depois sorteio (espalha a carga entre as sementes)."""
        cands = self._candidates(want, dl, now)
        if not cands:
            return cands
        random.shuffle(cands)
        known = [self._speeds[c[0]] for c in cands if c[0] in self._speeds]
        best = max(known) if known else 0.0
        optimistic = best * 0.75           # sem medição: logo abaixo das melhores conhecidas

        def key(c):
            pid = c[0]
            speed = self._speeds.get(pid, optimistic if known else 0.0)
            load = len(self._peers[pid].downloads) if pid in self._peers else 0
            return (-speed, load)
        cands.sort(key=key)
        return cands

    def _source_limit(self, dl):
        """Quantas sementes vale ter agora: `max_sources`, mas sem passar do que o arquivo comporta
        (cada semente custa um handshake cifrado; para 2 blocos não adianta abrir 8)."""
        limit = max(1, int(self.cfg.max_sources))
        if dl.n is not None:
            limit = min(limit, max(2, dl.n))
        return limit

    def _remember_speed(self, pid, rate):
        if not rate or rate <= 0:
            return
        old = self._speeds.pop(pid, None)
        self._speeds[pid] = rate if old is None else 0.5 * old + 0.5 * rate
        while len(self._speeds) > max(8, self.cfg.speed_memory):
            self._speeds.popitem(last=False)

    def _rebalance(self, dl, now):
        """Mede a velocidade das sementes, poda as mais lentas acima do limite e testa candidatas novas.

        1) toda semente fecha uma janela de medição (bytes/s de verdade);
        2) acima do limite (as de teste já tiveram `probe_min_time` s), saem as mais lentas até sobrar o limite;
        3) no limite, com sementes ainda não tentadas e blocos por baixar, entram até `probe_sources` de teste."""
        cfg = self.cfg
        if dl.finalizing or dl.n is None or now - dl.last_rebalance < cfg.rebalance_interval:
            return
        dl.last_rebalance = now
        live = [s for s in dl.sources.values() if not s.failed]
        for s in live:
            s.sample(now)
            if s.rated:
                self._remember_speed(s.peer_id, s.rate)
        limit = self._source_limit(dl)
        missing = dl.state.count(0)
        if len(live) > limit and missing > 0:
            measured = [s for s in live if s.ready_at is not None and s.rated
                        and now - s.ready_at >= cfg.probe_min_time]
            excess = min(len(live) - limit, len(measured))
            if excess > 0:
                measured.sort(key=lambda s: (s.rate, s.speed))
                want = self._want_of(dl)
                for src in measured[:excess]:
                    if want is not None:
                        want.penalized[src.peer_id] = now + cfg.slow_penalty   # volta a ser candidata depois
                    self._drop_source(dl, src.peer_id, "Semente mais lenta que as demais.",
                                      penalize=False, notify=True)
                    if self._downloads.get(dl.hash) is not dl:
                        return
            return
        probing = [s for s in live if s.probe and (s.ready_at is None or now - s.ready_at < cfg.probe_min_time)]
        if (len(live) >= limit and not probing and missing > max(cfg.endgame_blocks, 0)
                and cfg.probe_sources > 0 and now - dl.last_probe >= cfg.rebalance_interval):
            want = self._want_of(dl)
            if want is None:
                return
            fresh = self._ranked_candidates(want, dl, now)[:cfg.probe_sources]
            if fresh:
                dl.last_probe = now
                for pid, hints in fresh:
                    self._add_source(dl, pid, hints, probe=True)

    def _new_download(self, want):
        dl = _Download(want.hash)
        r = want.resume
        if r is not None:
            dl.size, dl.bs, dl.n, dl.digests, dl.root = r["size"], r["bs"], r["n"], r["digests"], r["root"]
            dl.state = bytearray(dl.n)
            dl.blocks = dict(r["blocks"])
            for i in dl.blocks:
                dl.state[i] = 2
        self._downloads[want.hash] = dl
        self._poke()
        return dl

    def _add_source(self, dl, pid, hints, probe=False):
        src = _Source(pid, hints)
        src.probe = probe
        dl.sources[pid] = src
        st = self._peers.get(pid)
        if st is not None:
            st.downloads.add(dl.hash)
        self._spawn(self._open_source(dl, src))

    async def _open_source(self, dl, src):
        how = None
        if self._ensure_link is not None:
            try:
                how = await self._ensure_link(src.peer_id, src.hints)
            except Exception:
                log.exception("falha ao abrir conexão de transferência")
        else:
            how = "mesh" if src.peer_id in self._peers else None
        if self._downloads.get(dl.hash) is not dl or dl.sources.get(src.peer_id) is not src:
            return
        if how is None:
            self._drop_source(dl, src.peer_id, "Não foi possível abrir conexão com a fonte.",
                              penalize=False, notify=False, soft=True)
            return
        src.ready = True
        src.last_rx = src.ready_at = src.win_start = time.monotonic()
        self._drive(dl)

    # --------------------------------------------- download: manifesto e blocos

    def _want_of(self, dl):
        return self._wanted.get(dl.hash)

    def _drive(self, dl):
        """Faz o que dá para avançar: pedir manifestos, escolher a raiz, pedir blocos."""
        if dl.finalizing or self._closed or self._downloads.get(dl.hash) is not dl:
            return
        now = time.monotonic()
        for src in dl.sources.values():
            if src.ready and not src.mf_sent and not src.failed and src.busy_until <= now:
                src.mf_sent = True
                self._spawn(self._ask(dl, src, {"type": "mf", "hash": dl.hash}))
        if dl.n is None:
            self._maybe_start_blocks(dl)
        if dl.n is not None:
            self._schedule(dl)

    async def _ask(self, dl, src, obj):
        ok = await self._send_data_json(src.peer_id, obj)
        if not ok and dl.sources.get(src.peer_id) is src:
            self._drop_source(dl, src.peer_id, "Não foi possível pedir ao par.", penalize=False,
                              notify=False)

    def _maybe_start_blocks(self, dl, force=False):
        if dl.n is not None or not dl.votes:
            return
        want = self._want_of(dl)
        now = time.monotonic()
        options = {r: v for r, v in dl.votes.items() if r not in dl.tried_roots}
        if not options:
            return
        expected = want.expected_root if want is not None else None
        if expected is not None and expected in options:
            pick = expected
        else:
            if expected is not None:
                return           # só vale a raiz autenticada pelos metadados
            pick = max(options, key=lambda r: len(options[r]["voters"]))
            asked = sum(1 for s in dl.sources.values() if s.mf_sent and not s.failed)
            elapsed = now - (dl.first_vote_at or now)
            if not (len(options[pick]["voters"]) >= 2 or asked <= 1 or elapsed >= self.cfg.mf_wait or force):
                self._spawn(self._manifest_deadline(dl))
                return
        self._adopt(dl, pick)

    async def _manifest_deadline(self, dl):
        try:
            await asyncio.sleep(self.cfg.mf_wait)
        except asyncio.CancelledError:
            return
        if self._downloads.get(dl.hash) is dl:
            self._maybe_start_blocks(dl, force=True)
            self._drive(dl)

    def _adopt(self, dl, root):
        m = dl.votes[root]["m"]
        if self._quota_blocks(m["size"], dl.hash):
            self._abort_download(dl, "Cota de armazenamento excedida.", penalize=False, notify=True,
                                 count_attempt=False, requeue=False)
            return
        dl.size, dl.bs, dl.digests, dl.root = m["size"], m["bs"], m["digests"], root
        dl.n = len(dl.digests)
        dl.state = bytearray(dl.n)
        dl.blocks = {}
        dl.contrib = {}
        voters = dl.votes[root]["voters"]
        self._emit({"type": "transfer_started", "hash": dl.hash, "from": voters[0], "size": dl.size,
                    "sources": len([s for s in dl.sources.values() if not s.failed])})
        dl.last_progress = time.monotonic()

    def _requeue_inflight(self, dl, src):
        for i in list(src.inflight):
            if dl.state is not None and dl.state[i] == 1 and not any(
                    i in s.inflight for s in dl.sources.values() if s is not src):
                dl.state[i] = 0
        src.inflight.clear()

    def _schedule(self, dl):
        if dl.n is None or dl.finalizing:
            return
        cfg, now = self.cfg, time.monotonic()
        needed = [i for i in range(dl.n) if dl.state[i] == 0]
        ready = [s for s in dl.sources.values()
                 if s.ready and not s.failed and s.root == dl.root and s.busy_until <= now]
        ready.sort(key=lambda s: -s.speed)
        for src in ready:
            batch = []
            while len(src.inflight) < cfg.pipeline_depth and needed:
                if not self._download_slot(dl, needed[0], now):
                    break                    # Fase 9: limite de entrada; o temporizador volta aqui
                i = needed.pop(0)
                dl.state[i] = 1
                src.inflight[i] = now
                batch.append(i)
            if batch:
                self._spawn(self._request_blocks(dl, src, batch))
        if not needed:
            pending = [i for i in range(dl.n) if dl.state[i] == 1]
            if 0 < len(pending) <= cfg.endgame_blocks:
                for src in ready:
                    if len(src.inflight) >= cfg.pipeline_depth:
                        continue
                    for i in pending:
                        oldest = min((s.inflight[i] for s in dl.sources.values() if i in s.inflight),
                                     default=now)
                        if i not in src.inflight and now - oldest >= cfg.endgame_after:
                            src.inflight[i] = now           # redundância deliberada para o último bloco
                            self._spawn(self._request_blocks(dl, src, [i]))
                            break

    # ----------------------------------- Fase 9: limite de velocidade de entrada

    def _download_slot(self, dl, i, now):
        """True se o próximo bloco pode ser PEDIDO agora sem passar de `download_rate_bps`.

        O limite é na média: cada bloco pedido "ocupa" o canal por `tamanho / taxa` segundos, e o
        próximo só é pedido depois disso. É global (todos os downloads e fontes dividem). Quando
        adia, avisa o download de que a espera é nossa (não é falha do par) e agenda a retomada."""
        rate = self.cfg.download_rate_bps
        if not rate or rate <= 0:
            return True
        if self._dl_next > now:
            dl.last_progress = now           # a espera é por NOSSA causa: não conta para o "tempo esgotado"
            self._arm_download_timer(self._dl_next - now)
            return False
        size = dl.block_len(i) if dl.n else (dl.bs or BLOCK_SIZE)
        self._dl_next = now + size / float(rate)
        return True

    def _arm_download_timer(self, delay):
        if self._dl_timer is not None or self._closed:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # pragma: no cover - sempre chamado dentro do laço
            return
        self._dl_timer = loop.call_later(max(0.001, delay), self._resume_downloads)

    def _resume_downloads(self):
        self._dl_timer = None
        if self._closed:
            return
        for dl in list(self._downloads.values()):
            if dl.n is not None and not dl.finalizing:
                self._schedule(dl)

    async def _request_blocks(self, dl, src, idxs):
        for i in idxs:
            msg = {"type": "getb", "hash": dl.hash, "i": i}
            if self.cfg.compress_wire:
                msg["z"] = 1                       # Fase 19: aceito o bloco compactado
            ok = await self._send_data_json(src.peer_id, msg)
            if not ok:
                if dl.sources.get(src.peer_id) is src:
                    self._drop_source(dl, src.peer_id, "Não foi possível pedir ao par.", penalize=False,
                                      notify=False)
                return

    # ------------------------------------------------- fontes: falha e descarte

    def _drop_source(self, dl, pid, reason, *, penalize, notify, forget=False, soft=False):
        src = dl.sources.pop(pid, None)
        if src is None:
            return
        src.failed = True
        src.sample(time.monotonic())
        if src.rated and not penalize:
            self._remember_speed(pid, src.rate)
        self._requeue_inflight(dl, src)
        now = time.monotonic()
        st = self._peers.get(pid)
        if st is not None:
            st.downloads.discard(dl.hash)
            if len(st.cancelled) > 256:
                st.cancelled = {k: v for k, v in st.cancelled.items() if v > now}
            st.cancelled[dl.hash] = now + STALE_GRACE
            if forget:
                st.inventory.discard(dl.hash)
            if notify:
                self._spawn(self._send_data_json(pid, {"type": "cancel", "hash": dl.hash}))
        want = self._want_of(dl)
        if want is not None:
            want.last_error = reason
            if forget:
                want.seeds.pop(pid, None)
            if penalize:
                want.penalized[pid] = now + self.cfg.penalty_seconds
            elif soft:
                want.penalized[pid] = now + 2.0
        if not dl.sources and not dl.finalizing:
            self._stalled(dl, reason, soft=soft)
        else:
            self._drive(dl)

    def _snapshot_resume(self, dl, want):
        if want is not None and dl.n is not None and dl.blocks:
            want.resume = {"size": dl.size, "bs": dl.bs, "n": dl.n, "digests": dl.digests,
                           "root": dl.root, "blocks": dict(dl.blocks)}

    def _stalled(self, dl, reason, soft=False):
        """Sem nenhuma fonte viva: guarda o que já foi verificado e espera novas fontes (retomada)."""
        want = self._want_of(dl)
        self._snapshot_resume(dl, want)
        self._release_download(dl)
        if want is None:
            return
        now = time.monotonic()
        if not soft:
            want.attempts += 1
        want.next_try = now + (min(self.cfg.retry_backoff * (2 ** max(want.attempts - 1, 0)), 30.0)
                               if want.attempts > 1 else 0.0)
        give_up = self._closed or want.attempts >= self.cfg.max_attempts
        if not soft or give_up:
            self._emit({"type": "transfer_failed", "hash": dl.hash, "reason": reason,
                        "final": bool(give_up)})
        if give_up:
            self._finish_want(want, error=f"Falhou após várias tentativas: {reason}")
        self._pump()

    def _release_download(self, dl):
        if self._downloads.get(dl.hash) is dl:
            del self._downloads[dl.hash]
        for pid in list(dl.sources):
            st = self._peers.get(pid)
            if st is not None:
                st.downloads.discard(dl.hash)
        dl.blocks = {}

    def _abort_download(self, dl, reason, *, penalize, notify, count_attempt=True, requeue=True):
        """Encerra o download inteiro (todas as fontes)."""
        if self._downloads.get(dl.hash) is not dl:
            return
        now = time.monotonic()
        want = self._want_of(dl)
        for pid in list(dl.sources):
            st = self._peers.get(pid)
            if st is not None:
                st.cancelled[dl.hash] = now + STALE_GRACE
                if notify:
                    self._spawn(self._send_data_json(pid, {"type": "cancel", "hash": dl.hash}))
            if penalize and want is not None:
                want.penalized[pid] = now + self.cfg.penalty_seconds
        if requeue:
            self._snapshot_resume(dl, want)
        self._release_download(dl)
        if want is None:
            return
        want.last_error = reason
        if count_attempt:
            want.attempts += 1
        want.next_try = now + (min(self.cfg.retry_backoff * (2 ** max(want.attempts - 1, 0)), 30.0)
                               if want.attempts > 1 or penalize else 0.0)
        give_up = (not requeue) or self._closed or want.attempts >= self.cfg.max_attempts
        self._emit({"type": "transfer_failed", "hash": dl.hash, "reason": reason, "final": bool(give_up)})
        if give_up:
            self._finish_want(
                want, error=reason if not requeue else f"Falhou após várias tentativas: {reason}")
        self._pump()

    # ---------------------------------------------------- mensagens (loop)

    async def handle(self, peer_id, msg):
        """Trata uma mensagem de transferência. ChannelError derruba a conexão."""
        state = self._peers.get(peer_id)
        if state is None or self._closed:
            return
        kind = msg.get("type")
        if kind in _PROOF_KINDS and self._proofs:
            ph = msg.get("hash")
            if isinstance(ph, str) and (peer_id, ph) in self._proofs:
                self._on_proof_msg(peer_id, state, msg)
                return
        if kind == "inv":
            self._on_inv(peer_id, state, msg)
        elif kind == "gone":
            self._on_gone(state, msg)
        elif kind == "mf":
            await self._on_mf(peer_id, state, msg)
        elif kind == "getb":
            await self._on_getb(peer_id, state, msg)
        elif kind == "mfr":
            self._on_mfr(peer_id, state, msg)
        elif kind == "blk":
            self._on_blk(peer_id, state, msg)
        elif kind == "nf":
            self._on_nf(peer_id, state, msg)
        elif kind == "cancel":
            self._on_cancel(state, msg)
        elif kind == "has":
            await self._on_has(peer_id, state, msg)
        elif kind == "hasr":
            self._on_hasr(peer_id, state, msg)

    def _violation(self, peer_id, state, why):
        state.violations += 1
        log.debug("violação de %s: %s", peer_id[:12], why)
        if state.violations >= self.cfg.max_violations:
            raise ChannelError("Par enviou mensagens indevidas demais.")

    def _hash_list(self, peer_id, state, msg):
        hashes = msg.get("hashes")
        if not isinstance(hashes, list) or len(hashes) > self.cfg.max_inventory_per_msg:
            self._violation(peer_id, state, "lista de hashes inválida")
            return []
        valid = [h for h in hashes if is_content_hash(h)]
        if len(valid) != len(hashes):
            self._violation(peer_id, state, "hash malformado")
        return valid

    def _on_inv(self, peer_id, state, msg):
        added = 0
        for h in self._hash_list(peer_id, state, msg):
            if h in state.inventory:
                continue
            if len(state.inventory) >= self.cfg.max_remote_inventory:
                break
            state.inventory.add(h)
            added += 1
            want = self._wanted.get(h)
            if want is not None:
                _hear(want, peer_id)
        if added:
            self._emit({"type": "inventory", "from": peer_id, "added": added,
                        "total": len(state.inventory)})
            self._pump()

    def _on_gone(self, state, msg):
        hashes = msg.get("hashes")
        if isinstance(hashes, list):
            for h in hashes[: self.cfg.max_inventory_per_msg]:
                if isinstance(h, str):
                    state.inventory.discard(h)
                    state.confirmed.pop(h, None)

    def _on_cancel(self, state, msg):
        h = msg.get("hash")
        if not isinstance(h, str):
            return
        state.sessions.pop(h, None)
        for task, th in list(state.serving.items()):
            if th == h:
                task.cancel()

    # ------------------------------------------------------------ servir

    async def _nf(self, peer_id, h, reason):
        await self._send_data_json(peer_id, {"type": "nf", "hash": h, "reason": reason})

    def _session_ok(self, state, h):
        """Abre (ou renova) a sessão de envio de `h` para este par, respeitando os limites."""
        now = time.monotonic()
        total = self._active_sessions()
        sess = state.sessions.get(h)
        if sess is not None:
            sess["t"] = now
            return True
        if total >= self.cfg.max_uploads or len(state.sessions) >= self.cfg.max_uploads_per_peer:
            return False
        state.sessions[h] = {"t": now, "n": None, "served": set()}
        return True

    async def _admission(self, peer_id, state, h, bucket):
        """Checagens comuns de `mf`/`getb`. True se pode servir."""
        if not bucket.take():
            self._violation(peer_id, state, "excesso de pedidos")
            await self._nf(peer_id, h, "rate")
            return False
        cfg = self.cfg
        if not cfg.serve_enabled:
            await self._nf(peer_id, h, "disabled")
            return False
        if self._blocked(h):
            await self._nf(peer_id, h, "blocked")
            return False
        if not self._session_ok(state, h):
            await self._nf(peer_id, h, "busy")
            return False
        if not self.store.has(h):
            state.sessions.pop(h, None)
            await self._nf(peer_id, h, "missing")
            return False
        return True

    async def _on_mf(self, peer_id, state, msg):
        if self.governor is not None:
            self.governor.touch()
        h = msg.get("hash")
        if not is_content_hash(h):
            self._violation(peer_id, state, "mf com hash inválido")
            return
        if not await self._admission(peer_id, state, h, state.bucket):
            return
        task = self._spawn(self._serve_manifest(peer_id, state, h))
        state.serving[task] = h
        task.add_done_callback(lambda t: state.serving.pop(t, None))

    async def _on_getb(self, peer_id, state, msg):
        if self.governor is not None:
            self.governor.touch()
        h, i = msg.get("hash"), msg.get("i")
        if not is_content_hash(h) or isinstance(i, bool) or not isinstance(i, int) or i < 0:
            self._violation(peer_id, state, "getb inválido")
            return
        if not await self._admission(peer_id, state, h, state.block_bucket):
            return
        task = self._spawn(self._serve_block(peer_id, state, h, i, msg.get("z") == 1))
        state.serving[task] = h
        task.add_done_callback(lambda t: state.serving.pop(t, None))

    async def _get_blob(self, h):
        """(bytes, manifesto) do pacote `h`, com cache pequeno para não reler o disco a cada bloco."""
        hit = self._blobs.get(h)
        if hit is not None:
            self._blobs.move_to_end(h)
            return hit
        data = await self._run_blocking(self.store.get_bytes, h)
        data = bytes(data)
        man = await self._run_blocking(build_manifest, data)
        self._blobs[h] = (data, man)
        self._remember_root(h, man)
        self._blob_bytes += len(data)
        while self._blob_bytes > self.cfg.serve_cache_bytes and len(self._blobs) > 1:
            _, (old, _) = self._blobs.popitem(last=False)
            self._blob_bytes -= len(old)
        return data, man

    def _remember_root(self, h, man):
        self._roots[h] = {"bs": man["bs"], "root": man["root"]}
        self._roots.move_to_end(h)
        while len(self._roots) > 4096:
            self._roots.popitem(last=False)

    async def manifest_meta(self, h):
        """{"bs","root"} de um pacote LOCAL para as respostas de busca. Depois da 1ª vez sai do cache pequeno,
        sem reler o arquivo nem refazer os hashes dos blocos (quem responde buscas gasta quase nada)."""
        if not self.store.has(h):
            self._roots.pop(h, None)
            return None
        hit = self._roots.get(h)
        if hit is not None:
            return hit
        man = await self.manifest_of(h)
        return None if man is None else {"bs": man["bs"], "root": man["root"]}

    def forget_blob(self, h):
        self._roots.pop(h, None)
        for key in [k for k in self._zcache if k[0] == h]:
            self._zbytes -= len(self._zcache.pop(key))
        hit = self._blobs.pop(h, None)
        if hit is not None:
            self._blob_bytes -= len(hit[0])

    async def manifest_of(self, h):
        """Manifesto de um pacote LOCAL (usado para publicar a raiz nos metadados de sementes)."""
        if not self.store.has(h):
            return None
        try:
            return (await self._get_blob(h))[1]
        except ShareError:
            return None

    async def _serve_manifest(self, peer_id, state, h):
        try:
            try:
                _, man = await self._get_blob(h)
            except ShareError:
                log.warning("objeto local ilegível/corrompido: %s", h[:12])
                state.sessions.pop(h, None)
                await self._nf(peer_id, h, "missing")
                return
            sess = state.sessions.get(h)
            if sess is not None:
                sess["n"] = len(man["digests"])
            await self._send_data_json(peer_id, {
                "type": "mfr", "hash": h, "size": man["size"], "bs": man["bs"],
                "blocks": [base64.b64encode(d).decode("ascii") for d in man["digests"]],
            })
        except asyncio.CancelledError:
            pass

    async def _zblock(self, h, i, part):
        """Bloco compactado para a rede, ou None se não compensa (ficou do mesmo tamanho ou maior). Guarda os
        últimos em cache pequeno: o mesmo bloco costuma ser pedido por várias sementes/downloads."""
        key = (h, i)
        hit = self._zcache.get(key)
        if hit is not None:
            self._zcache.move_to_end(key)
            return hit or None
        z = await self._run_blocking(squash.compress_block, part)
        z = z if len(z) < len(part) else b""
        self._zcache[key] = z
        self._zbytes += len(z)
        while self._zbytes > ZCACHE_BYTES and len(self._zcache) > 1:
            _, old = self._zcache.popitem(last=False)
            self._zbytes -= len(old)
        return z or None

    async def _serve_block(self, peer_id, state, h, i, want_z=False):
        try:
            try:
                data, man = await self._get_blob(h)
            except ShareError:
                state.sessions.pop(h, None)
                await self._nf(peer_id, h, "missing")
                return
            bs, n = man["bs"], len(man["digests"])
            if i >= n:
                self._violation(peer_id, state, "bloco fora do arquivo")
                return
            part = data[i * bs:(i + 1) * bs]
            await self.gate.bulk()                 # a busca tem prioridade sobre mandar blocos
            reply = {"type": "blk", "hash": h, "i": i}
            wire = part
            if want_z and self.cfg.compress_wire:
                zpart = await self._zblock(h, i, part)
                if zpart is not None:
                    wire = zpart
                    reply["z"] = 1
            await self._pace(len(wire))
            reply["data"] = base64.b64encode(wire).decode("ascii")
            ok = await self._send_data_json(peer_id, reply)
            sess = state.sessions.get(h)
            if ok and sess is not None:
                sess["t"] = time.monotonic()
                sess["n"] = n
                sess["served"].add(i)
                if len(sess["served"]) >= n:
                    del state.sessions[h]        # entregou tudo: libera a vaga de envio
                    # Aviso de que este usuário terminou de baixar `h` daqui (informativo; o contador da busca é de SEMENTES).
                    self._emit({"type": "upload_completed", "hash": h, "peer": peer_id})
        except asyncio.CancelledError:
            pass

    async def _pace(self, nbytes):
        rate = self.cfg.upload_rate_bps
        if not rate or rate <= 0:
            return
        now = time.monotonic()
        start = max(now, self._pace_next)
        self._pace_next = start + nbytes / float(rate)
        if start > now:
            await asyncio.sleep(start - now)

    # ------------------------------------- Fase 20: vizinhança inteligente

    def neighbor_view(self, h):
        """Segundo a tabela: vizinhos conectados que têm `h` (`holders`) e os que não têm (`others`)."""
        holders = sorted(pid for pid, st in self._peers.items() if st.mesh and h in st.inventory)
        others = sorted(pid for pid, st in self._peers.items() if st.mesh and h not in st.inventory)
        return {"holders": holders, "others": others}

    async def _probe_loop(self):
        try:
            while not self._closed:
                await asyncio.sleep(max(0.02, min(1.0, self.cfg.probe_interval / 4.0)))
                if self.cfg.probe_enabled:
                    await self._probe_round()
        except asyncio.CancelledError:
            pass

    async def _probe_round(self):
        """Uma volta: vence sondagens sem resposta e manda `has` aos vizinhos cuja hora chegou (um hash por vizinho)."""
        cfg, book = self.cfg, self._book
        book.interval, book.timeout, book.max_misses = cfg.probe_interval, cfg.probe_timeout, cfg.probe_max_misses
        now = time.monotonic()
        for pid, _h in book.expired(now):
            if book.is_silent(pid):
                await self._neighbor_silent(pid)
        live = [pid for pid, st in self._peers.items() if st.mesh and st.inventory]
        for pid in book.due(now, live):
            h = book.pick(pid, self._peers[pid].inventory)
            if h is None:
                continue
            nonce = os.urandom(6).hex()
            book.sent(pid, nonce, h, now)
            self.probe_stats["sent"] += 1
            self._spawn(self._send_json(pid, {"type": "has", "hash": h, "n": nonce}))

    async def _neighbor_silent(self, pid):
        """Vários `has` sem resposta: o vizinho sai da tabela e a conexão é derrubada (muito antes do tempo do ping)."""
        self._book.reset(pid, time.monotonic())
        st = self._peers.get(pid)
        if st is None or not st.mesh:
            return
        forgotten = len(st.inventory)
        st.inventory = set()
        st.confirmed = {}
        self.probe_stats["silent"] += 1
        self._emit({"type": "neighbor_silent", "peer": pid, "forgotten": forgotten})
        if self._drop_peer is not None:
            try:
                await self._drop_peer(pid)
            except Exception:  # pragma: no cover
                log.exception("falha ao derrubar vizinho calado")

    async def _on_has(self, peer_id, state, msg):
        h, n = msg.get("hash"), msg.get("n")
        if not is_content_hash(h) or not isinstance(n, str) or not 1 <= len(n) <= 32:
            self._violation(peer_id, state, "has inválido")
            return
        if not state.bucket.take():
            self._violation(peer_id, state, "excesso de sondagens")
            return
        # Sondagem não acorda o `ActivityGovernor`: é tráfego de manutenção, não atividade do usuário.
        ok = bool(self.cfg.serve_enabled and not self._blocked(h) and self.store.has(h))
        await self._send_json(peer_id, {"type": "hasr", "hash": h, "n": n, "ok": ok})

    def _apply_has_answer(self, peer_id, state, h, ok):
        """Efeito de uma resposta `hasr` na tabela do vizinho."""
        if ok:
            if h in state.inventory:
                state.confirmed[h] = time.monotonic()
        elif h in state.inventory:
            state.inventory.discard(h)
            state.confirmed.pop(h, None)
            self.probe_stats["corrected"] += 1
            self._emit({"type": "inventory_corrected", "peer": peer_id, "hash": h})

    def _on_hasr(self, peer_id, state, msg):
        h, n, ok = msg.get("hash"), msg.get("n"), msg.get("ok")
        if not is_content_hash(h) or not isinstance(n, str) or not isinstance(ok, bool):
            self._violation(peer_id, state, "hasr inválido")
            return
        waiter = self._has_waiters.pop((peer_id, n), None)
        if waiter is not None:                         # sondagem sob demanda (`verify_holder` sem raiz)
            wh, fut = waiter
            if wh != h:
                self._violation(peer_id, state, "hasr de outro hash")
                fut.cancel()
                return
            self._apply_has_answer(peer_id, state, h, ok)
            if not fut.done():
                fut.set_result(ok)
            return
        asked = self._book.answered(peer_id, n, time.monotonic())
        if asked is None:
            return                                     # atrasada (já vencida) ou repetida: ignora sem punir
        if asked != h:
            self._violation(peer_id, state, "hasr de outro hash")
            return
        self.probe_stats["answered"] += 1
        self._apply_has_answer(peer_id, state, h, ok)

    async def _probe_once(self, peer_id, state, h, timeout):
        nonce = os.urandom(6).hex()
        fut = asyncio.get_running_loop().create_future()
        self._has_waiters[(peer_id, nonce)] = (h, fut)
        try:
            if not await self._send_json(peer_id, {"type": "has", "hash": h, "n": nonce}):
                return None
            return await asyncio.wait_for(fut, timeout)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            return None
        finally:
            self._has_waiters.pop((peer_id, nonce), None)

    async def _open_link(self, peer_id):
        if self._ensure_link is not None:
            try:
                return await self._ensure_link(peer_id, ())
            except Exception:  # pragma: no cover
                log.exception("falha ao abrir conexão de transferência")
                return None
        return "mesh" if peer_id in self._peers else None

    async def verify_holder(self, peer_id, h, root=None, timeout=None):
        """
        Prova de posse: o vizinho `peer_id` REALMENTE tem `h`? True (tem), False (não tem ou mentiu), None (não deu
        para saber: inalcançável, ocupado, sem tempo).

        Com `root` (raiz do manifesto vinda de metadados autenticados, p. ex. a busca na rede): pede o manifesto,
        confere a raiz e depois UM bloco aleatório (compactado, ~poucos KB) contra o manifesto. Um par que não tem o
        arquivo não consegue produzir um bloco que bata. Sem `root` uma prova de bloco não provaria nada (o par
        poderia inventar manifesto e bloco coerentes entre si), então cai numa sondagem `has` simples.
        """
        timeout = self.cfg.proof_timeout if timeout is None else float(timeout)
        state = self._peers.get(peer_id)
        if self._closed or state is None or not state.mesh or not is_content_hash(h):
            return None
        dl = self._downloads.get(h)
        if (peer_id, h) in self._proofs or (dl is not None and peer_id in dl.sources):
            return None                                # já há conversa de conteúdo com este par sobre este hash
        if root is None:
            return await self._probe_once(peer_id, state, h, timeout)
        proof = {"fut": asyncio.get_running_loop().create_future(), "stage": "mf", "root": root,
                 "man": None, "i": None}
        self._proofs[(peer_id, h)] = proof
        try:
            if await self._open_link(peer_id) is None:
                return None
            if not await self._send_data_json(peer_id, {"type": "mf", "hash": h}):
                return None
            return await asyncio.wait_for(proof["fut"], timeout)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            return None
        finally:
            self._proofs.pop((peer_id, h), None)
            if not self._closed:
                self._spawn(self._send_data_json(peer_id, {"type": "cancel", "hash": h}))   # libera a vaga

    @staticmethod
    def _parse_mfr(msg):
        """(size, bs, digests) de uma mensagem `mfr`, ou None se malformada."""
        size, bs, blocks = msg.get("size"), msg.get("bs"), msg.get("blocks")
        if not (isinstance(size, int) and not isinstance(size, bool) and 1 <= size <= MAX_PACKAGE_BYTES
                and isinstance(bs, int) and not isinstance(bs, bool) and MIN_BLOCK_SIZE <= bs <= BLOCK_SIZE
                and isinstance(blocks, list) and len(blocks) == _ceil_div(size, bs)):
            return None
        digests = []
        try:
            for b in blocks:
                d = base64.b64decode(b.encode("ascii"), validate=True) if isinstance(b, str) else b""
                if len(d) != 32:
                    return None
                digests.append(d)
        except (ValueError, binascii.Error, UnicodeEncodeError):
            return None
        return size, bs, digests

    def _proof_result(self, peer_id, state, h, proof, value, why=""):
        fut = proof["fut"]
        if fut.done():
            return
        if value is True:
            self.probe_stats["proofs_ok"] += 1
            if h in state.inventory:
                state.confirmed[h] = time.monotonic()
        elif value is False:
            self.probe_stats["proofs_failed"] += 1
            if h in state.inventory:
                state.inventory.discard(h)
                state.confirmed.pop(h, None)
            self._emit({"type": "holder_proof_failed", "peer": peer_id, "hash": h, "reason": why})
        fut.set_result(value)

    def _on_proof_msg(self, peer_id, state, msg):
        h = msg["hash"]
        proof = self._proofs.get((peer_id, h))
        if proof is None or proof["fut"].done():
            return
        kind = msg.get("type")
        if kind == "nf":
            reason = msg.get("reason")
            if reason in ("busy", "rate"):
                self._proof_result(peer_id, state, h, proof, None)       # não deu para saber
            else:
                self._proof_result(peer_id, state, h, proof, False, f"nf:{reason}")
            return
        if kind == "mfr" and proof["stage"] == "mf":
            man = self._parse_mfr(msg)
            if man is None or manifest_root(*man) != proof["root"]:
                self._proof_result(peer_id, state, h, proof, False, "manifesto")
                return
            size, bs, digests = man
            i = random.randrange(len(digests))
            proof.update(stage="blk", man=man, i=i)
            req = {"type": "getb", "hash": h, "i": i}
            if self.cfg.compress_wire:
                req["z"] = 1
            self._spawn(self._send_data_json(peer_id, req))
            return
        if kind == "blk" and proof["stage"] == "blk":
            size, bs, digests = proof["man"]
            i, data = msg.get("i"), msg.get("data")
            if i != proof["i"] or not isinstance(data, str):
                self._proof_result(peer_id, state, h, proof, False, "bloco")
                return
            blen = bs if i < len(digests) - 1 else size - (len(digests) - 1) * bs
            try:
                part = base64.b64decode(data.encode("ascii"), validate=True)
                if msg.get("z") == 1:
                    if not self.cfg.compress_wire:
                        raise ShareError("bloco compactado não solicitado")
                    part = squash.decompress_block(part, blen)
            except (binascii.Error, UnicodeEncodeError, ValueError, ShareError):
                self._proof_result(peer_id, state, h, proof, False, "bloco inválido")
                return
            good = len(part) == blen and hashlib.sha256(part).digest() == digests[i]
            self._proof_result(peer_id, state, h, proof, good, "" if good else "bloco não confere")

    # ----------------------------------------------------------- receber

    @staticmethod
    def _is_stale(state, h):
        until = state.cancelled.get(h) if isinstance(h, str) else None
        return until is not None and until > time.monotonic()

    def _lookup(self, peer_id, state, msg, what):
        """(dl, src) do download que pediu isto a este par; senão registra violação (a menos que atrasado)."""
        h = msg.get("hash")
        dl = self._downloads.get(h) if isinstance(h, str) else None
        src = dl.sources.get(peer_id) if dl is not None else None
        if dl is None or src is None or dl.finalizing:
            if not self._is_stale(state, h):
                self._violation(peer_id, state, f"{what} não solicitado")
            return None, None
        return dl, src

    def _on_nf(self, peer_id, state, msg):
        dl, src = self._lookup(peer_id, state, msg, "nf")
        if dl is None:
            return
        reason = msg.get("reason")
        if reason not in _NF_REASONS:
            reason = "missing"
        dl.last_progress = time.monotonic()
        if reason in ("busy", "rate"):
            src.busy_until = time.monotonic() + self.cfg.busy_backoff
            self._requeue_inflight(dl, src)
            if src.root is None:
                src.mf_sent = False
            if dl.n is not None:
                self._schedule(dl)
        elif reason == "missing":
            self._drop_source(dl, peer_id, "O par não tem mais este conteúdo.", penalize=False,
                              notify=False, forget=True)
        else:
            self._drop_source(dl, peer_id, "O par recusou servir este conteúdo.", penalize=True,
                              notify=False, forget=True)

    def _on_mfr(self, peer_id, state, msg):
        dl, src = self._lookup(peer_id, state, msg, "manifesto")
        if dl is None:
            return
        if not src.mf_sent:
            self._violation(peer_id, state, "manifesto não solicitado")
            return
        size, bs, blocks = msg.get("size"), msg.get("bs"), msg.get("blocks")
        ok = (isinstance(size, int) and not isinstance(size, bool) and 1 <= size <= MAX_PACKAGE_BYTES
              and isinstance(bs, int) and not isinstance(bs, bool) and MIN_BLOCK_SIZE <= bs <= BLOCK_SIZE
              and isinstance(blocks, list) and len(blocks) == _ceil_div(size, bs))
        digests = []
        if ok:
            try:
                for b in blocks:
                    d = base64.b64decode(b.encode("ascii"), validate=True) if isinstance(b, str) else b""
                    if len(d) != 32:
                        raise ValueError
                    digests.append(d)
            except (ValueError, binascii.Error, UnicodeEncodeError):
                ok = False
        if not ok:
            self._drop_source(dl, peer_id, "Manifesto inválido.", penalize=True, notify=True)
            return
        root = manifest_root(size, bs, digests)
        want = self._want_of(dl)
        if want is not None and want.expected_root is not None and root != want.expected_root:
            self._drop_source(dl, peer_id, "O manifesto não confere com os metadados autenticados.",
                              penalize=True, notify=True)
            return
        src.root = root
        dl.last_progress = time.monotonic()
        vote = dl.votes.setdefault(root, {"m": {"size": size, "bs": bs, "digests": digests}, "voters": []})
        if peer_id not in vote["voters"]:
            vote["voters"].append(peer_id)
        if dl.first_vote_at is None:
            dl.first_vote_at = time.monotonic()
        if dl.n is None:
            self._maybe_start_blocks(dl)
        self._drive(dl)

    def _on_blk(self, peer_id, state, msg):
        dl, src = self._lookup(peer_id, state, msg, "bloco")
        if dl is None:
            return
        if dl.n is None:
            self._violation(peer_id, state, "bloco antes do manifesto")
            return
        i, data = msg.get("i"), msg.get("data")
        if isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < dl.n or not isinstance(data, str):
            self._drop_source(dl, peer_id, "Bloco malformado.", penalize=True, notify=True)
            return
        if i not in src.inflight:
            if dl.state[i] != 2:
                self._violation(peer_id, state, "bloco não pedido a este par")
            return
        t0 = src.inflight.pop(i)
        try:
            part = base64.b64decode(data.encode("ascii"), validate=True)
        except (binascii.Error, UnicodeEncodeError, ValueError):
            self._bad_block(dl, src, i, "Bloco com base64 inválido.")
            return
        wire_len = len(part)
        if msg.get("z") == 1:                      # Fase 19: bloco compactado (só se nós pedimos)
            if not self.cfg.compress_wire:
                self._bad_block(dl, src, i, "Bloco compactado não solicitado.")
                return
            try:
                part = squash.decompress_block(part, dl.block_len(i))
            except ShareError:
                self._bad_block(dl, src, i, "Bloco compactado inválido.")
                return
        if len(part) != dl.block_len(i) or hashlib.sha256(part).digest() != dl.digests[i]:
            self._bad_block(dl, src, i, "Bloco não confere com o manifesto.")
            return
        now = time.monotonic()
        src.last_rx = now
        if dl.state[i] == 2:
            return                          # cópia redundante do fim: o primeiro que chegou valeu
        dl.blocks[i] = part
        dl.wire += wire_len
        dl.state[i] = 2
        dl.contrib[src.peer_id] = dl.contrib.get(src.peer_id, 0) + len(part)
        src.bytes += len(part)
        src.win_bytes += len(part)
        rate = len(part) / max(now - t0, 1e-3)
        src.speed = rate if src.speed == 0 else 0.7 * src.speed + 0.3 * rate
        dl.last_progress = now
        if all(s == 2 for s in dl.state):
            dl.finalizing = True
            self._spawn(self._finalize(dl))
            return
        if now - dl.last_emit >= 0.25:
            dl.last_emit = now
            self._emit({"type": "transfer_progress", "hash": dl.hash, "from": src.peer_id,
                        "received": dl.received, "size": dl.size,
                        "sources": len([s for s in dl.sources.values() if not s.failed])})
        self._schedule(dl)

    def _bad_block(self, dl, src, i, reason):
        src.bad += 1
        if dl.state[i] == 1 and not any(i in s.inflight for s in dl.sources.values()):
            dl.state[i] = 0
        if src.bad >= 2:
            self._drop_source(dl, src.peer_id, reason, penalize=True, notify=True)
        else:
            self._schedule(dl)

    async def _make_room(self, incoming, keep_hash=None):
        """Fase 9: tira da cota o que for preciso para caber `incoming` bytes (menos usados primeiro).
        Só remove pacotes de OUTROS autores e não fixados; se isso não bastar, não remove nada."""
        limit = self.cfg.max_store_bytes
        if not limit or limit <= 0:
            return []
        if keep_hash and self.store.is_cache(keep_hash):
            return []                    # Fase 18: o banco temporário tem cota própria
        excess = self.store.user_bytes() + incoming - limit
        if excess <= 0:
            return []
        evicted = await self._run_blocking(
            lambda: self.store.evict_for(excess, keep_author=self.own_author_id,
                                         exclude=(keep_hash,) if keep_hash else ()))
        await self.after_evict(evicted)
        return evicted

    async def after_evict(self, evicted):
        """Avisa os pares e a interface de que estes pacotes saíram do disco."""
        if not evicted:
            return
        hashes = [e["hash"] for e in evicted]
        for h in hashes:
            self.forget_blob(h)
        await self.unannounce(hashes)
        self._emit({"type": "store_evicted", "hashes": hashes,
                    "freed": sum(e["size"] for e in evicted)})

    def _quota_blocks(self, incoming, h=None):
        """Fase 9: o download deve ser recusado já na chegada do manifesto? Só se, mesmo removendo tudo
        o que a limpeza automática pode remover, `incoming` não couber. Nada é removido aqui: a limpeza
        só acontece ao final, com o arquivo já verificado (`_finalize`)."""
        if not self._quota_exceeded(incoming, h):
            return False
        if not self.cfg.auto_evict:
            return True
        try:
            freeable = sum(e["size"] for e in self.store.evictable(self.own_author_id))
        except OSError:  # pragma: no cover
            freeable = 0
        return self.store.user_bytes() - freeable + incoming > self.cfg.max_store_bytes

    def _quota_exceeded(self, incoming, h=None):
        limit = self.cfg.max_store_bytes
        if h is not None and self.store.is_cache(h):
            return False                 # Fase 18: download do banco temporário não usa a cota do usuário
        return bool(limit and limit > 0 and self.store.user_bytes() + incoming > limit)

    async def _finalize(self, dl):
        data = b"".join(dl.blocks[i] for i in range(dl.n))
        want = self._want_of(dl)
        try:
            if self._quota_exceeded(len(data), dl.hash):
                if self.cfg.auto_evict:
                    await self._make_room(len(data), dl.hash)
                if self._quota_exceeded(len(data), dl.hash):
                    raise ShareError("Cota de armazenamento excedida.")
            await self._run_blocking(self._store_put, data, dl.hash)
        except ShareError as exc:
            dl.finalizing = False
            if "Cota" in str(exc):
                self._abort_download(dl, str(exc), penalize=False, notify=False,
                                     count_attempt=False, requeue=False)
                return
            self._rejected(dl, want, f"Conteúdo recebido foi rejeitado: {exc}")
            return
        except OSError as exc:
            dl.finalizing = False
            self._abort_download(dl, f"Erro ao gravar no disco: {exc}", penalize=False, notify=False)
            return
        elapsed = max(time.monotonic() - dl.started, 1e-6)
        contrib = dict(dl.contrib)
        top = max(contrib, key=contrib.get) if contrib else None
        self._release_download(dl)
        if want is not None:
            want.resume = None
        self._emit({"type": "content_received", "hash": dl.hash, "from": top, "size": len(data),
                    "seconds": round(elapsed, 3), "sources": contrib, "wire_bytes": dl.wire})
        if want is not None:
            self._finish_want(want)
        if self.cfg.reshare_downloaded:
            await self.announce([dl.hash])
        self._pump()

    def _store_put(self, data, h):
        """Grava o que chegou (verificado por `put`): compactado no disco se `store_compressed`."""
        return self.store.put(data, h, compress=bool(self.cfg.store_compressed))

    def _rejected(self, dl, want, reason):
        """Hash final não bate: quem contribuiu e quem votou na raiz errada é penalizado."""
        now = time.monotonic()
        culprits = set(dl.contrib) | set(dl.votes.get(dl.root, {}).get("voters", []))
        if want is not None:
            for pid in culprits:
                want.penalized[pid] = now + self.cfg.penalty_seconds
            want.resume = None
        dl.tried_roots.add(dl.root)
        for pid in culprits:
            dl.sources.pop(pid, None)
            st = self._peers.get(pid)
            if st is not None:
                st.downloads.discard(dl.hash)
        alt = [r for r in dl.votes if r not in dl.tried_roots]
        self._emit({"type": "transfer_failed", "hash": dl.hash, "reason": reason,
                    "from": next(iter(culprits), None), "final": False})
        if alt and any(s.root in alt for s in dl.sources.values()):
            dl.n = dl.size = dl.bs = dl.digests = dl.root = None      # tenta a outra raiz
            dl.state, dl.blocks, dl.contrib = None, {}, {}
            dl.first_vote_at = None
            self._maybe_start_blocks(dl, force=True)
            self._drive(dl)
            return
        for pid in list(dl.sources):
            self._spawn(self._send_data_json(pid, {"type": "cancel", "hash": dl.hash}))
        self._release_download(dl)
        if want is not None:
            want.attempts += 1
            want.next_try = now + min(self.cfg.retry_backoff * (2 ** max(want.attempts - 1, 0)), 30.0)
            if want.attempts >= self.cfg.max_attempts:
                self._emit({"type": "transfer_failed", "hash": dl.hash, "reason": reason, "final": True})
                self._finish_want(want, error=f"Falhou após várias tentativas: {reason}")
        self._pump()
