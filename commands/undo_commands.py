"""
Comandos de Desfazer/Refazer (Undo/Redo).

Cada classe aqui representa UMA ação reversível do editor
(criar objeto, remover objeto, mover, redimensionar, editar
propriedades). Elas são empilhadas em um QUndoStack através do
UndoManager (commands/undo_manager.py), que mantém uma pilha
independente para cada face do projeto.
"""

import logging

from PySide6.QtGui import QUndoCommand

logger = logging.getLogger("UniversalCaseDesigner")


# ==========================================================
# Captura de estado
# ==========================================================

def capture_state(obj):
    """
    Tira uma "foto" dos campos relevantes de um objeto gráfico
    (posição, tamanho, raios), para uso em comandos de
    Desfazer/Refazer.

    Só inclui os campos que o objeto realmente possui, então
    funciona tanto para RectangleItem quanto para CircleItem
    (ou qualquer outro item baseado em BaseItem).
    """

    state = {

        "x": obj.x,
        "y": obj.y,
        "object_name": getattr(obj, "object_name", "")

    }

    if hasattr(obj, "object_role"):
        state["object_role"] = obj.object_role

    if hasattr(obj, "depth_mm"):
        state["depth_mm"] = obj.depth_mm

    if hasattr(obj, "perfurante_forcado"):
        state["perfurante_forcado"] = obj.perfurante_forcado

    if hasattr(obj, "suavizacao_furo_mm"):
        state["suavizacao_furo_mm"] = obj.suavizacao_furo_mm

    if hasattr(obj, "width"):
        state["width"] = obj.width

    if hasattr(obj, "height"):
        state["height"] = obj.height

    if hasattr(obj, "corner_radius"):
        state["corner_radius"] = obj.corner_radius

    if hasattr(obj, "radius"):
        state["radius"] = obj.radius

    if hasattr(obj, "handle_angle"):
        state["handle_angle"] = obj.handle_angle

    return state




def apply_object_state(obj, state):
    """Fonte única para aplicar estado lógico e visual em Undo/Redo."""
    if "x" in state and "y" in state:
        if hasattr(obj, "move_to"):
            obj.move_to(state["x"], state["y"])
        else:
            obj.set_position(state["x"], state["y"])
            if hasattr(obj, "setPos"):
                obj.setPos(state["x"], state["y"])
    if "object_name" in state:
        obj.object_name = state["object_name"]
    if "object_role" in state:
        obj.object_role = state["object_role"]
    if "depth_mm" in state:
        obj.depth_mm = state["depth_mm"]
    if "perfurante_forcado" in state:
        obj.perfurante_forcado = state["perfurante_forcado"]
    if "suavizacao_furo_mm" in state:
        obj.suavizacao_furo_mm = state["suavizacao_furo_mm"]
    if "width" in state and "height" in state and hasattr(obj, "update_size"):
        obj.update_size(state["width"], state["height"])
    else:
        if "width" in state:
            obj.width = state["width"]
        if "height" in state:
            obj.height = state["height"]
    if "corner_radius" in state:
        if hasattr(obj, "update_corner_radius"):
            obj.update_corner_radius(state["corner_radius"])
        else:
            obj.corner_radius = state["corner_radius"]
    if "radius" in state:
        if hasattr(obj, "update_radius"):
            obj.update_radius(state["radius"])
        else:
            obj.radius = state["radius"]
    if "handle_angle" in state:
        obj.handle_angle = state["handle_angle"]
    if hasattr(obj, "update_geometry"):
        obj.update_geometry()
    if (
        ("object_role" in state or "perfurante_forcado" in state)
        and hasattr(obj, "apply_role_visual")
    ):
        obj.apply_role_visual()


def states_differ(state_a, state_b):
    """
    Compara dois estados capturados por capture_state().
    Usado para evitar empilhar comandos "vazios" (quando nada
    de fato mudou, ex.: clicar em um objeto sem arrastar).
    """

    return state_a != state_b


# ==========================================================
# Alterar estado de um objeto já existente
# (posição, tamanho, raio, raio de canto)
# ==========================================================

class ChangeObjectStateCommand(QUndoCommand):
    """
    Comando genérico que aplica um conjunto de valores
    antigos/novos a um objeto (posição, largura/altura, raio,
    raio de canto).

    Usado pelo arraste de objetos, pelos handles de
    redimensionamento e pelo painel de propriedades, evitando
    duplicar a lógica de undo/redo para cada tipo de alteração.
    """

    def __init__(
        self,
        obj,
        old_state,
        new_state,
        text="Alterar objeto"
    ):

        super().__init__(text)

        self.obj = obj

        self.old_state = old_state

        self.new_state = new_state

    def redo(self):

        self._apply(self.new_state)

    def undo(self):

        self._apply(self.old_state)

    def _apply(self, state):

        apply_object_state(self.obj, state)


