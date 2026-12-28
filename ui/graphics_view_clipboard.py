"""
Mixin de área de transferência/biblioteca do GraphicsView: excluir,
copiar/colar, menu de contexto e inserção de formas rápidas ou
conjuntos salvos da biblioteca.

Extraído de ui/graphics_view.py para reduzir o tamanho da classe
GraphicsView (God Object). Não é usado sozinho: é combinado com os
outros mixins na classe GraphicsView (ver ui/graphics_view.py).
"""

from PySide6.QtCore import Qt

from PySide6.QtWidgets import QMenu, QMessageBox, QInputDialog

from objects.factory import create_object_from_dict
from library_manager import save_set, load_set, list_sets, set_display_label
from shapes_manager import (
    save_shape,
    load_shape,
    list_shapes,
    shape_display_label
)
from commands.undo_commands import (
    AddObjectCommand,
    RemoveObjectCommand,
    RemoveObjectsCommand
)


class ClipboardMixin:

    def delete_item_at(self, event):

        pos = self.mapToScene(
            event.position().toPoint()
        )

        items = self.scene.items(pos)

        for item in items:

            if item == self.image_item:
                continue


            if hasattr(item, "handle_type"):
                continue

            if getattr(item, "_group_handle", None):
                continue

            if item == self._group_overlay:
                continue

            if not hasattr(item, "object_type"):
                continue

            command = RemoveObjectCommand(
                self,
                self.project.get_current_face(),
                item
            )

            self.undo_manager.push(command)


            return

    def delete_selected(self):

        objects = [
            obj for obj in self.selected_items
            if obj != self.image_item
        ]

        if not objects:
            return

        if len(objects) == 1:
            command = RemoveObjectCommand(
                self,
                self.project.get_current_face(),
                objects[0]
            )
        else:
            command = RemoveObjectsCommand(
                self,
                self.project.get_current_face(),
                objects
            )

        self.undo_manager.push(command)

    # ==================================================
    # COPIAR / COLAR
    # ==================================================

    def copy_selected(self):

        objects = list(self.selected_items)

        if not objects:
            return

        if len(objects) == 1:
            self.clipboard_data = {
                "objects": [
                    objects[0].get_properties()
                ]
            }
            return

        rect = self.selection_bounding_rect()
        cx = rect.center().x()
        cy = rect.center().y()

        copied = []
        for obj in objects:
            data = obj.get_properties()
            data["x"] = obj.x - cx
            data["y"] = obj.y - cy
            copied.append(data)

        self.clipboard_data = {
            "objects": copied,
            "relative": True
        }

    def paste_selected(self):

        if not self.clipboard_data:
            return

        data_list = self.clipboard_data.get("objects", [])

        if not data_list:
            return

        if self.clipboard_data.get("relative"):
            center = (
                self._last_mouse_scene_pos
                if self._last_mouse_scene_pos is not None
                else self.mapToScene(self.viewport().rect().center())
            )
        else:
            center = None

        objects = []

        for index, data in enumerate(data_list):
            data = dict(data)

            if center is not None:
                data["x"] = center.x() + data.get("x", 0) + 20
                data["y"] = center.y() + data.get("y", 0) + 20
            else:
                data["x"] = data.get("x", 0) + 20
                data["y"] = data.get("y", 0) + 20

            # keep_id=False: colar sempre cria uma nova entidade
            # lógica, nunca deve reaproveitar o UUID do objeto copiado.
            obj = create_object_from_dict(data, keep_id=False)

            if obj is not None:
                objects.append(obj)

        if not objects:
            return

        self.undo_manager.push(
            AddObjectCommand(
                self,
                self.project.get_current_face(),
                objects,
                select=True,
                text="Colar objetos"
            )
        )

    # ==================================================
    # MENU DE CONTEXTO / BIBLIOTECA
    # ==================================================

    def show_context_menu(self, event):

        pos = self.mapToScene(event.position().toPoint())
        clicked = self._item_at_scene_pos(pos)

        if clicked is not None and clicked not in self.selected_items:
            self.select_object(
                clicked,
                additive=bool(event.modifiers() & Qt.ShiftModifier)
            )

        menu = QMenu(self)

        # Clique direito direto em cima da imagem base (e não em um objeto):
        # opções rápidas de espelhamento da imagem.
        mirror_handlers = {}

        if clicked is None and self.is_over_reference_image(pos):
            mirror_handlers = self._add_image_mirror_actions(menu)

        if self.selected_items:
            copy_action = menu.addAction("Copiar")
            paste_action = menu.addAction("Colar")
            duplicate_action = menu.addAction("Duplicar")
            delete_action = menu.addAction("Excluir")
            menu.addSeparator()
            align_handlers = self.add_align_menu(menu)
            menu.addSeparator()
            save_set_action = menu.addAction("Salvar como conjunto...")

            # "Salvar como forma rápida..." só faz sentido para um
            # único objeto por vez (uma forma rápida nunca é um
            # grupo — ver shapes_manager.py).
            save_shape_action = None
            if len(self.selected_items) == 1:
                save_shape_action = menu.addAction(
                    "Salvar como forma rápida..."
                )

            action = menu.exec(
                self.mapToGlobal(event.position().toPoint())
            )

            if action in mirror_handlers:
                mirror_handlers[action]()
            elif action == copy_action:
                self.copy_selected()
            elif action == paste_action:
                self.paste_selected()
            elif action == duplicate_action:
                self.copy_selected()
                self.paste_selected()
            elif action == delete_action:
                self.delete_selected()
            elif action in align_handlers:
                align_handlers[action]()
            elif action == save_set_action:
                self.save_selection_as_set()
            elif save_shape_action is not None and action == save_shape_action:
                self.save_selection_as_shape()

        else:
            insert_action = menu.addAction(
                "Inserir forma ou conjunto..."
            )

            usb_c_action = v8_action = None
            if self.project.get_current_face() == "Inferior":
                menu.addSeparator()
                usb_c_action = menu.addAction("Inserir conector USB-C (centralizado)")
                v8_action = menu.addAction("Inserir conector V8 (centralizado)")

            action = menu.exec(
                self.mapToGlobal(event.position().toPoint())
            )

            if action in mirror_handlers:
                mirror_handlers[action]()
            elif action == insert_action:
                self.open_library_insertion(
                    self.mapToGlobal(event.position().toPoint())
                )
            elif usb_c_action is not None and action == usb_c_action:
                self.automation.insert_connector("conector_usb_c")
            elif v8_action is not None and action == v8_action:
                self.automation.insert_connector("conector_v8")

    def _add_image_mirror_actions(self, menu):
        """
        Acrescenta ao menu as opções de espelhamento da imagem base (seguidas de um separador)
        e devolve {ação: função} para o despacho do clique.
        """

        horizontal = menu.addAction("Espelhar imagem horizontalmente")
        vertical = menu.addAction("Espelhar imagem verticalmente")
        both = menu.addAction("Espelhar imagem nos dois sentidos")
        menu.addSeparator()

        return {
            horizontal: lambda: self.mirror_reference_image(horizontal=True, vertical=False),
            vertical: lambda: self.mirror_reference_image(horizontal=False, vertical=True),
            both: lambda: self.mirror_reference_image(horizontal=True, vertical=True),
        }

    def save_selection_as_set(self):

        if not self.selected_items:
            return

        name, ok = QInputDialog.getText(
            self,
            "Salvar como conjunto",
            "Nome do conjunto:"
        )

        if not ok or not name.strip():
            return

        tag, ok = QInputDialog.getText(
            self,
            "Salvar como conjunto",
            "Tag/categoria (opcional):"
        )

        if not ok:
            return

        try:
            filename = save_set(
                name.strip(),
                self.selected_items,
                tag.strip()
            )
        except OSError as exc:
            QMessageBox.warning(
                self,
                "Biblioteca",
                f"Não foi possível salvar o conjunto:\n{exc}"
            )
            return

        if filename:
            self.library_changed.emit()

    def save_selection_as_shape(self):
        """
        Salva o único objeto selecionado como uma forma rápida nova
        (ver shapes_manager.py), ficando disponível na aba "Formas
        rápidas" a partir de agora — inclusive para renomear ou
        excluir depois, sem precisar editar código.
        """

        if len(self.selected_items) != 1:
            return

        obj = self.selected_items[0]

        default_name = obj.get_role_info().get(
            "label",
            obj.object_name
        )

        name, ok = QInputDialog.getText(
            self,
            "Salvar como forma rápida",
            "Nome da forma:",
            text=default_name
        )

        if not ok or not name.strip():
            return

        try:
            filename = save_shape(
                name.strip(),
                [obj]
            )
        except OSError as exc:
            QMessageBox.warning(
                self,
                "Formas rápidas",
                f"Não foi possível salvar a forma:\n{exc}"
            )
            return

        if filename:
            self.shapes_changed.emit()

    def open_library_insertion(self, global_pos=None):

        menu = QMenu(self)
        basic = menu.addMenu("Formas rápidas")

        shapes_entries = list_shapes()

        if not shapes_entries:
            empty_shape = basic.addAction("(nenhuma forma rápida)")
            empty_shape.setEnabled(False)

        for data in shapes_entries:
            label = shape_display_label(data)
            action = basic.addAction(label)
            action.setData(("basic", data["path"]))

        sets_menu = menu.addMenu("Conjuntos salvos")
        entries = list_sets()

        if not entries:
            empty = sets_menu.addAction("(nenhum conjunto salvo)")
            empty.setEnabled(False)

        for data in entries:
            label = set_display_label(data)
            action = sets_menu.addAction(label)
            action.setData(("set", data["path"]))

        # O menu deve nascer no ponto onde o usuário clicou.
        # Assim, ao abrir os submenus, o mouse permanece próximo
        # da região de trabalho em vez de saltar para o centro do canvas.
        if global_pos is None:
            global_pos = self.viewport().mapToGlobal(
                self.viewport().rect().center()
            )

        action = menu.exec(global_pos)

        if action is None:
            return

        payload = action.data()

        if not payload:
            return

        if payload[0] == "basic":
            self.insert_basic_shape(payload[1])
        elif payload[0] == "set":
            self.insert_library_set(payload[1])

    def insert_library_set(self, filename, drop_scene_pos=None):
        """
        Insere um conjunto salvo da biblioteca (ver
        library_manager.py). `drop_scene_pos`, se informado, é onde
        o conjunto deve cair — usado quando é arrastado e solto
        direto no canvas (ver dropEvent em ui/graphics_view.py e
        insert_basic_shape logo abaixo, que segue o mesmo padrão).
        """

        try:
            data = load_set(filename)
        except (OSError, ValueError, TypeError) as exc:
            QMessageBox.warning(
                self,
                "Biblioteca",
                f"Não foi possível abrir o conjunto:\n{exc}"
            )
            return

        center = (
            drop_scene_pos
            if drop_scene_pos is not None
            else self._last_mouse_scene_pos
            if self._last_mouse_scene_pos is not None
            else self.mapToScene(self.viewport().rect().center())
        )

        objects = []

        skipped = 0
        for item_data in data.get("objects", []):
            try:
                item_data = dict(item_data)
                item_data["x"] = center.x() + float(item_data.get("x", 0))
                item_data["y"] = center.y() + float(item_data.get("y", 0))

                # keep_id=False: inserir um conjunto da biblioteca cria
                # objetos novos — reaproveitar o UUID salvo faria todo
                # objeto inserido a partir do mesmo conjunto colidir.
                obj = create_object_from_dict(item_data, keep_id=False)
            except (TypeError, ValueError, KeyError, AttributeError):
                skipped += 1                    # objeto malformado no arquivo: ignora só ele
                continue
            if obj is not None:
                objects.append(obj)

        if skipped:
            QMessageBox.warning(
                self, "Biblioteca",
                f"{skipped} objeto(s) do conjunto estavam inválidos e foram ignorados."
            )

        if objects:
            self.undo_manager.push(
                AddObjectCommand(
                    self,
                    self.project.get_current_face(),
                    objects,
                    select=True,
                    text="Inserir conjunto"
                )
            )

            self.set_tool("select")

    def insert_basic_shape(self, path, drop_scene_pos=None):
        """
        Insere uma forma rápida salva em disco (ver
        shapes_manager.py). `path` é o caminho do arquivo .json da
        forma, do mesmo jeito que insert_library_set() recebe o
        caminho de um conjunto salvo.

        `drop_scene_pos`, se informado, é onde a forma deve cair —
        usado quando a forma é arrastada e solta direto no canvas
        (ver dropEvent em ui/graphics_view.py). Sem isso (duplo
        clique ou menu de contexto), cai na última posição
        conhecida do mouse sobre o canvas, ou no centro da view.
        """

        try:
            data = load_shape(path)
        except (OSError, ValueError, TypeError) as exc:
            QMessageBox.warning(
                self,
                "Formas rápidas",
                f"Não foi possível abrir a forma:\n{exc}"
            )
            return

        objects = data.get("objects") or []
        if not objects:
            return

        center = (
            drop_scene_pos
            if drop_scene_pos is not None
            else self._last_mouse_scene_pos
            if self._last_mouse_scene_pos is not None
            else self.mapToScene(self.viewport().rect().center())
        )

        item_data = dict(objects[0])
        item_data["x"] = center.x() + item_data.get("x", 0)
        item_data["y"] = center.y() + item_data.get("y", 0)

        # keep_id=False: mesma razão do insert_library_set() acima.
        obj = create_object_from_dict(item_data, keep_id=False)
        if obj is None:
            return

        self.undo_manager.push(
            AddObjectCommand(
                self,
                self.project.get_current_face(),
                obj,
                select=True,
                text="Inserir forma"
            )
        )

        # Depois de inserir uma forma rápida, entra imediatamente
        # no modo Selecionar. Assim o próximo arraste move a forma
        # recém-criada em vez de criar outra forma.
        self.set_tool("select")
