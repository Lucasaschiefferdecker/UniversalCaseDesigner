from PySide6.QtCore import Signal

from library_manager import (
    list_sets,
    rename_set,
    delete_set,
    restore_default_sets,
    set_display_label,
    LIBRARY_DRAG_MIME_TYPE
)

from ui.draggable_library_panel import DraggableLibraryPanel


class LibraryPanel(DraggableLibraryPanel):
    """
    Aba "Conjuntos salvos": biblioteca de conjuntos de objetos
    reutilizáveis, salvos anteriormente pelo usuário. Separada da
    aba de Formas rápidas porque é um assunto diferente (biblioteca
    de conteúdo salvo, não ferramentas fixas de inserção).

    Toda a mecânica de lista/drag/menu de contexto/diálogos é
    herdada de DraggableLibraryPanel (ver
    ui/draggable_library_panel.py) — aqui só ficam as
    particularidades desta aba: a tag opcional ao lado do nome, e
    as três operações de dados vindas de library_manager.py.
    """

    library_set_requested = Signal(str)

    PANEL_TITLE = "Conjuntos salvos"
    REFRESH_BUTTON_LABEL = "Atualizar biblioteca"
    MIME_TYPE = LIBRARY_DRAG_MIME_TYPE
    DIALOG_TITLE = "Biblioteca"
    NOUN = "conjunto"
    NOUN_WITH_ARTICLE = "o conjunto"

    LIST_TOOLTIP = (
        "Duplo clique para inserir no centro do canvas.\n"
        "Arraste um item direto para o canvas para inserir "
        "no lugar exato onde soltar.\n"
        "Clique com o botão direito para mais opções."
    )

    def list_items(self):
        return list_sets()

    def item_label(self, data):
        return set_display_label(data)

    def do_rename(self, path, new_name):
        rename_set(path, new_name)

    def do_delete(self, path):
        delete_set(path)

    def do_restore(self):
        return restore_default_sets()

    def emit_request(self, path):
        self.library_set_requested.emit(path)

    # Alias com o nome que o resto do app já espera (ver
    # ui/editor_page.py), pra não precisar mexer em quem já chama
    # refresh_library() diretamente.
    def refresh_library(self):
        self.refresh()
