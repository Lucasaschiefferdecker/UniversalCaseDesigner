"""
Mixin de imagem de referência do GraphicsView: carregar/exibir a
imagem de fundo de uma face, mover e escalar essa imagem (sempre de
forma proporcional) e desenhar a guia/silhueta tracejada do aparelho
a partir das dimensões reais do casco.

Extraído de ui/graphics_view.py para reduzir o tamanho da classe
GraphicsView (God Object). Não é usado sozinho: é combinado com os
outros mixins na classe GraphicsView (ver ui/graphics_view.py).
"""

import math
import os

from geometry.constraints import clamp_image_scale
from geometry.edge_profile import silhouette_points
from geometry.face_transform import screen_side, side_face_drawing_offset
from PySide6.QtCore import Qt, QPointF, QRectF

from PySide6.QtGui import QPen, QBrush, QColor, QPainterPath, QPolygonF, QFont

from PySide6.QtWidgets import (
    QGraphicsPixmapItem,
    QGraphicsPathItem,
    QGraphicsLineItem,
    QGraphicsSimpleTextItem,
    QGraphicsItem,
    QMessageBox,
)

from objects.handles.image_scale_handle import ImageScaleHandle
from project.image_formats import decode_hint
from project.image_ops import mirror_image_bytes
from ui.image_utils import pixmap_from_bytes
from commands.undo_commands import (
    ChangeImageTransformCommand,
    ChangeFaceImageCommand
)


# Cor do contorno tracejado da guia/silhueta do aparelho, desenhada
# em cada face a partir das dimensões reais do casco.
DEVICE_GUIDE_COLOR = QColor(255, 140, 0, 220)

# Linha grossa que marca o lado da TELA nas faces de borda (Superior,
# Inferior, Esquerda, Direita). Cor própria (diferente do laranja da guia e
# do azul da base selecionada) para ler de relance.
SCREEN_EDGE_COLOR = DEVICE_GUIDE_COLOR  # mesma cor da linha pontilhada da guia
SCREEN_EDGE_WIDTH_PX = 5


