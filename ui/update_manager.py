"""
Verificação de atualização na abertura (porta de entrada) e durante o uso.

- `run_startup_gate(app)`: roda ANTES da janela do CAD. Achou versão nova -> pergunta (ou instala, se automático).
- `UpdateManager`: já com o CAD aberto, confere de tempos em tempos (mais seguido se estiver sem internet ou com
  atualização pendente). Achou versão nova -> pergunta uma vez por versão; no modo automático só avisa na faixa
  e instala na próxima abertura (não reinicia o programa no meio do trabalho).

O módulo P2P em segundo plano (`--p2p-background`) não usa nada disto: nunca é bloqueado nem interrompido.
"""

import logging
import os

import sys
import threading
import time
from dataclasses import dataclass

import app_version
from PySide6.QtCore import QEventLoop, QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QLabel

from updates import github, installer
from updates.github import CheckResult
from updates.versioning import display
from settings_manager import load_app_settings
from ui.update_dialog import OUTCOME_RESTART, UpdateDialog

log = logging.getLogger("ucd.ui.update_manager")

CHECK_INTERVAL_MS = 30 * 60 * 1000
RETRY_INTERVAL_MS = 3 * 60 * 1000
MAX_WAIT_MS = 65 * 60 * 1000


def next_check_ms(unverified, retry_at, now=None):
    """Com o limite do GitHub estourado, espera a renovação em vez de insistir."""
    if unverified and retry_at:
        wait = int((retry_at - (time.time() if now is None else now) + 5) * 1000)
        if wait > 0:
            return min(wait, MAX_WAIT_MS)
    return RETRY_INTERVAL_MS if unverified else CHECK_INTERVAL_MS


def updates_disabled():
    """Só para desenvolvimento a partir do código-fonte; no programa empacotado a atualização nunca se desliga."""
    return (not getattr(sys, "frozen", False)) and os.environ.get("UCD_DISABLE_UPDATE_CHECK") == "1"


@dataclass
class StartupOutcome:
    exit_app: bool = False
    pending: object = None      # Release que ficou pendente (não deu para instalar)
    unverified: bool = False    # não deu para conferir
    message: str = ""         # por quê
    retry_at: float = 0.0


def auto_enabled():
    return load_app_settings().auto_update_enabled


def _check_in_thread(callback):
    def work():
        dev = github.dev_overrides_allowed() and os.environ.get("UCD_UPDATE_API_URL")
        if not (app_version.repo_configured() or dev):
            log.info("repositório de atualização não configurado: verificação ignorada")
            callback(CheckResult(CheckResult.UP_TO_DATE))
            return
        try:
            result = github.check_latest(installer.effective_version())
        except Exception:
            log.exception("falha inesperada ao verificar atualização")
            result = CheckResult(CheckResult.ERROR, message="Erro inesperado.")
        callback(result)
    threading.Thread(target=work, name="ucd-update-check", daemon=True).start()


class _Waiter(QObject):
    done = Signal(object)


def run_startup_gate(app):
    if updates_disabled():
        log.info("verificação de atualização desligada (desenvolvimento)")
        return StartupOutcome()

    splash = QLabel("Verificando atualizações...")
    splash.setWindowFlags(Qt.SplashScreen | Qt.WindowStaysOnTopHint)
    splash.setAlignment(Qt.AlignCenter)
    splash.setStyleSheet("padding:18px 36px; font-size:14px; border:1px solid gray;")
    splash.show()
    app.processEvents()

    waiter = _Waiter()
    loop = QEventLoop()
    holder = {}

    def finished(result):
        holder["result"] = result
        loop.quit()

    waiter.done.connect(finished, Qt.QueuedConnection)
    _check_in_thread(waiter.done.emit)
    QTimer.singleShot(int((github.CHECK_TIMEOUT + 5) * 1000), loop.quit)   # trava de segurança
    loop.exec()
    splash.close()

    result = holder.get("result") or CheckResult(CheckResult.OFFLINE, message="Tempo esgotado.")
    log.info("verificação de atualização: %s %s", result.status, result.message)

    if result.status == CheckResult.AVAILABLE:
        dialog = UpdateDialog(result.release, auto=auto_enabled())
        dialog.exec()
        if dialog.outcome == OUTCOME_RESTART:
            return StartupOutcome(exit_app=True)
        return StartupOutcome(pending=result.release)
    if result.status in (CheckResult.OFFLINE, CheckResult.ERROR):
        return StartupOutcome(unverified=True, message=result.message, retry_at=result.retry_at)
    return StartupOutcome()


class UpdateManager(QObject):

    _checked = Signal(object)

    def __init__(self, window, startup=None):
        super().__init__(window)
        self._window = window
        self._pending = getattr(startup, "pending", None)
        self._unverified = bool(getattr(startup, "unverified", False))
        self._message = getattr(startup, "message", "")
        self._retry_at = getattr(startup, "retry_at", 0.0)
        self._dialog_open = False
        self._asked = getattr(self._pending, "tag", None)      # já perguntado na abertura
        self._manual = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.check_now)
        self._checked.connect(self._on_checked)
        window.update_banner.action_clicked.connect(self._on_banner_clicked)

    def start(self):
        if updates_disabled():
            return
        self._refresh_banner()
        self._schedule()

    def _schedule(self):
        # Sem conseguir conferir (sem internet): tenta de novo logo. Com atualização pendente e internet, a
        # janela obrigatória não volta a cada poucos minutos: só na próxima conferência normal.
        self._timer.start(next_check_ms(self._unverified, self._retry_at))

    def _refresh_banner(self):
        banner = self._window.update_banner
        if self._pending is not None:
            banner.show_pending(display(self._pending.version))
        elif self._unverified:
            banner.show_unverified(self._message)
        else:
            banner.hide()

    # ------------------------------------------------------------- verificar

    def check_now(self):
        _check_in_thread(self._checked.emit)

    def _on_banner_clicked(self):
        if self._pending is not None:
            self._open_dialog()
        else:
            self._manual = True
            self.check_now()

    def _on_checked(self, result):
        manual, self._manual = self._manual, False
        self._message, self._retry_at = result.message, result.retry_at
        if result.status == CheckResult.AVAILABLE:
            self._pending = result.release
            self._unverified = False
        elif result.status in (CheckResult.OFFLINE, CheckResult.ERROR):
            self._unverified = self._pending is None
        else:
            self._pending = None
            self._unverified = False
        self._refresh_banner()
        self._schedule()
        if result.status == CheckResult.AVAILABLE:
            if manual or (result.release.tag != self._asked and not auto_enabled()):
                self._asked = result.release.tag
                self._open_dialog()
        elif manual and self._unverified:
            self._window.statusBar().showMessage(result.message or "Ainda não deu para verificar.", 6000)

    # ---------------------------------------------------------------- janela

    def _save_before_update(self):
        page = self._window.editor_page
        if self._window._projeto_tem_trabalho_nao_salvo():
            return bool(page.save_project())
        return True

    def _open_dialog(self):
        if self._dialog_open or self._pending is None:
            return
        self._dialog_open = True
        try:
            dialog = UpdateDialog(self._pending, self._window, before_install=self._save_before_update)
            dialog.exec()
        finally:
            self._dialog_open = False
        if dialog.outcome == OUTCOME_RESTART:
            self._window.close_for_update()
        else:
            self._refresh_banner()
