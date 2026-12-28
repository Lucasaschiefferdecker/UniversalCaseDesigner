from PySide6.QtGui import (
    QBrush,
    QColor,
    QPen,
    QTransform
)

from PySide6.QtWidgets import (
    QGraphicsPathItem,
    QGraphicsSimpleTextItem
)

from objects.base_item import BaseItem
from objects.handles.resize_handle import ResizeHandle
from PySide6.QtWidgets import QGraphicsItem
from PySide6.QtGui import QPainterPath


# Piso mínimo de largura/altura, só para evitar tamanho zero ou
# negativo (o que quebraria a geometria/handles). NÃO é um limite
# de design: o usuário pode escalar o objeto para qualquer valor
# maior que isso, por menor que seja.
from geometry.constraints import MIN_OBJECT_SIZE

MIN_SIZE = MIN_OBJECT_SIZE


class RectangleItem(QGraphicsPathItem, BaseItem):


    def __init__(
        self,
        x=0,
        y=0,
        w=120,
        h=80
    ):


        QGraphicsPathItem.__init__(
            self
        )


        BaseItem.__init__(
            self
        )



        # =====================
        # Dados do objeto
        # =====================

        self.object_name = "Retângulo"

        self.object_type = "rectangle"


        self.width = max(MIN_SIZE, float(w))
        self.height = max(MIN_SIZE, float(h))

        self.corner_radius = 0

        self.update_shape()



        # handles

        self.handles = []



        # posição lógica

        self.set_position(
            x,
            y
        )


        # posição gráfica

        self.setPos(
            x,
            y
        )



        # =====================
        # Aparência
        # =====================


        self.setBrush(
            QBrush(
                QColor(
                    0,
                    170,
                    255,
                    40
                )
            )
        )


        pen = QPen(
            QColor(
                0,
                120,
                255
            ),
            2
        )

        # Cosmético: a borda sempre com a mesma espessura na
        # tela, não importa o quanto a view está com zoom.
        pen.setCosmetic(True)

        self.setPen(
            pen
        )



        # =====================
        # Interação
        # =====================


        self.setFlags(
            QGraphicsItem.ItemIsMovable |
            QGraphicsItem.ItemIsSelectable |
            QGraphicsItem.ItemSendsGeometryChanges
        )



        self.create_handles()


        # =====================
        # Papel funcional
        # =====================

        # Item filho usado para exibir o ícone do papel funcional
        # atual sobre o objeto (ver apply_role_visual()).
        self._role_icon_item = None

        self.apply_role_visual()


    def update_shape(self):

        self.prepareGeometryChange()

        path = QPainterPath()


        radius = min(
            self.corner_radius,
            self.width / 2,
            self.height / 2
        )


        path.addRoundedRect(
            -self.width / 2,
            -self.height / 2,
            self.width,
            self.height,
            radius,
            radius
        )


        self.setPath(
            path
        )



    def update_corner_radius(self, radius):

        radius = float(radius)

        max_radius = min(
            self.width / 2,
            self.height / 2
        )


        self.corner_radius = max(
            0,
            min(radius, max_radius)
        )


        self.update_shape()


    # ==================================================
    # Atualiza toda geometria
    # ==================================================

    def update_geometry(self):

        self.update_shape()

        self.update_handles_position()



    # ==================================================
    # Atualiza tamanho programaticamente
    # ==================================================

    def update_size(self, width=None, height=None):

        if width is not None:
            self.width = max(
                MIN_SIZE,
                float(width)
            )

        if height is not None:
            self.height = max(
                MIN_SIZE,
                float(height)
            )


        self.update_geometry()



    # ==================================================
    # Criar handles
    # ==================================================

    def create_handles(self):


        positions = {

            "top":
            (0, -self.height / 2),


            "bottom":
            (0, self.height / 2),


            "left":
            (-self.width / 2, 0),


            "right":
            (self.width / 2, 0)

        }



        for handle_type, position in positions.items():


            handle = ResizeHandle(
                self,
                handle_type
            )


            handle.setPos(
                position[0],
                position[1]
            )


            handle.hide()


            self.handles.append(
                handle
            )



    # ==================================================
    # Atualiza posição dos handles
    # ==================================================

    def update_handles_position(self):


        positions = {


            "top":
            (0, -self.height / 2),


            "bottom":
            (0, self.height / 2),


            "left":
            (-self.width / 2, 0),


            "right":
            (self.width / 2, 0)

        }



        for handle in self.handles:

            if handle.handle_type in positions:

                x, y = positions[
                    handle.handle_type
                ]

                handle.update_position(
                    x,
                    y
                )


    # ==================================================
    # Resize chamado pelo handle
    # ==================================================

    def resize_from_handle(
        self,
        handle_type,
        position,
        symmetric=False
    ):

        """
        Redimensiona a partir do handle arrastado.

        symmetric=False (padrão): modo UNILATERAL. Só a borda
        arrastada se move; a borda oposta fica fixa no lugar (a
        posição do objeto é deslocada para compensar, já que a
        geometria interna é sempre desenhada em torno do centro
        local). É o comportamento esperado ao alinhar/posicionar
        peças com precisão.

        symmetric=True: modo SIMÉTRICO (ativado com Alt). As duas
        bordas se movem ao mesmo tempo, mantendo o objeto centrado
        na mesma posição — útil para elementos centrados em algo
        (ex.: um furo no meio de uma borda).
        """

        x = position.x()
        y = position.y()

        if handle_type in ("left", "right"):

            old_width = self.width

            old_half = old_width / 2

            if symmetric:

                self.width = max(
                    MIN_SIZE,
                    abs(x) * 2
                )

            else:

                if handle_type == "right":

                    new_width = max(
                        MIN_SIZE,
                        x - (-old_half)
                    )

                    shift = (new_width - old_width) / 2

                else:  # "left"

                    new_width = max(
                        MIN_SIZE,
                        old_half - x
                    )

                    shift = (old_width - new_width) / 2

                self.width = new_width

                self.moveBy(
                    shift,
                    0
                )

        elif handle_type in ("top", "bottom"):

            old_height = self.height

            old_half = old_height / 2

            if symmetric:

                self.height = max(
                    MIN_SIZE,
                    abs(y) * 2
                )

            else:

                if handle_type == "bottom":

                    new_height = max(
                        MIN_SIZE,
                        y - (-old_half)
                    )

                    shift = (new_height - old_height) / 2

                else:  # "top"

                    new_height = max(
                        MIN_SIZE,
                        old_half - y
                    )

                    shift = (old_height - new_height) / 2

                self.height = new_height

                self.moveBy(
                    0,
                    shift
                )

        else:

            return

        self.update_geometry()



    # ==================================================
    # Atualiza posição
    # ==================================================

    def itemChange(
        self,
        change,
        value
    ):


        if change == QGraphicsItem.ItemPositionChange:


            self.set_position(
                value.x(),
                value.y()
            )



        return super().itemChange(
            change,
            value
        )



    # ==================================================
    # Papel funcional (indicação visual)
    # ==================================================

    def apply_role_visual(self):

        """
        Aplica a cor de contorno e o ícone correspondentes ao
        papel funcional atual (object_role), usando o registro
        central em objects/roles.py.
        """

        info = self.get_role_info()


        pen = self.pen()

        pen.setColor(
            QColor(
                info["color"]
            )
        )

        self.setPen(
            pen
        )


        if self._role_icon_item is None:

            self._role_icon_item = QGraphicsSimpleTextItem(
                self
            )

            self._role_icon_item.setZValue(
                1000
            )

            # Ícone com tamanho fixo em pixels de tela, não
            # importa o zoom da view.
            self._role_icon_item.setFlag(
                QGraphicsItem.ItemIgnoresTransformations
            )


        icon_text = info.get("icon", "")

        # Marca visualmente qualquer objeto com "Perfurante" ligado
        # (ver objects/base_item.py: perfurante_forcado), não
        # importa a categoria/papel -- inclusive "Personalizado".
        if getattr(self, "perfurante_forcado", False):
            icon_text = (icon_text + " ✂").strip()

        self._role_icon_item.setText(
            icon_text
        )

        rect = self._role_icon_item.boundingRect()

        # Centraliza o ícone na origem do retângulo (seu centro).
        # Como o ícone tem ItemIgnoresTransformations, o
        # deslocamento de centralização precisa ir no transform
        # PRÓPRIO do item (não em setPos): setPos aqui seria
        # tratado como parte da posição herdada, que a flag
        # ignora/recalcula de outro jeito, fazendo o ícone
        # "escorregar" para um canto conforme o zoom mudava.
        self._role_icon_item.setPos(0, 0)

        self._role_icon_item.setTransform(
            QTransform.fromTranslate(
                -rect.width() / 2,
                -rect.height() / 2
            )
        )


    # ==================================================
    # Propriedades
    # ==================================================

    def get_properties(self):


        data = super().get_properties()


        data.update(
            {
                "largura": self.width,
                "altura": self.height,
                "raio_canto": self.corner_radius
            }
        )


        return data