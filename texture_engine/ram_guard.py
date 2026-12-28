"""
Trava de RAM do motor direto de textura (0_29_26, sem Qt).

O motor direto guarda a malha inteira na RAM e não consultava o limite das Configurações Globais. Aqui:
  1. antes de gerar, o orçamento de RAM vira um teto de triângulos;
  2. durante o trabalho, `RamGuard.check()` para com MemoryError (mensagem clara) antes de o sistema derrubar o programa.
"""

import json
import os
import shutil
import tempfile
import threading
import weakref

import numpy as np

from engine import disk_guard
from engine import resource_guard
from texture_engine import memory as mem

BYTES_PER_TRIANGLE = 350          # pico com suavização em blocos, antes de haver medição neste computador (0_47_9: antes 600)
BYTES_RANGE = (200, 900)          # limites de segurança para o valor medido
CALIBRATION_MARGIN = 1.25         # folga sobre o pico medido
CALIBRATION_MIN_TRIANGLES = 2_000_000    # malhas menores são dominadas por custos fixos
CALIBRATION_ENV = "UCD_TEX_CALIBRATION"  # caminho alternativo do arquivo (testes)
SLOW_DISK_TEXT = "vai usar o disco e ficar mais lenta"
MIN_BUDGET_BYTES = 512 * 2 ** 20  # menos que isto não gera nem um modelo pequeno
MB = 2 ** 20
SAMPLE_SECONDS = 0.25                 # intervalo do monitor de RAM
LOW_WATER_BYTES = 1024 * MB           # RAM livre abaixo disto: os próximos blocos grandes vão para o disco
COMMIT_FLOOR_BYTES = 768 * MB         # RAM + arquivo de paginação livres: abaixo disto para (senão o sistema derruba tudo)
DISK_FLOOR_BYTES = 2048 * MB          # folga deixada no disco temporário
DISK_BYTES_PER_TRIANGLE = 300         # lotes, solda, malha e suavização em arquivos temporários
STORE_RAM_SHARE = 0.25                # acima desta fração do orçamento, os lotes são juntados no disco


def commit_available_bytes():
    """Quanto o sistema ainda consegue entregar (RAM + paginação/swap); None se não der para medir."""
    try:
        if os.name == "nt":
            import ctypes

            class _Status(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + [
                    (n, ctypes.c_ulonglong) for n in ("totalPhys", "availPhys", "totalPageFile", "availPageFile",
                                                      "totalVirtual", "availVirtual", "availExtended")]

            status = _Status()
            status.dwLength = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.availPageFile)
        else:
            values = {}
            with open("/proc/meminfo", "r", encoding="ascii") as handle:
                for line in handle:
                    key, rest = line.split(":", 1)
                    values[key] = int(rest.split()[0]) * 1024
            return values["MemAvailable"] + values.get("SwapFree", 0)
    except Exception:  # noqa: BLE001
        pass
    return None


