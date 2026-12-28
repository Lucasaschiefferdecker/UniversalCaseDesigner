"""
Handle de escala da imagem de referência.

Diferente de ResizeHandle (objects/handles/resize_handle.py), este
handle NÃO é filho do item que ele controla: a imagem de
referência (QGraphicsPixmapItem) não tem object_type nem
handle_type e não pode ganhar as flags nativas de seleção/
movimento do Qt (isso quebraria os vários loops do app que
assumem `hasattr(item, "object_type")` = objeto de verdade).

Por isso o handle fica solto na cena (como o `_group_overlay` de
seleção múltipla), é reposicionado manualmente pela GraphicsView
(`_update_image_handle_position()`) e delega toda a lógica de
arraste para métodos da própria view (`_begin_image_scale` /
`_apply_image_scale` / `_finish_image_scale`), já que a imagem não
é um BaseItem (sem `.x`/`.y`/`get_properties()`) e por isso não
pode usar o `ChangeObjectStateCommand` genérico.

Como este handle TEM `handle_type` (mesmo não sendo um objeto),
ele entra de graça no roteamento já existente em
`GraphicsView.select_item_at()`: um clique nele retorna "handle",
e o evento é entregue nativamente pelo Qt via
`super().mousePressEvent(event)` — o mesmo caminho usado pelos
handles de redimensionamento dos objetos.
"""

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


class ImageScaleHandle(QGraphicsRectItem):

    def __init__(self, size=12):

        super().__init__(
            -size / 2,
            -size / 2,
            size,
            size
        )

        # Assim como o ResizeHandle, não é um objeto do projeto:
        # não tem object_type, só handle_type (usado pelo
        # roteamento de seleção/handles já existente na view).
        self.handle_type = "image_scale"

        self.setBrush(
            QBrush(
                QColor(
                    0,
                    200,
                    120,
                    220
                )
            )
        )

        pen = QPen(
            QColor(
                0,
                90,
                50
            ),
            1
        )

        # Cosmético: borda sempre com 1px na tela, independente
        # do zoom.
        pen.setCosmetic(True)

        self.setPen(
            pen
        )

        self.setFlags(
            # Tamanho fixo em pixels de tela, não importa o zoom
            # da view (mesma ideia do ResizeHandle).
            QGraphicsItem.ItemIgnoresTransformations
        )

        # Acima da imagem (zValue -100) e da guia do aparelho
        # (zValue -90), mas abaixo dos handles dos objetos (100).
        self.setZValue(95)

        self.setCursor(
            Qt.SizeFDiagCursor
        )

        self.setAcceptedMouseButtons(
            Qt.LeftButton
        )

    # ==================================================
    # Mouse pressionado
    # ==================================================

    def mousePressEvent(self, event):

        view = self._get_view()

        if view is not None:
            view._begin_image_scale()

        event.accept()

    # ==================================================
    # Mouse movido
    # ==================================================

    def mouseMoveEvent(self, event):

        view = self._get_view()

        if view is not None:
            view._apply_image_scale(event.scenePos())

        event.accept()

    # ==================================================
    # Mouse liberado
    # ==================================================

    def mouseReleaseEvent(self, event):

        view = self._get_view()

        if view is not None:
            view._finish_image_scale()

        event.accept()

    # ==================================================
    # Utilitário: encontra a GraphicsView que exibe este handle
    # ==================================================

    def _get_view(self):

        scene = self.scene()

        if scene is None:
            return None

        views = scene.views()

        return views[0] if views else None
