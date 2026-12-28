"""
Mixin de alinhamento/distribuição de múltiplos itens selecionados
do GraphicsView.

Diferente do "snap" já existente (ui/graphics_view_selection.py):
aquele só ajuda a ENCOSTAR um objeto (ou um grupo inteiro, movido
em bloco) numa borda de outro objeto ENQUANTO você arrasta. Não
existia nenhuma forma de pegar vários itens JÁ soltos entre si (ex.:
três botões de volume, cada um numa altura diferente porque foram
posicionados um de cada vez) e arrumá-los de uma vez -- mesmo X,
mesmo Y, ou igualmente espaçados -- sem medir e arrastar cada um
manualmente.

A matemática pura mora em geometry/align.py (testada sem Qt em
tests/test_align.py); este mixin só extrai (x, y, half_width,
half_height) de cada item selecionado, chama uma função de lá, e
aplica o resultado através do mesmo comando de Desfazer/Refazer já
usado por outras alterações em lote
(commands.undo_commands.ChangeMultipleObjectsStateCommand) -- então
Ctrl+Z desfaz um alinhamento inteiro (todos os itens voltam de uma
vez) como uma única ação.

Extraído como mixin separado pelo mesmo motivo dos demais (ver
ui/graphics_view.py): manter GraphicsView de tamanho gerenciável,
uma responsabilidade por arquivo.
"""

from geometry.align import (
    align_items,
    align_to_reference,
    distribute_items,
    distribute_within,
)

from commands.undo_commands import (
    capture_state,
    states_differ,
    ChangeMultipleObjectsStateCommand,
)


ALIGN_ACTION_LABELS = {
    "left": "Alinhar à esquerda",
    "right": "Alinhar à direita",
    "h_center": "Centralizar horizontalmente",
    "top": "Alinhar ao topo",
    "bottom": "Alinhar embaixo",
    "v_center": "Centralizar verticalmente",
}

DISTRIBUTE_ACTION_LABELS = {
    "horizontal": "Distribuir horizontalmente",
    "vertical": "Distribuir verticalmente",
}


def _half_extents(item):
    """
    Metade da largura/altura da caixa envolvente de um item, na
    MESMA convenção de geometry/align.py (item.x/item.y já são o
    centro -- ver objects/base_item.py).

    Funciona para RectangleItem (largura/altura) e CircleItem
    (raio -- caixa envolvente quadrada, raio nos dois eixos). Um
    tipo de item futuro sem nenhum dos dois cai em (0.0, 0.0): ele
    ainda participa do alinhamento pela própria posição (x, y), só
    não contribui com nenhuma folga de tamanho.
    """

    if hasattr(item, "radius"):
        return item.radius, item.radius

    if hasattr(item, "width") and hasattr(item, "height"):
        return item.width / 2.0, item.height / 2.0

    return 0.0, 0.0