# ==========================================================
# Alterar estado de vários objetos em uma única ação
# ==========================================================

class ChangeMultipleObjectsStateCommand(QUndoCommand):

    def __init__(
        self,
        objects,
        old_states,
        new_states,
        text="Alterar objetos"
    ):

        super().__init__(text)

        self.objects = list(objects)
        self.old_states = list(old_states)
        self.new_states = list(new_states)

    def redo(self):

        for obj, state in zip(self.objects, self.new_states):
            self._apply(obj, state)

    def undo(self):

        for obj, state in zip(self.objects, self.old_states):
            self._apply(obj, state)

    def _apply(self, obj, state):

        apply_object_state(obj, state)


# ==========================================================
# Alterar dimensões da base do aparelho
# ==========================================================

class ChangeDeviceDimensionsCommand(QUndoCommand):
    """
    Altera as dimensões globais da base do aparelho.

    A edição dinâmica aplica os valores apenas visualmente enquanto
    o mouse está pressionado. O comando só entra na pilha quando o
    arraste termina; o QUndoStack chama redo() nesse momento para
    consolidar a alteração.
    """

    def __init__(self, view, old_state, new_state, text="Editar dimensões do aparelho"):
        super().__init__(text)

        self.view = view
        self.old_state = dict(old_state)
        self.new_state = dict(new_state)

    def redo(self):
        self._apply(self.new_state)

    def undo(self):
        self._apply(self.old_state)

    def _apply(self, state):
        if self.view is None:
            return

        self.view.apply_device_dimensions(
            state["altura_mm"],
            state["largura_mm"],
            state["espessura_mm"],
            state["raio_canto_mm"],
            edge_angle_deg=state.get("angulo_borda_z_deg"),
            edge_radius_mm=state.get("raio_borda_z_mm"),
            emit_changed=True
        )


class ChangeCaseParametersCommand(QUndoCommand):
    """
    Altera os parâmetros da capa (espessuras, folga, lábio, bevel, segmentos)
    editados na base do aparelho. Mesmo ciclo do ChangeDeviceDimensionsCommand:
    entra na pilha só quando a edição termina.
    """

    def __init__(self, view, old_params, new_params, text="Editar parâmetros da capa"):
        super().__init__(text)

        self.view = view
        self.old_params = dict(old_params)
        self.new_params = dict(new_params)

    def redo(self):
        self._apply(self.new_params)

    def undo(self):
        self._apply(self.old_params)

    def _apply(self, params):
        if self.view is None:
            return

        self.view.apply_case_parameters(params, emit_changed=True)


# ==========================================================
# Alterar transformação (posição/escala) da imagem de referência
# ==========================================================
# Independente de ChangeObjectStateCommand porque a imagem de
# referência NÃO é um BaseItem (não tem .x/.y nem
# get_properties()) — ver GraphicsView._capture_image_state() /
# _apply_image_state() em ui/graphics_view.py.

class ChangeImageTransformCommand(QUndoCommand):
    """
    Move/escala a imagem de referência de UMA face específica.

    old_state/new_state são dicts {"x", "y", "scale"} (ver
    GraphicsView._capture_image_state()). A alteração só é
    refletida visualmente se a face afetada for a que está
    aberta no momento — a imagem de outra face nem está
    carregada na cena.
    """

    def __init__(
        self,
        view,
        face,
        old_state,
        new_state,
        text="Transformar imagem"
    ):

        super().__init__(text)

        self.view = view
        self.face = face
        self.old_state = old_state
        self.new_state = new_state

    def redo(self):

        self._apply(self.new_state)

    def undo(self):

        self._apply(self.old_state)

    def _apply(self, state):

        self.view.project.set_image_transform(
            self.face,
            state
        )

        if self.view.project.get_current_face() == self.face:

            self.view._apply_image_state(state)


# ==========================================================
# Trocar / remover a imagem de referência de UMA face
# ==========================================================

