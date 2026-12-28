import logging

from PySide6.QtCore import Qt, Signal, QTimer, QPointF, QEvent, QRectF

from PySide6.QtGui import QPainter, QMouseEvent, QTransform

from PySide6.QtWidgets import (
    QGraphicsView,
    QGraphicsScene,
    QMessageBox
)

from objects.rectangle_item import RectangleItem
from objects.circle_item import CircleItem

from commands.shortcut_manager import ShortcutManager
from commands.undo_manager import UndoManager
from commands.undo_commands import (
    AddObjectCommand,
    apply_object_state,
    capture_state,
    states_differ,
)

from project.image_formats import is_supported_filename
from shapes_manager import SHAPE_DRAG_MIME_TYPE
from library_manager import LIBRARY_DRAG_MIME_TYPE

from ui.graphics_view_selection import SelectionMixin
from ui.graphics_view_image import ImageInteractionMixin
from ui.graphics_view_clipboard import ClipboardMixin
from ui.graphics_view_align import AlignMixin

logger = logging.getLogger("UniversalCaseDesigner")

# Tolerância (cena/mm) para considerar que algo "andou" entre sair e voltar.
_DRIFT_EPS = 1e-6


class GraphicsView(
    SelectionMixin,
    ImageInteractionMixin,
    ClipboardMixin,
    AlignMixin,
    QGraphicsView
):
    """
    Canvas de edição de uma face do projeto.

    Esta classe ficou grande demais como um único arquivo (era um
    "God Object" concentrando seleção/grupo, imagem de referência
    e área de transferência/biblioteca no mesmo lugar), então o
    corpo dela foi dividido em mixins, um por responsabilidade,
    mantendo a MESMA classe/API pública de antes (nada muda para
    quem já usa ``GraphicsView`` — ex.: ui/editor_page.py):

    - ``SelectionMixin`` (ui/graphics_view_selection.py): seleção
      simples/múltipla, handles de grupo, arraste/escala em grupo
      com snap.
    - ``ImageInteractionMixin`` (ui/graphics_view_image.py): imagem
      de referência (carregar, mover, escalar) e guia do aparelho.
    - ``ClipboardMixin`` (ui/graphics_view_clipboard.py): excluir,
      copiar/colar, menu de contexto e biblioteca de formas/conjuntos.
    - ``AlignMixin`` (ui/graphics_view_align.py): alinhar/distribuir
      vários itens selecionados entre si (esquerda/direita/centro/
      topo/baixo, espaçamento igual) -- diferente do snap acima, que
      só ajuda a encostar objetos ENQUANTO se arrasta.

    O que continua diretamente nesta classe é o que amarra tudo:
    __init__, troca de projeto/face, eventos de mouse/teclado/drag &
    drop e a ferramenta atual (``current_tool``).
    """

    # Envia objeto selecionado
    object_selected = Signal(object)

    # Envia atualização de movimento
    object_moved = Signal(object)

    # Emitido sempre que um objeto é criado, apagado ou colado,
    # para que outros painéis (ex.: ProjectPanel) possam se atualizar
    objects_changed = Signal()

    # Emitido quando a biblioteca de conjuntos foi alterada.
    library_changed = Signal()

    # Emitido quando a biblioteca de formas rápidas foi alterada
    # (forma nova, renomeada ou excluída).
    shapes_changed = Signal()

    # Emitido para qualquer alteração real do projeto que NÃO
    # passa pelo UndoManager (calibração de escala, imagem de
    # referência carregada, projeto limpo). Usado pelo Auto Save.
    project_data_changed = Signal()

    # Emitido após calibrar a escala px<->mm de uma face (face, escala).
    # Antes o sinal não existia: a calibração quebrava com AttributeError
    # antes de redesenhar a guia do aparelho e de avisar o Auto Save.
    scale_calibrated = Signal(object, float)

    def __init__(self,project):

        super().__init__()

        self.project = project

        # Automações do CAD (conector centralizado, câmera inicial, etc.)
        from ui.cad_automation_controller import CadAutomation
        self.automation = CadAutomation(self)

        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)

        self.image_item = None

        # Guia/silhueta tracejada do aparelho (não é um objeto do
        # projeto: sem object_type, não arrastável/copiável/
        # excluível), desenhada a partir das dimensões reais do
        # casco. Pode ser clicada/selecionada (ver select_device_base
        # em ui/graphics_view_selection.py) para editar as
        # dimensões no painel de propriedades, mas isso não a torna
        # um objeto comum da cena.
        self.device_guide_item = None

        # Contorno interno (Raio borda Z) da guia na Traseira; só aparece
        # com a base selecionada (ver update_device_guide()).
        self.device_guide_inner_item = None

        # Retângulo (em coordenadas de cena) do casco na face atual,
        # usado só para detectar cliques sobre a base — ver
        # update_device_guide()/_remove_device_guide() em
        # ui/graphics_view_image.py.
        self.device_guide_rect = None

        # Indica se a BASE do aparelho está selecionada. Sozinha, ela abre
        # as dimensões no painel; junto com objetos (Shift + clique na base)
        # serve só de REFERÊNCIA para alinhar/centralizar/distribuir. Nunca
        # entra em self.selected_items, então não pode ser movida, copiada,
        # recortada nem excluída.
        self.device_base_selected = False

        # Câmera (zoom + posição) de cada face, guardada ao sair dela e
        # restaurada ao voltar; faces nunca visitadas são enquadradas na base
        # do aparelho. `_displayed_face` = face que está de fato na tela.
        self._face_view_states = {}
        self._displayed_face = None

        # Retrato do CONTEÚDO de cada face (objetos + imagem de referência)
        # tirado ao sair dela, para voltar exatamente como foi deixada.
        self._face_snapshots = {}

        # Handle de escala proporcional da imagem de referência
        # (ver objects/handles/image_scale_handle.py). Solto na
        # cena, reposicionado manualmente — a imagem não é filho
        # dele nem vice-versa.
        self._image_handle = None

        # Estado do arraste em andamento sobre a própria imagem de
        # referência (mover), independente do arraste de handle.
        self._image_move_active = False
        self._image_move_start = None
        self._image_move_start_pos = None
        self._image_move_old_state = None

        # Estado do arraste em andamento no handle de escala da
        # imagem de referência.
        self._image_scale_active = False
        self._image_scale_start_scale = None
        self._image_scale_start_dist = None
        self._image_scale_old_state = None

        self.selected_items = []

        self._group_overlay = None
        self._group_handles = []
        self._group_drag_start = None
        self._group_drag_old_states = None
        self._group_scale_handle = None
        self._group_scale_rect = None
        self._group_scale_pivot = None
        self._group_scale_old_states = None

        # Alinhamento magnético (snap) durante o arraste.
        # O cálculo usa sempre a geometria no início do arraste para
        # evitar oscilações quando o objeto já estiver magnetizado.
        self._snap_enabled = True
        self._snap_threshold_px = 8.0
        self._snap_precision_mm = 0.5
        self._snap_guides = []
        self._group_drag_start_rects = []
        self._group_drag_snap_delta = None

        self._last_mouse_scene_pos = None

        # Navegação com botão do meio (scroll):
        # enquanto o botão estiver pressionado, o canvas acompanha
        # o movimento do mouse sem alterar a seleção nem os objetos.
        self._pan_active = False
        self._pan_last_pos = None

        # Auto-scroll ao arrastar perto/fora da borda da view:
        # enquanto um objeto (ou grupo, imagem, handle de
        # redimensionar/escalar) está sendo arrastado, se o cursor
        # chega perto da borda do viewport ou sai um pouco para
        # fora da janela, a view rola sozinha na direção do
        # cursor — como "puxar a interface". Um QTimer é necessário
        # porque o cursor pode ficar parado colado na borda: sem
        # ele o scroll pararia assim que o mouse deixasse de se
        # mover (ver mouseMoveEvent/_autoscroll_tick).
        self._autoscroll_margin = 40.0
        self._autoscroll_min_speed = 4.0
        self._autoscroll_max_speed = 28.0
        self._autoscroll_viewport_pos = None
        self._autoscroll_timer = QTimer(self)
        self._autoscroll_timer.setInterval(16)
        self._autoscroll_timer.timeout.connect(self._autoscroll_tick)


        self.current_tool = "select"


        self.scene = QGraphicsScene()

        # Linhas de medidas (cotas) entre os objetos -- Visualizar > Linhas de medidas.
        from ui.measurement_overlay import MeasurementOverlay
        self.measurements = MeasurementOverlay(self)

        self.setScene(
            self.scene
        )


        self.setRenderHint(
            QPainter.Antialiasing
        )


        # IMPORTANTE
        # libera movimento dos objetos
        self.setDragMode(
            QGraphicsView.NoDrag
        )


        self.setTransformationAnchor(
            QGraphicsView.AnchorUnderMouse
        )


        self.setResizeAnchor(
            QGraphicsView.AnchorUnderMouse
        )


        self.scale_factor = 1.15

        self.clipboard_data = None

        self.shortcut_manager = ShortcutManager(
            self
        )

        # ==================================================
        # Desfazer/Refazer (uma pilha isolada por face)
        # ==================================================

        self.undo_manager = UndoManager(
            self.project.get_faces()
        )

        self.undo_manager.set_current_face(
            self.project.get_current_face()
        )

        # Estado do arraste em andamento (para gerar o comando
        # de "mover objeto" somente quando o arraste terminar)
        self._drag_item = None
        self._drag_start_state = None

    # ==================================================
    # PROJETO ATUAL (troca de instância, ex.: abrir/novo projeto)
    # ==================================================

    def set_project(self, project):

        self.deselect_all()

        self.project = project
        self._face_view_states = {}
        self._face_snapshots = {}
        self._displayed_face = None

        # Novo projeto: histórico de desfazer/refazer também
        # começa do zero, com uma pilha vazia por face.
        self.undo_manager.reset(
            project.get_faces()
        )

    # ==================================================
    # LIMPAR PROJETO ATUAL (descarta TUDO, todas as faces)
    # ==================================================

    def clear_project(self):

        # scene.clear() já destrói TODOS os itens (imagem, guia do
        # aparelho, handle de escala da imagem inclusive) — só
        # cancela qualquer arraste em andamento e zera as
        # referências Python, sem tentar removeItem() de novo.
        self._cancel_image_interactions()

        self.scene.clear()

        self.image_item = None
        self.device_guide_item = None
        self.device_guide_rect = None
        self._image_handle = None
        self._face_view_states = {}
        self._face_snapshots = {}
        self._displayed_face = None

        for face in self.project.faces:

            self.project.clear_face(face)

        self.project.clear_all_images()

        self.project.reset_image_transforms()

        self.selected_items = []
        self.device_base_selected = False

        self.hide_handles()

        self.object_selected.emit(
            None
        )

        self.objects_changed.emit()

        self.project_data_changed.emit()

    # ==================================================
    # CÂMERA POR FACE
    # ==================================================

    def _save_face_view_state(self):
        """Guarda zoom, posição e área navegável da face atualmente na tela."""

        face = self._displayed_face

        if face is None:
            return

        self._face_view_states[face] = {
            "transform": QTransform(self.transform()),
            "center": QPointF(self.mapToScene(self.viewport().rect().center())),
            "scene_rect": QRectF(self.scene.sceneRect()),
        }

    def _restore_face_view_state(self, face):
        """Restaura a câmera guardada desta face. False se nunca foi visitada."""

        state = self._face_view_states.get(face)

        if state is None:
            return False

        self.scene.setSceneRect(state["scene_rect"])
        self.setTransform(state["transform"])
        self.centerOn(state["center"])

        return True

    # ==================================================
    # RETRATO DO CONTEÚDO DE CADA FACE (objetos + imagem)
    # ==================================================

    def _live_image_state_for(self, face):
        """Estado da imagem de referência EXATAMENTE como está na tela agora.

        Lê a transformação da `face` informada (e não da face corrente do
        projeto, que a janela já trocou antes de chamar load_face()).
        """

        if self.image_item is None:
            return None

        pos = self.image_item.pos()
        stored = self.project.get_image_transform(face)

        return {
            "x": pos.x(), "y": pos.y(), "scale": self.image_item.scale(),
            "visible": self.image_item.isVisible(),
            "locked": bool(stored.get("locked", False)),
            "opacity": self.image_item.opacity(),
        }

    def _snapshot_displayed_face(self):
        """Guarda como a face em exibição está agora (chamado ao sair dela)."""

        face = self._displayed_face

        if face is None or self.project is None or not self.project.has_face(face):
            return

        # 1) A imagem que está na tela precisa ser a que o projeto guarda.
        #    Se divergirem, vale o que o usuário estava VENDO.
        live_image = self._live_image_state_for(face)

        if live_image is not None:
            stored = self.project.get_image_transform(face)

            if any(
                abs(float(stored.get(k, 0.0)) - float(live_image[k])) > _DRIFT_EPS
                for k in ("x", "y", "scale")
            ):
                logger.warning(
                    "Face %s: a imagem de referência na tela (%.3f, %.3f, esc. %.4f) "
                    "diferia da guardada no projeto (%.3f, %.3f, esc. %.4f); "
                    "guardando a da tela.",
                    face, live_image["x"], live_image["y"], live_image["scale"],
                    float(stored.get("x", 0.0)), float(stored.get("y", 0.0)),
                    float(stored.get("scale", 1.0)),
                )
                self.project.set_image_transform(face, live_image)

        # 2) Objetos: estado lógico + posição gráfica real.
        objects = []

        for obj in self.project.get_objects(face):
            if obj.scene() is not self.scene:
                continue

            pos = obj.pos()
            objects.append((obj, capture_state(obj), (pos.x(), pos.y())))

        stack = self.undo_manager.stacks.get(face)

        self._face_snapshots[face] = {
            "objects": objects,
            "image": live_image,
            "undo_index": stack.index() if stack is not None else None,
        }

    def _restore_face_snapshot(self, face):
        """
        Ao voltar a uma face, garante que objetos e imagem estejam exatamente
        como foram deixados. Só age (e registra no log) se detectar diferença,
        e só se nenhuma edição desfazível aconteceu nessa face desde a saída.
        """

        snapshot = self._face_snapshots.get(face)

        if snapshot is None:
            return

        stack = self.undo_manager.stacks.get(face)
        index_now = stack.index() if stack is not None else None

        if index_now != snapshot["undo_index"]:
            # Houve edição legítima (ex.: Desfazer/Refazer) depois do retrato.
            self._face_snapshots.pop(face, None)
            return

        # Imagem de referência
        saved_image = snapshot["image"]

        if saved_image is not None and self.image_item is not None:
            pos = self.image_item.pos()

            if (
                abs(pos.x() - saved_image["x"]) > _DRIFT_EPS
                or abs(pos.y() - saved_image["y"]) > _DRIFT_EPS
                or abs(self.image_item.scale() - saved_image["scale"]) > _DRIFT_EPS
            ):
                logger.warning(
                    "Face %s: a imagem voltou em (%.3f, %.3f, esc. %.4f) em vez de "
                    "(%.3f, %.3f, esc. %.4f); restaurando.",
                    face, pos.x(), pos.y(), self.image_item.scale(),
                    saved_image["x"], saved_image["y"], saved_image["scale"],
                )
                self.project.set_image_transform(face, saved_image)
                self._apply_image_state(saved_image)

        # Objetos
        for obj, state, (px, py) in snapshot["objects"]:
            if obj.scene() is not self.scene:
                continue

            pos = obj.pos()
            now = capture_state(obj)

            if (
                states_differ(state, now)
                or abs(pos.x() - px) > _DRIFT_EPS
                or abs(pos.y() - py) > _DRIFT_EPS
            ):
                logger.warning(
                    "Face %s: o objeto %r voltou em (%.3f, %.3f) [lógico (%.3f, %.3f)] "
                    "em vez de (%.3f, %.3f); restaurando.",
                    face, getattr(obj, "object_name", "?"), pos.x(), pos.y(),
                    now.get("x", 0.0), now.get("y", 0.0), px, py,
                )
                apply_object_state(obj, state)
                obj.setPos(px, py)

    def _face_content_rect(self):
        """
        Retângulo de cena da base do aparelho + objetos (+ imagem, se não houver
        base) da face atual. Ignora de propósito cotas, guias de ímã e handles:
        eles são transitórios e não podem influenciar o enquadramento.
        """

        parts = []

        if self.device_guide_rect is not None:
            parts.append(QRectF(self.device_guide_rect))

        for obj in self.project.get_objects(self.project.get_current_face()):
            if obj.scene() is self.scene:
                parts.append(obj.sceneBoundingRect())

        if self.device_guide_rect is None and self.image_item is not None:
            parts.append(self.image_item.sceneBoundingRect())

        if not parts:
            return None

        rect = parts[0]

        for part in parts[1:]:
            rect = rect.united(part)

        return rect

    def _frame_device_base(self):
        """Câmera centralizada e com zoom ajustado à base do aparelho (e objetos)."""

        rect = self._face_content_rect()

        if rect is None or rect.isNull():
            return

        if self.image_item is None:
            # Sem imagem: a área navegável acompanha o conteúdo (como antes).
            self.scene.setSceneRect(rect)
        else:
            self.scene.setSceneRect(self.scene.sceneRect().united(rect))

        margin = max(rect.width(), rect.height()) * 0.06
        self.fitInView(
            rect.adjusted(-margin, -margin, margin, margin),
            Qt.KeepAspectRatio
        )

    # ==================================================
    # TROCA DE FACE (mantém dados; só troca o que é exibido)
    # ==================================================

    def unload_current_face_items(self):
        """
        Remove da cena a imagem e os objetos atualmente exibidos,
        SEM apagar os dados do projeto. Usado ao trocar de face.

        Diferente de clear_project()/scene.clear(): aqui os objetos
        continuam vivos em self.project.faces[...] e podem ser
        reexibidos depois.
        """

        # Remove a imagem (e cancela qualquer arraste/escala nela
        # em andamento) e a guia do aparelho: nenhum dos dois tem
        # object_type, então o loop abaixo não os pegaria sozinho.
        self._remove_image_item()

        self._remove_device_guide()

        # Cotas (linhas + números) da face que está saindo: precisam sair
        # JUNTO, senão ficam soltas na cena e bagunçam o enquadramento.
        self.measurements.clear_for_face_change()

        for item in list(self.scene.items()):

            if hasattr(item, "object_type"):

                self.scene.removeItem(item)

        self.selected_items = []
        self.device_base_selected = False

        self.hide_handles()

        self.object_selected.emit(
            None
        )

    def load_face(self, face):
        """
        Troca a face atualmente exibida no canvas:
        remove o que está exibido (sem apagar dados) e carrega
        a imagem de referência + objetos salvos da nova face.
        """

        if not self.project.has_face(face):
            return

        # Guarda a câmera e o conteúdo (objetos + imagem) da face que está
        # saindo, antes de descarregá-la.
        self._save_face_view_state()
        self._snapshot_displayed_face()

        self.unload_current_face_items()

        self.project.set_current_face(face)

        # A partir daqui, Desfazer/Refazer passam a atuar sobre o
        # histórico desta face (cada face tem sua própria pilha).
        self.undo_manager.set_current_face(face)

        image_bytes = self.project.get_face_image_bytes(face)

        if image_bytes:

            self.display_image_data(image_bytes)

            # Restaura a posição/escala da imagem salvas para ESTA
            # face (cada face tem sua própria transformação — ver
            # Project.image_transforms).
            self._apply_image_state(
                self.project.get_image_transform(face)
            )

        for obj in self.project.get_objects(face):

            self.scene.addItem(obj)

        # Volta exatamente como a face foi deixada (e avisa no log se algo
        # tinha andado).
        self._restore_face_snapshot(face)

        # Guia/silhueta do aparelho: depende da face (cada face
        # tem seu próprio recorte largura x altura, largura x
        # espessura ou altura x espessura) e da imagem (é
        # centralizada sobre ela, se houver). Precisa ser
        # (re)criada ANTES do enquadramento abaixo: mesmo sem
        # nenhum objeto na face, a base do aparelho deve contar
        # para o enquadramento/centralização, e não ser tratada
        # como se "não existisse".
        self.update_device_guide()

        # Câmera: volta exatamente onde o usuário deixou esta face; na
        # primeira visita, centraliza e enquadra a base do aparelho.
        if not self._restore_face_view_state(face):
            self._frame_device_base()

        self._displayed_face = face

        self.objects_changed.emit()

    def dragMoveEvent(self, event):
        event.acceptProposedAction()

    # ==================================================
    # DRAG AND DROP DE IMAGEM
    # ==================================================

    def dragEnterEvent(self, event):

        mime = event.mimeData()

        # Forma rápida arrastada da aba "Formas rápidas"
        # (ui/shapes_panel.py) — ver dropEvent logo abaixo.
        if mime.hasFormat(SHAPE_DRAG_MIME_TYPE):
            event.acceptProposedAction()
            return

        # Conjunto salvo arrastado da aba "Conjuntos salvos"
        # (ui/library_panel.py) — mesmo mecanismo, ver dropEvent.
        if mime.hasFormat(LIBRARY_DRAG_MIME_TYPE):
            event.acceptProposedAction()
            return

        if mime.hasUrls():

            for url in mime.urls():

                filename = url.toLocalFile()

                if is_supported_filename(filename):

                    event.acceptProposedAction()
                    return


        event.ignore()



    def dropEvent(self, event):

        mime = event.mimeData()

        # Forma rápida solta no canvas: insere exatamente na
        # posição do mouse, em vez do centro da view (o mesmo
        # resultado do duplo clique / "Inserir no canvas" do menu
        # de contexto, só que sem precisar abrir nada — ver
        # insert_basic_shape em ui/graphics_view_clipboard.py).
        if mime.hasFormat(SHAPE_DRAG_MIME_TYPE):

            path = bytes(
                mime.data(SHAPE_DRAG_MIME_TYPE)
            ).decode("utf-8")

            drop_pos = self.mapToScene(
                event.position().toPoint()
            )

            self.insert_basic_shape(
                path,
                drop_scene_pos=drop_pos
            )

            event.acceptProposedAction()
            return

        # Conjunto salvo solto no canvas: mesma ideia, insere na
        # posição exata do mouse (ver insert_library_set em
        # ui/graphics_view_clipboard.py).
        if mime.hasFormat(LIBRARY_DRAG_MIME_TYPE):

            path = bytes(
                mime.data(LIBRARY_DRAG_MIME_TYPE)
            ).decode("utf-8")

            drop_pos = self.mapToScene(
                event.position().toPoint()
            )

            self.insert_library_set(
                path,
                drop_scene_pos=drop_pos
            )

            event.acceptProposedAction()
            return

        urls = event.mimeData().urls()


        if not urls:
            return


        filename = urls[0].toLocalFile()


        if not is_supported_filename(filename):
            return



        # Soltar uma imagem apenas IMPORTA/SUBSTITUI a imagem de
        # referência da face atual (com Desfazer). Não cria novo
        # projeto e não descarta objetos nem as imagens das outras
        # faces.
        self.load_image(
            filename
        )


        event.acceptProposedAction()

    def confirm_discard_project(self):

        if not self.has_project_data():

            return True


        resposta = QMessageBox.question(
            self,
            "Descartar projeto?",
            "Existe um projeto em andamento.\n\n"
            "Deseja descartar todos os objetos atuais?",
            QMessageBox.Yes |
            QMessageBox.No
        )


        return resposta == QMessageBox.Yes



    def has_project_data(self):

        for item in self.scene.items():

            if item == self.image_item:
                continue

            if hasattr(item, "object_type"):
                return True


        return False

    def set_tool(self, tool):

        self.current_tool = tool

        if tool == "select":

            self.setDragMode(
                QGraphicsView.NoDrag
            )

    def select_item_at(self, event):

        pos = self.mapToScene(event.position().toPoint())

        # Clique em handle de redimensionamento de um único objeto:
        # deixa o handle receber o evento normalmente.
        for item in self.scene.items(pos):
            if hasattr(item, "handle_type"):
                return "handle"

            group_handle = getattr(item, "_group_handle", None)
            if group_handle:
                return group_handle

        obj = self._item_at_scene_pos(pos)

        additive = bool(event.modifiers() & Qt.ShiftModifier)

        if obj is None:
            # Nenhum objeto comum sob o clique: se o ponto cair
            # dentro do retângulo da base do aparelho, seleciona a
            # base (ver select_device_base() em
            # ui/graphics_view_selection.py) em vez de simplesmente
            # limpar a seleção.
            if self._select_device_base_at(pos, additive=additive):
                return "device_base"

            if not additive:
                self.deselect_all()
            return None

        # Clique em um objeto que JÁ faz parte da seleção, sem Shift:
        # mantém a seleção múltipla para permitir mover todo o conjunto.
        # Antes, este clique chamava select_object(..., additive=False),
        # limpando os demais objetos imediatamente antes do arraste.
        if not additive and obj in self.selected_items:
            self.update_group_handles()
            if len(self.selected_items) == 1:
                self.show_handles(self.selected_items[0])
            else:
                self.hide_handles()
            self._emit_selection_changed()
            return "object"

        self.select_object(obj, additive=additive)
        return "object"

    def mouseDoubleClickEvent(self, event):

        if event.button() == Qt.LeftButton and self.measurements.handle_double_click(event):
            event.accept()
            return

        super().mouseDoubleClickEvent(event)

    def mousePressEvent(self, event):

        self._last_mouse_scene_pos = self.mapToScene(
            event.position().toPoint()
        )

        # Botão do meio (scroll) = navegação/pan dinâmica.
        # Não entra em conflito com seleção ou edição de objetos.
        if event.button() == Qt.MiddleButton:
            self._pan_active = True
            self._pan_last_pos = event.position().toPoint()
            self.setCursor(Qt.ClosedHandCursor)
            event.accept()
            return

        if event.button() == Qt.RightButton:
            self.show_context_menu(event)
            return

        if self.current_tool == "rectangle":
            pos = self._last_mouse_scene_pos
            rect = RectangleItem(pos.x(), pos.y())

            self.undo_manager.push(
                AddObjectCommand(
                    self,
                    self.project.get_current_face(),
                    rect,
                    select=True
                )
            )
            # Uma inserção é uma ação única: depois dela o próximo
            # clique volta a ser navegação/seleção, não outra inserção.
            self.set_tool("select")
            return

        if self.current_tool == "circle":
            pos = self._last_mouse_scene_pos
            circle = CircleItem(pos.x(), pos.y(), 30)

            self.undo_manager.push(
                AddObjectCommand(
                    self,
                    self.project.get_current_face(),
                    circle,
                    select=True
                )
            )
            self.set_tool("select")
            return

        if self.current_tool == "apagar":
            self.delete_item_at(event)
            return

        if self.current_tool == "select" and event.button() == Qt.LeftButton:

            result = self.select_item_at(event)

            if result in (
                "top_left",
                "top_right",
                "bottom_left",
                "bottom_right"
            ):
                self._begin_group_scale(result)
                return

            if result == "handle":
                super().mousePressEvent(event)
                return

            # A base do aparelho foi selecionada: não inicia
            # nenhum arraste (a base nunca pode ser movida).
            if result == "device_base":
                return

            if result == "object" and self.selected_items:
                self._begin_group_drag(self._last_mouse_scene_pos)
                return

            # Nenhum objeto/handle foi clicado (select_item_at já
            # desmarcou a seleção): se o clique caiu literalmente
            # sobre a imagem de referência, arrasta a imagem.
            if result is None:
                if self._try_begin_image_move(self._last_mouse_scene_pos):
                    return

            return

        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):

        # Navegação contínua pelo botão do meio.
        if self._pan_active and self._pan_last_pos is not None:
            current = event.position().toPoint()
            delta = current - self._pan_last_pos

            self._scroll_view_by(-delta.x(), -delta.y())

            self._pan_last_pos = current
            event.accept()
            return

        self._update_autoscroll(event)

        pos = self.mapToScene(event.position().toPoint())
        self._last_mouse_scene_pos = pos

        if self._group_drag_start is not None:
            self._apply_group_drag(pos)
            if self.selected_items:
                self.object_moved.emit(self.selected_items[0])
            return

        if self._group_scale_rect is not None:
            self._apply_group_scale(pos)
            if self.selected_items:
                self.object_moved.emit(self.selected_items[0])
            return

        # Arraste de MOVIMENTO da imagem de referência (a imagem
        # não é um QGraphicsItem "movível" nativamente, então o
        # movimento é aplicado manualmente aqui — diferente da
        # escala, que é feita pelo próprio ImageScaleHandle via
        # entrega nativa de eventos do Qt).
        if self._image_move_active:
            self._apply_image_move(pos)
            return

        super().mouseMoveEvent(event)

        if self.selected_items:
            self.object_moved.emit(self.selected_items[0])

    def mouseReleaseEvent(self, event):

        self._stop_autoscroll()

        if event.button() == Qt.MiddleButton:
            self._pan_active = False
            self._pan_last_pos = None
            self.unsetCursor()
            event.accept()
            return

        if self._group_drag_start is not None:
            self._finish_group_drag()
            return

        if self._group_scale_rect is not None:
            self._finish_group_scale()
            return

        if self._image_move_active:
            self._finish_image_move()
            return

        super().mouseReleaseEvent(event)

    # ==================================================
    # AUTO-SCROLL DURANTE ARRASTE (perto/fora da borda da view)
    # ==================================================

    def _is_dragging_for_autoscroll(self):
        """
        Verdadeiro enquanto algum arraste que deve "puxar" a view
        estiver em andamento: mover a seleção, redimensionar a
        seleção em grupo, mover a imagem de referência, ou um
        handle nativo (redimensionar objeto / escalar imagem) que
        tenha capturado o mouse na cena.
        """

        return (
            self._group_drag_start is not None
            or self._group_scale_rect is not None
            or self._image_move_active
            or self._image_scale_active
            or self.scene.mouseGrabberItem() is not None
        )

    def _autoscroll_speed_for(self, overshoot):
        """Converte a distância além do limite em pixels/tick de rolagem."""

        if self._autoscroll_margin <= 0:
            return 0.0

        overshoot = max(0.0, min(overshoot, self._autoscroll_margin))
        ratio = overshoot / self._autoscroll_margin

        return self._autoscroll_min_speed + ratio * (
            self._autoscroll_max_speed - self._autoscroll_min_speed
        )

    def _autoscroll_vector(self, viewport_pos):
        """
        Quanto a view deveria rolar agora (em pixels de tela), dado
        o ponto do cursor em coordenadas do viewport. Zero nos dois
        eixos quando o cursor está longe o bastante das bordas.
        Funciona também com o cursor um pouco fora do viewport
        (coordenadas negativas ou maiores que a largura/altura),
        que é o que o Qt entrega enquanto o botão está pressionado.
        """

        rect = self.viewport().rect()
        margin = self._autoscroll_margin

        dx = 0.0
        dy = 0.0

        if viewport_pos.x() < margin:
            dx = -self._autoscroll_speed_for(margin - viewport_pos.x())
        elif viewport_pos.x() > rect.width() - margin:
            dx = self._autoscroll_speed_for(
                viewport_pos.x() - (rect.width() - margin)
            )

        if viewport_pos.y() < margin:
            dy = -self._autoscroll_speed_for(margin - viewport_pos.y())
        elif viewport_pos.y() > rect.height() - margin:
            dy = self._autoscroll_speed_for(
                viewport_pos.y() - (rect.height() - margin)
            )

        return dx, dy

    def _update_autoscroll(self, event):
        """
        Chamado a cada mouseMoveEvent real para armar/desarmar o
        timer de auto-scroll e guardar a última posição do cursor
        no viewport — é ela que o timer usa enquanto o cursor fica
        parado colado na borda (sem isso não haveria mais nenhum
        mouseMoveEvent para disparar a rolagem).
        """

        dragging = bool(
            event.buttons() & Qt.LeftButton
        ) and self._is_dragging_for_autoscroll()

        if not dragging:
            self._stop_autoscroll()
            return

        pos = event.position().toPoint()
        self._autoscroll_viewport_pos = pos

        dx, dy = self._autoscroll_vector(pos)

        if dx == 0 and dy == 0:
            self._stop_autoscroll()
            return

        if not self._autoscroll_timer.isActive():
            self._autoscroll_timer.start()

    def _stop_autoscroll(self):

        if self._autoscroll_timer.isActive():
            self._autoscroll_timer.stop()

        self._autoscroll_viewport_pos = None

    def _scroll_view_by(self, dx, dy):
        """
        Rola a view por (dx, dy) pixels de tela, em QUALQUER
        direção que tenha espaço no sceneRect atual.

        O sceneRect fica ajustado bem justo ao redor do conteúdo
        (imagem de referência ou guia do aparelho — ver
        display_image_data/update_device_guide), sem nenhuma folga
        extra. Isso significa que, dependendo do zoom e da
        proporção da imagem, pode não haver NENHUM intervalo para
        rolar num eixo (ex.: uma foto em retrato, canvas mais largo
        que alto: sobra espaço para rolar verticalmente bem antes
        de sobrar horizontalmente) — nesse caso, mover o botão do
        meio (pan) naquele eixo não fazia nada, ainda que o outro
        eixo respondesse normalmente (bug relatado: "não consigo
        mover horizontalmente").

        Por isso, sempre que rolar não muda o valor do scrollbar
        (já está no limite do sceneRect), abrimos espaço extra na
        direção do movimento antes de tentar de novo — usado tanto
        aqui (pan manual) quanto pelo auto-scroll ao arrastar perto
        da borda (ver _autoscroll_tick).
        """

        hbar = self.horizontalScrollBar()
        vbar = self.verticalScrollBar()

        if dx != 0:
            before = hbar.value()
            hbar.setValue(int(before + dx))
            if hbar.value() == before:
                self._grow_scene_rect(dx=dx)
                hbar.setValue(int(before + dx))

        if dy != 0:
            before = vbar.value()
            vbar.setValue(int(before + dy))
            if vbar.value() == before:
                self._grow_scene_rect(dy=dy)
                vbar.setValue(int(before + dy))

    def _autoscroll_tick(self):

        if (
            self._autoscroll_viewport_pos is None
            or not self._is_dragging_for_autoscroll()
        ):
            self._stop_autoscroll()
            return

        pos = self._autoscroll_viewport_pos
        dx, dy = self._autoscroll_vector(pos)

        if dx == 0 and dy == 0:
            self._stop_autoscroll()
            return

        self._scroll_view_by(dx, dy)

        # A rolagem muda a que ponto da CENA corresponde o mesmo
        # pixel do viewport onde o cursor está parado. Reenvia um
        # mouseMoveEvent sintético nessa mesma posição de tela para
        # que o arraste em andamento (mover seleção, handle de
        # redimensionar/escalar, etc.) acompanhe a rolagem — do
        # contrário o objeto ficaria "para trás" enquanto a view
        # se move sozinha.
        global_pos = self.viewport().mapToGlobal(pos)

        synthetic_event = QMouseEvent(
            QEvent.MouseMove,
            QPointF(pos),
            QPointF(global_pos),
            Qt.NoButton,
            Qt.LeftButton,
            Qt.NoModifier
        )

        self.mouseMoveEvent(synthetic_event)

    def _scene_length_for_viewport_px(self, px):
        """Converte uma distância em pixels de tela para unidades de cena."""

        try:
            p1 = self.mapToScene(0, 0)
            p2 = self.mapToScene(int(px), 0)
            return max(1.0, abs(p2.x() - p1.x()))
        except Exception:
            return float(px)

    def _grow_scene_rect(self, dx=0, dy=0):
        """
        Alarga o sceneRect na direção indicada, dando à view espaço
        para rolar além do retângulo "oficial" da cena — que
        normalmente fica ajustado bem justo ao redor da imagem de
        referência ou da guia do aparelho, sem nenhuma folga extra.
        Chamado sob demanda (via _scroll_view_by) sempre que a
        rolagem — manual (pan com o botão do meio) ou automática
        (arrastar perto da borda) — já bateu nesse limite; não move
        nem altera nenhum objeto do projeto, só a área navegável
        da view.
        """

        margin = self._scene_length_for_viewport_px(600)
        rect = QRectF(self.scene.sceneRect())

        if dx < 0:
            rect.setLeft(rect.left() - margin)
        elif dx > 0:
            rect.setRight(rect.right() + margin)

        if dy < 0:
            rect.setTop(rect.top() - margin)
        elif dy > 0:
            rect.setBottom(rect.bottom() + margin)

        self.scene.setSceneRect(rect)

    def wheelEvent(self, event):

        if event.angleDelta().y() > 0:

            self.scale(
                self.scale_factor,
                self.scale_factor
            )

        else:

            self.scale(
                1 / self.scale_factor,
                1 / self.scale_factor
            )

    def event(self, event):

        # Enquanto um número de cota está sendo digitado, atalhos como
        # Delete/Ctrl+Z não podem agir sobre os objetos: a tecla é do texto.
        if (
            event.type() == QEvent.ShortcutOverride
            and self.measurements.is_editing()
        ):
            event.accept()
            return True

        return super().event(event)

    def keyPressEvent(self, event):

        if self.measurements.is_editing():
            super().keyPressEvent(event)
            return

        if self.shortcut_manager.handle_key(event):

            return


        super().keyPressEvent(
            event
        )
