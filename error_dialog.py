"""
Caixa de erro estilo Windows para QUALQUER erro não tratado do programa (importação, interface, threads...).

    import error_dialog
    error_dialog.install()                 # 1ª coisa do main.py: antes de importar PySide6, scipy, numpy...
    error_dialog.attach_qt()               # depois de criar o QApplication (erros de threads passam a usar o Qt)
    error_dialog.report_error(exc, "ao abrir o projeto")   # uso manual, dentro de um `except`

O que é capturado
    sys.excepthook          erros do código principal e dos slots/eventos do Qt (o PySide6 repassa para cá)
    threading.excepthook    erros em threading.Thread
    sys.unraisablehook      erros em __del__/callbacks que o Python não consegue propagar

Como a caixa aparece (sempre a mais bonita que funcionar, em ordem)
    1. QMessageBox crítico (ícone de erro, botões OK e "Copiar detalhes", traceback em "Mostrar detalhes");
       em outra thread a chamada vai para a thread da interface (sinal enfileirado);
    2. Windows sem Qt (ex.: falha ao importar o PySide6): MessageBoxW nativo via ctypes;
    3. Linux/macOS sem Qt: janela do tkinter;
    4. último recurso: stderr.
Nunca levanta exceção, nunca abre uma caixa em cima da outra e não repete o mesmo erro em sequência (um erro dentro de
paintGL, por exemplo, aconteceria a cada quadro e encheria a tela de caixas).

Modos sem janela (--p2p-background, --elevated-*) não mostram caixa: o erro só vai para o log.
"""

import logging
import os
import sys
import threading
import time
import traceback

APP_TITLE = "Universal Case Designer"
LOGGER_NAME = "UniversalCaseDesigner"        # o mesmo de logging_config.py
REPEAT_SILENCE_S = 30.0                      # o mesmo erro não reabre a caixa por este tempo
MAX_DETAILS_CHARS = 20000

# Pacotes que costumam faltar: nome do módulo -> pacote do pip.
PIP_NAMES = {
    "PySide6": "PySide6",
    "scipy": "scipy",
    "numpy": "numpy",
    "PIL": "Pillow",
    "cryptography": "cryptography",
    "manifold3d": "manifold3d",
}

_lock = threading.RLock()
_state = {
    "installed": False,
    "dialogs": True,          # False nos modos sem janela
    "showing": False,         # já há uma caixa aberta
    "last": {},               # assinatura do erro -> instante da última caixa
    "suppressed": 0,          # erros que chegaram com a caixa aberta (só contados e gravados no log)
    "bridge": None,           # objeto Qt que leva a caixa para a thread da interface
}

_HEADLESS_FLAGS = ("--p2p-background", "--elevated-firewall-setup", "--elevated-ipv6-setup",
                   "--elevated-task-setup", "--elevated-update")


# ------------------------------------------------------------------
# Texto da mensagem
# ------------------------------------------------------------------

