"""
Matemática pura (sem Qt) de alinhamento e distribuição de um
GRUPO de itens no canvas 2D do editor.

Por que este módulo existe separado: o editor já tinha um "snap"
(geometry/snap.py + ui/graphics_view_selection.py) que arrasta um
objeto (ou um grupo inteiro, movido em bloco) até encostar numa
borda de outro objeto -- útil para posicionar UM item de cada vez,
mas não serve para arrumar vários itens JÁ soltos entre si (ex.:
três botões de volume, cada um puxado a mão para uma altura
diferente): não há como, arrastando, deixá-los com o mesmo X ou
igualmente espaçados sem medir manualmente cada um.

Cada item é representado como uma tupla (x, y, half_width,
half_height):

- x, y = o CENTRO do item -- mesma convenção usada por
  objects/base_item.py (self.x/self.y NUNCA são um canto; ver
  RectangleItem, que desenha a partir de (-w/2, -h/2), e
  CircleItem, que desenha a partir de (-r, -r)).
- half_width, half_height = metade da largura/altura da caixa
  envolvente do item (para um círculo, ambos valem o raio).

Este módulo não sabe nada de QGraphicsItem/BaseItem de propósito,
para ficar testável sem PySide6 (ver tests/test_align.py). O mixin
de UI (ui/graphics_view_align.py) só extrai essas tuplas de cada
item selecionado, chama uma função daqui, e aplica os novos x/y de
volta através do sistema de Desfazer/Refazer já existente
(commands/undo_commands.ChangeMultipleObjectsStateCommand).
"""

ALIGN_LEFT = "left"
ALIGN_RIGHT = "right"
ALIGN_H_CENTER = "h_center"
ALIGN_TOP = "top"
ALIGN_BOTTOM = "bottom"
ALIGN_V_CENTER = "v_center"

ALIGN_MODES = (
    ALIGN_LEFT,
    ALIGN_RIGHT,
    ALIGN_H_CENTER,
    ALIGN_TOP,
    ALIGN_BOTTOM,
    ALIGN_V_CENTER,
)

DISTRIBUTE_HORIZONTAL = "horizontal"
DISTRIBUTE_VERTICAL = "vertical"

DISTRIBUTE_AXES = (DISTRIBUTE_HORIZONTAL, DISTRIBUTE_VERTICAL)


def _group_bounds(items):
    """(min_left, max_right, min_top, max_bottom) do grupo inteiro."""

    lefts = [x - hw for x, y, hw, hh in items]
    rights = [x + hw for x, y, hw, hh in items]
    tops = [y - hh for x, y, hw, hh in items]
    bottoms = [y + hh for x, y, hw, hh in items]

    return min(lefts), max(rights), min(tops), max(bottoms)


def align_items(items, mode):
    """
    Recebe uma lista de (x, y, half_width, half_height) e devolve
    uma NOVA lista de (x, y) -- na MESMA ordem de entrada, e só a
    posição muda, nunca o tamanho.

    A referência é a caixa envolvente do GRUPO INTEIRO (borda mais
    à esquerda/direita/topo/baixo entre todos os itens, ou o centro
    dela), nunca o primeiro ou o último item selecionado -- assim o
    resultado não depende da ordem em que os itens foram
    selecionados/clicados.

    Precisa de pelo menos 2 itens: com 0 ou 1, não há nada em
    relação ao que alinhar -- devolve as posições originais sem
    alteração.
    """

    if len(items) < 2:
        return [(x, y) for x, y, hw, hh in items]

    if mode not in ALIGN_MODES:
        raise ValueError(f"Modo de alinhamento desconhecido: {mode!r}")

    min_left, max_right, min_top, max_bottom = _group_bounds(items)
    h_center = (min_left + max_right) / 2.0
    v_center = (min_top + max_bottom) / 2.0

    result = []

    for x, y, hw, hh in items:
        new_x, new_y = x, y

        if mode == ALIGN_LEFT:
            new_x = min_left + hw
        elif mode == ALIGN_RIGHT:
            new_x = max_right - hw
        elif mode == ALIGN_H_CENTER:
            new_x = h_center
        elif mode == ALIGN_TOP:
            new_y = min_top + hh
        elif mode == ALIGN_BOTTOM:
            new_y = max_bottom - hh
        elif mode == ALIGN_V_CENTER:
            new_y = v_center

        result.append((new_x, new_y))

    return result