class ImageInteractionMixin:

    def display_image_data(self, image_bytes):
        """
        Cria e exibe o QGraphicsPixmapItem a partir dos bytes
        BRUTOS de uma imagem (PNG, JPEG, BMP, WEBP...), SEM mexer
        em objetos já presentes na cena e sem associar a imagem a
        nenhuma face do projeto.

        Recebe bytes (não um caminho de arquivo) porque a imagem
        de referência passou a viver dentro do próprio projeto
        (ver Project.images): tanto ao trocar de face quanto ao
        recuperar um Auto Save, o que se tem em mãos são bytes.

        Retorna True se a imagem foi carregada com sucesso.
        """

        pixmap = pixmap_from_bytes(image_bytes)

        if pixmap.isNull():

            return False

        # Remove qualquer imagem/handle anterior (e cancela um
        # arraste em andamento) antes de criar a nova.
        self._remove_image_item()

        self.image_item = QGraphicsPixmapItem(
            pixmap
        )

        # Origem da transformação no canto superior esquerdo (0,0)
        # da imagem: setScale() passa a escalar SEMPRE de forma
        # proporcional (largura e altura juntas), sem precisar de
        # nenhuma lógica extra para impedir esticar só um eixo.
        self.image_item.setTransformOriginPoint(
            0,
            0
        )

        self.scene.addItem(
            self.image_item
        )


        self.scene.setSceneRect(
            self.image_item.boundingRect()
        )


        self.fitInView(
            self.image_item,
            Qt.KeepAspectRatio
        )

        self.image_item.setZValue(
            -100
        )

        self._create_image_handle()

        self._update_image_handle_position()

        return True


    def load_image(self, filename):
        """
        Lê os bytes BRUTOS do arquivo de imagem escolhido (uma
        única vez, aqui), define a imagem de referência da FACE
        ATUAL do projeto a partir desses bytes e a exibe
        imediatamente no canvas (usado pelo diálogo "Abrir
        Imagem" e pelo drag & drop).

        A partir daqui o arquivo original em `filename` não é mais
        necessário: a imagem passa a viver dentro do projeto (ver
        Project.set_face_image), então Salvar/Auto Save/
        Recuperação Automática não dependem dele continuar
        existindo nesse caminho.
        """

        try:

            with open(filename, "rb") as file:

                image_bytes = file.read()

        except OSError:

            return

        if pixmap_from_bytes(image_bytes).isNull():

            hint = decode_hint(filename)

            QMessageBox.warning(
                self,
                "Abrir imagem",
                "Não foi possível abrir esta imagem (formato não reconhecido ou arquivo "
                "danificado)."
                + (f"\n\n{hint}" if hint else "")
            )

            return

        image_format = os.path.splitext(filename)[1].lstrip(".").lower()

        face = self.project.get_current_face()

        old_image = self.project.get_face_image(face)

        # Imagem nova: escala 1 e CENTRADA na base do aparelho (fixa em
        # (0, 0)). Só a face ATUAL é afetada; as outras faces e todos os
        # objetos continuam intactos.
        pixmap = pixmap_from_bytes(image_bytes)

        if self.device_guide_rect is not None:
            anchor = self.device_guide_rect.center()
        else:
            anchor = QPointF(0, 0)

        start_x = anchor.x() - pixmap.width() / 2.0
        start_y = anchor.y() - pixmap.height() / 2.0

        self._push_image_command(
            ChangeFaceImageCommand(
                self,
                face,
                dict(old_image) if old_image else None,
                self.project.get_image_transform(face),
                {"data": image_bytes, "format": image_format or "png"},
                {
                    "x": start_x,
                    "y": start_y,
                    "scale": 1.0,
                    "visible": True,
                    "locked": False,
                    "opacity": 1.0
                },
                "Importar imagem" if old_image is None
                else "Substituir imagem"
            )
        )

    def _push_image_command(self, command):
        """Empilha o comando (com Desfazer); sem pilha disponível, só executa."""

        if self.undo_manager.current_stack() is None:

            command.redo()

            return

        self.undo_manager.push(command)

    def remove_reference_image(self):
        """
        Apaga a imagem de referência da FACE ATUAL (com Desfazer).
        Não mexe nos objetos nem nas imagens das outras faces.
        Retorna True se havia imagem para remover.
        """

        face = self.project.get_current_face()

        old_image = self.project.get_face_image(face)

        if not old_image:

            return False

        self._push_image_command(
            ChangeFaceImageCommand(
                self,
                face,
                dict(old_image),
                self.project.get_image_transform(face),
                None,
                {
                    "x": 0.0,
                    "y": 0.0,
                    "scale": 1.0,
                    "visible": True,
                    "locked": False,
                    "opacity": 1.0
                },
                "Remover imagem"
            )
        )

        return True

    def is_over_reference_image(self, scene_pos):
        """O ponto da cena está em cima da imagem de referência da face atual?"""

        if self.image_item is None or not self.image_item.isVisible():

            return False

        return self.image_item.sceneBoundingRect().contains(scene_pos)

    def mirror_reference_image(self, horizontal=True, vertical=False):
        """
        Espelha a imagem de referência da FACE ATUAL (com Desfazer): horizontal = troca esquerda
        e direita; vertical = troca cima e baixo. Os pixels são trocados e a imagem continua no
        mesmo lugar e na mesma escala; objetos e as outras faces não são tocados.
        Retorna True se espelhou.
        """

        face = self.project.get_current_face()

        old_image = self.project.get_face_image(face)

        if not old_image:

            return False

        try:

            data, image_format = mirror_image_bytes(
                old_image["data"],
                old_image.get("format"),
                horizontal=horizontal,
                vertical=vertical
            )

        except Exception as exc:

            QMessageBox.warning(
                self,
                "Espelhar imagem",
                f"Não foi possível espelhar a imagem:\n{exc}"
            )

            return False

        transform = dict(self.project.get_image_transform(face))

        if horizontal and vertical:
            text = "Espelhar imagem (horizontal e vertical)"
        elif vertical:
            text = "Espelhar imagem verticalmente"
        else:
            text = "Espelhar imagem horizontalmente"

        self._push_image_command(
            ChangeFaceImageCommand(
                self,
                face,
                dict(old_image),
                dict(transform),
                {"data": data, "format": image_format},
                dict(transform),
                text
            )
        )

        return True

    def _apply_face_image(self, face, image, transform):
        """
        Grava no projeto (imagem + transformação) e, se `face` for a
        face exibida, atualiza o canvas. Usado pelo comando
        ChangeFaceImageCommand (redo/undo).
        """

        if image:

            self.project.set_face_image(
                face,
                image["data"],
                image.get("format", "png")
            )

        else:

            self.project.clear_face_image(face)

        self.project.set_image_transform(face, transform)

        if self.project.get_current_face() == face:

            if image:

                if self.display_image_data(image["data"]):

                    self._apply_image_state(transform)

            else:

                self._remove_image_item()

            self.update_device_guide()

            # Área navegável = imagem + base + objetos (display_image_data
            # a reduziu à imagem), e câmera enquadrando o conteúdo.
            rect = self._face_content_rect()

            if self.image_item is not None:

                bounds = self.image_item.sceneBoundingRect()

                rect = bounds if rect is None else rect.united(bounds)

            if rect is not None and not rect.isNull():

                self.scene.setSceneRect(rect)

            self._frame_device_base()

        self.project_data_changed.emit()

    # ==================================================
    # IMAGEM DE REFERÊNCIA: remoção, handle de escala e
    # transformação (mover/escalar proporcionalmente)
    # ==================================================

    def _remove_image_item(self):
        """
        Remove da cena a imagem de referência e seu handle de
        escala (se existirem) e cancela qualquer arraste/escala
        dela em andamento.
        """

        self._cancel_image_interactions()

        if self.image_item is not None:

            if self.image_item.scene() is not None:

                self.scene.removeItem(
                    self.image_item
                )

            self.image_item = None

        if self._image_handle is not None:

            if self._image_handle.scene() is not None:

                self.scene.removeItem(
                    self._image_handle
                )

            self._image_handle = None

    def _create_image_handle(self):

        if self._image_handle is not None:

            if self._image_handle.scene() is not None:

                self.scene.removeItem(
                    self._image_handle
                )

        self._image_handle = ImageScaleHandle()

        self.scene.addItem(
            self._image_handle
        )

    def _update_image_handle_position(self):

        if self._image_handle is None or self.image_item is None:
            return

        corner = self.image_item.mapToScene(
            self.image_item.boundingRect().bottomRight()
        )

        self._image_handle.setPos(
            corner
        )

    def _cancel_image_interactions(self):
        """
        Cancela qualquer arraste (mover ou escalar) em andamento
        sobre a imagem de referência, sem gerar comando de
        Desfazer/Refazer. Usado ao trocar de face ou limpar o
        projeto no meio de um arraste.
        """

        self._image_move_active = False
        self._image_move_start = None
        self._image_move_start_pos = None
        self._image_move_old_state = None

        self._image_scale_active = False
        self._image_scale_start_scale = None
        self._image_scale_start_dist = None
        self._image_scale_old_state = None

    def _capture_image_state(self):

        if self.image_item is None:
            return None

        pos = self.image_item.pos()

        stored = self.project.get_image_transform()
        return {
            "x": pos.x(), "y": pos.y(), "scale": self.image_item.scale(),
            "visible": self.image_item.isVisible(),
            "locked": bool(stored.get("locked", False)),
            "opacity": self.image_item.opacity()
        }

    def _apply_image_state(self, state):

        if self.image_item is None or not state:
            return

        self.image_item.setPos(
            state.get("x", 0.0),
            state.get("y", 0.0)
        )

        self.image_item.setScale(clamp_image_scale(state.get("scale", 1.0)))
        self.image_item.setVisible(bool(state.get("visible", True)))
        self.image_item.setOpacity(max(0.0, min(1.0, float(state.get("opacity", 1.0)))))
        if self._image_handle is not None:
            self._image_handle.setVisible(self.image_item.isVisible() and not bool(state.get("locked", False)))
        self._update_image_handle_position()

    def _push_image_transform_undo(self, old_state):

        new_state = self._capture_image_state()

        if old_state is None or new_state is None:
            return

        if old_state == new_state:
            return

        face = self.project.get_current_face()

        self.undo_manager.push(
            ChangeImageTransformCommand(
                self,
                face,
                old_state,
                new_state
            )
        )

        self.project_data_changed.emit()

    # --------------------------------------------------
    # Mover a imagem (arrastar clicando diretamente sobre ela)
    # --------------------------------------------------

    def _try_begin_image_move(self, scene_pos):
        """
        Se `scene_pos` cair literalmente sobre a imagem de
        referência (e nenhum objeto/handle tiver sido clicado),
        inicia o arraste de movimento da imagem. Retorna True se
        o arraste foi iniciado.
        """

        if self.image_item is None:
            return False
        if self.project.get_image_transform().get("locked", False):
            return False

        local_pos = self.image_item.mapFromScene(scene_pos)

        if not self.image_item.contains(local_pos):
            return False

        self._begin_image_move(scene_pos)

        return True

    def _begin_image_move(self, scene_pos):

        self._image_move_active = True
        self._image_move_start = scene_pos
        self._image_move_start_pos = self.image_item.pos()
        self._image_move_old_state = self._capture_image_state()

    def _apply_image_move(self, scene_pos):

        if not self._image_move_active or self.image_item is None:
            return

        delta = scene_pos - self._image_move_start

        new_pos = self._image_move_start_pos + delta

        self.image_item.setPos(
            new_pos
        )

        self._update_image_handle_position()

    def _finish_image_move(self):

        if not self._image_move_active:
            return

        self._image_move_active = False

        self._push_image_transform_undo(
            self._image_move_old_state
        )

        self._image_move_old_state = None

    # --------------------------------------------------
    # Escalar a imagem (arrastar o handle de canto) — SEMPRE
    # proporcional, nunca esticando X/Y separadamente
    # --------------------------------------------------

    def _begin_image_scale(self):

        if self.image_item is None:
            return
        if self.project.get_image_transform().get("locked", False):
            return

        self._image_scale_active = True
        self._image_scale_start_scale = self.image_item.scale()

        pivot = self.image_item.pos()

        corner = self.image_item.mapToScene(
            self.image_item.boundingRect().bottomRight()
        )

        self._image_scale_start_dist = math.hypot(
            corner.x() - pivot.x(),
            corner.y() - pivot.y()
        )

        self._image_scale_old_state = self._capture_image_state()

    def _apply_image_scale(self, scene_pos):

        if not self._image_scale_active or self.image_item is None:
            return

        if not self._image_scale_start_dist:
            return

        pivot = self.image_item.pos()

        dist = math.hypot(
            scene_pos.x() - pivot.x(),
            scene_pos.y() - pivot.y()
        )

        factor = dist / self._image_scale_start_dist

        new_scale = clamp_image_scale(self._image_scale_start_scale * factor)

        # setScale() é sempre uniforme (mesmo fator em X e Y): é
        # fisicamente impossível distorcer a imagem por aqui,
        # diferente do redimensionamento de retângulo/círculo.
        self.image_item.setScale(
            new_scale
        )

        self._update_image_handle_position()

    def _finish_image_scale(self):

        if not self._image_scale_active:
            return

        self._image_scale_active = False

        self._push_image_transform_undo(
            self._image_scale_old_state
        )

        self._image_scale_old_state = None

    def set_reference_image_visible(self, visible):
        state = dict(self.project.get_image_transform())
        state["visible"] = bool(visible)
        self.project.set_image_transform(self.project.get_current_face(), state)
        self._apply_image_state(state)
        self.project_data_changed.emit()

    def set_reference_image_locked(self, locked):
        state = dict(self.project.get_image_transform())
        state["locked"] = bool(locked)
        self.project.set_image_transform(self.project.get_current_face(), state)
        self._apply_image_state(state)
        self.project_data_changed.emit()

    def set_reference_image_opacity(self, opacity):
        state = dict(self.project.get_image_transform())
        state["opacity"] = max(0.0, min(1.0, float(opacity)))
        self.project.set_image_transform(self.project.get_current_face(), state)
        self._apply_image_state(state)
        self.project_data_changed.emit()

    def center_reference_image(self):
        if self.image_item is None:
            return
        target = self.device_guide_rect.center() if self.device_guide_rect is not None else self.scene.sceneRect().center()
        scaled = self.image_item.boundingRect()
        scale = self.image_item.scale()
        x = target.x() - (scaled.width() * scale) / 2.0
        y = target.y() - (scaled.height() * scale) / 2.0
        state = dict(self.project.get_image_transform())
        state.update({"x": x, "y": y})
        self.project.set_image_transform(self.project.get_current_face(), state)
        self._apply_image_state(state)
        self.project_data_changed.emit()

    def reset_reference_image_transform(self):
        state = dict(self.project.get_image_transform())
        state.update({"x": 0.0, "y": 0.0, "scale": 1.0})
        self.project.set_image_transform(self.project.get_current_face(), state)
        self._apply_image_state(state)
        self.project_data_changed.emit()

    # ==================================================
    # GUIA/SILHUETA DO APARELHO (desenhada a partir das dimensões
    # reais do casco, em cada face)
    # ==================================================

    def apply_device_dimensions(
        self,
        height_mm,
        width_mm,
        thickness_mm,
        corner_radius_mm,
        edge_angle_deg=None,
        edge_radius_mm=None,
        emit_changed=True
    ):
        """
        Aplica novas dimensões do casco do aparelho ao projeto e
        atualiza a guia visual na face atual.

        Usada tanto pelo diálogo "Dimensões do Aparelho..." (ver
        ui/device_dimensions_dialog.py) quanto pela edição da base
        diretamente no painel de propriedades (ver
        ui/property_panel.py): em ambos os casos os valores vão
        para os MESMOS campos de Project (device_height_mm,
        device_width_mm, device_thickness_mm,
        device_corner_radius_mm, device_edge_angle_deg,
        device_edge_radius_mm), sem nenhuma cópia paralela do
        dado. `edge_angle_deg`/`edge_radius_mm` (borda interna em Z)
        são opcionais: None mantém o valor atual. Como todas as faces leem esses mesmos campos (ver
        Project.get_face_guide_size_mm()), a mudança se propaga
        automaticamente para elas.

        A edição dinâmica pelo painel pode chamar este método com
        ``emit_changed=False`` para atualizar somente a visualização
        durante o arraste. O comando de Undo/Redo chama com
        ``emit_changed=True`` ao consolidar/desfazer/refazer a ação.
        """

        self.project.set_device_dimensions(
            height_mm,
            width_mm,
            thickness_mm,
            corner_radius_mm,
            edge_angle_deg=edge_angle_deg,
            edge_radius_mm=edge_radius_mm
        )

        self.update_device_guide()

        if emit_changed:
            self.project_data_changed.emit()

    def apply_case_parameters(self, params, emit_changed=True):
        """
        Aplica os parâmetros da capa (editados na base do aparelho) ao projeto e
        redesenha a guia (o nº de segmentos muda o arco desenhado).
        """

        self.project.set_case_parameters(params)

        self.update_device_guide()

        if emit_changed:
            self.project_data_changed.emit()

    def update_device_guide(self):
        """
        (Re)desenha o contorno tracejado da guia do aparelho na
        face atualmente exibida, a partir das dimensões reais do
        casco (Project.device_*_mm). Não é selecionável nem
        exportável: é só uma referência visual, fixa na origem da
        cena (0, 0), independente da posição da imagem de referência.

        Não faz nada (e remove a guia anterior) se as dimensões do
        aparelho ainda não tiverem sido informadas.
        """

        self._remove_device_guide()

        project = self.project

        if not project.has_device_dimensions():
            return

        face = project.get_current_face()

        width_mm, height_mm = project.get_face_guide_size_mm(face)

        if width_mm <= 0 or height_mm <= 0:
            return

        width_px = project.mm_to_pixel(width_mm, face)
        height_px = project.mm_to_pixel(height_mm, face)

        if width_px <= 0 or height_px <= 0:
            return

        # A base é FIXA em (0, 0) da cena (a mesma origem usada pela
        # exportação, ver geometry.face_transform). Ela NÃO acompanha a
        # imagem de referência: é a imagem que se move para alinhar com a base.
        center = QPointF(0, 0)

        rect = QRectF(
            center.x() - width_px / 2,
            center.y() - height_px / 2,
            width_px,
            height_px
        )

        # Guardado à parte (fora do path arredondado) para permitir
        # detectar cliques sobre a base do aparelho e selecioná-la
        # (ver _select_device_base_at() em
        # ui/graphics_view_selection.py): o path sem preenchimento
        # (QBrush NoBrush) só responderia a cliques bem em cima do
        # traço, não em toda a área da base.
        self.device_guide_rect = rect

        path = QPainterPath()

        edge_angle, edge_radius, edge_segments = (
            project.get_effective_device_edge_profile()
        )

        if face == "Traseira":
            self._add_back_face_guide_to_path(
                path,
                rect,
                face,
                edge_angle,
                edge_radius
            )
        else:
            self._add_side_face_guide_to_path(
                path,
                rect,
                face,
                edge_angle,
                edge_radius,
                edge_segments
            )

        self.device_guide_item = QGraphicsPathItem(
            path
        )

        # Guia de referência mais discreta para não atrapalhar
        # a visualização dos objetos sobre a base do aparelho.
        pen = QPen(
            DEVICE_GUIDE_COLOR,
            1,
            Qt.DashLine
        )
        pen.setCosmetic(True)
        pen.setDashPattern([3, 4])

        self.device_guide_item.setPen(pen)

        self.device_guide_item.setBrush(
            QBrush(Qt.NoBrush)
        )

        self.device_guide_item.setZValue(
            -90
        )

        self.device_guide_item.setAcceptedMouseButtons(
            Qt.NoButton
        )

        self.scene.addItem(
            self.device_guide_item
        )

        # Linha grossa do lado da TELA (faces de borda).
        if face != "Traseira":
            self._add_screen_side_marker(
                rect,
                face,
                edge_angle,
                edge_radius,
                edge_segments
            )

        # Contorno INTERNO da Traseira (onde o arco do "Raio borda Z"
        # encontra a face plana). Filho da guia: some junto com ela.
        # Só fica visível com a base selecionada (ver
        # _refresh_device_base_highlight()).
        self.device_guide_inner_item = None

        if face == "Traseira":
            self._add_back_face_inner_contour(
                rect,
                face,
                edge_angle,
                edge_radius
            )

        # A guia foi recriada: o contorno "normal" é este, e a base volta a
        # aparecer destacada se continuava selecionada.
        self._device_guide_default_pen = QPen(pen)
        self._refresh_device_base_highlight()

    def _add_back_face_guide_to_path(
        self,
        path,
        rect,
        face,
        edge_angle,
        edge_radius
    ):
        """
        Guia da Traseira (tampa): UM único contorno, o externo, com o
        raio de canto do corpo. O "Raio borda Z" (suavização em Z) é
        um detalhe de espessura e NÃO aparece nesta vista: desenhar um
        segundo contorno recuado dava a impressão de duas cascas/tampas.
        O raio de borda continua visível nas faces de lado (silhueta) e
        é aplicado normalmente na exportação.
        """

        project = self.project

        corner_radius_px = project.mm_to_pixel(
            project.get_device_corner_radius_mm(),
            face
        )

        corner_radius_px = max(
            0.0,
            min(
                corner_radius_px,
                rect.width() / 2,
                rect.height() / 2
            )
        )

        path.addRoundedRect(
            rect,
            corner_radius_px,
            corner_radius_px
        )

    def _add_back_face_inner_contour(
        self,
        rect,
        face,
        edge_angle,
        edge_radius
    ):
        """
        Cria (oculto) o contorno recuado da Traseira, que mostra o efeito
        do "Raio borda Z" quando a base está selecionada. O recuo na face
        plana é raio * (1 - cos(ângulo)), a mesma regra do motor Python
        (ver geometry/edge_profile.py). Sem suavização, não cria nada.
        """

        if edge_radius <= 0 or edge_angle <= 0:
            return

        project = self.project

        inset_mm = edge_radius * (
            1.0 - math.cos(math.radians(edge_angle))
        )

        inset_px = project.mm_to_pixel(inset_mm, face)

        if inset_px <= 0.01:
            return

        inner_rect = rect.adjusted(
            inset_px,
            inset_px,
            -inset_px,
            -inset_px
        )

        if inner_rect.width() <= 0 or inner_rect.height() <= 0:
            return

        corner_px = project.mm_to_pixel(
            project.get_device_corner_radius_mm(),
            face
        )

        inner_corner_px = max(
            0.0,
            min(
                corner_px - inset_px,
                inner_rect.width() / 2,
                inner_rect.height() / 2
            )
        )

        path = QPainterPath()

        path.addRoundedRect(
            inner_rect,
            inner_corner_px,
            inner_corner_px
        )

        item = QGraphicsPathItem(
            path,
            self.device_guide_item
        )

        pen = QPen(
            QColor(90, 170, 255, 200),
            1,
            Qt.DotLine
        )
        pen.setCosmetic(True)

        item.setPen(pen)
        item.setBrush(QBrush(Qt.NoBrush))
        item.setAcceptedMouseButtons(Qt.NoButton)
        item.setToolTip(
            "Contorno interno: onde o arco do Raio borda Z "
            "encontra a face plana da tampa."
        )
        item.setVisible(False)

        self.device_guide_inner_item = item

    def _add_side_face_guide_to_path(
        self,
        path,
        rect,
        face,
        edge_angle,
        edge_radius,
        edge_segments
    ):
        """
        Guia das faces de lado (Superior, Inferior, Esquerda,
        Direita): a silhueta do aparelho com os cantos suavizados
        pelo ângulo/raio da borda interna em Z.

        Nessas faces o eixo Z (espessura) é uma das duas dimensões da
        guia -- a VERTICAL em Superior/Inferior e a HORIZONTAL em
        Esquerda/Direita (ver Project.get_face_guide_size_mm) --, e o
        arco de borda aparece nos dois cantos de cada extremo dele.
        """

        project = self.project

        thickness_mm = project.device_thickness_mm

        z_is_vertical = face in ("Superior", "Inferior")

        # Dimensão perpendicular a Z, em mm (largura ou altura).
        if z_is_vertical:
            perpendicular_mm = project.device_width_mm
        else:
            perpendicular_mm = project.device_height_mm

        if edge_radius <= 0 or edge_angle <= 0 or perpendicular_mm <= 0:
            path.addRect(rect)
            return

        points = silhouette_points(
            perpendicular_mm / 2.0,
            edge_angle,
            edge_radius,
            thickness_mm,
            edge_segments
        )

        polygon = QPolygonF()

        for u_mm, z_mm in points:
            polygon.append(
                self._side_face_scene_point(face, rect.center(), u_mm, z_mm)
            )

        path.addPolygon(polygon)
        path.closeSubpath()

    def _side_face_scene_point(self, face, center, u_mm, z_mm):
        """
        Ponto de cena para (u_mm, z_mm) da silhueta de uma face de borda,
        com a MESMA orientação usada na exportação 3D
        (geometry/face_transform.py, onde a cena cresce para baixo e o CAD
        para cima):

        - Superior/Inferior: horizontal = X (u), VERTICAL = Z. +Z (tela)
          fica PARA CIMA e -Z (tampa) PARA BAIXO.
        - Esquerda/Direita: horizontal = Z, vertical = Y (u). +Z (tela) fica
          à DIREITA e +Y (altura) para cima.
        """

        project = self.project

        dx_mm, dy_mm = side_face_drawing_offset(face, u_mm, z_mm)

        # dy do CAD cresce para cima; a cena Qt, para baixo.
        return QPointF(
            center.x() + project.mm_to_pixel(dx_mm, face),
            center.y() - project.mm_to_pixel(dy_mm, face)
        )

    def _screen_edge_segment(self, face, rect, edge_angle, edge_radius, edge_segments):
        """
        Extremos (cena) do trecho RETO da guia que fica do lado da TELA
        (+Z): o topo em Superior/Inferior, a direita em Esquerda/Direita.
        Com borda suavizada o trecho reto é menor que a guia (recuado pelos
        arcos); sem suavização é a aresta inteira do retângulo.
        """

        project = self.project
        thickness_mm = project.device_thickness_mm
        half_z = thickness_mm / 2.0

        if face in ("Superior", "Inferior"):
            perpendicular_mm = project.device_width_mm
        else:
            perpendicular_mm = project.device_height_mm

        half_u = perpendicular_mm / 2.0

        if edge_radius > 0 and edge_angle > 0 and perpendicular_mm > 0:
            points = silhouette_points(
                half_u, edge_angle, edge_radius, thickness_mm, edge_segments
            )
            top = [u for u, z in points if z >= half_z - 1e-9]
            if top:
                u_lo, u_hi = min(top), max(top)
            else:
                u_lo, u_hi = -half_u, half_u
        else:
            u_lo, u_hi = -half_u, half_u

        center = rect.center()

        return (
            self._side_face_scene_point(face, center, u_lo, half_z),
            self._side_face_scene_point(face, center, u_hi, half_z),
        )

    def _add_screen_side_marker(self, rect, face, edge_angle, edge_radius, edge_segments):
        """
        Linha grossa (mesma cor da guia, sem rótulo) no lado da tela da guia, nas 4 faces de
        borda. Filhos da própria guia: somem junto com ela quando ela é
        recriada/removida, não são selecionáveis e não entram na exportação.
        A Traseira não tem (a tela fica atrás da imagem, não em um dos lados).
        """

        side = screen_side(face)

        if side is None or self.device_guide_item is None:
            return

        p1, p2 = self._screen_edge_segment(
            face, rect, edge_angle, edge_radius, edge_segments
        )

        pen = QPen(SCREEN_EDGE_COLOR, SCREEN_EDGE_WIDTH_PX, Qt.SolidLine)
        pen.setCosmetic(True)
        pen.setCapStyle(Qt.FlatCap)

        line = QGraphicsLineItem(p1.x(), p1.y(), p2.x(), p2.y(), self.device_guide_item)
        line.setPen(pen)
        line.setAcceptedMouseButtons(Qt.NoButton)
        line.setZValue(-89)

    def _remove_device_guide(self):

        if self.device_guide_item is not None:

            if self.device_guide_item.scene() is not None:

                self.scene.removeItem(
                    self.device_guide_item
                )

            self.device_guide_item = None

        self.device_guide_inner_item = None

        self.device_guide_rect = None