def describe(exc_type, exc, tb=None, context=None):
    """(mensagem curta para a caixa, detalhes completos com o traceback)."""
    name = getattr(exc_type, "__name__", str(exc_type))
    text = str(exc).strip() if exc is not None else ""
    head = "%s: %s" % (name, text) if text else name
    lines = []
    if context:
        lines.append("Ocorreu um erro %s." % context)
    else:
        lines.append("Ocorreu um erro inesperado.")
    lines.append("")
    lines.append(head)
    hint = _hint(exc_type, exc)
    if hint:
        lines.extend(["", hint])
    lines.extend(["", "Os detalhes técnicos foram gravados em data/logs/universal_case_designer.log."])
    try:
        details = "".join(traceback.format_exception(exc_type, exc, tb))
    except Exception:  # noqa: BLE001
        details = head
    if len(details) > MAX_DETAILS_CHARS:
        details = details[:MAX_DETAILS_CHARS // 2] + "\n[...]\n" + details[-MAX_DETAILS_CHARS // 2:]
    return "\n".join(lines), details


def _hint(exc_type, exc):
    """Dica de solução para o erro mais comum: biblioteca que não está instalada."""
    try:
        if isinstance(exc, ModuleNotFoundError) and getattr(exc, "name", None):
            module = exc.name.split(".")[0]
            package = PIP_NAMES.get(module, module)
            return ("A biblioteca \"%s\" não está instalada neste Python.\n"
                    "Instale com:  pip install %s\n"
                    "ou:  pip install -r requirements.txt" % (module, package))
        if isinstance(exc, ImportError):
            return ("Falha ao carregar uma biblioteca (versão incompatível ou instalação incompleta).\n"
                    "Tente:  pip install --upgrade -r requirements.txt")
    except Exception:  # noqa: BLE001
        pass
    return ""


def _signature(exc_type, exc, tb):
    last = ""
    try:
        frames = traceback.extract_tb(tb)
        if frames:
            f = frames[-1]
            last = "%s:%s" % (f.filename, f.lineno)
    except Exception:  # noqa: BLE001
        pass
    return "%s|%s|%s" % (getattr(exc_type, "__name__", exc_type), str(exc)[:200], last)


# ------------------------------------------------------------------
# Caixas
# ------------------------------------------------------------------

def _qt_app():
    """QApplication existente (ou None). Nunca importa o Qt se ele ainda não foi carregado por outra parte."""
    if "PySide6.QtWidgets" not in sys.modules:
        return None
    try:
        from PySide6.QtWidgets import QApplication
        return QApplication.instance()
    except Exception:  # noqa: BLE001
        return None


def _show_qt(message, details):
    """QMessageBox crítico (deve rodar na thread da interface). Devolve True se mostrou."""
    app = _qt_app()
    if app is None:
        return False
    try:
        from PySide6.QtWidgets import QMessageBox

        box = QMessageBox()
        box.setIcon(QMessageBox.Critical)
        box.setWindowTitle("%s — Erro" % APP_TITLE)
        box.setText(message)
        box.setDetailedText(details)
        box.setStandardButtons(QMessageBox.Ok)
        copy = box.addButton("Copiar detalhes", QMessageBox.ActionRole)
        box.setDefaultButton(QMessageBox.Ok)
        # Sempre por cima das outras janelas (o erro pode acontecer com o programa minimizado/em tela cheia).
        from PySide6.QtCore import Qt
        box.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        while True:
            box.exec()
            if box.clickedButton() is copy:
                try:
                    app.clipboard().setText(message + "\n\n" + details)
                except Exception:  # noqa: BLE001
                    pass
                continue                    # copiou: a caixa continua aberta até o OK
            break
        return True
    except Exception:  # noqa: BLE001
        return False


def _show_windows_native(message, details):
    """MessageBoxW do Windows (funciona sem Qt e em qualquer thread). Devolve True se mostrou."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        MB_OK, MB_ICONERROR, MB_SETFOREGROUND, MB_TOPMOST = 0x0, 0x10, 0x10000, 0x40000
        # A caixa nativa não tem "detalhes": mostra o fim do traceback (a parte que importa) abaixo da mensagem.
        tail = "\n".join(details.strip().splitlines()[-8:])
        text = message + "\n\n" + "-" * 40 + "\n" + tail
        ctypes.windll.user32.MessageBoxW(None, text[:3500], "%s — Erro" % APP_TITLE,
                                         MB_OK | MB_ICONERROR | MB_SETFOREGROUND | MB_TOPMOST)
        return True
    except Exception:  # noqa: BLE001
        return False


def _show_linux_tool(message, details):
    """zenity/kdialog: o executável compilado não leva tkinter. Devolve True se mostrou."""
    if not sys.platform.startswith("linux") or not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    import shutil
    import subprocess

    text = message + "\n\n" + "\n".join(details.strip().splitlines()[-8:])
    title = "%s — Erro" % APP_TITLE
    for command in (["zenity", "--error", "--no-markup", "--title", title, "--text", text[:3500]],
                    ["kdialog", "--title", title, "--error", text[:3500]]):
        if shutil.which(command[0]):
            try:
                if subprocess.run(command, timeout=600).returncode == 0:
                    return True
            except (OSError, subprocess.SubprocessError):
                pass
    return False


def _show_tk(message, details):
    """Janela do tkinter (Linux/macOS sem Qt). Devolve True se mostrou."""
    try:
        import tkinter
        from tkinter import messagebox

        root = tkinter.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:  # noqa: BLE001
            pass
        tail = "\n".join(details.strip().splitlines()[-8:])
        messagebox.showerror("%s — Erro" % APP_TITLE, message + "\n\n" + tail, parent=root)
        root.destroy()
        return True
    except Exception:  # noqa: BLE001
        return False


def _show_stderr(message, details):
    try:
        sys.stderr.write("\n=== %s — ERRO ===\n%s\n\n%s\n" % (APP_TITLE, message, details))
        sys.stderr.flush()
    except Exception:  # noqa: BLE001
        pass
    return True


def _display(message, details):
    """Mostra a caixa pelo melhor meio disponível."""
    in_main = threading.current_thread() is threading.main_thread()
    app = _qt_app()
    if app is not None:
        if in_main:
            if _show_qt(message, details):
                return
        else:
            bridge = _state["bridge"]
            if bridge is not None:
                try:
                    bridge.request.emit(message, details)       # sinal enfileirado: a caixa abre na thread da interface
                    return
                except Exception:  # noqa: BLE001
                    pass
    if _show_windows_native(message, details):
        return
    if _show_linux_tool(message, details):
        return
    if sys.platform != "win32" and _show_tk(message, details):
        return
    _show_stderr(message, details)


# ------------------------------------------------------------------
# Entrada comum
# ------------------------------------------------------------------

def _handle(exc_type, exc, tb, context=None):
    try:
        message, details = describe(exc_type, exc, tb, context)
        try:
            logging.getLogger(LOGGER_NAME).error("Erro não tratado%s\n%s",
                                                 " (%s)" % context if context else "", details)
        except Exception:  # noqa: BLE001
            pass
        try:
            sys.__stderr__ and sys.__stderr__.write(details)
        except Exception:  # noqa: BLE001
            pass
        if not _state["dialogs"]:
            return
        sig = _signature(exc_type, exc, tb)
        now = time.monotonic()
        with _lock:
            if _state["showing"]:
                _state["suppressed"] += 1
                return
            if now - _state["last"].get(sig, -1e9) < REPEAT_SILENCE_S:
                return
            _state["last"][sig] = now
            if len(_state["last"]) > 200:
                _state["last"].clear()
            _state["showing"] = True
        try:
            _display(message, details)
        finally:
            with _lock:
                _state["showing"] = False
    except Exception:  # noqa: BLE001 - o tratador de erros nunca pode causar outro erro
        pass


def _excepthook(exc_type, exc, tb):
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc, tb)
        return
    _handle(exc_type, exc, tb)


def _thread_hook(args):
    if args.exc_type is SystemExit:
        return
    _handle(args.exc_type, args.exc_value, args.exc_traceback,
            "em uma tarefa em segundo plano (%s)" % getattr(args.thread, "name", "thread"))


def _unraisable_hook(args):
    if args.exc_type is None or args.exc_type is SystemExit:
        return
    where = getattr(args.object, "__qualname__", None) or repr(args.object)[:80]
    _handle(args.exc_type, args.exc_value, args.exc_traceback, "interno (%s)" % where)


def install(dialogs=None):
    """Instala os tratadores. Chame ANTES de importar as bibliotecas. `dialogs=None` decide pelos argumentos."""
    if dialogs is None:
        dialogs = not any(flag in sys.argv for flag in _HEADLESS_FLAGS)
    _state["dialogs"] = bool(dialogs)
    if _state["installed"]:
        return
    _state["installed"] = True
    sys.excepthook = _excepthook
    threading.excepthook = _thread_hook
    sys.unraisablehook = _unraisable_hook


def attach_qt():
    """Depois de criar o QApplication: erros de outras threads abrem a caixa na thread da interface."""
    if _state["bridge"] is not None:
        return
    try:
        from PySide6.QtCore import QObject, Qt, Signal, Slot

        class _Bridge(QObject):
            request = Signal(str, str)

            def __init__(self):
                super().__init__()
                self.request.connect(self._on_request, Qt.QueuedConnection)

            @Slot(str, str)
            def _on_request(self, message, details):
                with _lock:
                    if _state["showing"]:
                        return
                    _state["showing"] = True
                try:
                    if not _show_qt(message, details):
                        _show_stderr(message, details)
                finally:
                    with _lock:
                        _state["showing"] = False

        _state["bridge"] = _Bridge()
    except Exception:  # noqa: BLE001
        _state["bridge"] = None


def report_error(exc=None, context=None):
    """Uso manual: mostra a caixa para uma exceção já tratada (dentro de `except`) sem derrubar o programa."""
    if exc is None:
        exc_type, exc, tb = sys.exc_info()
    else:
        exc_type, tb = type(exc), exc.__traceback__
    if exc is None:
        return
    _handle(exc_type, exc, tb, context)
