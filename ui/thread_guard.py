"""
0_46_10: nenhuma QThread é destruída ENQUANTO ainda roda.

Causa das quedas (Qt6Core.dll, c0000409): o Qt chama qFatal("QThread: Destroyed while thread is still running") e o
Windows mostra a queda. Acontecia quando a janela soltava a referência Python do worker no callback "pronto"
(`self._worker = None`), mas a thread ainda estava terminando o `run()` (liberando GBs da malha de qualidade
altíssima). Aqui toda thread iniciada fica num registro até `isRunning()` ser falso, conferido na thread da interface.
"""

import logging
import os

from PySide6.QtCore import QCoreApplication, QObject, QThread, QTimer, qInstallMessageHandler, QtMsgType

logger = logging.getLogger(__name__)

_LIVE = []                      # threads iniciadas e ainda não terminadas
_reaper = None
_installed = False
_original_start = None
WAIT_ON_QUIT_MS = 8000


def live_threads():
    return list(_LIVE)


def _reap():
    for t in list(_LIVE):
        try:
            if not t.isRunning():
                _LIVE.remove(t)
        except RuntimeError:                                  # objeto C++ já não existe
            _LIVE.remove(t)
    if not _LIVE and _reaper is not None:
        _reaper.stop()


def keep_alive(thread):
    """Registra a thread; ela só é liberada depois de terminar."""
    global _reaper
    if thread not in _LIVE:
        _LIVE.append(thread)
    if _reaper is None:
        _reaper = QTimer()
        _reaper.setInterval(500)
        _reaper.timeout.connect(_reap)
    if not _reaper.isActive():
        _reaper.start()


def _guarded_start(self, *args, **kwargs):
    keep_alive(self)
    return _original_start(self, *args, **kwargs)


def shutdown_threads(timeout_ms=WAIT_ON_QUIT_MS):
    """Pede o cancelamento e espera as threads; devolve as que não terminaram."""
    for t in list(_LIVE):
        try:
            cancel = getattr(t, "cancel", None)
            if callable(cancel):
                cancel()
        except Exception:  # noqa: BLE001
            pass
    stuck = []
    for t in list(_LIVE):
        try:
            if t.isRunning() and not t.wait(int(timeout_ms)):
                stuck.append(t)
        except RuntimeError:
            pass
    return stuck


def _on_quit():
    stuck = shutdown_threads()
    if stuck:
        logger.warning("%d thread(s) não terminaram ao sair; encerrando o processo sem destruí-las", len(stuck))
        try:
            logging.shutdown()
        finally:
            os._exit(0)             # destruir uma QThread rodando abortaria o processo (c0000409)


_LEVELS = {QtMsgType.QtFatalMsg: logging.CRITICAL, QtMsgType.QtCriticalMsg: logging.ERROR,
           QtMsgType.QtWarningMsg: logging.WARNING}


def _qt_message(kind, context, message):
    level = _LEVELS.get(kind)
    if level is None:
        return
    logger.log(level, "Qt: %s (%s:%s)", message, getattr(context, "file", None), getattr(context, "line", None))
    if kind == QtMsgType.QtFatalMsg:                          # o Qt vai abortar: deixa o motivo no log antes
        for h in logging.getLogger().handlers:
            try:
                h.flush()
            except Exception:  # noqa: BLE001
                pass


def install(app=None):
    """Liga o registro de threads, a espera na saída e o log das mensagens do Qt. Idempotente."""
    global _installed, _original_start
    if _installed:
        return
    _installed = True
    _original_start = QThread.start
    QThread.start = _guarded_start
    try:
        qInstallMessageHandler(_qt_message)
    except Exception:  # noqa: BLE001
        logger.debug("não foi possível instalar o log do Qt", exc_info=True)
    app = app or QCoreApplication.instance()
    if app is not None:
        app.aboutToQuit.connect(_on_quit)
