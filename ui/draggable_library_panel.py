from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QMenu,
    QInputDialog,
    QMessageBox,
    QAbstractItemView
)

from PySide6.QtCore import Qt

from ui.styles import (
    PANEL_MARGINS,
    PANEL_SPACING
)


class DraggableListWidget(QListWidget):
    """
    QListWidget especializada só para poder arrastar um item da
    lista direto pro canvas.

    Por padrão, o mimeData() de um QListWidget serializa a lista
    inteira de itens/roles num formato interno do Qt (usado para
    reordenar itens de uma lista pra outra), o que o canvas não tem
    como interpretar. Aqui a gente sobrescreve mimeData() pra
    colocar só o que interessa — o caminho do arquivo .json do item
    (guardado no papel `path_role`) — num formato MIME próprio
    (`mime_type`) que o GraphicsView reconhece em
    dragEnterEvent/dropEvent (ver ui/graphics_view.py).

    `mime_type` e `path_role` vêm de fora (ver
    DraggableLibraryPanel.MIME_TYPE / _PATH_ROLE) porque essa
    mesma classe serve tanto pra Formas rápidas quanto pra
    Conjuntos salvos — só o formato MIME muda entre as duas.
    """

    def __init__(self, mime_type, path_role):
        super().__init__()
        self._mime_type = mime_type
        self._path_role = path_role

    def mimeData(self, items):

        mime = super().mimeData(items)

        if items:

            path = items[0].data(self._path_role)

            if path:

                mime.setData(
                    self._mime_type,
                    str(path).encode("utf-8")
                )

        return mime


