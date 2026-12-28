"""
Janela de atualização: PERGUNTA se o usuário quer atualizar ("Agora não" segue usando o programa).
Com `auto=True` (atualização automática ligada nas Configurações) começa a instalar sozinha.

Enquanto baixa/instala não fecha. Resultado em `outcome`: OUTCOME_RESTART (instalou; a versão nova já foi
aberta, o chamador deve sair) ou OUTCOME_CONTINUE (segue sem atualizar).
"""

import logging
import threading

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QProgressBar, QPushButton, QVBoxLayout,
)

import app_version
from updates import autoupdate, github, installer
from updates.errors import OfflineError, PermissionRefused, UpdateError
from updates.versioning import display

log = logging.getLogger("ucd.ui.update_dialog")

OUTCOME_RESTART = "restart"
OUTCOME_CONTINUE = "continue"

NOTES_LIMIT = 3000

TEXT_OFFLINE = (
    "Parece que você está sem conexão com a internet agora. Sem problemas: você pode usar o programa "
    "normalmente. Mas atualize assim que puder para não perder as novidades!"
)
TEXT_REFUSED = (
    "Sem a permissão de administrador não dá para instalar. Você pode tentar de novo ou atualizar depois."
)


class UpdateDialog(QDialog):

    _progress = Signal(int, int)
    _phase = Signal(str)
    _finished = Signal(str, str)

    def __init__(self, release, parent=None, before_install=None, current_version=None, auto=False):
        super().__init__(parent)
        self.release = release
        self.outcome = None
        self._before_install = before_install
        self._busy = False

        self.setWindowTitle("Atualização disponível")
        self.setModal(True)
        self.setWindowFlags(Qt.Dialog | Qt.CustomizeWindowHint | Qt.WindowTitleHint)
        self.setMinimumWidth(520)

        current = display(current_version or installer.effective_version())

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        self.title = QLabel(f"Nova versão disponível: {display(release.version)}")
        self.title.setTextFormat(Qt.PlainText)
        self.title.setStyleSheet("font-size:17px; font-weight:bold;")
        layout.addWidget(self.title)

        self.message = QLabel(
            f"Você está usando a versão {current}. Deseja atualizar o {_app_name()} agora?\n\n"
            "Baixamos e instalamos tudo para você. Se o programa estiver numa pasta protegida, o sistema vai pedir "
            "a permissão de administrador.\n\n"
            "Seus projetos e configurações não serão alterados."
        )
        self.message.setTextFormat(Qt.PlainText)
        self.message.setWordWrap(True)
        layout.addWidget(self.message)

        notes = (release.notes or "").strip()
        self.notes = QPlainTextEdit()
        self.notes.setReadOnly(True)
        self.notes.setPlainText(notes[:NOTES_LIMIT] + ("…" if len(notes) > NOTES_LIMIT else ""))
        self.notes.setMaximumHeight(130)
        self.notes.setVisible(bool(notes))
        layout.addWidget(self.notes)

        self.status = QLabel("")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.status.setVisible(False)
        layout.addWidget(self.status)

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        layout.addWidget(self.progress)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.secondary_button = QPushButton("Agora não")
        self.secondary_button.clicked.connect(self._on_secondary)
        buttons.addWidget(self.secondary_button)
        self.primary_button = QPushButton("Atualizar agora")
        self.primary_button.setDefault(True)
        self.primary_button.setStyleSheet("font-weight:bold; padding:6px 18px;")
        self.primary_button.clicked.connect(self._start)
        buttons.addWidget(self.primary_button)
        layout.addLayout(buttons)

        self._progress.connect(self._on_progress)
        self._phase.connect(self._on_phase)
        self._finished.connect(self._on_finished)
        if auto:
            QTimer.singleShot(0, self._start)

    # ------------------------------------------------------------ fechamento

    def reject(self):          # Esc
        if not self._busy:
            self.outcome = OUTCOME_CONTINUE
            super().reject()

    def closeEvent(self, event):
        if self._busy:
            event.ignore()
        else:
            self.outcome = self.outcome or OUTCOME_CONTINUE
            event.accept()

    def _end(self, outcome):
        self.outcome = outcome
        self.accept()

    # ------------------------------------------------------------- ações

    def _on_secondary(self):
        if not self._busy:
            self._end(OUTCOME_CONTINUE)

    def _start(self):
        if self._busy:
            return
        if self._before_install is not None:
            try:
                saved = bool(self._before_install())
            except Exception:
                log.exception("falha ao salvar o projeto antes de atualizar")
                saved = False
            if not saved:
                self._show_status("Salve o seu projeto para continuar: assim nada se perde durante a atualização.")
                return
        self._busy = True
        self.primary_button.setEnabled(False)
        self.secondary_button.setEnabled(False)
        self.progress.setVisible(True)
        self.progress.setRange(0, 0)
        self._show_status("Baixando a atualização...")
        threading.Thread(target=self._work, name="ucd-update", daemon=True).start()

    def _work(self):
        updating = None
        try:
            updating = autoupdate.lock("install")
            if updating is None:
                raise UpdateError("Outra atualização já está em andamento.")
            zip_path, digest, sig = installer.download_release(
                self.release, progress=lambda done, total: self._progress.emit(int(done), int(total)))
            self._phase.emit("installing")
            if github.is_setup_name(self.release.asset_name):
                # o Setup encerra este programa, instala e o reabre
                installer.run_setup(zip_path, digest, sig, self.release.tag, visible=True, relaunch=True)
                self._finished.emit("setup", "")
                return
            installer.run_install(zip_path, digest, sig)
            installer.record_installed(self.release.tag)
            installer.cleanup_work_dir()
            self._finished.emit("ok", "")
        except OfflineError as exc:
            self._finished.emit("offline", str(exc))
        except PermissionRefused as exc:
            self._finished.emit("refused", str(exc))
        except UpdateError as exc:
            self._finished.emit("failed", str(exc))
        except Exception:
            log.exception("erro inesperado na atualização")
            self._finished.emit("failed", "Ocorreu um erro inesperado ao atualizar.")
        finally:
            if updating is not None:
                updating.release()

    # ------------------------------------------------------------ sinais

    def _show_status(self, text):
        self.status.setText(text)
        self.status.setVisible(True)

    def _on_progress(self, done, total):
        if total > 0:
            self.progress.setRange(0, 1000)
            self.progress.setValue(int(done * 1000 / total))
            self._show_status(f"Baixando a atualização... {done / 1e6:.1f} de {total / 1e6:.1f} MB")
        else:
            self._show_status(f"Baixando a atualização... {done / 1e6:.1f} MB")

    def _on_phase(self, phase):
        if phase == "installing":
            self.progress.setRange(0, 0)
            self._show_status("Instalando... Aceite o aviso de permissão de administrador do sistema quando "
                              "ele aparecer.")

    def _on_finished(self, kind, message):
        self._busy = False
        self.progress.setVisible(False)
        self.secondary_button.setText("Continuar sem atualizar")
        if kind == "setup":                     # o Setup já reabre o programa
            self._end(OUTCOME_RESTART)
            return
        if kind == "ok":
            self._show_status("Pronto! Abrindo a nova versão...")
            try:
                installer.relaunch()
            except OSError:
                log.warning("não foi possível abrir a nova versão automaticamente", exc_info=True)
            self._end(OUTCOME_RESTART)
            return
        self.primary_button.setEnabled(True)
        self.secondary_button.setEnabled(True)
        self.primary_button.setText("Tentar novamente")
        if kind == "refused":
            self._show_status(TEXT_REFUSED)
        elif kind == "offline":
            self._show_status(TEXT_OFFLINE)
        else:
            self._show_status(f"Não foi possível atualizar agora. {message}\nVocê pode usar o programa e tentar "
                              "de novo mais tarde.")


def _app_name():
    return "Universal Case Designer"
