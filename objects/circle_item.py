from PySide6.QtGui import (
    QBrush,
    QColor,
    QPen,
    QTransform
)

from PySide6.QtWidgets import (
    QGraphicsEllipseItem,
    QGraphicsItem,
    QGraphicsSimpleTextItem
)

from objects.base_item import BaseItem
from objects.handles.resize_handle import ResizeHandle

import math


# Piso mínimo do raio, só para evitar valor zero ou negativo (o
# que quebraria a geometria/handle). NÃO é um limite de design: o
# usuário pode escalar o círculo para qualquer valor maior que
# isso, por menor que seja.
from geometry.constraints import MIN_OBJECT_RADIUS

MIN_RADIUS = MIN_OBJECT_RADIUS


class CircleItem(QGraphicsEllipseItem, BaseItem):


    def __init__(
        self,
        x=0,
        y=0,
        radius=30
    ):

        radius = max(MIN_RADIUS, float(radius))

        QGraphicsEllipseItem.__init__(
            self,
            -radius,
            -radius,
            radius * 2,
            radius * 2
        )


        BaseItem.__init__(
            self
        )


        # =====================
        # Dados do objeto
        # =====================

        self.object_name = "Círculo"

        self.object_type = "circle"


        self.radius = max(MIN_RADIUS, float(radius))

        self.handle_angle = 0.0


        # Handle do raio

        self.radius_handle = None



        # =====================
        # Posição
        # =====================

        self.set_position(
            x,
            y
        )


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
                    255,
                    170,
                    0,
                    60
                )
            )
        )


        pen = QPen(
            QColor(
                255,
                120,
                0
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


        self.create_radius_handle()


        # =====================
        # Papel funcional
        # =====================

        self._role_icon_item = None

        self.apply_role_visual()


    # ==================================================
    # Atualiza toda geometria
    # ==================================================

    def update_geometry(self):

        self.prepareGeometryChange()

        self.setRect(
            -self.radius,
            -self.radius,
            self.radius * 2,
            self.radius * 2
        )

        self.update_radius_handle_position()


    # ==================================================
    # Resize chamado pelo handle
    # ==================================================

    def resize_from_handle(
        self,
        handle_type,
        position,
        symmetric=False
    ):

        # Círculo só tem o handle de raio: redimensionar sempre
        # significa crescer a partir do centro, então não existe
        # "lado oposto" para manter fixo. O parâmetro symmetric é
        # aceito só para manter a mesma assinatura de todo objeto
        # redimensionável (ver ResizeHandle.mouseMoveEvent).

        if handle_type != "radius":
            return

        dx = position.x()
        dy = position.y()

        radius = math.hypot(dx, dy)

        self.handle_angle = math.atan2(
            dy,
            dx
        )

        self.update_radius(radius)


    def create_radius_handle(self):

        self.radius_handle = ResizeHandle(
            self,
            "radius"
        )

        self.update_radius_handle_position()

        self.radius_handle.hide()



    def update_radius_handle_position(self):

        if not self.radius_handle:
            return

        x = math.cos(self.handle_angle) * self.radius
        y = math.sin(self.handle_angle) * self.radius

        self.radius_handle.update_position(
            x,
            y
        )



    # ==================================================
    # Atualiza raio programaticamente
    # ==================================================

    def update_radius(
        self,
        radius
    ):

        self.radius = max(
            MIN_RADIUS,
            float(radius)
        )

        self.update_geometry()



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


    def get_properties(self):


        data = super().get_properties()


        data.update(
            {
                "raio": self.radius
            }
        )


        return data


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

        # Centraliza o ícone na origem do círculo (seu centro).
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