class DraggableLibraryPanel(QWidget):
    """
    Base comum das abas "Formas rápidas" (ShapesPanel) e "Conjuntos
    salvos" (LibraryPanel): as duas listam itens salvos em disco que
    podem ser inseridos no canvas por duplo clique, menu de contexto
    ou arrastar-e-soltar, e renomeados/excluídos direto pela lista.

    Isso era escrito duas vezes, quase idêntico, em ui/shapes_panel.py
    e ui/library_panel.py — inclusive o mecanismo de drag-and-drop
    teve que ser copiado manualmente de um pro outro. Ficou aqui uma
    vez só; cada aba agora é uma subclasse pequena que só define o
    que realmente muda entre as duas (textos, formato MIME do drag,
    e as três operações de dados: listar/renomear/excluir).

    O que uma subclasse precisa fazer:

    - Definir os atributos de classe PANEL_TITLE, LIST_TOOLTIP,
      REFRESH_BUTTON_LABEL, MIME_TYPE, DIALOG_TITLE, NOUN (ex.:
      "forma rápida") e NOUN_WITH_ARTICLE (ex.: "a forma").
    - Declarar seu próprio Signal(str) (nome esperado por quem
      conecta o painel, ex.: ui/editor_page.py) e sobrescrever
      `emit_request()` pra emiti-lo.
    - Implementar `list_items()`, `do_rename()` e `do_delete()`
      chamando as funções do módulo de dados correspondente
      (shapes_manager.py ou library_manager.py).
    - Opcionalmente sobrescrever `item_label()`/`item_name()` se o
      texto exibido na lista precisar de algo a mais (ícone, tag
      etc.) além do nome puro do item.
    - Expor um método `refresh()` com o nome que o resto do app já
      espera (ex.: `refresh_shapes`/`refresh_library`) — normalmente
      só um alias de uma linha pro `refresh()` daqui, pra não
      precisar mexer em quem já chama esse nome.
    """

    # Papel de dado (Qt.UserRole) usado no QListWidgetItem para
    # guardar o caminho do arquivo .json do item.
    _PATH_ROLE = 0x0100

    # Papel de dado usado para guardar o nome "puro" do item (sem
    # ícone/tag na frente), pra preencher a caixa de renomear e as
    # mensagens de confirmação sem precisar desmontar o texto
    # exibido na lista.
    _NAME_ROLE = 0x0101

    # --- toda subclasse define isto ---
    PANEL_TITLE = ""
    LIST_TOOLTIP = ""
    REFRESH_BUTTON_LABEL = ""
    MIME_TYPE = ""
    DIALOG_TITLE = ""
    NOUN = ""                # ex.: "forma rápida" / "conjunto"
    NOUN_WITH_ARTICLE = ""   # ex.: "a forma" / "o conjunto"

    def __init__(self):
        super().__init__()

        # Largura inicial sugerida (não é mais um limite fixo: o
        # usuário pode redimensionar a aba livremente arrastando
        # sua borda, já que agora ela vive dentro de um QDockWidget).
        self.setMinimumWidth(140)
        self.resize(200, self.height())

        layout = QVBoxLayout(self)
        layout.setContentsMargins(*PANEL_MARGINS)
        layout.setSpacing(PANEL_SPACING)

        # O nome da aba (PANEL_TITLE) aparece só na barra do dock; não
        # repetir aqui dentro.

        self.list_widget = DraggableListWidget(
            self.MIME_TYPE,
            self._PATH_ROLE
        )
        self.list_widget.setToolTip(self.LIST_TOOLTIP)
        layout.addWidget(self.list_widget, 1)

        # Habilita arrastar um item da lista pra fora (o canvas é
        # quem decide, em dragEnterEvent/dropEvent, se aceita o
        # MIME_TYPE desta aba — ver DraggableListWidget acima).
        # DragOnly porque essa lista não recebe drops de volta, só
        # envia.
        self.list_widget.setDragEnabled(True)
        self.list_widget.setDragDropMode(
            QAbstractItemView.DragOnly
        )

        self.list_widget.itemDoubleClicked.connect(
            self.insert_item
        )

        # Menu de contexto (botão direito): inserir, renomear e
        # excluir um item diretamente pela lista, sem precisar
        # editar nenhum arquivo ou código.
        self.list_widget.setContextMenuPolicy(
            Qt.CustomContextMenu
        )
        self.list_widget.customContextMenuRequested.connect(
            self.show_context_menu
        )

        refresh_button = QPushButton(self.REFRESH_BUTTON_LABEL)
        refresh_button.setToolTip(
            "Relê a pasta e atualiza a lista (use se alterou arquivos "
            "por fora do programa)."
        )
        refresh_button.clicked.connect(self.refresh)
        layout.addWidget(refresh_button)

        restore_button = QPushButton("Restaurar padrões")
        restore_button.setToolTip(
            "Traz de volta os itens que vêm com o programa e que você "
            "excluiu ou renomeou. Os seus itens não são alterados."
        )
        restore_button.clicked.connect(self.restore_default_items)
        layout.addWidget(restore_button)

        self.refresh()

    # ==================================================
    # GANCHOS QUE CADA SUBCLASSE IMPLEMENTA
    # ==================================================

    def list_items(self):
        """Lista de dicts com pelo menos "name" e "path"."""
        raise NotImplementedError

    def item_label(self, data):
        """Texto exibido na lista para um item."""
        return data["name"]

    def item_name(self, data):
        """Nome "puro" do item, guardado em _NAME_ROLE."""
        return data["name"]

    def do_rename(self, path, new_name):
        raise NotImplementedError

    def do_delete(self, path):
        raise NotImplementedError

    def emit_request(self, path):
        raise NotImplementedError

    def do_restore(self):
        """Repõe os itens padrão e devolve quantos voltaram."""
        raise NotImplementedError

    # ==================================================
    # MECÂNICA COMUM (lista / inserir / menu de contexto)
    # ==================================================

    def refresh(self):

        self.list_widget.clear()

        for data in self.list_items():

            item = QListWidgetItem(self.item_label(data))
            item.setData(self._PATH_ROLE, data["path"])
            item.setData(self._NAME_ROLE, self.item_name(data))
            self.list_widget.addItem(item)

    def restore_default_items(self):

        try:
            restored = self.do_restore()
        except OSError as exc:
            QMessageBox.warning(
                self,
                self.DIALOG_TITLE,
                f"Não foi possível restaurar os padrões:\n{exc}"
            )
            return

        self.refresh()

        QMessageBox.information(
            self,
            self.DIALOG_TITLE,
            f"Itens padrão restaurados: {restored}."
            if restored else
            "Todos os itens padrão já estão na lista."
        )

    def insert_item(self, item):
        path = item.data(self._PATH_ROLE)
        if path:
            self.emit_request(path)

    def show_context_menu(self, pos):

        item = self.list_widget.itemAt(pos)

        if item is None:
            return

        menu = QMenu(self)

        insert_action = menu.addAction("Inserir no canvas")
        menu.addSeparator()
        rename_action = menu.addAction("Renomear...")
        delete_action = menu.addAction("Excluir")

        action = menu.exec(
            self.list_widget.viewport().mapToGlobal(pos)
        )

        if action == insert_action:
            self.insert_item(item)
        elif action == rename_action:
            self.rename_item(item)
        elif action == delete_action:
            self.delete_item(item)

    def rename_item(self, item):

        path = item.data(self._PATH_ROLE)
        if not path:
            return

        current_name = item.data(self._NAME_ROLE) or item.text()

        new_name, ok = QInputDialog.getText(
            self,
            f"Renomear {self.NOUN}",
            "Novo nome:",
            text=current_name
        )

        if not ok or not new_name.strip():
            return

        try:
            self.do_rename(path, new_name.strip())
        except (OSError, ValueError, TypeError) as exc:
            QMessageBox.warning(
                self,
                self.DIALOG_TITLE,
                "Não foi possível renomear "
                f"{self.NOUN_WITH_ARTICLE}:\n{exc}"
            )
            return

        self.refresh()

    def delete_item(self, item):

        path = item.data(self._PATH_ROLE)
        if not path:
            return

        current_name = item.data(self._NAME_ROLE) or item.text()

        resposta = QMessageBox.question(
            self,
            f"Excluir {self.NOUN}",
            f'Excluir {self.NOUN_WITH_ARTICLE} "{current_name}"?\n'
            "Essa ação não pode ser desfeita (só os itens que vêm com o "
            "programa voltam em \"Restaurar padrões\").",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No
        )

        if resposta != QMessageBox.Yes:
            return

        try:
            self.do_delete(path)
        except OSError as exc:
            QMessageBox.warning(
                self,
                self.DIALOG_TITLE,
                "Não foi possível excluir "
                f"{self.NOUN_WITH_ARTICLE}:\n{exc}"
            )
            return

        self.refresh()
