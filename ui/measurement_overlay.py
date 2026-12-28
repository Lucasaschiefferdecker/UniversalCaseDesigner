"""
Linhas de medidas (cotas) do CAD -- item 25 das melhorias.

Mostra, na face atual, o espaço livre entre cada objeto e o vizinho mais
próximo (ou a borda da guia do aparelho). As linhas acompanham os objetos
(são recalculadas quando algo muda). Visual discreto: só uma linha fina e translúcida
(sem marcas "|" nas pontas) e o número pequeno, sem caixa.

Cada valor é editado DIRETAMENTE no próprio número: duplo clique -> digitar ->
Enter (ou clicar fora) aplica e move o objeto correspondente; Esc cancela.
Ocultar/mostrar em Visualizar > Linhas de medidas.
"""

from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPen, QTextCursor, QTransform
from PySide6.QtWidgets import QGraphicsLineItem, QGraphicsTextItem

from commands.undo_commands import (
    ChangeMultipleObjectsStateCommand,
    ChangeObjectStateCommand,
    capture_state,
)
from geometry.measurements import Box, compute_dimensions, resolve_edit

DIM_COLOR = QColor(255, 190, 90, 110)        # laranja claro, bem translúcido
DIM_TEXT_COLOR = QColor(255, 205, 130, 200)  # número discreto, sem caixa
DIM_LINE_WIDTH = 0.8                         # fino (px de tela, cosmético)
DIM_FONT_PT = 12
Z_LINE = 9000
Z_LABEL = 9001


