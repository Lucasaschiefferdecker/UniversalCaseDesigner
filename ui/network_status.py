"""
Indicador de status da rede da comunidade: bolinha colorida + texto.

    vermelho  não conectado
    amarelo   procurando rede
    verde     conectado

Fase 25: ao lado fica a SITUAÇÃO deste nó na rede (sem restrições / denunciado / banido por 24 h / banido para
sempre / lista azul) e o botão "Identidade...", que abre a janela com o identificador do nó (para o administrador
pôr na lista azul), o e-mail de contato e os estados dos outros nós.

Só mostra; nunca altera nada. Recebe o `ShareController` e se atualiza por `refresh()` (ligue a
`controller.network_changed`).
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from ui.share_controller import ShareController

_COLORS = {
    ShareController.STATE_DISCONNECTED: "#FF0000",   # vermelho
    ShareController.STATE_SEARCHING: "#FFFF00",      # amarelo
    ShareController.STATE_CONNECTED: "#1e8e3e",      # verde
}
_LABELS = {
    ShareController.STATE_DISCONNECTED: "Não conectado",
    ShareController.STATE_SEARCHING: "Procurando rede...",
    ShareController.STATE_CONNECTED: "Conectado",
}


class NetworkStatusWidget(QWidget):

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self._controller = controller
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.dot = QLabel()
        self.dot.setFixedSize(14, 14)
        layout.addWidget(self.dot)
        self.text = QLabel("")
        self.text.setTextFormat(Qt.PlainText)
        layout.addWidget(self.text, 1)
        self.standing_chip = QLabel("")
        self.standing_chip.setTextFormat(Qt.PlainText)
        layout.addWidget(self.standing_chip)
        self.identity_button = QPushButton("Identidade...")
        self.identity_button.setFlat(True)
        self.identity_button.setToolTip("Seu identificador na rede, sua reputação e o contato dos administradores.")
        self.identity_button.clicked.connect(self._open_identity)
        layout.addWidget(self.identity_button)
        self.references_button = QPushButton("Referências...")
        self.references_button.setFlat(True)
        self.references_button.setToolTip("Nós de referência que ajudam a achar a rede (arquivo reference_nodes.json).")
        self.references_button.clicked.connect(self._open_references)
        layout.addWidget(self.references_button)
        self._identity_dialog = None
        self._references_dialog = None
        self.refresh()

    def _open_identity(self):
        from ui.identity_dialog import IdentityDialog
        if self._controller.service is None:
            return
        if self._identity_dialog is None:
            self._identity_dialog = IdentityDialog(self._controller, self.window())
        self._identity_dialog.show()
        self._identity_dialog.raise_()
        self._identity_dialog.activateWindow()

    def _open_references(self):
        from ui.reference_nodes_dialog import ReferenceNodesDialog
        if self._controller.service is None:
            return
        if self._references_dialog is None:
            self._references_dialog = ReferenceNodesDialog(self._controller, self.window())
        self._references_dialog.show()
        self._references_dialog.raise_()
        self._references_dialog.activateWindow()

    @property
    def state(self):
        return self._controller.connection_state()

    def refresh(self):
        state = self._controller.connection_state()
        self.dot.setStyleSheet(
            f"background-color:{_COLORS[state]}; border-radius:7px; border:1px solid palette(mid);"
        )
        text = _LABELS[state]
        if state == ShareController.STATE_CONNECTED:
            n = self._controller.peer_count()
            text += f" — {n} usuário{'s' if n != 1 else ''}"
        self.text.setText(text)
        self.dot.setToolTip(text)
        self._refresh_standing()

    def _refresh_standing(self):
        from ui.identity_dialog import chip_style
        st = self._controller.my_standing()
        self.identity_button.setVisible(self._controller.service is not None)
        self.references_button.setVisible(self._controller.service is not None)
        if st is None:
            self.standing_chip.setVisible(False)
            return
        self.standing_chip.setVisible(True)
        self.standing_chip.setText(st["label"])
        self.standing_chip.setStyleSheet(chip_style(st["color"]))
        tip = st.get("detail") or "Nenhuma restrição conhecida contra este nó."
        if st["status"] != "ok":
            tip += f"\nContato: {st['contact']}"
        self.standing_chip.setToolTip(tip)