class AlignMixin:

    def _alignable_selection(self):
        """
        Mesma filtragem usada por delete_selected/copy_selected
        (ui/graphics_view_clipboard.py): a imagem de referência
        nunca entra, só objetos de verdade do projeto.
        """

        return [
            obj for obj in self.selected_items
            if obj != self.image_item
        ]

    def _base_reference(self):
        """
        Caixa (left, top, right, bottom) da base do aparelho SE ela estiver
        selecionada como referência (Shift + clique na base); senão None.
        A base nunca é movida: só serve de régua.
        """

        rect = getattr(self, "device_guide_rect", None)
        if not getattr(self, "device_base_selected", False) or rect is None:
            return None

        return (rect.left(), rect.top(), rect.right(), rect.bottom())

    def can_align(self):
        """Há seleção suficiente para alinhar? (2+ objetos, ou 1+ objeto com a base)"""

        count = len(self._alignable_selection())
        return count >= (1 if self._base_reference() is not None else 2)

    def can_distribute(self):
        """Há seleção suficiente para distribuir? (3+ objetos, ou 1+ objeto com a base)"""

        count = len(self._alignable_selection())
        return count >= (1 if self._base_reference() is not None else 3)

    def align_selected(self, mode):
        """
        Alinha os itens atualmente selecionados pelo modo pedido
        (ver geometry.align.ALIGN_MODES).

        - Sem a base na seleção: precisa de pelo menos 2 itens, alinhados
          entre si (caixa do grupo).
        - Com a base selecionada (Shift + clique nela): 1 item já basta; os
          itens são alinhados/centralizados em relação à BASE, que não se move.

        Sem seleção suficiente não faz nada e devolve False (para a UI avisar).
        """

        if not self.can_align():
            return False

        objects = self._alignable_selection()
        items = [(obj.x, obj.y, *_half_extents(obj)) for obj in objects]
        reference = self._base_reference()

        if reference is not None:
            new_positions = align_to_reference(items, reference, mode)
        else:
            new_positions = align_items(items, mode)

        self._apply_new_positions(objects, new_positions, ALIGN_ACTION_LABELS.get(mode, "Alinhar"))
        return True

    def distribute_selected(self, axis):
        """
        Distribui os itens selecionados com espaçamento igual ao longo do
        eixo pedido ("horizontal" ou "vertical").

        - Sem a base: precisa de 3+ itens (extremos ficam onde estão).
        - Com a base selecionada: 1+ itens; os vãos ficam iguais entre as
          bordas da base e os itens.

        Sem seleção suficiente não faz nada e devolve False.
        """

        if not self.can_distribute():
            return False

        objects = self._alignable_selection()
        items = [(obj.x, obj.y, *_half_extents(obj)) for obj in objects]
        reference = self._base_reference()

        if reference is not None:
            new_positions = distribute_within(items, reference, axis)
        else:
            new_positions = distribute_items(items, axis)

        self._apply_new_positions(objects, new_positions, DISTRIBUTE_ACTION_LABELS.get(axis, "Distribuir"))
        return True

    def add_align_menu(self, menu):
        """
        Acrescenta o submenu "Alinhar / Distribuir" ao menu de contexto
        (botão direito). Devolve {QAction: função} para o chamador executar
        a escolhida. Itens ficam desabilitados quando a seleção não basta.
        """

        submenu = menu.addMenu("Alinhar / Distribuir")
        handlers = {}
        can_align = self.can_align()
        can_distribute = self.can_distribute()

        align_entries = (
            ("left", "Alinhar à esquerda"),
            ("h_center", "Centralizar horizontalmente"),
            ("right", "Alinhar à direita"),
            (None, None),
            ("top", "Alinhar ao topo"),
            ("v_center", "Centralizar verticalmente"),
            ("bottom", "Alinhar embaixo"),
        )
        for mode, label in align_entries:
            if mode is None:
                submenu.addSeparator()
                continue
            action = submenu.addAction(label)
            action.setEnabled(can_align)
            handlers[action] = lambda m=mode: self.align_selected(m)

        submenu.addSeparator()
        for axis, label in (
            ("horizontal", "Distribuir horizontalmente"),
            ("vertical", "Distribuir verticalmente"),
        ):
            action = submenu.addAction(label)
            action.setEnabled(can_distribute)
            handlers[action] = lambda a=axis: self.distribute_selected(a)

        if self._base_reference() is None:
            hint = submenu.addAction("Dica: Shift + clique na base usa a base como referência")
            hint.setEnabled(False)
        else:
            hint = submenu.addAction("Referência: base do aparelho (não é movida)")
            hint.setEnabled(False)

        return handlers

    def _apply_new_positions(self, objects, new_positions, text):
        old_states = [capture_state(obj) for obj in objects]

        new_states = []
        for obj, (new_x, new_y), old_state in zip(objects, new_positions, old_states):
            new_state = dict(old_state)
            new_state["x"] = new_x
            new_state["y"] = new_y
            new_states.append(new_state)

        if not any(states_differ(a, b) for a, b in zip(old_states, new_states)):
            # Já estavam alinhados/distribuídos -- nada a fazer, e
            # nada a empilhar no Desfazer/Refazer (evita uma ação
            # "fantasma" que não desfaz coisa nenhuma).
            return

        command = ChangeMultipleObjectsStateCommand(
            objects, old_states, new_states, text=text
        )

        self.undo_manager.push(command)
