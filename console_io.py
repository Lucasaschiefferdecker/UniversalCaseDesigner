"""
Entrada e saída padrão no executável sem console (PyInstaller, console=False).

Nesse modo o Python pode deixar sys.stdin/stdout/stderr como None, e os processos auxiliares (texturização e
espessura) conversam com o programa justamente por eles. Sem Qt.
"""

import io
import os
import sys

_STREAMS = (("stdin", 0, -10, False), ("stdout", 1, -11, True), ("stderr", 2, -12, True))


def _ensure_fd(fd, std_handle_id, write):
    """Garante que o descritor `fd` existe, ligando-o ao pipe recebido do processo pai. False = não há pipe."""
    try:
        os.fstat(fd)
        return True
    except OSError:
        pass
    if os.name != "nt":
        return False
    import ctypes
    import msvcrt

    get_std_handle = ctypes.windll.kernel32.GetStdHandle
    get_std_handle.restype = ctypes.c_void_p
    handle = get_std_handle(std_handle_id)
    if handle in (None, 0, ctypes.c_void_p(-1).value):
        return False
    try:
        new_fd = msvcrt.open_osfhandle(handle, os.O_WRONLY if write else os.O_RDONLY)
        if new_fd != fd:
            os.dup2(new_fd, fd)
    except OSError:
        return False
    return True


def ensure_std_streams():
    """Recria sys.stdin/stdout/stderr que estiverem como None. Sem pipe, saída vai para o "nada"."""
    for name, fd, std_handle_id, write in _STREAMS:
        if getattr(sys, name) is not None:
            continue
        if _ensure_fd(fd, std_handle_id, write):
            raw = io.open(fd, "wb" if write else "rb", closefd=False)
        else:
            raw = io.open(os.devnull, "wb" if write else "rb")
        setattr(sys, name, io.TextIOWrapper(raw, encoding="utf-8", errors="replace", line_buffering=write))


def attach_parent_console():
    """Windows: usa o terminal de quem chamou o .exe, para --check, --show-id e --help aparecerem."""
    if os.name != "nt" or sys.stdout is not None:
        return
    try:
        import ctypes

        if not ctypes.windll.kernel32.AttachConsole(-1):       # -1 = console do processo pai
            return
        sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace")
        sys.stderr = sys.stderr or sys.stdout
    except OSError:
        pass
