"""
Controle de memória da texturização (0_46_1, sem Qt).

A texturização refina a malha até milhões de triângulos e isso pode estourar a RAM. Duas proteções:

 1. BLOCOS: as contas grandes (refino, classificação, suavização, deslocamento) rodam em blocos de BLOCK_ROWS
    linhas, então os temporários ficam pequenos e não crescem com a malha.
 2. MEMÓRIA SECUNDÁRIA (disco): `alloc()` entrega um array normal da RAM quando ele cabe no orçamento e, quando
    não cabe (ou quando o sistema recusa a alocação), um array mapeado em ARQUIVO TEMPORÁRIO no disco (np.memmap).
    Fica mais lento, mas não derruba o programa. Os arquivos são apagados sozinhos.

As opções (Configurações Globais) chegam por `configure()`, que também grava variáveis de ambiente UCD_TEX_* para
o processo isolado (engine/isolated_worker.py) herdar os mesmos valores.
"""

import atexit
import logging
import os
import shutil
import tempfile
import threading
import weakref

import numpy as np

logger = logging.getLogger(__name__)

BLOCK_ROWS = 200_000                 # linhas por bloco nas contas por triângulo/vértice (0_28_26: antes 400 mil)
BYTES_PER_TRIANGLE = 700             # 0_28_9: estimativa conservadora do pico do pipeline final (malha + Boolean + limpeza); antes 320 e o Boolean estourava (std::bad_alloc)

DEFAULT_RAM_PERCENT = 75        # 0_46_9: antes 60 (a RAM sobrava e o processamento ficava limitado)
RAM_PERCENT_RANGE = (20, 90)

_ENV_DISK = "UCD_TEX_USE_DISK"
_ENV_PERCENT = "UCD_TEX_RAM_PERCENT"
_ENV_DIR = "UCD_TEX_SCRATCH_DIR"

_lock = threading.Lock()
_scratch_dir = [None]                # pasta temporária criada sob demanda
_pending_remove = []                 # arquivos que não puderam ser apagados ainda (Windows mantém o mapeamento aberto)
_force_disk = [False]                # True = tudo grande vai para o disco (RAM acabando ou nova tentativa após MemoryError)
_ENV_FORCE = "UCD_TEX_FORCE_DISK"     # herdado pelo processo auxiliar do 3D Viewer
_stats = {"disk_arrays": 0, "disk_bytes": 0}


def _env_bool(name, default):
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() not in ("0", "false", "nao", "não", "off", "")


def _env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def clamp_percent(value):
    try:
        value = int(value)
    except (TypeError, ValueError):
        value = DEFAULT_RAM_PERCENT
    lo, hi = RAM_PERCENT_RANGE
    return max(lo, min(hi, value))


def configure(use_disk=None, ram_percent=None, scratch_dir=None):
    """Define as opções (None = não mexe) e as repassa aos processos filhos pelo ambiente."""
    if use_disk is not None:
        os.environ[_ENV_DISK] = "1" if use_disk else "0"
    if ram_percent is not None:
        os.environ[_ENV_PERCENT] = str(clamp_percent(ram_percent))
    if scratch_dir is not None:
        os.environ[_ENV_DIR] = str(scratch_dir)


def use_disk():
    return _env_bool(_ENV_DISK, True)


def ram_percent():
    return clamp_percent(_env_int(_ENV_PERCENT, DEFAULT_RAM_PERCENT))


def set_force_disk(value):
    _force_disk[0] = bool(value)
    os.environ[_ENV_FORCE] = "1" if value else "0"       # o processo auxiliar herda


def force_disk():
    return _force_disk[0] or _env_bool(_ENV_FORCE, False)


