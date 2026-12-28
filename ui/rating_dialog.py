"""
Diálogo "Avaliar projeto" (Fase 7).

Só coleta os dados; quem assina e envia é `ShareService.rate()` (veja
`CommunityDialog._rate_selected`). Também permite retirar a avaliação anterior.

Depois de `exec()`, olhe `dialog.action`:
  "send"      -> `dialog.values()` devolve (estrelas 1–5, comentário)
  "withdraw"  -> retirar a avaliação anterior
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
)

from sharing.ratings import MAX_COMMENT

STAR_LABELS = {
    1: "★☆☆☆☆  Ruim",
    2: "★★☆☆☆  Fraco",
    3: "★★★☆☆  Bom",
    4: "★★★★☆  Muito bom",
    5: "★★★★★  Excelente",
}


def stars_text(stars):
    """'★★★★☆' para 4 (0..5)."""
    stars = max(0, min(5, int(stars)))
    return "★" * stars + "☆" * (5 - stars)


class RatingDialog(QDialog):

    def __init__(self, project_title, parent=None, *, existing=None):
        """
        project_title  título do projeto (texto vindo da rede: exibido como texto puro)
        existing       avaliação ativa deste usuário (dict de `my_rating`) ou None
        """
        super().__init__(parent)
        self.setWindowTitle("Avaliar projeto")
        self.setMinimumWidth(420)
        self.action = None
        self._buttons = {}

        root = QVBoxLayout(self)
        heading = QLabel(f"Avaliar: {project_title}")
        heading.setTextFormat(Qt.PlainText)
        heading.setWordWrap(True)
        root.addWidget(heading)

        intro = QLabel(
            "A avaliação é assinada com a sua chave e enviada aos usuários conectados a você. "
            "O autor do projeto não conta na média. Você pode mudar ou retirar depois."
        )
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.PlainText)
        intro.setStyleSheet("color:gray;")
        root.addWidget(intro)

        if existing is not None:
            note = QLabel("Você já avaliou este projeto. Enviar de novo substitui a avaliação anterior.")
            note.setWordWrap(True)
            note.setTextFormat(Qt.PlainText)
            root.addWidget(note)

        self._group = QButtonGroup(self)
        for stars in (5, 4, 3, 2, 1):
            button = QRadioButton(STAR_LABELS[stars])
            self._group.addButton(button)
            self._buttons[stars] = button
            root.addWidget(button)
        preset = existing["stars"] if existing is not None and existing.get("stars") in self._buttons else 5
        self._buttons[preset].setChecked(True)

        self.comment_edit = QLineEdit(existing["comment"] if existing is not None else "")
        self.comment_edit.setMaxLength(MAX_COMMENT)
        self.comment_edit.setPlaceholderText("Comentário curto (opcional, aparece para outros usuários)")
        root.addWidget(self.comment_edit)

        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.button(QDialogButtonBox.Ok).setText("Enviar avaliação")
        box.button(QDialogButtonBox.Cancel).setText("Cancelar")
        box.accepted.connect(self._send)
        box.rejected.connect(self.reject)
        if existing is not None:
            withdraw = QPushButton("Retirar minha avaliação")
            box.addButton(withdraw, QDialogButtonBox.ActionRole)
            withdraw.clicked.connect(self._withdraw)
        root.addWidget(box)

    def selected_stars(self):
        for stars, button in self._buttons.items():
            if button.isChecked():
                return stars
        return 5

    def values(self):
        """(estrelas, comentário)"""
        return self.selected_stars(), self.comment_edit.text().strip()

    def _send(self):
        self.action = "send"
        self.accept()

    def _withdraw(self):
        self.action = "withdraw"
        self.accept()
