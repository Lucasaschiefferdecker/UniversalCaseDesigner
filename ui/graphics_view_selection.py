"""
Mixin de seleção do GraphicsView: seleção simples/múltipla, handles de
grupo (retângulo + alças nos cantos), arraste/escala em grupo com
alinhamento magnético (snap) e renomear/escalar a seleção para um
tamanho alvo.

Extraído de ui/graphics_view.py para reduzir o tamanho da classe
GraphicsView (God Object). Não é usado sozinho: é combinado com os
outros mixins na classe GraphicsView (ver ui/graphics_view.py), que é
quem de fato herda de QGraphicsView e fornece self.scene,
self.mapToScene, self.undo_manager etc.
"""

from geometry.constraints import uniform_scale_factor
from geometry.snap import snap_mm, item_rect, rect_anchors, pick_axis_snap
from PySide6.QtCore import Qt, QLineF

from PySide6.QtGui import QPen, QBrush, QColor

from PySide6.QtWidgets import (
    QGraphicsEllipseItem,
    QGraphicsItem,
    QGraphicsLineItem,
    QGraphicsRectItem
)

from commands.undo_commands import (
    capture_state,
    states_differ,
    ChangeMultipleObjectsStateCommand,
    RenameObjectCommand
)

from objects.device_base_ref import DEVICE_BASE_SELECTION


