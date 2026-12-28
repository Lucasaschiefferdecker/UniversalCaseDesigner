from PySide6.QtCore import Qt


class ShortcutManager:


    def __init__(self, view):

        self.view = view



    # ==================================================
    # PROCESSAMENTO DE TECLAS
    # ==================================================

    def handle_key(self, event):


        if event.key() == Qt.Key_Delete:

            view = self.view

            # Sem nenhum objeto (nem a base) selecionado, Delete apaga
            # a imagem de referência da face atual (com Desfazer).
            if (
                not view.selected_items
                and not getattr(view, "device_base_selected", False)
                and view.remove_reference_image()
            ):

                return True

            view.delete_selected()

            return True



        if (
            event.modifiers() & Qt.ControlModifier
            and event.key() == Qt.Key_C
        ):

            self.view.copy_selected()

            return True



        if (
            event.modifiers() & Qt.ControlModifier
            and event.key() == Qt.Key_V
        ):

            self.view.paste_selected()

            return True


        # ==================================================
        # Desfazer / Refazer
        # ==================================================
        # Reforço além dos atalhos do menu: Ctrl+Z desfaz,
        # Ctrl+Shift+Z ou Ctrl+Y refaz (na pilha da face atual).

        if (
            event.modifiers() & Qt.ControlModifier
            and event.key() == Qt.Key_Z
        ):

            if event.modifiers() & Qt.ShiftModifier:

                self.view.undo_manager.redo()

            else:

                self.view.undo_manager.undo()

            return True


        if (
            event.modifiers() & Qt.ControlModifier
            and event.key() == Qt.Key_Y
        ):

            self.view.undo_manager.redo()

            return True



        return False