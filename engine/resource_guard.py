"""
Proteção do computador durante o trabalho pesado (0_46_2, sem Qt).

O que fazia o PC inteiro ficar lento/travar:
  1. usar TODOS os núcleos (threads do motor, processos da análise de espessura, threads escondidas do numpy);
  2. rodar com a prioridade normal, disputando CPU com o Windows e com a interface;
  3. encher a RAM até o sistema começar a usar o disco (paginação), o que trava a máquina inteira.

O que este módulo oferece:
  - reserved_cores() / auto_workers(): quantos núcleos usar sozinho (deixa 1 a 2 livres para o computador).
  - limited_env(): variáveis de ambiente que limitam as threads de numpy/BLAS/OpenMP nos processos filhos.
  - lower_process_priority() / lower_thread_priority(): prioridade abaixo do normal (Windows e Linux/macOS).
  - available_ram_bytes() / min_free_ram_bytes() / ensure_free_ram(): piso de RAM livre que nunca se invade;
    ensure_free_ram() levanta MemoryError (tratado pelo motor, que tenta de novo com o disco) em vez de deixar o
    sistema paginar.
  - start_memory_watchdog(): vigia, em segundo plano, a RAM livre de um processo auxiliar e o encerra com uma
    mensagem clara antes de o computador travar.
"""

import os
import threading

THREAD_ENV_VARS = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS",
                   "VECLIB_MAXIMUM_THREADS")

MIN_FREE_FLOOR_BYTES = 768 * 2 ** 20      # nunca deixa a RAM livre do computador abaixo disto (no mínimo)
MIN_FREE_TOTAL_SHARE = 0.08               # ...nem abaixo de 8% da RAM total (o que for maior)

_BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
_THREAD_PRIORITY_BELOW_NORMAL = -1


def cpu_count():
    try:
        return max(1, len(os.sched_getaffinity(0)))
    except (AttributeError, OSError):
        return max(1, os.cpu_count() or 1)


def reserved_cores(cores=None):
    """
    Núcleos que ficam livres para o computador. 0_46_9: 0 (antes 1 a 2) - o trabalho pesado já roda em processos
    com prioridade abaixo do normal, então o computador e a interface passam na frente sem desperdiçar núcleos.
    Quem quiser deixar núcleos livres define a variável de ambiente UCD_RESERVED_CORES ou fixa o número de threads
    nas Configurações Globais.
    """
    cores = cpu_count() if cores is None else max(1, int(cores))
    try:
        wanted = int(os.environ.get("UCD_RESERVED_CORES", "0"))
    except ValueError:
        wanted = 0
    return max(0, min(wanted, cores - 1))


def auto_workers(cores=None, cap=64):
    """Threads/processos do modo automático: todos os núcleos menos a reserva (mínimo 1, máximo `cap`)."""
    cores = cpu_count() if cores is None else max(1, int(cores))
    return max(1, min(int(cap), cores - reserved_cores(cores)))


def limited_env(env=None, threads=None):
    """Cópia de `env` (padrão os.environ) com as threads de numpy/BLAS limitadas (padrão: 1 por processo filho)."""
    out = dict(os.environ if env is None else env)
    value = str(max(1, int(threads if threads is not None else 1)))
    for name in THREAD_ENV_VARS:
        out[name] = value
    return out


def limit_threads_in_this_process(threads=None):
    """Para chamar ANTES de importar numpy: limita as threads escondidas do BLAS do processo atual."""
    value = str(max(1, int(threads if threads is not None else auto_workers())))
    for name in THREAD_ENV_VARS:
        os.environ.setdefault(name, value)


def lower_process_priority(extra_nice=10):
    """Prioridade abaixo do normal para o processo atual (o computador e a interface passam na frente)."""
    try:
        if os.name == "nt":
            import ctypes
            kernel = ctypes.windll.kernel32
            kernel.SetPriorityClass(kernel.GetCurrentProcess(), _BELOW_NORMAL_PRIORITY_CLASS)
        else:
            os.nice(int(extra_nice))
        return True
    except Exception:  # noqa: BLE001 - prioridade é um favor, nunca um requisito
        return False


def lower_thread_priority():
    """Prioridade abaixo do normal só para a thread atual (exportação feita dentro do processo da interface)."""
    try:
        if os.name == "nt":
            import ctypes
            kernel = ctypes.windll.kernel32
            kernel.SetThreadPriority(kernel.GetCurrentThread(), _THREAD_PRIORITY_BELOW_NORMAL)
            return True
        if hasattr(os, "setpriority") and hasattr(threading, "get_native_id"):
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)      # Linux: nice por thread
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def total_ram_bytes():
    from engine.parallel import total_ram_bytes as _total
    return _total()


def available_ram_bytes():
    """RAM livre agora (bytes); psutil se existir, senão API do sistema; sem como saber, None."""
    try:
        import psutil
        return int(psutil.virtual_memory().available)
    except Exception:  # noqa: BLE001
        pass
    try:
        if os.name == "nt":
            import ctypes

            class _Status(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]

            status = _Status()
            status.dwLength = ctypes.sizeof(_Status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.ullAvailPhys)
        else:
            with open("/proc/meminfo", "r", encoding="ascii", errors="ignore") as handle:
                for line in handle:
                    if line.startswith("MemAvailable:"):
                        return int(line.split()[1]) * 1024
    except Exception:  # noqa: BLE001
        pass
    return None


def min_free_ram_bytes():
    """Piso de RAM livre que a texturização/geração nunca invade."""
    return max(MIN_FREE_FLOOR_BYTES, int(total_ram_bytes() * MIN_FREE_TOTAL_SHARE))


def ensure_free_ram(what="o processamento"):
    """Levanta MemoryError se a RAM livre do computador já está abaixo do piso (evita a paginação que trava o PC)."""
    free = available_ram_bytes()
    if free is not None and free < min_free_ram_bytes():
        raise MemoryError("a RAM livre do computador caiu para ~%d MB durante %s (piso de segurança: %d MB)"
                          % (free // 2 ** 20, what, min_free_ram_bytes() // 2 ** 20))


def start_memory_watchdog(on_low, interval_s=0.5, floor_bytes=None):
    """
    Thread de vigia: se a RAM livre ficar abaixo do piso, chama `on_low(mensagem)`. 0_28_9: o chamador NÃO encerra mais o
    processo; liga o modo disco e a vigia continua (chama de novo só depois de a RAM se recuperar e cair outra vez).
    Devolve a thread (daemon) ou None quando não há como medir a RAM.
    """
    if available_ram_bytes() is None:
        return None
    stop = threading.Event()

    def watch():
        limit = int(floor_bytes) if floor_bytes else max(512 * 2 ** 20, min_free_ram_bytes() // 2)
        tripped = False
        while not stop.wait(interval_s):
            free = available_ram_bytes()
            if free is not None and free < limit:
                if not tripped:
                    tripped = True
                    on_low("A RAM livre do computador caiu para ~%d MB; o excesso passa a usar o disco como memória "
                           "secundária (mais lento, sem perder qualidade)." % (free // 2 ** 20))
            elif free is not None and free > limit * 2:
                tripped = False

    thread = threading.Thread(target=watch, name="ucd-memory-watchdog", daemon=True)
    thread.stop_event = stop
    thread.start()
    return thread
