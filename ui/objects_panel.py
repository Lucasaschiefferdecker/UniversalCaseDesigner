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


class ObjectsPanel(QWidget):
    """Painel independente com os objetos existentes na face atual."""

    object_rename_requested = Signal(object, str)

    # Emitido quando o usuário clica num item da lista (fora do modo
    # de edição de nome), pra selecionar o mesmo objeto no canvas —
    # ver ui/editor_page.py, que conecta isto a
    # GraphicsView.select_object().
    object_selection_requested = Signal(object)

    def __init__(self):
        super().__init__()

        self.setMinimumWidth(180)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(*PANEL_MARGINS)
        layout.setSpacing(PANEL_SPACING)

        # O nome "Objetos" aparece só na barra do dock; não repetir aqui.

        self.objects = QListWidget()
        self.objects.setToolTip(
            "Objetos da face atual. Clique para selecionar no canvas; "
            "duplo clique (ou F2) para renomear."
        )
        self.objects.setEditTriggers(
            QListWidget.DoubleClicked | QListWidget.EditKeyPressed
        )
        self.objects.itemChanged.connect(self.object_name_changed)
        self.objects.itemClicked.connect(self.object_item_clicked)

        layout.addWidget(self.objects)

    def update_objects(self, objects):
        self.objects.blockSignals(True)
        self.objects.clear()

        if not objects:
            item = QListWidgetItem("(sem objetos)")
            item.setFlags(item.flags() & ~Qt.ItemIsEditable)
            self.objects.addItem(item)
            self.objects.blockSignals(False)
            return

        for obj in objects:
            item = QListWidgetItem(
                getattr(obj, "object_name", str(obj))
            )
            item.setData(Qt.UserRole, obj)
            item.setFlags(item.flags() | Qt.ItemIsEditable)
            self.objects.addItem(item)

        self.objects.blockSignals(False)

    def object_name_changed(self, item):
        obj = item.data(Qt.UserRole)
        if obj is None:
            return

        new_name = item.text().strip()
        old_name = getattr(obj, "object_name", "")

        if not new_name:
            item.setText(old_name)
            return

        if new_name != old_name:
            self.object_rename_requested.emit(obj, new_name)

    def object_item_clicked(self, item):
        obj = item.data(Qt.UserRole)
        if obj is not None:
            self.object_selection_requested.emit(obj)

    def highlight_objects(self, selection):
        """
        Realça na lista o(s) objeto(s) atualmente selecionado(s) no
        canvas (ver ui/editor_page.py, que conecta
        GraphicsView.object_selected aqui) — a direção oposta de
        object_item_clicked/object_selection_requested acima.

        `selection` vem exatamente como GraphicsView.object_selected
        emite: None (nada selecionado), um objeto único, ou uma
        lista (seleção múltipla). Um valor que não é um objeto desta
        face (ex.: DEVICE_BASE_SELECTION, a base do aparelho) apenas
        não corresponde a nenhum item, o que limpa o destaque — é o
        comportamento certo, já que a base não aparece nesta lista.

        blockSignals evita um loop: mudar a seleção da lista aqui
        não deve reemitir object_selection_requested de volta pro
        canvas.
        """

        if selection is None:
            objects = []
        elif isinstance(selection, list):
            objects = selection
        else:
            objects = [selection]

        self.objects.blockSignals(True)

        for i in range(self.objects.count()):
            item = self.objects.item(i)
            item.setSelected(item.data(Qt.UserRole) in objects)

        self.objects.blockSignals(False)
