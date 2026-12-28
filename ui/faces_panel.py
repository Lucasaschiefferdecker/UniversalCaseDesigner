from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QListWidget,
    QListWidgetItem,
)

from ui.styles import (
    PANEL_MARGINS,
    PANEL_SPACING,
)


FACE_LABELS = {
    "Traseira": "🟦 Traseira",
    "Inferior": "⬇ Inferior",
    "Superior": "⬆ Superior",
    "Esquerda": "⬅ Lateral Esquerda",
    "Direita": "➡ Lateral Direita",
}


class FacesPanel(QWidget):
    """Painel independente para selecionar a face do aparelho."""

    face_changed = Signal(str)

    def __init__(self):
        super().__init__()

        self.setMinimumWidth(180)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(*PANEL_MARGINS)
        layout.setSpacing(PANEL_SPACING)

        # O nome "Faces do aparelho" aparece só na barra do dock (destacada
        # em negrito); não repetir aqui dentro.

        self.faces = QListWidget()
        self.faces.setToolTip(
            "As 5 faces do aparelho (Traseira, Superior, Inferior, "
            "Esquerda e Direita). Clique para trocar a face exibida; "
            "cada face tem imagem, escala e objetos próprios."
        )
        self.faces.setStyleSheet("""
            QListWidget::item {
                padding: 10px 4px;
            }
        """)

        for name, text in FACE_LABELS.items():
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, name)
            self.faces.addItem(item)

        self.faces.currentItemChanged.connect(self._face_selected)
        self.faces.setCurrentRow(0)

        layout.addWidget(self.faces)
        layout.addStretch(1)

    def _face_selected(self, item, previous=None):
        if not item:
            return
        self.face_changed.emit(item.data(Qt.UserRole))

    def set_current_face(self, name):
        for i in range(self.faces.count()):
            item = self.faces.item(i)
            if item.data(Qt.UserRole) == name:
                self.faces.setCurrentItem(item)
                return

    def current_face(self):
        item = self.faces.currentItem()
        return item.data(Qt.UserRole) if item else None

    def set_project(self, project):
        self.set_current_face(project.get_current_face())
