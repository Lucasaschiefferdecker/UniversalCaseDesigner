from PySide6.QtCore import Signal

from shapes_manager import (
    list_shapes,
    rename_shape,
    delete_shape,
    restore_default_shapes,
    shape_display_label,
    SHAPE_DRAG_MIME_TYPE
)

from ui.draggable_library_panel import DraggableLibraryPanel


class ShapesPanel(DraggableLibraryPanel):
    """
    Aba "Formas rápidas": lista de formas individuais (câmera,
    botões, conectores etc.) para inserir rapidamente na face
    atual. Cada forma é salva em disco (ver shapes_manager.py) e
    pode ser inserida, renomeada e excluída diretamente por aqui,
    do mesmo jeito que um conjunto salvo (ver LibraryPanel) — a
    diferença é que uma forma rápida sempre representa um único
    elemento, nunca um grupo. Novas formas são criadas a partir do
    canvas (menu de contexto -> "Salvar como forma rápida...").

    Vive em sua própria aba, separada da biblioteca de conjuntos
    salvos, porque continua sendo um assunto diferente (formas
    soltas de inserção rápida, não grupos reutilizáveis).

    Toda a mecânica de lista/drag/menu de contexto/diálogos é
    herdada de DraggableLibraryPanel (ver
    ui/draggable_library_panel.py) — aqui só ficam as
    particularidades desta aba: o ícone do papel funcional na frente
    do nome, e as três operações de dados vindas de
    shapes_manager.py.
    """

    basic_shape_requested = Signal(str)

    PANEL_TITLE = "Formas rápidas"
    REFRESH_BUTTON_LABEL = "Atualizar formas"
    MIME_TYPE = SHAPE_DRAG_MIME_TYPE
    DIALOG_TITLE = "Formas rápidas"
    NOUN = "forma rápida"
    NOUN_WITH_ARTICLE = "a forma"

    LIST_TOOLTIP = (
        "Duplo clique para inserir no centro do canvas.\n"
        "Arraste um item direto para o canvas para inserir "
        "no lugar exato onde soltar.\n"
        "Clique com o botão direito para mais opções.\n"
        "Para criar uma forma nova, selecione um objeto no "
        "canvas e use \"Salvar como forma rápida...\"."
    )

    def list_items(self):
        return list_shapes()

    def item_label(self, data):
        return shape_display_label(data)

    def do_rename(self, path, new_name):
        rename_shape(path, new_name)

    def do_delete(self, path):
        delete_shape(path)

    def do_restore(self):
        return restore_default_shapes()

    def emit_request(self, path):
        self.basic_shape_requested.emit(path)

    # Aliases com o nome que o resto do app já espera (ver
    # ui/editor_page.py), pra não precisar mexer em quem já chama
    # refresh_shapes() diretamente.
    def refresh_shapes(self):
        self.refresh()
