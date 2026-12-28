"""
Proteção de disco cheio (0_47_16, sem Qt) e limpeza da cache do programa.

Um monitor próprio olha o espaço livre a cada segundo. Com 1 GB ou menos ele CONGELA o trabalho: suspende os processos
auxiliares e para as outras threads na próxima chamada de função do programa. A janela de aviso é ui/disk_dialog.py.
"""

import os
import shutil
import signal
import sys
import threading
import weakref

FLOOR = 1024 ** 3
MARGIN = 100 * 1024 ** 2            # folga para descongelar (evita ficar ligando e desligando)
INTERVAL = 1.0

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_run = threading.Event()
_run.set()
_lock = threading.RLock()
_children = weakref.WeakSet()
_exempt = set()
_monitor = None


def paused():
    return not _run.is_set()


def data_root():
    if getattr(sys, "frozen", False):
        import app_paths
        return app_paths.data_root()
    return os.path.join(_ROOT, "data")


def free_bytes():
    """Menor espaço livre entre o disco do programa e o do disco temporário. None = não deu para medir."""
    values = []
    for path in (data_root(), os.environ.get("UCD_TEX_SCRATCH"), _ROOT):
        if path and os.path.isdir(path):
            try:
                values.append(shutil.disk_usage(path).free)
            except OSError:
                pass
    return min(values) if values else None


def wait_if_paused():
    """Ponto de parada das threads de trabalho. A thread da interface nunca espera aqui."""
    if paused() and threading.get_ident() not in _exempt:
        _run.wait()


def _signal_child(proc, stop):
    try:
        if proc.poll() is not None:
            return
        if os.name == "nt":
            import ctypes
            ntdll = ctypes.windll.ntdll
            (ntdll.NtSuspendProcess if stop else ntdll.NtResumeProcess)(ctypes.c_void_p(int(proc._handle)))
        else:
            proc.send_signal(signal.SIGSTOP if stop else signal.SIGCONT)
    except Exception:  # noqa: BLE001
        pass


def register(proc):
    """Todo processo auxiliar passa por aqui para poder ser suspenso."""
    with _lock:
        _children.add(proc)
        if paused():
            _signal_child(proc, True)
    return proc


def kill_children():
    for proc in list(_children):
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


_PACKAGES = frozenset(("__main__", "commands", "engine", "geometry", "gpu_accel", "objects", "project", "sharing",
                       "texture_engine", "ui", "updates"))


def _is_program_code(frame):
    if getattr(sys, "frozen", False):
        # no executável, co_filename é relativo e a biblioteca padrão mora na mesma pasta: vale o nome do módulo
        name = frame.f_globals.get("__name__", "")
        return name != __name__ and name.split(".")[0] in _PACKAGES
    filename = frame.f_code.co_filename
    return filename.startswith(_ROOT) and filename != __file__


def _hook(frame, event, arg):
    # só para em código DO PROGRAMA: parar dentro da biblioteca padrão poderia segurar uma trava que a interface usa
    if event == "call" and _is_program_code(frame):
        wait_if_paused()


def _set_hook(function):
    setter = getattr(threading, "setprofile_all_threads", None)       # Python 3.12+
    if setter is None:
        return                                                       # antes disso: só os pontos wait_if_paused()
    setter(function)
    sys.setprofile(None)                                             # a própria thread do monitor fica de fora


def freeze():
    with _lock:
        if paused():
            return
        _run.clear()
        for proc in list(_children):
            _signal_child(proc, True)
    _set_hook(_hook)


def resume():
    with _lock:
        if not paused():
            return
        _set_hook(None)
        _run.set()
        for proc in list(_children):
            _signal_child(proc, False)


def check():
    free = free_bytes()
    if free is None:
        return
    if free <= FLOOR:
        freeze()
    elif paused() and free > FLOOR + MARGIN:
        resume()


def start():
    """Liga o monitor. Chamar na thread da interface."""
    global _monitor
    _exempt.add(threading.get_ident())
    if _monitor is not None:
        return

    def loop():
        _exempt.add(threading.get_ident())
        stop = threading.Event()
        while True:
            try:
                check()
            except Exception:  # noqa: BLE001 - o monitor nunca morre
                pass
            stop.wait(INTERVAL)

    _monitor = threading.Thread(target=loop, name="ucd-disk-guard", daemon=True)
    _monitor.start()


def clear_cache(include_temp=True, include_cache=True):
    """
    Apaga a cache do programa: data/cache e, se include_temp, data/temp. Ficam: data/temp/update (atualização em
    andamento) e translucent_guard.flag (proteção contra queda do driver). Projetos, Auto Save, biblioteca e
    configurações não são tocados. Arquivo em uso é ignorado. include_temp=False quando há trabalho em andamento.
    """
    root = data_root()
    folders = [os.path.join(root, name) for name, wanted in (("cache", include_cache), ("temp", include_temp)) if wanted]
    for folder in folders:
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for entry in entries:
            if entry.name in ("update", "translucent_guard.flag"):
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    shutil.rmtree(entry.path, ignore_errors=True)
                else:
                    os.remove(entry.path)
            except OSError:
                pass


owner = False          # True na única janela aberta que pode apagar a cache deixada pela sessão anterior


def has_cache():
    for _folder, _dirs, files in os.walk(os.path.join(data_root(), "cache")):
        if files:
            return True
    return False


def release_project_cache():
    """O projeto foi fechado ou trocado: a cache dele sai (os temporários ficam, podem estar em uso)."""
    clear_cache(include_temp=False)
