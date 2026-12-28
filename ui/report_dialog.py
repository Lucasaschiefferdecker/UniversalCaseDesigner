"""
Diálogo "Denunciar projeto" (Fase 6).

Só coleta os dados; quem assina e envia é `ShareService.report()` (veja
`CommunityDialog._report_selected`). Também permite retirar uma denúncia que o
próprio usuário já fez (`ShareService.withdraw_report()`).

Depois de `exec()`, olhe `dialog.action`:
  "send"      -> `dialog.values()` devolve (motivo, nota, ocultar)
  "withdraw"  -> retirar a denúncia anterior
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
)

from sharing.moderation import MAX_NOTE, REASON_LABELS, REASONS


class ReportDialog(QDialog):

    def __init__(self, project_title, parent=None, *, existing=None):
        """
        project_title  título do projeto denunciado (texto vindo da rede: exibido como texto puro)
        existing       denúncia ativa deste usuário contra o projeto (dict) ou None
        """
        super().__init__(parent)
        self.setWindowTitle("Denunciar projeto")
        self.setMinimumWidth(460)
        self.action = None
        self._buttons = {}

        root = QVBoxLayout(self)

        heading = QLabel(f"Denunciar: {project_title}")
        heading.setTextFormat(Qt.PlainText)
        heading.setWordWrap(True)
        root.addWidget(heading)

        intro = QLabel(
            "A denúncia é assinada com a sua chave e enviada aos usuários conectados a você. "
            "Ela NÃO apaga o projeto de ninguém: cada usuário decide o que fazer. "
            "Quando vários usuários diferentes denunciam, os programas deles podem passar a "
            "ocultar o projeto (sempre dá para mostrar de novo)."
        )
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.PlainText)
        intro.setStyleSheet("color:gray;")
        root.addWidget(intro)

        if existing is not None:
            note = QLabel("Você já denunciou este projeto. Enviar de novo substitui a denúncia anterior.")
            note.setWordWrap(True)
            note.setTextFormat(Qt.PlainText)
            root.addWidget(note)

        self._group = QButtonGroup(self)
        for reason in REASONS:
            button = QRadioButton(REASON_LABELS[reason])
            self._group.addButton(button)
            self._buttons[reason] = button
            root.addWidget(button)
        preset = existing["reason"] if existing is not None and existing.get("reason") in self._buttons else "other"
        self._buttons[preset].setChecked(True)

        self.note_edit = QLineEdit(existing["note"] if existing is not None else "")
        self.note_edit.setMaxLength(MAX_NOTE)
        self.note_edit.setPlaceholderText("Explique em poucas palavras (opcional, aparece para outros usuários)")
        root.addWidget(self.note_edit)

        self.hide_check = QCheckBox("Ocultar este projeto no meu computador")
        self.hide_check.setChecked(True)
        root.addWidget(self.hide_check)

        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.button(QDialogButtonBox.Ok).setText("Enviar denúncia")
        box.button(QDialogButtonBox.Cancel).setText("Cancelar")
        box.accepted.connect(self._send)
        box.rejected.connect(self.reject)
        if existing is not None:
            withdraw = QPushButton("Retirar minha denúncia")
            box.addButton(withdraw, QDialogButtonBox.ActionRole)
            withdraw.clicked.connect(self._withdraw)
        root.addWidget(box)

    def selected_reason(self):
        for reason, button in self._buttons.items():
            if button.isChecked():
                return reason
        return "other"

    def values(self):
        """(motivo, nota, ocultar_aqui)"""
        return self.selected_reason(), self.note_edit.text().strip(), self.hide_check.isChecked()

    def _send(self):
        self.action = "send"
        self.accept()

    def _withdraw(self):
        self.action = "withdraw"
        self.accept()
