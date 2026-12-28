from PySide6.QtCore import (
    Qt,
    Signal,
    QPoint,
    QEvent
)

from PySide6.QtGui import (
    QCursor
)

from PySide6.QtWidgets import (
    QWidget,
    QLabel,
    QHBoxLayout,
    QLineEdit
)


class PropertyField(QWidget):

    # Enter pressionado ou perda de foco
    editingFinished = Signal()

    # Valor alterado (inclusive durante arraste)
    valueChanged = Signal(float)

    # Início/fim/cancelamento de um arraste dinâmico.
    # O painel usa estes sinais para criar UMA única operação de Undo.
    dragStarted = Signal()
    dragCancelled = Signal()


    def __init__(
        self,
        label="",
        value="",
        readonly=False,
        numeric=False
    ):

        super().__init__()

        self.numeric = numeric

        self.layout = QHBoxLayout(self)

        # Compacto: poucas margens verticais para o painel de Propriedades
        # ocupar menos altura.
        self.layout.setContentsMargins(
            0,
            1,
            0,
            1
        )

        self.layout.setSpacing(4)

        # ==========================
        # Controle do arraste
        # ==========================

        self.dragging = False

        self.drag_start = QPoint()

        self.start_value = 0.0
        self.start_text = ""

        self.drag_value = 0

        self.ignore_mouse_move = False

        # sensibilidade
        # 1 pixel = 0.10 unidade
        self.step = 0.10

        # ==========================
        # Nome
        # ==========================

        self.label = QLabel(label)

        self.label.setMinimumWidth(80)

        self.label.setAlignment(
            Qt.AlignLeft | Qt.AlignVCenter
        )

        # ==========================
        # Campo
        # ==========================

        self.edit = QLineEdit()

        if self.numeric:

            self.edit.setText(
                self.format_value(value)
            )

        else:

            self.edit.setText(
                str(value)
            )

        self.edit.setReadOnly(
            readonly
        )

        self.edit.editingFinished.connect(
            self.editingFinished.emit
        )

        # receber eventos do mouse
        self.edit.setMouseTracking(True)
        self.edit.installEventFilter(self)

        self.layout.addWidget(
            self.label
        )

        self.layout.addWidget(
            self.edit,
            1
        )


    def format_value(self, value):
        try:
            return f"{float(value):.3f}"

        except ValueError:
            return str(value)


    # ==================================================
    # Event Filter
    # ==================================================

    def eventFilter(
        self,
        obj,
        event
    ):

        if obj != self.edit:

            return super().eventFilter(
                obj,
                event
            )


        # somente campos numéricos possuem arraste
        if not self.numeric:

            return super().eventFilter(
                obj,
                event
            )


        # Campo somente leitura
        if self.edit.isReadOnly():

            return super().eventFilter(
                obj,
                event
            )


        # Garante que o evento é do QLineEdit
        if obj != self.edit:

            return super().eventFilter(
                obj,
                event
            )


        # ==================================================
        # INÍCIO DO ARRASTE
        # ==================================================

        if event.type() == QEvent.MouseButtonPress:


            if event.button() == Qt.LeftButton:


                texto = self.edit.text().strip()


                try:

                    self.start_value = float(texto)
                    self.start_text = self.edit.text()

                    self.drag_value = self.start_value


                except ValueError:

                    self.dragging = False

                    return False



                self.dragging = True


                self.drag_start = (
                    event.globalPosition()
                    .toPoint()
                )


                self.edit.selectAll()

                self.dragStarted.emit()

                return True



        # ==================================================
        # CANCELAMENTO COM BOTÃO DIREITO
        # ==================================================

        if (
            event.type() == QEvent.MouseButtonPress
            and event.button() == Qt.RightButton
            and self.dragging
        ):

            self.dragging = False
            self.ignore_mouse_move = False

            self.edit.setText(self.start_text)

            QCursor.setPos(self.drag_start)

            self.dragCancelled.emit()

            return True


        # ==================================================
        # MOVIMENTO DO MOUSE
        # ==================================================

        if event.type() == QEvent.MouseMove:


            if self.dragging:


                if self.ignore_mouse_move:

                    self.ignore_mouse_move = False

                    return True



                mouse_pos = (
                    event.globalPosition()
                    .toPoint()
                )


                delta = (
                    mouse_pos.x()
                    -
                    self.drag_start.x()
                )


                factor = self.step


                modifiers = event.modifiers()


                # Precisão fina
                if modifiers & Qt.ShiftModifier:

                    factor *= 0.1


                # Movimento rápido
                elif modifiers & Qt.ControlModifier:

                    factor *= 10



                self.drag_value += (
                    delta * factor
                )


                value = self.drag_value



                self.edit.setText(
                    self.format_value(value)
                )


                self.valueChanged.emit(
                    value
                )



                # ==========================================
                # Mantém mouse parado para continuar arraste
                # ==========================================

                self.ignore_mouse_move = True


                QCursor.setPos(
                    self.drag_start
                )


                return True



        # ==================================================
        # FINAL DO ARRASTE
        # ==================================================

        if event.type() == QEvent.MouseButtonRelease:


            if self.dragging:


                self.dragging = False


                QCursor.setPos(
                    self.drag_start
                )


                self.editingFinished.emit()


                return True



        return super().eventFilter(
            obj,
            event
        )


    # ==================================================
    # Valor
    # ==================================================

    def set_value(
        self,
        value
    ):

        if self.numeric:

            self.edit.setText(
                self.format_value(value)
            )

        else:

            self.edit.setText(
                str(value)
            )


    def value(self):

        return self.edit.text()


    # ==================================================
    # Label
    # ==================================================

    def set_label(
        self,
        text
    ):

        self.label.setText(
            text
        )


    # ==================================================
    # Limpa
    # ==================================================

    def clear(self):

        self.edit.clear()