def process_rss_bytes():
    """RAM física usada por este processo agora; None se não der para medir."""
    try:
        import psutil
        return int(psutil.Process().memory_info().rss)
    except Exception:  # noqa: BLE001
        pass
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class _Counters(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
                    (name, ctypes.c_size_t) for name in (
                        "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                        "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]

            kernel = ctypes.windll.kernel32
            kernel.GetCurrentProcess.restype = wintypes.HANDLE
            query = ctypes.windll.psapi.GetProcessMemoryInfo
            query.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Counters), wintypes.DWORD]
            counters = _Counters()
            counters.cb = ctypes.sizeof(counters)
            if query(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
                return int(counters.WorkingSetSize)
        else:
            with open("/proc/self/statm", "r", encoding="ascii") as handle:
                return int(handle.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except Exception:  # noqa: BLE001
        pass
    return None


def _calibration_path():
    path = os.environ.get(CALIBRATION_ENV)
    if path:
        return path
    from app_paths import data_dir
    return os.path.join(data_dir(), "calibracao_ram.json")


def _load_calibration():
    try:
        with open(_calibration_path(), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 - sem medição, vale o padrão
        return {}


class BlockStore:
    """Junta os blocos prontos: na RAM enquanto há folga; no disco se o monitor acusar aperto (ou desde o começo)."""

    def __init__(self, columns, on_disk=False):
        self.parts = [[] for _ in range(columns)]
        self.spools = None
        if on_disk:
            self._spill()

    def _spill(self):
        self.spools = [Spool() for _ in self.parts]
        for spool, parts in zip(self.spools, self.parts):
            for block in parts:
                spool.add(block)
            parts.clear()

    def add(self, blocks):
        if self.spools is None and mem.use_disk() and mem.force_disk():
            self._spill()
        for k, block in enumerate(blocks):
            if self.spools is None:
                self.parts[k].append(block)
            else:
                self.spools[k].add(block)

    def arrays(self):
        """Um array por coluna; solta os blocos de cada coluna assim que ela é montada."""
        if self.spools is None and mem.use_disk():
            total = sum(block.nbytes for parts in self.parts for block in parts)
            if total > mem.ram_budget_bytes() * STORE_RAM_SHARE:
                self._spill()
        if self.spools is not None:
            return [spool.array() for spool in self.spools]
        out = []
        for parts in self.parts:
            out.append(np.concatenate(parts, axis=0))
            parts.clear()
        return out


class RamGuard:
    """
    Monitor contínuo: uma thread mede a RAM livre; se apertar, liga o modo disco (vale para o que for alocado dali em diante).
    Com o disco ligado, só para quando RAM + paginação estiverem no fim. Com o disco desligado, vale o orçamento de RAM.
    """

    def __init__(self):
        self.budget = max(MIN_BUDGET_BYTES, mem.ram_budget_bytes())
        self.start = process_rss_bytes()
        self.spilled = False
        self.peak = 0
        self.profile = "liso"
        self.per_triangle = BYTES_PER_TRIANGLE
        self._previous = mem.force_disk()
        self._stop = threading.Event()
        self._thread = None

    def __enter__(self):
        self._thread = threading.Thread(target=self._watch, name="ucd-ram", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join()
        mem.set_force_disk(self._previous)
        return False

    def _watch(self):
        while True:
            self.sample()
            if self._stop.wait(SAMPLE_SECONDS):
                return

    def set_profile(self, smoothing):
        self.profile = "suavizado" if smoothing else "liso"
        try:
            value = float(_load_calibration()[self.profile])
        except (KeyError, TypeError, ValueError):
            return
        self.per_triangle = int(max(BYTES_RANGE[0], min(BYTES_RANGE[1], value)))

    def learn(self, triangles):
        """Guarda o pico medido desta geração. Com disco em uso a medição não vale (parte fica fora da RAM)."""
        self.sample()
        if self.spilled or self.start is None or triangles < CALIBRATION_MIN_TRIANGLES or self.peak <= self.start:
            return
        measured = (self.peak - self.start) / float(triangles) * CALIBRATION_MARGIN
        data = _load_calibration()
        try:
            old = float(data[self.profile])
        except (KeyError, TypeError, ValueError):
            old = measured
        # sobe na hora (segurança) e desce devagar
        data[self.profile] = round(max(BYTES_RANGE[0], min(BYTES_RANGE[1], max(measured, (old + measured) / 2))), 1)
        try:
            with open(_calibration_path(), "w", encoding="utf-8") as handle:
                json.dump(data, handle)
        except OSError:
            pass

    def forecast(self, triangles):
        """Previsão de uma geração com `triangles` triângulos: {"ram", "disco" (bool), "disco_bytes", "texto"}."""
        need = int(triangles) * self.per_triangle
        disk = mem.use_disk() and (mem.force_disk() or need > min(self.budget, mem.available_ram_bytes()) * 0.8)
        # lotes (vértices, chaves, triângulos) e matrizes grandes: ~120 B por triângulo em arquivos temporários
        disk_bytes = int(triangles) * DISK_BYTES_PER_TRIANGLE if disk else 0
        text = ""
        if triangles >= CALIBRATION_MIN_TRIANGLES or disk:
            text = "Esta geração precisa de ~%d MB de RAM" % (need // MB)
            if disk:
                text += " e ~%d MB de disco temporário: %s." % (disk_bytes // MB, SLOW_DISK_TEXT)
            else:
                text += " (orçamento: %d MB)." % (self.budget // MB)
        return {"ram": need, "disco": bool(disk), "disco_bytes": disk_bytes, "texto": text}

    def sample(self):
        used = process_rss_bytes()
        if used is not None:
            self.peak = max(self.peak, used)
        if not mem.use_disk() or self.spilled:
            return
        over = used is not None and self.start is not None and used - self.start > self.budget
        if over or mem.available_ram_bytes() < LOW_WATER_BYTES:
            self.spilled = True
            mem.set_force_disk(True)

    def max_triangles(self):
        """Com disco: o limite é o espaço livre no disco temporário (0_47_11). Sem disco: só a RAM."""
        if mem.use_disk():
            try:
                free = shutil.disk_usage(mem._get_scratch_dir()).free
            except OSError:
                free = 0
            return int(max(self.budget // self.per_triangle, (free - DISK_FLOOR_BYTES) // DISK_BYTES_PER_TRIANGLE))
        return int(self.budget // self.per_triangle)

    def check(self, what="a texturização"):
        disk_guard.wait_if_paused()
        if mem.use_disk():
            # 0_47_11: com o disco ligado a falta de RAM NUNCA interrompe: o monitor só manda os próximos blocos para o disco
            self.sample()
            commit = commit_available_bytes()
            if commit is not None and commit < COMMIT_FLOOR_BYTES and not mem.force_disk():
                self.spilled = True
                mem.set_force_disk(True)
            return
        used = process_rss_bytes()
        if used is not None and self.start is not None and used - self.start > self.budget:
            raise MemoryError("Parei %s para não derrubar o programa: ela passou do limite de RAM (%d MB). Ligue o uso "
                              "do disco, aumente a parcela de RAM ou use uma qualidade menor." % (what, self.budget // MB))
        resource_guard.ensure_free_ram(what)


class Spool:
    """Junta blocos em um arquivo do disco, sem nunca ter duas cópias na RAM."""

    def __init__(self):
        self.file = tempfile.NamedTemporaryFile(prefix="bloco_", dir=mem._get_scratch_dir(), delete=False)
        self.rows, self.dtype, self.tail = 0, None, ()

    def add(self, block):
        disk_guard.wait_if_paused()
        self.dtype, self.tail = block.dtype, block.shape[1:]
        self.rows += len(block)
        np.ascontiguousarray(block).tofile(self.file)

    def array(self):
        self.file.close()
        if not self.rows:
            mem._remove_later(self.file.name)
            return np.empty((0,) + self.tail, dtype=self.dtype or np.float64)
        out = np.memmap(self.file.name, dtype=self.dtype, mode="r+", shape=(self.rows,) + self.tail)
        weakref.finalize(out, mem._remove_later, self.file.name)
        return out