def spill_if_low(what="a texturização"):
    """
    0_28_9: RAM livre abaixo do piso NÃO é erro nem limite: liga o modo disco (tudo grande passa a ir para a memória secundária)
    e segue. Devolve True na primeira vez que ligou.
    """
    from engine import resource_guard
    free = resource_guard.available_ram_bytes()
    if free is not None and free < resource_guard.min_free_ram_bytes() and not force_disk():
        set_force_disk(True)
        logger.warning("RAM livre baixa durante %s (~%d MB): usando o disco como memória secundária.", what, free // 2 ** 20)
        return True
    return False


# ---------------------------------------------------------------------------
# RAM
# ---------------------------------------------------------------------------

def available_ram_bytes():
    """RAM livre agora (bytes). Usa psutil se existir; senão API do sistema; sem como saber, assume 4 GB."""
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
    return 4 * 2 ** 30


def ram_budget_bytes():
    """Quanto da RAM livre a texturização pode ocupar agora (porcentagem escolhida)."""
    free = available_ram_bytes()
    return max(0, int(free * ram_percent() / 100.0))


# ---------------------------------------------------------------------------
# Disco (memória secundária)
# ---------------------------------------------------------------------------

def _get_scratch_dir():
    with _lock:
        if _scratch_dir[0] is None or not os.path.isdir(_scratch_dir[0]):
            base = os.environ.get(_ENV_DIR) or None
            if base:
                try:
                    os.makedirs(base, exist_ok=True)
                except OSError:
                    base = None
            _scratch_dir[0] = tempfile.mkdtemp(prefix="ucd_textura_", dir=base)
        return _scratch_dir[0]


def _try_remove(path):
    try:
        os.remove(path)
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


def _remove_later(path):
    if not _try_remove(path):
        with _lock:
            _pending_remove.append(path)


def _retry_pending():
    with _lock:
        pending, _pending_remove[:] = list(_pending_remove), []
    for path in pending:
        if not _try_remove(path):
            with _lock:
                _pending_remove.append(path)


def cleanup_scratch():
    """Apaga o que for possível dos arquivos temporários (chamado ao fechar e ao fim de cada texturização)."""
    _retry_pending()
    folder = _scratch_dir[0]
    if folder and os.path.isdir(folder):
        try:
            if not os.listdir(folder):
                os.rmdir(folder)
                _scratch_dir[0] = None
        except OSError:
            pass


def _final_cleanup():
    _retry_pending()
    folder = _scratch_dir[0]
    if folder:
        shutil.rmtree(folder, ignore_errors=True)


atexit.register(_final_cleanup)


def is_on_disk(array):
    return isinstance(array, np.memmap)


def _disk_array(shape, dtype):
    nbytes = int(np.prod(shape, dtype=np.int64)) * np.dtype(dtype).itemsize
    folder = _get_scratch_dir()
    try:
        free = shutil.disk_usage(folder).free
    except OSError:
        free = None
    if free is not None and free < nbytes * 1.05 + 64 * 2 ** 20:
        raise MemoryError(
            "Memória insuficiente: faltam ~%d MB de RAM e o disco temporário (%s) tem só ~%d MB livres. "
            "Libere espaço, escolha uma qualidade menor ou feche outros programas."
            % (nbytes // 2 ** 20, folder, free // 2 ** 20))
    fd, path = tempfile.mkstemp(suffix=".bin", dir=folder)
    os.close(fd)
    try:
        array = np.memmap(path, dtype=dtype, mode="w+", shape=tuple(int(s) for s in shape))
    except (OSError, ValueError) as exc:
        _remove_later(path)
        raise MemoryError("Não foi possível usar o disco como memória secundária: %s" % exc)
    weakref.finalize(array, _remove_later, path)
    _stats["disk_arrays"] += 1
    _stats["disk_bytes"] += nbytes
    return array


def alloc(shape, dtype, fill=None):
    """
    Array novo (shape, dtype). Na RAM quando cabe no orçamento; senão num arquivo temporário do disco (se a opção
    estiver ligada). `fill` = valor inicial (None = sem inicializar).
    """
    if isinstance(shape, (int, np.integer)):
        shape = (int(shape),)
    nbytes = int(np.prod(shape, dtype=np.int64)) * np.dtype(dtype).itemsize
    _retry_pending()
    disk_ok = use_disk()
    on_disk = disk_ok and (force_disk() or nbytes > ram_budget_bytes()) and nbytes >= 8 * 2 ** 20
    array = None
    if not on_disk:
        try:
            array = np.empty(shape, dtype=dtype)
        except MemoryError:
            if not disk_ok:
                raise
            on_disk = True
    if on_disk:
        array = _disk_array(shape, dtype)
    if fill is not None:
        array[...] = fill
    return array


def to_ram_if_fits(array):
    """Traz um array do disco de volta para a RAM se agora couber folgado; senão o devolve como está."""
    if not is_on_disk(array):
        return array
    if array.nbytes * 1.2 <= ram_budget_bytes():
        try:
            return np.array(array)
        except MemoryError:
            return array
    return array


def stats():
    return dict(_stats)


def reset_stats():
    _stats["disk_arrays"] = 0
    _stats["disk_bytes"] = 0


ADAPTIVE_BYTES_PER_ROW = 1200        # temporários por linha de bloco (estimativa conservadora)
ADAPTIVE_RAM_SHARE = 0.25            # fração da RAM livre que os blocos de todas as threads juntos podem ocupar
# 0_28_26: antes 3 milhões. Cada linha de bloco só depende dela mesma (conta por triângulo/vértice, sem comunicação entre
# blocos), então o tamanho do bloco NÃO muda o desenho: medido, malha idêntica e coordenadas iguais a 1e-14 mm (ruído de
# soma em ponto flutuante), tempo igual ou menor (blocos cabem melhor no cache) e menos RAM transitória no pico.
ADAPTIVE_MAX_ROWS = 200_000


def adaptive_rows(workers=1, base=BLOCK_ROWS):
    """
    0_46_9: linhas por bloco. A RAM livre sobrava e blocos pequenos só somam chamadas do Python: com bastante RAM livre o
    bloco cresce (até ADAPTIVE_MAX_ROWS), dividido entre as threads; nunca fica abaixo de `base`.
    """
    try:
        from engine import resource_guard
        free = resource_guard.available_ram_bytes()
    except Exception:  # noqa: BLE001
        free = None
    if not free:
        return int(base)
    rows = int(free * ADAPTIVE_RAM_SHARE / (max(1, int(workers)) * ADAPTIVE_BYTES_PER_ROW))
    return int(max(base, min(ADAPTIVE_MAX_ROWS, rows)))


def block_ranges(count, size=None):
    """[(lo, hi), ...] cobrindo 0..count em blocos de `size` (None = adaptativo). Antes de cada fase confere o piso de RAM livre."""
    from engine import resource_guard
    spill_if_low("a texturização")                          # RAM baixa: passa a usar o disco (não levanta erro)
    if size is None:
        size = adaptive_rows(1)
    count = int(count)
    return [(lo, min(lo + size, count)) for lo in range(0, count, size)]


def estimate_peak_bytes(triangles):
    """Pico aproximado (bytes) para gerar e fechar um modelo com `triangles` triângulos."""
    return int(triangles) * BYTES_PER_TRIANGLE


REFINE_GROWTH = 3.0                  # uma passada do refino pode multiplicar os triângulos por até ~4; conta-se 3 (média de arestas marcadas)


def refine_fits(current_triangles, growth=REFINE_GROWTH):
    """
    0_28_9: True se, depois de mais uma passada de refino, o modelo final ainda caberia na RAM livre de agora
    (BYTES_PER_TRIANGLE por triângulo). Usado pelo laço de refino para PARAR ANTES de faltar memória.
    """
    return True                      # 0_28_9: sem limite; a memória que faltar vai para o disco (mem.alloc / spill_if_low)

