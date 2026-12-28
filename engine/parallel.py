"""
Paralelismo do motor Python (threads, sem Qt).

O que roda ao mesmo tempo em CaseBuilder.build():
    - o casco (caixa externa - bolso + lábio);
    - os cutters, em grupos (cada grupo gera as malhas, cria os sólidos e já os une);
    - o envelope externo.
Só depois disso vem a parte que depende da ordem: casco + sólidos, - furos, ∩ envelope.

Quanto isso ganha depende de o manifold3d liberar o GIL durante os Booleans e de quantos
núcleos o computador tem; use `python tools/bench_engine.py` para medir no seu projeto.
Com 1 thread nada roda em paralelo (comportamento igual ao motor sem paralelismo).
"""

import os
from concurrent.futures import Future, ThreadPoolExecutor

MAX_WORKERS = 64        # teto de threads aceito (0_46_9: antes 16)
AUTO_WORKERS_CAP = 64   # modo automático: todos os núcleos (0_46_9: antes teto de 6)

_default_workers = 0    # 0 = automático (núcleos menos a reserva do computador, até AUTO_WORKERS_CAP)


def set_default_workers(count):
    """Valor usado quando o motor é chamado sem `workers` (Configurações Globais)."""
    global _default_workers
    try:
        value = int(count)
    except (TypeError, ValueError):
        value = 0
    _default_workers = max(0, min(MAX_WORKERS, value))


def get_default_workers():
    return _default_workers


def cpu_count():
    try:
        return max(1, len(os.sched_getaffinity(0)))      # respeita limite de afinidade (Linux)
    except (AttributeError, OSError):
        return max(1, os.cpu_count() or 1)


def total_ram_bytes():
    """Memória RAM total do computador (bytes). Sem como descobrir, assume 4 GB."""
    try:
        if os.name == "nt":
            import ctypes

            class _MemStatus(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]

            status = _MemStatus()
            status.dwLength = ctypes.sizeof(_MemStatus)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.ullTotalPhys)
        else:
            return int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
    except Exception:  # noqa: BLE001
        pass
    return 4 * 2 ** 30


def auto_workers():
    """Modo automático (0_46_2): deixa 1 a 2 núcleos livres para o computador (engine/resource_guard.py)."""
    from engine import resource_guard
    return resource_guard.auto_workers(cpu_count(), AUTO_WORKERS_CAP)


def resolve_workers(requested=None):
    """None -> padrão global; 0 ou negativo -> automático; N -> N (entre 1 e MAX_WORKERS)."""
    if requested is None:
        requested = _default_workers
    try:
        requested = int(requested)
    except (TypeError, ValueError):
        requested = 0
    if requested <= 0:
        return auto_workers()
    return min(requested, MAX_WORKERS)


class TaskRunner:
    """
    submit(fn, *args) -> Future. Com 1 thread executa na hora, na ordem, e devolve um Future
    já pronto (a exceção fica guardada e só sobe no .result(), igual ao modo paralelo).
    Usar com `with`: ao sair espera as tarefas terminarem.
    """

    def __init__(self, workers=1):
        self.workers = max(1, int(workers))
        self._pool = (ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="ucd-engine")
                      if self.workers > 1 else None)

    def submit(self, fn, *args):
        if self._pool is not None:
            return self._pool.submit(fn, *args)
        future = Future()
        try:
            future.set_result(fn(*args))
        except BaseException as exc:  # noqa: BLE001 - repassa pelo Future, como o ThreadPoolExecutor
            future.set_exception(exc)
        return future

    def close(self):
        if self._pool is not None:
            self._pool.shutdown(wait=True)
            self._pool = None

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()
        return False


def in_worker():
    """
    0_28_14: True quando o código já roda DENTRO de um worker nosso (thread de um pool "ucd-..." ou processo auxiliar).
    Quem quer paralelizar por conta própria (ex.: consulta ao envelope) só o faz fora de workers, para não criar
    threads em cima de threads (núcleos x núcleos) nem brigar com os processos auxiliares (1 por núcleo).
    """
    import threading
    return os.environ.get("UCD_WORKER_PROCESS") == "1" or threading.current_thread().name.startswith("ucd-")


def parallel_blocks(func, spans, workers=None):
    """Roda func(span) para cada span; em threads (prefixo "ucd-par") se valer a pena, senão em ordem. Mantém a ordem."""
    spans = list(spans)
    count = resolve_workers(workers)
    if count <= 1 or len(spans) <= 1 or in_worker():
        return [func(s) for s in spans]
    with ThreadPoolExecutor(max_workers=min(count, len(spans)), thread_name_prefix="ucd-par") as pool:
        return list(pool.map(func, spans))


def split_chunks(items, workers):
    """Divide em pedaços contíguos e equilibrados (mantém a ordem); no mínimo 2 itens por pedaço (exceto se só houver 1)."""
    items = list(items)
    if not items:
        return []
    count = max(1, min(int(workers), len(items) // 2))
    base, extra = divmod(len(items), count)
    chunks, start = [], 0
    for i in range(count):
        size = base + (1 if i < extra else 0)
        chunks.append(items[start:start + size])
        start += size
    return chunks