class _DimensionLabel(QGraphicsTextItem):
    """Número da cota: tamanho fixo na tela; duplo clique edita no próprio lugar."""

    def __init__(self, overlay, dim):
        super().__init__(self._format(dim.value_mm))
        self._overlay = overlay
        self._dim = dim
        self._editing = False
        self._original = self.toPlainText()

        self.setFlag(self.GraphicsItemFlag.ItemIgnoresTransformations, True)
        self.setDefaultTextColor(DIM_TEXT_COLOR)
        font = QFont()
        font.setPointSize(DIM_FONT_PT)
        self.setFont(font)
        self.document().setDocumentMargin(1)
        self.setZValue(Z_LABEL)
        self.setAcceptedMouseButtons(Qt.LeftButton)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Duplo clique para editar (mm)")
        self.setTextInteractionFlags(Qt.NoTextInteraction)

    @staticmethod
    def _format(value_mm):
        return f"{value_mm:.1f}"

    def center_on_origin(self):
        """Centraliza o número no ponto médio da linha (offset em px de tela)."""
        rect = super().boundingRect()
        self.setTransform(QTransform.fromTranslate(-rect.width() / 2.0, -rect.height() / 2.0))

    def paint(self, painter, option, widget=None):
        if self._editing:
            painter.fillRect(super().boundingRect(), QColor(20, 20, 20, 170))
        super().paint(painter, option, widget)

    # ---------------------------------------------------------- edição inline

    def begin_edit(self):
        if self._editing:
            return
        self._editing = True
        self._original = self.toPlainText()
        self.setDefaultTextColor(QColor(255, 255, 255, 255))
        self.setTextInteractionFlags(Qt.TextEditorInteraction)
        self.setCursor(Qt.IBeamCursor)
        self.setFocus(Qt.MouseFocusReason)
        cursor = self.textCursor()
        cursor.select(QTextCursor.Document)
        self.setTextCursor(cursor)
        self.update()

    def _end_edit(self):
        self._editing = False
        self.setTextInteractionFlags(Qt.NoTextInteraction)
        self.setDefaultTextColor(DIM_TEXT_COLOR)
        self.setCursor(Qt.PointingHandCursor)
        cursor = self.textCursor()
        cursor.clearSelection()
        self.setTextCursor(cursor)
        self.update()

    def _commit(self):
        if not self._editing:
            return
        text = self.toPlainText().strip().replace(",", ".")
        self._end_edit()
        try:
            value = float(text)
        except ValueError:
            self.setPlainText(self._original)
            return
        if abs(value - float(self._original)) < 1e-9:
            self.setPlainText(self._original)
            return
        # Adia: aplicar refaz as cotas (apaga este item) e não pode ocorrer
        # dentro do próprio evento de teclado/foco.
        overlay, dim = self._overlay, self._dim
        QTimer.singleShot(0, lambda: overlay.apply_edit(dim, value))

    def _cancel(self):
        if not self._editing:
            return
        self._end_edit()
        self.setPlainText(self._original)
        self.clearFocus()

    def keyPressEvent(self, event):
        if not self._editing:
            event.ignore()
            return
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self._commit()
            self.clearFocus()
            event.accept()
        elif event.key() == Qt.Key_Escape:
            self._cancel()
            event.accept()
        else:
            super().keyPressEvent(event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self._commit()

    def mousePressEvent(self, event):
        if self._editing:
            super().mousePressEvent(event)
        else:
            event.accept()       # não deixa o canvas tratar como clique no vazio

    def mouseDoubleClickEvent(self, event):
        event.accept()
        self.begin_edit()


class MeasurementOverlay:

    def __init__(self, view):
        self.view = view
        self.enabled = True
        self._items = []
        self._signature = None

        self._timer = QTimer(view)
        self._timer.setSingleShot(True)
        self._timer.setInterval(60)
        self._timer.timeout.connect(self.refresh)

        view.scene.changed.connect(self._schedule)

    # ------------------------------------------------------------ ligar/desligar

    def set_enabled(self, enabled):
        self.enabled = bool(enabled)
        self._signature = None
        self.refresh()

    # ------------------------------------------------------------ atualização

    def _schedule(self, *_):
        if self.enabled or self._items:
            self._timer.start()

    def _collect(self):
        guide = getattr(self.view, "device_guide_rect", None)
        if guide is None:
            return None, []

        boxes = []
        for obj in self.view.project.get_objects(self.view.project.get_current_face()):
            if obj.scene() is None or not obj.isVisible():
                continue
            r = obj.mapRectToScene(obj.path().boundingRect()) if hasattr(obj, "path") \
                else obj.mapRectToScene(obj.rect())
            boxes.append(Box(obj, r.left(), r.top(), r.right(), r.bottom()))

        g = Box(None, guide.left(), guide.top(), guide.right(), guide.bottom())
        return g, boxes

    def owns(self, item):
        """O item da cena é uma linha/número destas cotas? (não faz parte do desenho)"""
        return any(item is own for own in self._items)

    def clear_for_face_change(self):
        """
        Remove já as cotas da face que está saindo. Sem isto, linhas e números
        antigos ficavam na cena durante a troca (o refresh só roda 60 ms
        depois), inflavam o retângulo da cena e o enquadramento, e os números
        amontoavam no canto da tela.
        """
        self._timer.stop()
        self._clear()
        self._signature = None

    def _clear(self):
        for item in self._items:
            scene = item.scene()
            if scene is not None:
                scene.removeItem(item)
        self._items = []

    def refresh(self):
        if not self.enabled:
            self._clear()
            self._signature = None
            return

        guide, boxes = self._collect()
        if guide is None:
            self._clear()
            self._signature = None
            return

        signature = (
            (round(guide.left, 2), round(guide.top, 2), round(guide.right, 2), round(guide.bottom, 2)),
            tuple((id(b.key), round(b.left, 2), round(b.top, 2), round(b.right, 2), round(b.bottom, 2))
                  for b in boxes),
        )
        if signature == self._signature:
            return       # nada mudou (evita laço com o scene.changed das próprias cotas)
        self._signature = signature

        self._clear()
        for dim in compute_dimensions(boxes, guide):
            self._draw(dim)

    def _draw(self, dim):
        scene = self.view.scene
        pen = QPen(DIM_COLOR, DIM_LINE_WIDTH)
        pen.setCosmetic(True)
        p1, p2 = QPointF(*dim.p1), QPointF(*dim.p2)

        line = QGraphicsLineItem(p1.x(), p1.y(), p2.x(), p2.y())
        line.setPen(pen)
        line.setZValue(Z_LINE)
        line.setAcceptedMouseButtons(Qt.NoButton)
        scene.addItem(line)
        self._items.append(line)

        label = _DimensionLabel(self, dim)
        mid = (p1 + p2) / 2.0
        label.center_on_origin()
        label.setPos(mid)
        scene.addItem(label)
        self._items.append(label)

    def is_editing(self):
        """Há um número de cota sendo digitado agora?"""
        return any(
            isinstance(item, _DimensionLabel) and item._editing
            for item in self._items
        )

    def handle_double_click(self, event):
        """Chamado pelo canvas: duplo clique sobre um número abre a edição ali mesmo."""
        if not self.enabled:
            return False
        for item in self.view.items(event.position().toPoint()):
            if isinstance(item, _DimensionLabel):
                item.begin_edit()
                return True
        return False

    # ------------------------------------------------------------ edição

    def apply_edit(self, dim, new_value_mm):
        """
        Move o(s) objeto(s) da cota (entra no Desfazer/Refazer).

        Com objeto(s) selecionado(s), a edição ajusta DIRETAMENTE a posição do
        selecionado (e dos demais selecionados, juntos) em vez do objeto
        "padrão" da cota -- ver geometry/measurements.py:resolve_edit.
        """
        selected = list(getattr(self.view, "selected_items", []) or [])
        movers, dx, dy = resolve_edit(dim, new_value_mm, selected)

        if abs(dx) < 1e-9 and abs(dy) < 1e-9:
            return

        old_states = [capture_state(obj) for obj in movers]

        for obj in movers:
            obj.move_to(obj.x + dx, obj.y + dy)

        new_states = [capture_state(obj) for obj in movers]

        if len(movers) == 1:
            command = ChangeObjectStateCommand(
                movers[0], old_states[0], new_states[0], text="Alterar medida"
            )
        else:
            command = ChangeMultipleObjectsStateCommand(
                movers, old_states, new_states, text="Alterar medida"
            )

        self.view.undo_manager.push(command)

        if len(movers) > 1 and hasattr(self.view, "update_group_handles"):
            self.view.update_group_handles()    # a caixa do grupo acompanha o deslocamento

        self.view.objects_changed.emit()
        self._signature = None
        self.refresh()
