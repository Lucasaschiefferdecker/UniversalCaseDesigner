import logging
from PySide6.QtCore import QObject, Signal, Qt
from PySide6.QtGui import QUndoStack

logger = logging.getLogger("UniversalCaseDesigner")


class UndoManager(QObject):
    """
    Gerencia uma pilha de Desfazer/Refazer (QUndoStack) independente
    para cada face do projeto.

    As conexões das QUndoStack são DIRECT para evitar callbacks
    pendentes no event loop depois que uma pilha ou o próprio
    UndoManager estiver sendo destruído.
    """

    can_undo_changed = Signal(bool)
    can_redo_changed = Signal(bool)

    # Emite o NOME DA FACE cuja pilha mudou (empilhar, desfazer
    # ou refazer um comando). Como cada face tem sua própria
    # QUndoStack, saber qual pilha disparou o sinal já diz
    # exatamente qual face precisa ser regravada no próximo
    # Salvar/Auto Save — ver Project.mark_face_dirty() em
    # project/project.py.
    changed = Signal(str)

    def __init__(self, faces=None, undo_limit=100, parent=None):
        super().__init__(parent)

        self.undo_limit = undo_limit
        self.stacks = {}
        self.current_face = None
        self._destroying = False

        for face in (faces or []):
            self.add_face(face)

    # ==================================================
    # Gerência das faces
    # ==================================================

    def add_face(self, face):
        """Cria a pilha da face caso ela ainda não exista."""

        if self._destroying or face in self.stacks:
            return

        stack = QUndoStack(self)
        stack.setUndoLimit(self.undo_limit)

        # Conectamos diretamente a métodos do próprio QObject.
        # Isso é importante: o Qt reconhece self como receptor e
        # desconecta automaticamente as conexões quando o UndoManager
        # é destruído. Não usar lambda/partial aqui.
        stack.canUndoChanged.connect(
            self._on_can_undo_changed,
            Qt.ConnectionType.DirectConnection,
        )

        stack.canRedoChanged.connect(
            self._on_can_redo_changed,
            Qt.ConnectionType.DirectConnection,
        )

        stack.indexChanged.connect(
            self._on_stack_changed,
            Qt.ConnectionType.DirectConnection,
        )

        self.stacks[face] = stack

    def reset(self, faces):
        """
        Descarta os históricos atuais e cria pilhas novas.

        Antes de limpar as pilhas, todas as conexões são removidas.
        Assim nenhuma QUndoStack antiga consegue chamar o UndoManager
        durante a reconstrução do projeto.
        """

        if self._destroying:
            return

        old_stacks = list(self.stacks.values())
        self.stacks.clear()
        self.current_face = None

        for stack in old_stacks:
            try:
                stack.blockSignals(True)

                try:
                    stack.canUndoChanged.disconnect()
                except (RuntimeError, TypeError) as exc:
                    logger.debug("Sinal de undo já desconectado: %s", exc)

                try:
                    stack.canRedoChanged.disconnect()
                except (RuntimeError, TypeError) as exc:
                    logger.debug("Sinal de redo já desconectado: %s", exc)

                try:
                    stack.indexChanged.disconnect()
                except (RuntimeError, TypeError) as exc:
                    logger.debug("Sinal de índice já desconectado: %s", exc)

                stack.clear()
                stack.setParent(None)
                stack.deleteLater()

            except RuntimeError as exc:
                logger.debug("Pilha Qt já destruída durante reset: %s", exc)

        for face in faces:
            self.add_face(face)

    def set_current_face(self, face):
        """Define qual face controla undo/redo."""

        if self._destroying:
            return

        self.add_face(face)
        self.current_face = face

        stack = self.stacks.get(face)
        if stack is None:
            return

        self._emit_can_undo(stack.canUndo())
        self._emit_can_redo(stack.canRedo())

    # ==================================================
    # Sinais internos
    # ==================================================

    def _face_from_sender(self):
        """Retorna a face da QUndoStack que emitiu o sinal."""
        if self._destroying:
            return None

        try:
            sender = self.sender()
        except RuntimeError:
            return None

        if sender is None:
            return None

        for face, stack in self.stacks.items():
            if stack is sender:
                return face

        return None

    def _on_stack_changed(self, index):
        """
        Notifica o Auto Save de uma alteração real, informando
        qual face mudou (a face dona da pilha que disparou o
        sinal), para que o salvamento saiba exatamente o que
        precisa recalcular em vez de reprocessar o projeto
        inteiro.
        """
        if self._destroying:
            return

        face = self._face_from_sender()

        if face is not None:
            self._emit_changed(face)

    def _on_can_undo_changed(self, enabled):
        if self._destroying:
            return

        face = self._face_from_sender()
        if face == self.current_face:
            self._emit_can_undo(enabled)

    def _on_can_redo_changed(self, enabled):
        if self._destroying:
            return

        face = self._face_from_sender()
        if face == self.current_face:
            self._emit_can_redo(enabled)

    def _emit_changed(self, face):
        if not self._destroying:
            self.changed.emit(face)

    def _emit_can_undo(self, enabled):
        if not self._destroying:
            self.can_undo_changed.emit(enabled)

    def _emit_can_redo(self, enabled):
        if not self._destroying:
            self.can_redo_changed.emit(enabled)

    # ==================================================
    # Pilha ativa
    # ==================================================

    def current_stack(self):
        if self._destroying or self.current_face is None:
            return None

        return self.stacks.get(self.current_face)

    def push(self, command):
        stack = self.current_stack()

        if stack is not None:
            stack.push(command)

    # ==================================================
    # Desfazer / Refazer
    # ==================================================

    def undo(self):
        stack = self.current_stack()

        if stack is not None:
            stack.undo()

    def redo(self):
        stack = self.current_stack()

        if stack is not None:
            stack.redo()

    def can_undo(self):
        stack = self.current_stack()
        return stack.canUndo() if stack else False

    def can_redo(self):
        stack = self.current_stack()
        return stack.canRedo() if stack else False

    def __del__(self):
        # Evita qualquer emissão durante a destruição do wrapper Python.
        self._destroying = True