class SelectionMixin:

    def _emit_selection_changed(self):
        if len(self.selected_items) == 0:
            self.object_selected.emit(None)
        elif len(self.selected_items) == 1:
            self.object_selected.emit(self.selected_items[0])
        else:
            self.object_selected.emit(list(self.selected_items))

    def sync_selection_after_history(self):
        """
        Chamado logo depois de Desfazer/Refazer (item 9 da lista de melhorias).

        Desfazer/Refazer muda valores (e até cria/remove objetos) direto na
        cena, sem passar pelos sinais de seleção; por isso o painel de
        propriedades continuava mostrando os números antigos. Aqui:

        1) objetos que saíram da cena (ex.: desfazer uma criação) deixam a
           seleção;
        2) alças e moldura do grupo são refeitas para a geometria atual;
        3) a seleção é reenviada ao painel, que relê todos os campos.
        """

        kept = []

        for item in self.selected_items:
            scene_of_item = getattr(item, "scene", None)

            if callable(scene_of_item) and scene_of_item() is None:
                continue

            kept.append(item)

        removed_any = len(kept) != len(self.selected_items)
        self.selected_items = kept

        self.update_group_handles()

        if len(self.selected_items) == 1:
            self.show_handles(self.selected_items[0])
        elif removed_any or len(self.selected_items) == 0:
            self.hide_handles()

        if self.selected_items:
            self._emit_selection_changed()
        elif getattr(self, "device_base_selected", False):
            self.object_selected.emit(DEVICE_BASE_SELECTION)
        else:
            self.object_selected.emit(None)

    def clear_selection(self):
        """Limpa completamente a seleção interna e visual.

        A seleção do editor é mantida em ``self.selected_items``.
        Antes, este método limpava somente o estado visual do
        QGraphicsItem, deixando a lista interna intacta. Isso fazia
        a seleção antiga sobreviver ao selecionar outro objeto ou
        ao colar um conjunto de objetos.
        """

        for item in self.scene.selectedItems():

            if hasattr(item, "handle_type"):
                continue

            item.setSelected(False)

        for obj in self.selected_items:
            if obj.scene() is not None:
                obj.setSelected(False)

        self.selected_items = []
        self.device_base_selected = False
        self._refresh_device_base_highlight()

    # ==================================================
    # Nome do objeto
    # ==================================================

    def rename_object(self, obj, new_name):
        """Renomeia um objeto e registra a alteração no Undo/Redo."""

        if obj is None or not hasattr(obj, "object_name"):
            return False

        new_name = str(new_name).strip()
        if not new_name:
            return False

        old_name = obj.object_name
        if new_name == old_name:
            return False

        self.undo_manager.push(
            RenameObjectCommand(
                self,
                obj,
                old_name,
                new_name
            )
        )

        return True

    # ==================================================
    # Seleção
    # ==================================================

    def select_object(self, obj, additive=False):

        if obj is None or obj == self.image_item:
            return

        # Shift + clique mantém a base como REFERÊNCIA da seleção; um clique
        # simples começa uma seleção nova (e solta a base).
        if not additive:
            self.device_base_selected = False
            self.clear_selection()

        if obj not in self.selected_items:
            self.selected_items.append(obj)
            obj.setSelected(True)
        elif additive:
            self.selected_items.remove(obj)
            obj.setSelected(False)

        self.update_group_handles()

        if len(self.selected_items) == 1:
            self.show_handles(self.selected_items[0])
        else:
            self.hide_handles()

        self._emit_selection_changed()

    def select_objects(self, objects):

        self.device_base_selected = False

        self.clear_selection()

        for obj in objects:
            if obj is None or obj == self.image_item:
                continue
            if obj not in self.selected_items:
                self.selected_items.append(obj)
                obj.setSelected(True)

        self.update_group_handles()

        if len(self.selected_items) == 1:
            self.show_handles(self.selected_items[0])
        else:
            self.hide_handles()

        self._emit_selection_changed()

    def deselect_all(self):

        for obj in list(self.selected_items):
            obj.setSelected(False)

        self.selected_items = []
        self.device_base_selected = False
        self._refresh_device_base_highlight()
        self.hide_handles()
        self.remove_group_handles()
        self._emit_selection_changed()

    # ==================================================
    # Seleção da BASE do aparelho (guia/silhueta do casco)
    # ==================================================
    #
    # A base nunca entra em self.selected_items: ela não é um
    # objeto comum da cena (sem object_type), então não pode ser
    # arrastada, copiada, colada ou excluída pelos mesmos caminhos
    # usados para RectangleItem/CircleItem — todos eles filtram por
    # hasattr(item, "object_type") ou operam sobre selected_items.

    def _select_device_base_at(self, pos, additive=False):
        """
        Se o ponto (em coordenadas de cena) cair dentro do
        retângulo do casco na face atual, seleciona a base e
        retorna True. Retorna False se não houver guia visível ou
        se o ponto estiver fora dela.

        Com `additive` (Shift), a base entra/sai da seleção atual SEM
        derrubar os objetos já selecionados: ela serve só de referência
        para alinhar/centralizar/distribuir e nunca é alterada.
        """

        if self.device_guide_item is None:
            return False

        if self.device_guide_rect is None:
            return False

        if not self.device_guide_rect.contains(pos):
            return False

        self.select_device_base(additive=additive)

        return True

    def select_device_base(self, additive=False):
        """
        Seleciona a base do aparelho: limpa qualquer seleção normal
        e avisa o painel de propriedades (via object_selected) para
        exibir e permitir editar altura/largura/espessura/raio de
        canto do casco (ver ui/property_panel.py), lendo e
        escrevendo diretamente em Project.device_*_mm — sem
        duplicar esses dados em nenhum outro lugar.

        additive=True: a base é acrescentada (ou retirada, se já estava) à
        seleção de objetos, só como referência de alinhamento. Nesse modo o
        painel de propriedades continua mostrando os objetos.
        """

        if additive and self.selected_items:
            self.device_base_selected = not self.device_base_selected
            self._refresh_device_base_highlight()
            return

        self.clear_selection()

        self.hide_handles()

        self.device_base_selected = True
        self._refresh_device_base_highlight()

        self.object_selected.emit(
            DEVICE_BASE_SELECTION
        )

    def _refresh_device_base_highlight(self):
        """Contorno da guia mais forte enquanto a base está selecionada."""

        item = getattr(self, "device_guide_item", None)
        if item is None:
            return

        from PySide6.QtCore import Qt
        from PySide6.QtGui import QColor, QPen

        default_pen = getattr(self, "_device_guide_default_pen", None)
        if default_pen is None:
            default_pen = QPen(item.pen())
            self._device_guide_default_pen = default_pen

        if self.device_base_selected:
            pen = QPen(QColor(90, 170, 255, 235), 2, Qt.SolidLine)
            pen.setCosmetic(True)
            item.setPen(pen)
        else:
            item.setPen(default_pen)

        # Na Traseira o "Raio borda Z" só aparece como um segundo contorno
        # (recuado); mostrado apenas com a base selecionada para não parecer
        # uma segunda tampa quando ela não está em edição.
        inner = getattr(self, "device_guide_inner_item", None)

        if inner is not None:
            inner.setVisible(bool(self.device_base_selected))

    def selection_bounding_rect(self):

        rect = None

        for obj in self.selected_items:
            item_rect = obj.sceneBoundingRect()
            rect = item_rect if rect is None else rect.united(item_rect)

        return rect if rect is not None else self.scene.sceneRect()

    def remove_group_handles(self):

        for handle in self._group_handles:
            if handle.scene() is not None:
                self.scene.removeItem(handle)

        self._group_handles = []

        if self._group_overlay is not None:
            if self._group_overlay.scene() is not None:
                self.scene.removeItem(self._group_overlay)
            self._group_overlay = None

    def update_group_handles(self):

        self.remove_group_handles()

        if len(self.selected_items) < 2:
            return

        rect = self.selection_bounding_rect()

        self._group_overlay = QGraphicsRectItem(rect)
        overlay_pen = QPen(QColor(80, 80, 80), 1, Qt.DashLine)
        # Cosmético: contorno sempre com 1px na tela, não
        # importa o zoom da view.
        overlay_pen.setCosmetic(True)
        self._group_overlay.setPen(overlay_pen)
        self._group_overlay.setBrush(QBrush(Qt.NoBrush))
        self._group_overlay.setZValue(900)
        self._group_overlay.setAcceptedMouseButtons(Qt.NoButton)
        self.scene.addItem(self._group_overlay)

        size = 10
        positions = {
            "top_left": rect.topLeft(),
            "top_right": rect.topRight(),
            "bottom_left": rect.bottomLeft(),
            "bottom_right": rect.bottomRight(),
        }

        for handle_type, pos in positions.items():
            handle = QGraphicsEllipseItem(
                -size / 2, -size / 2, size, size
            )
            handle.setPos(pos)
            handle.setBrush(QBrush(QColor(255, 255, 255)))
            handle_pen = QPen(QColor(40, 40, 40), 1)
            handle_pen.setCosmetic(True)
            handle.setPen(handle_pen)
            handle.setZValue(901)
            handle.setAcceptedMouseButtons(Qt.NoButton)
            # Tamanho fixo em pixels de tela, não importa o zoom
            # da view (mesma ideia do ResizeHandle).
            handle.setFlag(QGraphicsItem.ItemIgnoresTransformations)
            handle._group_handle = handle_type
            self.scene.addItem(handle)
            self._group_handles.append(handle)

    def show_handles(self, obj):

        self.hide_handles()

        if hasattr(obj, "handles"):
            for handle in obj.handles:
                handle.show()

        if hasattr(obj, "radius_handle"):
            obj.radius_handle.show()

    def hide_handles(self):

        for item in self.scene.items():
            if hasattr(item, "handles"):
                for handle in item.handles:
                    handle.hide()

            if hasattr(item, "radius_handle"):
                item.radius_handle.hide()

    def _item_at_scene_pos(self, pos):

        for item in self.scene.items(pos):
            if item == self.image_item:
                continue
            if hasattr(item, "handle_type"):
                continue
            if getattr(item, "_group_handle", None):
                continue
            if item == self._group_overlay:
                continue
            if hasattr(item, "object_type"):
                return item

        return None

    def _begin_group_drag(self, scene_pos):

        self._group_drag_start = scene_pos
        self._group_drag_old_states = [
            capture_state(obj)
            for obj in self.selected_items
        ]

        # Retém os retângulos no momento em que o usuário começa a
        # arrastar. O snap é calculado em relação a eles, e não em
        # relação ao item que já foi magnetizado no frame anterior.
        self._group_drag_start_rects = [
            self._snap_rect(obj)
            for obj in self.selected_items
        ]
        self._group_drag_snap_delta = None
        # Alvo "preso" no quadro anterior (histerese do ímã), por eixo.
        self._snap_sticky = {"x": None, "y": None}
        self._clear_snap_guides()

    def _snap_threshold_scene(self):
        """Converte a tolerância visual em pixels para unidades da cena."""
        try:
            p1 = self.mapToScene(0, 0)
            p2 = self.mapToScene(int(self._snap_threshold_px), 0)
            return max(0.5, abs(p2.x() - p1.x()))
        except Exception:
            return self._snap_threshold_px

    @staticmethod
    def _snap_rect(obj):
        """
        (esquerda, topo, direita, base) EXATOS do item na cena.

        Usa a geometria do próprio item (x, y, largura/altura ou raio),
        não sceneBoundingRect(): a caixa do Qt é inflada pela espessura
        do contorno e deixava as bordas ~1 mm fora da guia do aparelho.
        """

        x, y = obj.pos().x(), obj.pos().y()

        if hasattr(obj, "radius"):
            return item_rect(x, y, obj.radius, obj.radius)

        if hasattr(obj, "width") and hasattr(obj, "height"):
            return item_rect(x, y, obj.width / 2.0, obj.height / 2.0)

        r = obj.sceneBoundingRect()
        return (r.left(), r.top(), r.right(), r.bottom())

    @staticmethod
    def _rect_lines(rect, prefix):
        left, top, right, bottom = rect
        xs = [(left, prefix + "-left"), ((left + right) / 2.0, prefix + "-center"), (right, prefix + "-right")]
        ys = [(top, prefix + "-top"), ((top + bottom) / 2.0, prefix + "-center"), (bottom, prefix + "-bottom")]
        return xs, ys

    def _snap_candidates(self):
        """Retorna linhas de alinhamento [(posição, tipo)] por eixo."""
        candidates_x = []
        candidates_y = []

        def add(rect, prefix):
            xs, ys = self._rect_lines(rect, prefix)
            candidates_x.extend(xs)
            candidates_y.extend(ys)

        # Guia do aparelho: bordas e centro do corpo físico.
        device_rect = getattr(self, "device_guide_rect", None)
        if device_rect is not None and not device_rect.isNull():
            add((device_rect.left(), device_rect.top(),
                 device_rect.right(), device_rect.bottom()), "device")

        # Objetos fora da seleção (visíveis) são referências.
        for obj in self.scene.items():
            if obj in self.selected_items:
                continue
            if obj == self.image_item or obj == self._group_overlay:
                continue
            if getattr(obj, "_group_handle", None):
                continue
            if not hasattr(obj, "object_type"):
                continue
            if not obj.isVisible():
                continue
            add(self._snap_rect(obj), "object")

        # Só usa o retângulo da cena como referência quando não há guia
        # do aparelho: com o scene rect crescendo conforme se arrasta,
        # o "centro do canvas" se movia e puxava o objeto sem motivo.
        if device_rect is None or device_rect.isNull():
            scene_rect = self.scene.sceneRect()
            if not scene_rect.isNull():
                add((scene_rect.left(), scene_rect.top(),
                     scene_rect.right(), scene_rect.bottom()), "canvas")

        return candidates_x, candidates_y

    def _find_snap(self, start_rects, raw_delta):
        """Encontra o melhor encaixe X/Y para o movimento proposto."""
        threshold = self._snap_threshold_scene()
        candidates_x, candidates_y = self._snap_candidates()
        sticky = getattr(self, "_snap_sticky", None) or {"x": None, "y": None}

        dx, dy = raw_delta.x(), raw_delta.y()
        moved = [(l + dx, t + dy, r + dx, b + dy) for l, t, r, b in start_rects]

        # Cada item selecionado pode alinhar qualquer uma das suas três
        # referências (início/centro/fim) -- uma seleção múltipla também
        # alinha por uma de suas extremidades.
        anchors_x = [v for l, t, r, b in moved for v in rect_anchors(l, r)]
        anchors_y = [v for l, t, r, b in moved for v in rect_anchors(t, b)]

        best_x = pick_axis_snap(anchors_x, candidates_x, threshold, sticky["x"])
        best_y = pick_axis_snap(anchors_y, candidates_y, threshold, sticky["y"])

        sticky["x"] = best_x[1] if best_x is not None else None
        sticky["y"] = best_y[1] if best_y is not None else None
        self._snap_sticky = sticky

        snap_x = best_x[0] if best_x is not None else 0.0
        snap_y = best_y[0] if best_y is not None else 0.0

        # Se nenhuma linha geométrica próxima venceu, aplica grade de
        # precisão em milímetros relativa ao centro lógico do aparelho.
        precision = getattr(self, "_snap_precision_mm", None)
        device_rect = getattr(self, "device_guide_rect", None)
        if precision and moved and device_rect is not None and not device_rect.isNull():
            left = min(m[0] for m in moved)
            top = min(m[1] for m in moved)
            right = max(m[2] for m in moved)
            bottom = max(m[3] for m in moved)
            origin = device_rect.center()
            if best_x is None:
                mm_x = self.project.pixel_to_mm((left + right) / 2.0 - origin.x())
                snap_x = self.project.mm_to_pixel(snap_mm(mm_x, precision) - mm_x)
            if best_y is None:
                mm_y = self.project.pixel_to_mm((top + bottom) / 2.0 - origin.y())
                snap_y = self.project.mm_to_pixel(snap_mm(mm_y, precision) - mm_y)

        # Mesmo formato de antes para o resto do código: (score, corr, alvo, rect, tipo)
        def pack(best):
            return None if best is None else (abs(best[0]), best[0], best[1], None, best[2])

        return snap_x, snap_y, pack(best_x), pack(best_y)

    def _clear_snap_guides(self):
        for guide in self._snap_guides:
            if guide.scene() is not None:
                self.scene.removeItem(guide)
        self._snap_guides = []

    def _show_snap_guides(self, best_x, best_y):
        self._clear_snap_guides()

        scene_rect = self.scene.sceneRect()
        if scene_rect.isNull():
            return

        def make_pen(best):
            # Centro = magenta; borda = ciano (fica claro o que alinhou).
            is_center = best is not None and str(best[4]).endswith("center")
            pen = QPen(QColor(255, 0, 200) if is_center else QColor(0, 180, 255), 1, Qt.DashLine)
            pen.setCosmetic(True)
            return pen

        if best_x is not None:
            pen = make_pen(best_x)
            line = QGraphicsLineItem(
                QLineF(best_x[2], scene_rect.top(), best_x[2], scene_rect.bottom())
            )
            line.setPen(pen)
            line.setZValue(10000)
            line.setAcceptedMouseButtons(Qt.NoButton)
            self.scene.addItem(line)
            self._snap_guides.append(line)

        if best_y is not None:
            pen = make_pen(best_y)
            line = QGraphicsLineItem(
                QLineF(scene_rect.left(), best_y[2], scene_rect.right(), best_y[2])
            )
            line.setPen(pen)
            line.setZValue(10000)
            line.setAcceptedMouseButtons(Qt.NoButton)
            self.scene.addItem(line)
            self._snap_guides.append(line)

    def _apply_group_drag(self, scene_pos):

        if self._group_drag_start is None:
            return

        raw_delta = scene_pos - self._group_drag_start
        snap_x, snap_y, best_x, best_y = self._find_snap(
            self._group_drag_start_rects,
            raw_delta
        ) if self._snap_enabled else (0.0, 0.0, None, None)

        self._group_drag_snap_delta = (snap_x, snap_y)
        self._show_snap_guides(best_x, best_y)

        total_delta = raw_delta
        total_delta.setX(total_delta.x() + snap_x)
        total_delta.setY(total_delta.y() + snap_y)

        for obj, state in zip(
            self.selected_items,
            self._group_drag_old_states
        ):
            new_x = state["x"] + total_delta.x()
            new_y = state["y"] + total_delta.y()

            obj.set_position(new_x, new_y)
            obj.setPos(new_x, new_y)

        self.update_group_handles()

    def _finish_group_drag(self):

        if self._group_drag_old_states is None:
            return

        old_states = self._group_drag_old_states
        new_states = [
            capture_state(obj)
            for obj in self.selected_items
        ]

        if len(old_states) == len(new_states) and any(
            states_differ(a, b)
            for a, b in zip(old_states, new_states)
        ):
            self.undo_manager.push(
                ChangeMultipleObjectsStateCommand(
                    list(self.selected_items),
                    old_states,
                    new_states,
                    text="Mover seleção"
                )
            )

        self._group_drag_start = None
        self._group_drag_old_states = None
        self._group_drag_start_rects = []
        self._group_drag_snap_delta = None
        self._clear_snap_guides()

    def _begin_group_scale(self, handle_type):

        rect = self.selection_bounding_rect()

        if rect.isNull():
            return

        pivots = {
            "top_left": rect.bottomRight(),
            "top_right": rect.bottomLeft(),
            "bottom_left": rect.topRight(),
            "bottom_right": rect.topLeft(),
        }

        self._group_scale_handle = handle_type
        self._group_scale_rect = rect
        self._group_scale_pivot = pivots[handle_type]
        self._group_scale_old_states = [
            capture_state(obj)
            for obj in self.selected_items
        ]

    def _apply_group_scale(self, scene_pos):

        if self._group_scale_rect is None:
            return

        rect = self._group_scale_rect
        pivot = self._group_scale_pivot

        old_dx = (
            rect.right() - pivot.x()
            if self._group_scale_handle in ("bottom_right", "top_right")
            else rect.left() - pivot.x()
        )

        old_dy = (
            rect.bottom() - pivot.y()
            if self._group_scale_handle in ("bottom_right", "bottom_left")
            else rect.top() - pivot.y()
        )

        if abs(old_dx) < 0.001 or abs(old_dy) < 0.001:
            return

        new_dx = scene_pos.x() - pivot.x()
        new_dy = scene_pos.y() - pivot.y()

        fx = new_dx / old_dx
        fy = new_dy / old_dy

        # Escala uniforme: usa o eixo limitante do arraste diagonal,
        # evitando a média artificial que podia ampliar além do gesto.
        factor = uniform_scale_factor(fx, fy)

        for obj, state in zip(
            self.selected_items,
            self._group_scale_old_states
        ):
            old_x = state["x"]
            old_y = state["y"]

            new_x = pivot.x() + (old_x - pivot.x()) * factor
            new_y = pivot.y() + (old_y - pivot.y()) * factor

            obj.set_position(new_x, new_y)
            obj.setPos(new_x, new_y)

            if "width" in state and "height" in state:
                obj.update_size(
                    state["width"] * factor,
                    state["height"] * factor
                )
                if "corner_radius" in state:
                    obj.update_corner_radius(
                        state["corner_radius"] * factor
                    )

            elif "radius" in state:
                obj.update_radius(
                    state["radius"] * factor
                )

        self.update_group_handles()

    def _finish_group_scale(self):

        if self._group_scale_old_states is None:
            return

        old_states = self._group_scale_old_states
        new_states = [
            capture_state(obj)
            for obj in self.selected_items
        ]

        if len(old_states) == len(new_states) and any(
            states_differ(a, b)
            for a, b in zip(old_states, new_states)
        ):
            self.undo_manager.push(
                ChangeMultipleObjectsStateCommand(
                    list(self.selected_items),
                    old_states,
                    new_states,
                    text="Escalar seleção"
                )
            )

        self._group_scale_handle = None
        self._group_scale_rect = None
        self._group_scale_old_states = None
        self.update_group_handles()

    def scale_selected_to(
        self,
        target_width,
        target_height,
        push_undo=True
    ):

        if len(self.selected_items) < 2:
            return

        rect = self.selection_bounding_rect()
        if rect.width() <= 0 or rect.height() <= 0:
            return

        old_states = [
            capture_state(obj)
            for obj in self.selected_items
        ]

        fx = float(target_width) / rect.width()
        fy = float(target_height) / rect.height()

        # O painel fornece largura e altura separadamente; para não
        # distorcer os objetos, o grupo usa o menor fator.
        # O alvo já é explícito (o usuário digitou o tamanho
        # desejado), então não há teto: só um piso mínimo para
        # evitar fator zero/negativo.
        factor = uniform_scale_factor(fx, fy)

        pivot = rect.center()

        for obj, state in zip(
            self.selected_items,
            old_states
        ):
            x = pivot.x() + (state["x"] - pivot.x()) * factor
            y = pivot.y() + (state["y"] - pivot.y()) * factor

            obj.set_position(x, y)
            obj.setPos(x, y)

            if "width" in state and "height" in state:
                obj.update_size(
                    state["width"] * factor,
                    state["height"] * factor
                )
                if "corner_radius" in state:
                    obj.update_corner_radius(
                        state["corner_radius"] * factor
                    )
            elif "radius" in state:
                obj.update_radius(state["radius"] * factor)

        self.update_group_handles()

        if push_undo:
            new_states = [
                capture_state(obj)
                for obj in self.selected_items
            ]
            if any(
                states_differ(a, b)
                for a, b in zip(old_states, new_states)
            ):
                self.undo_manager.push(
                    ChangeMultipleObjectsStateCommand(
                        self.selected_items,
                        old_states,
                        new_states,
                        text="Escalar seleção"
                    )
                )
