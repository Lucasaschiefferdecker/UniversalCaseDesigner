from PySide6.QtCore import Qt

from PySide6.QtGui import (
    QBrush,
    QColor,
    QPen
)

from PySide6.QtWidgets import (
    QGraphicsRectItem,
    QGraphicsItem
)

from commands.undo_commands import (
    capture_state,
    states_differ,
    ChangeObjectStateCommand
)


class ResizeHandle(QGraphicsRectItem):

    def __init__(
        self,
        parent_object=None,
        handle_type="resize",
        size=10
    ):

        super().__init__(
            -size / 2,
            -size / 2,
            size,
            size
        )

        # ==========================
        # Objeto controlado
        # ==========================

        self.parent_object = parent_object

        if parent_object:
            self.setParentItem(parent_object)

        # ==========================
        # Tipo do handle
        # ==========================

        self.handle_type = handle_type

        # ==========================
        # Aparência
        # ==========================

        self.setBrush(
            QBrush(
                QColor(
                    255,
                    0,
                    0,
                    200
                )
            )
        )

        pen = QPen(
            QColor(
                0,
                0,
                0
            ),
            1
        )

        # Cosmético: a borda do handle sempre com 1px na tela,
        # independente do zoom da view.
        pen.setCosmetic(True)

        self.setPen(
            pen
        )

        # ==========================
        # Interação
        # ==========================

        self.setFlags(
            # Mantém o handle com tamanho fixo em pixels de tela,
            # não importa o zoom aplicado na view. A posição
            # continua acompanhando corretamente o objeto pai
            # (ver update_position / mouseMoveEvent), só o
            # desenho em si deixa de escalar.
            QGraphicsItem.ItemIgnoresTransformations
        )

        self.setZValue(100)

        self.setCursor(
            Qt.SizeAllCursor
        )

        self.setAcceptedMouseButtons(
            Qt.LeftButton
        )

        # Estado do objeto antes de começar a arrastar este handle,
        # usado para gerar um comando de Desfazer/Refazer quando o
        # redimensionamento terminar.
        self._start_state = None

    # ==================================================
    # Atualiza posição manualmente
    # ==================================================

    def update_position(
        self,
        x,
        y
    ):

        self.setPos(
            x,
            y
        )

    # ==================================================
    # Mouse pressionado
    # ==================================================

    def mousePressEvent(
        self,
        event
    ):

        if self.parent_object is not None:

            self._start_state = capture_state(
                self.parent_object
            )

        event.accept()

    # ==================================================
    # Mouse movido
    # ==================================================

    def mouseMoveEvent(
        self,
        event
    ):

        if self.parent_object:

            # Importante: NÃO usar mapToParent(event.pos()) aqui.
            # Como este handle tem ItemIgnoresTransformations, sua
            # posição/tamanho locais não escalam com o zoom, e
            # mapToParent (que passa pelas transformações do
            # próprio handle) acaba dando um resultado incorreto.
            # mapFromScene() no objeto pai, a partir da posição
            # real na cena do clique, é imune a esse problema.
            position = self.parent_object.mapFromScene(
                event.scenePos()
            )

            if hasattr(
                self.parent_object,
                "resize_from_handle"
            ):

                # Alt (Option no Mac) alterna para escalonamento
                # simétrico, crescendo a partir do centro para os
                # dois lados ao mesmo tempo. Sem o modificador, o
                # padrão é unilateral: só o lado puxado se move e
                # o lado oposto fica fixo no lugar — é o
                # comportamento mais previsível para posicionar
                # peças com precisão (mesma lógica do Figma, do
                # Illustrator e da maioria dos editores visuais).
                symmetric = bool(
                    event.modifiers() & Qt.AltModifier
                )

                self.parent_object.resize_from_handle(
                    self.handle_type,
                    position,
                    symmetric=symmetric
                )

        event.accept()

    # ==================================================
    # Mouse liberado
    # ==================================================

    def mouseReleaseEvent(
        self,
        event
    ):

        if (
            self.parent_object is not None
            and self._start_state is not None
        ):

            new_state = capture_state(
                self.parent_object
            )

            if states_differ(self._start_state, new_state):

                scene = self.parent_object.scene()

                views = scene.views() if scene else []

                if views:

                    view = views[0]

                    command = ChangeObjectStateCommand(
                        self.parent_object,
                        self._start_state,
                        new_state,
                        text="Redimensionar objeto"
                    )

                    view.undo_manager.push(command)

        self._start_state = None

        event.accept()