class ChangeFaceImageCommand(QUndoCommand):
    """
    Importa, substitui ou remove a imagem de referência de uma face.

    old_image/new_image são {"data", "format"} ou None (sem imagem);
    old_transform/new_transform são os dicts de transformação da
    imagem. Só afeta a face indicada: as demais faces e os objetos
    não são tocados.
    """

    def __init__(
        self,
        view,
        face,
        old_image,
        old_transform,
        new_image,
        new_transform,
        text="Alterar imagem de referência"
    ):

        super().__init__(text)

        self.view = view
        self.face = face
        self.old_image = old_image
        self.old_transform = dict(old_transform)
        self.new_image = new_image
        self.new_transform = dict(new_transform)

    def redo(self):

        self.view._apply_face_image(
            self.face,
            self.new_image,
            self.new_transform
        )

    def undo(self):

        self.view._apply_face_image(
            self.face,
            self.old_image,
            self.old_transform
        )


# ==========================================================
# Renomear objeto
# ==========================================================

class RenameObjectCommand(QUndoCommand):

    def __init__(self, view, obj, old_name, new_name):
        super().__init__("Renomear objeto")
        self.view = view
        self.obj = obj
        self.old_name = str(old_name)
        self.new_name = str(new_name)

    def _apply(self, name):
        self.obj.object_name = name
        if self.view is not None:
            self.view.objects_changed.emit()
            self.view._emit_selection_changed()

    def redo(self):
        self._apply(self.new_name)

    def undo(self):
        self._apply(self.old_name)


# ==========================================================
# Adicionar objeto (criação com ferramenta, ou colar)
# ==========================================================

class AddObjectCommand(QUndoCommand):
    """
    Adiciona um ou vários objetos em uma única ação de Undo/Redo.
    """

    def __init__(
        self,
        view,
        face,
        obj,
        select=False,
        text="Adicionar objeto"
    ):
        super().__init__(text)

        self.view = view
        self.face = face
        self.objects = list(obj) if isinstance(obj, (list, tuple)) else [obj]
        self.select = select

    def redo(self):

        for obj in self.objects:
            self.view.project.add_object(obj, self.face)

            if obj.scene() is None:
                self.view.scene.addItem(obj)

        if self.select:
            self.view.select_objects(self.objects)
        else:
            self.view.deselect_all()

        self.view.objects_changed.emit()
        for obj in self.objects:
            logger.info("Objeto criado/adicionado: %s (%s)", getattr(obj, "object_id", "?"), getattr(obj, "object_type", "?"))

    def undo(self):

        for obj in self.objects:
            self.view.project.remove_object(obj, self.face)

            if obj.scene() is not None:
                self.view.scene.removeItem(obj)

        self.view.deselect_all()
        self.view.objects_changed.emit()


# ==========================================================
# Remover objeto (apagar / tecla Delete)
# ==========================================================

class RemoveObjectCommand(QUndoCommand):
    """
    Remove um objeto da face do projeto e da cena.
    O inverso exato de AddObjectCommand.
    """

    def __init__(
        self,
        view,
        face,
        obj,
        text="Remover objeto"
    ):

        super().__init__(text)

        self.view = view

        self.face = face

        self.obj = obj

    def redo(self):

        self.view.project.remove_object(
            self.obj,
            self.face
        )

        if self.obj.scene() is not None:

            self.view.scene.removeItem(
                self.obj
            )

        if self.view.selected_items == [self.obj]:

            self.view.deselect_all()

        else:

            self.view.hide_handles()

        self.view.objects_changed.emit()
        logger.info("Objeto removido: %s", getattr(self.obj, "object_id", "?"))

    def undo(self):

        self.view.project.add_object(
            self.obj,
            self.face
        )

        if self.obj.scene() is None:

            self.view.scene.addItem(
                self.obj
            )

        self.view.select_object(
            self.obj
        )

        self.view.objects_changed.emit()


# ==========================================================
# Remover vários objetos em uma única ação
# ==========================================================

class RemoveObjectsCommand(QUndoCommand):

    def __init__(self, view, face, objects, text="Remover objetos"):
        super().__init__(text)
        self.view = view
        self.face = face
        self.objects = list(objects)

    def redo(self):
        for obj in self.objects:
            self.view.project.remove_object(obj, self.face)
            if obj.scene() is not None:
                self.view.scene.removeItem(obj)

        self.view.deselect_all()
        self.view.objects_changed.emit()

    def undo(self):
        for obj in self.objects:
            self.view.project.add_object(obj, self.face)
            if obj.scene() is None:
                self.view.scene.addItem(obj)

        self.view.select_objects(self.objects)
        self.view.objects_changed.emit()
