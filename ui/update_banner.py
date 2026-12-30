"""Faixa de alerta no topo da janela: há atualização pendente (ou não deu para conferir). Só mostra e avisa."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton


class UpdateBanner(QFrame):

    action_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet("QFrame#updateBanner { background:#fff4ce; border-bottom:1px solid #e0b800; }"
                           "QLabel { color:#5c4400; }"
                           "QPushButton { color:#3d2d00; background:#ffe08a; border:1px solid #9a7800;"
                           " border-radius:4px; padding:3px 12px; }"
                           "QPushButton:hover { background:#ffd454; }")
        self.setObjectName("updateBanner")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 4, 10, 4)
        self.label = QLabel("")
        self.label.setTextFormat(Qt.PlainText)
        self.label.setWordWrap(True)
        layout.addWidget(self.label, 1)
        self.button = QPushButton("")
        self.button.clicked.connect(self.action_clicked)
        layout.addWidget(self.button)
        self.hide()

    def show_pending(self, version):
        self.label.setText(f"⚠ A versão {version} está disponível. Atualize para não perder as novidades!")
        self.button.setText("Atualizar agora")
        self.show()

    def show_unverified(self, reason=""):
        reason = " ".join(str(reason).split())[:220] or "Motivo desconhecido."
        self.label.setText(f"⚠ Não foi possível verificar atualizações. {reason}")
        self.button.setText("Verificar agora")
        self.show()