def distribute_items(items, axis):
    """
    Recebe uma lista de (x, y, half_width, half_height) e devolve
    uma NOVA lista de (x, y) -- na MESMA ordem de entrada -- com
    espaçamento IGUAL (borda a borda) entre os itens ao longo do
    eixo pedido, exatamente como "Distribuir espaçamento" no
    Figma/Illustrator:

    1. Ordena os itens pela posição nesse eixo.
    2. Mantém os dois itens das EXTREMIDADES (o primeiro e o
       último da ordenação) exatamente onde já estão -- eles
       definem o espaço total disponível.
    3. Reparte o espaço que sobra (espaço total menos a soma dos
       tamanhos de todo mundo) em partes iguais entre todos os
       "vãos", e posiciona cada item do meio um após o outro.

    Precisa de pelo menos 3 itens: com 0, 1 ou 2, não existe nenhum
    item "do meio" para reposicionar -- devolve as posições
    originais sem alteração. O espaçamento pode dar negativo (itens
    sobrepostos) se a soma dos tamanhos for maior que o espaço
    disponível entre as extremidades -- o resultado continua
    consistente (mesma sobreposição para todos os vãos), só não tem
    como evitar a sobreposição em si.
    """

    if len(items) < 3:
        return [(x, y) for x, y, hw, hh in items]

    if axis == DISTRIBUTE_HORIZONTAL:
        pos_index, half_index = 0, 2
    elif axis == DISTRIBUTE_VERTICAL:
        pos_index, half_index = 1, 3
    else:
        raise ValueError(f"Eixo de distribuição desconhecido: {axis!r}")

    order = sorted(range(len(items)), key=lambda i: items[i][pos_index])

    first_i, last_i = order[0], order[-1]

    span_start = items[first_i][pos_index] - items[first_i][half_index]
    span_end = items[last_i][pos_index] + items[last_i][half_index]

    total_size = sum(items[i][half_index] * 2.0 for i in order)
    gap_count = len(order) - 1
    gap = ((span_end - span_start) - total_size) / gap_count

    result = [None] * len(items)
    result[first_i] = (items[first_i][0], items[first_i][1])
    result[last_i] = (items[last_i][0], items[last_i][1])

    cursor = span_start + items[first_i][half_index] * 2.0 + gap

    for i in order[1:-1]:
        half = items[i][half_index]
        center = cursor + half

        x, y, hw, hh = items[i]
        result[i] = (center, y) if axis == DISTRIBUTE_HORIZONTAL else (x, center)

        cursor = center + half + gap

    return result


# ==========================================================
# Alinhar / distribuir EM RELAÇÃO A UMA REFERÊNCIA FIXA (a base do aparelho)
# ==========================================================
#
# A base do aparelho pode entrar na seleção só como REFERÊNCIA: ela nunca se
# move. Os itens são alinhados às bordas/ao centro dela, e a distribuição
# reparte o espaço livre DENTRO dela (vãos iguais entre as bordas da base e
# os itens). A referência é uma tupla (left, top, right, bottom).


def align_to_reference(items, ref, mode):
    """
    items: lista de (x, y, half_width, half_height); ref: (left, top, right, bottom).
    Devolve uma NOVA lista de (x, y) na mesma ordem; só a posição muda.
    Funciona com 1 item ou mais (a referência é a própria base).
    """

    if mode not in ALIGN_MODES:
        raise ValueError(f"Modo de alinhamento desconhecido: {mode!r}")

    ref_left, ref_top, ref_right, ref_bottom = ref
    h_center = (ref_left + ref_right) / 2.0
    v_center = (ref_top + ref_bottom) / 2.0

    result = []

    for x, y, hw, hh in items:
        new_x, new_y = x, y

        if mode == ALIGN_LEFT:
            new_x = ref_left + hw
        elif mode == ALIGN_RIGHT:
            new_x = ref_right - hw
        elif mode == ALIGN_H_CENTER:
            new_x = h_center
        elif mode == ALIGN_TOP:
            new_y = ref_top + hh
        elif mode == ALIGN_BOTTOM:
            new_y = ref_bottom - hh
        elif mode == ALIGN_V_CENTER:
            new_y = v_center

        result.append((new_x, new_y))

    return result


def distribute_within(items, ref, axis):
    """
    Distribui os itens com vãos IGUAIS entre si e entre as bordas da
    referência (n itens => n + 1 vãos). Devolve uma NOVA lista de (x, y) na
    mesma ordem de entrada. Com 1 item, ele fica centralizado no eixo.
    """

    if axis == DISTRIBUTE_HORIZONTAL:
        pos_index, half_index = 0, 2
        span_start, span_end = ref[0], ref[2]
    elif axis == DISTRIBUTE_VERTICAL:
        pos_index, half_index = 1, 3
        span_start, span_end = ref[1], ref[3]
    else:
        raise ValueError(f"Eixo de distribuição desconhecido: {axis!r}")

    if not items:
        return []

    order = sorted(range(len(items)), key=lambda i: items[i][pos_index])
    total_size = sum(items[i][half_index] * 2.0 for i in order)
    gap = ((span_end - span_start) - total_size) / (len(order) + 1)

    result = [None] * len(items)
    cursor = span_start + gap

    for i in order:
        half = items[i][half_index]
        center = cursor + half
        x, y, _hw, _hh = items[i]
        result[i] = (center, y) if axis == DISTRIBUTE_HORIZONTAL else (x, center)
        cursor = center + half + gap

    return result
