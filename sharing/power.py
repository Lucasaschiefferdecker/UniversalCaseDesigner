"""
Economia de processamento e prioridade da BUSCA sobre o envio de arquivos (sem Qt).

Dois mecanismos pequenos, usados pelo nó (`sharing/node.py`) e pelos gerentes dele:

ActivityGovernor — "só gasta CPU quando há trabalho"
    O nó roda em Python, então cada despertar do laço de eventos custa. As rotinas periódicas (manutenção da
    topologia, descoberta em LAN, gravação do catálogo, avaliações, moderação...) dormem com
    `await governor.sleep(base)`: com a rede OCIOSA (nada de busca, transferência ou conexão nova há
    `idle_after` segundos) o intervalo é multiplicado por `idle_factor`; assim que há atividade real
    (`touch()`), quem dorme é acordado e volta ao ritmo normal. Ping/pong de keepalive NÃO conta como atividade.

    - `touch()`        há trabalho de verdade (consulta, resposta, download, envio, conexão nova)
    - `active`         True enquanto houver trabalho recente
    - `scale(base)`    intervalo efetivo agora
    - `sleep(base)`    dorme `scale(base)`, acordando antes se a atividade começar

SearchPriority — "busca primeiro, envio de arquivos depois"
    Servir blocos de arquivo (base64 + cifra + JSON, tudo em Python) pode ocupar o laço de eventos e atrasar as
    consultas de OUTROS usuários e a busca do próprio usuário. Quem serve bloco chama `await gate.bulk()` antes de
    cada bloco; enquanto há busca em andamento (`with gate.searching():` ou `gate.hold(segundos)` ao tratar
    consulta/resposta ou iniciar busca própria) o envio de bloco ESPERA um pouco — no máximo `max_wait` por bloco, para o envio
    nunca morrer de fome. Sem busca em andamento não custa nada (retorna na hora).
"""

import asyncio
import socket
import time


class ActivityGovernor:

    def __init__(self, idle_after=20.0, idle_factor=6.0, enabled=True):
        self.idle_after = float(idle_after)
        self.idle_factor = max(1.0, float(idle_factor))
        self.enabled = bool(enabled)
        self._last = time.monotonic()
        self._wake = None            # asyncio.Event criado no laço do nó (sob demanda)
        self.touches = 0

    # --------------------------------------------------------------- estado

    def touch(self):
        """Marca atividade real. Barato: pode ser chamado por mensagem."""
        was_idle = not self.active
        self._last = time.monotonic()
        self.touches += 1
        if was_idle and self._wake is not None:
            self._wake.set()        # acorda quem dorme no ritmo lento

    @property
    def active(self):
        return (not self.enabled) or (time.monotonic() - self._last) < self.idle_after

    def idle_for(self):
        return time.monotonic() - self._last

    def scale(self, base):
        return float(base) if self.active else float(base) * self.idle_factor

    # ---------------------------------------------------------------- sono

    async def sleep(self, base):
        """Dorme `base` s (ou `base * idle_factor` se ocioso); acorda antes quando a atividade recomeça."""
        if self.active:
            await asyncio.sleep(base)
            return
        if self._wake is None:
            self._wake = asyncio.Event()
        self._wake.clear()
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=self.scale(base))
        except asyncio.TimeoutError:
            pass


class SearchPriority:

    def __init__(self, max_wait=0.25, step=0.01):
        self.max_wait = float(max_wait)
        self.step = float(step)
        self._busy = 0
        self._until = 0.0            # `hold`: busca "em andamento" até este instante (sem bloco de código em volta)
        self.delayed = 0             # quantas vezes um bloco esperou por uma busca (estatística/testes)

    class _Ctx:
        def __init__(self, gate):
            self.gate = gate

        def __enter__(self):
            self.gate._busy += 1
            return self

        def __exit__(self, *exc):
            self.gate._busy -= 1
            return False

    def searching(self):
        """`with gate.searching():` marca trabalho de busca em andamento."""
        return SearchPriority._Ctx(self)

    def hold(self, seconds):
        """Marca busca em andamento pelos próximos `seconds` (consulta recebida, início de busca própria)."""
        self._until = max(self._until, time.monotonic() + float(seconds))

    @property
    def busy(self):
        return self._busy > 0 or time.monotonic() < self._until

    async def bulk(self):
        """Chamado antes de enviar um bloco de arquivo: cede a vez à busca (por no máximo `max_wait`)."""
        if not self.busy:
            await asyncio.sleep(0)       # sempre devolve o controle ao laço entre blocos
            return
        self.delayed += 1
        waited = 0.0
        while self.busy and waited < self.max_wait:
            await asyncio.sleep(self.step)
            waited += self.step


def tune_socket(sock, keepalive_idle=60, keepalive_interval=15, keepalive_count=4):
    """Ajustes de TCP para conexões P2P longas e baratas. Nunca levanta (o que o sistema não aceitar é ignorado).

    - TCP_NODELAY: quadros pequenos (ping/pong, consultas) saem na hora, sem esperar o algoritmo de Nagle;
    - SO_KEEPALIVE: o PRÓPRIO sistema operacional confere conexões paradas (sem acordar o Python) e derruba as
      mortas: sonda depois de `keepalive_idle` s de silêncio, a cada `keepalive_interval` s, `keepalive_count` vezes.
    """
    if sock is None:
        return False
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except (OSError, AttributeError):
        pass
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    except (OSError, AttributeError):
        return False
    try:
        if hasattr(socket, "SIO_KEEPALIVE_VALS"):                      # Windows
            sock.ioctl(socket.SIO_KEEPALIVE_VALS, (1, int(keepalive_idle * 1000), int(keepalive_interval * 1000)))
        else:
            if hasattr(socket, "TCP_KEEPIDLE"):                        # Linux
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, int(keepalive_idle))
            elif hasattr(socket, "TCP_KEEPALIVE"):                     # macOS
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPALIVE, int(keepalive_idle))
            if hasattr(socket, "TCP_KEEPINTVL"):
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, int(keepalive_interval))
            if hasattr(socket, "TCP_KEEPCNT"):
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, int(keepalive_count))
    except (OSError, AttributeError, ValueError):
        pass
    return True


def tune_writer(writer, **kw):
    """`tune_socket` no socket de um `asyncio.StreamWriter`."""
    try:
        return tune_socket(writer.get_extra_info("socket"), **kw)
    except Exception:  # pragma: no cover
        return False


def lower_process_priority():
    """Processo em segundo plano: prioridade baixa de CPU (Windows: BELOW_NORMAL; Unix: nice 10). Nunca levanta."""
    try:
        import os
        if os.name == "nt":
            import ctypes
            BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
            handle = ctypes.windll.kernel32.GetCurrentProcess()
            return bool(ctypes.windll.kernel32.SetPriorityClass(handle, BELOW_NORMAL_PRIORITY_CLASS))
        os.nice(10)
        return True
    except Exception:
        return False
