import math

from geometry.align import (
    align_items,
    distribute_items,
    ALIGN_LEFT,
    ALIGN_RIGHT,
    ALIGN_H_CENTER,
    ALIGN_TOP,
    ALIGN_BOTTOM,
    ALIGN_V_CENTER,
    DISTRIBUTE_HORIZONTAL,
    DISTRIBUTE_VERTICAL,
)


def close(a, b, tol=1e-9):
    return abs(a - b) < tol


# ------------------------------------------------------------
# align_items -- casos degenerados (0 ou 1 item)
# ------------------------------------------------------------

def test_align_with_zero_or_one_item_is_a_no_op():
    assert align_items([], ALIGN_LEFT) == []

    one = [(10.0, 20.0, 5.0, 5.0)]
    assert align_items(one, ALIGN_LEFT) == [(10.0, 20.0)]


# ------------------------------------------------------------
# align_items -- referência é a caixa envolvente do GRUPO, não o
# primeiro/último item selecionado
# ------------------------------------------------------------

def test_align_left_uses_group_bounding_box_not_selection_order():
    # três botões em alturas (y) diferentes -- exatamente o caso
    # relatado: precisam ficar todos na mesma "coluna" (mesmo X).
    items = [
        (30.0, 0.0, 5.0, 10.0),   # o mais à direita
        (10.0, 50.0, 5.0, 10.0),  # o mais à esquerda
        (20.0, 100.0, 5.0, 10.0),
    ]

    result = align_items(items, ALIGN_LEFT)

    # borda esquerda do grupo = min(10-5, 20-5, 30-5) = 5.0
    for (new_x, new_y), (orig_x, orig_y, hw, hh) in zip(result, items):
        assert close(new_x, 5.0 + hw)
        assert close(new_y, orig_y)  # eixo perpendicular não muda


def test_align_right_matches_rightmost_edge_of_group():
    items = [(0.0, 0.0, 5.0, 5.0), (100.0, 0.0, 10.0, 10.0), (50.0, 0.0, 2.0, 2.0)]
    result = align_items(items, ALIGN_RIGHT)
    max_right = 100.0 + 10.0  # 110.0
    for (new_x, _), (_, _, hw, _) in zip(result, items):
        assert close(new_x, max_right - hw)


def test_align_h_center_uses_midpoint_of_group_bounding_box():
    items = [(0.0, 0.0, 10.0, 10.0), (200.0, 0.0, 10.0, 10.0)]
    # borda esquerda = -10, borda direita = 210 -> centro = 100
    result = align_items(items, ALIGN_H_CENTER)
    for new_x, _ in result:
        assert close(new_x, 100.0)


def test_align_top_and_bottom_and_v_center():
    items = [(0.0, 0.0, 5.0, 5.0), (0.0, 40.0, 5.0, 15.0)]

    top = align_items(items, ALIGN_TOP)
    min_top = min(y - hh for _, y, _, hh in items)
    for (_, new_y), (_, _, _, hh) in zip(top, items):
        assert close(new_y, min_top + hh)

    bottom = align_items(items, ALIGN_BOTTOM)
    max_bottom = max(y + hh for _, y, _, hh in items)
    for (_, new_y), (_, _, _, hh) in zip(bottom, items):
        assert close(new_y, max_bottom - hh)

    v_center = align_items(items, ALIGN_V_CENTER)
    expected_center = (min_top + max_bottom) / 2.0
    for _, new_y in v_center:
        assert close(new_y, expected_center)


def test_align_does_not_change_the_perpendicular_axis():
    items = [(0.0, 12.5, 5.0, 5.0), (30.0, -7.0, 5.0, 5.0), (15.0, 3.3, 5.0, 5.0)]
    result = align_items(items, ALIGN_LEFT)
    for (_, new_y), (_, orig_y, _, _) in zip(result, items):
        assert close(new_y, orig_y)


def test_align_unknown_mode_raises():
    try:
        align_items([(0, 0, 1, 1), (1, 1, 1, 1)], "diagonal")
        assert False, "deveria ter levantado ValueError"
    except ValueError:
        pass


# ------------------------------------------------------------
# distribute_items -- casos degenerados (0, 1 ou 2 itens)
# ------------------------------------------------------------

def test_distribute_with_fewer_than_three_items_is_a_no_op():
    assert distribute_items([], DISTRIBUTE_HORIZONTAL) == []

    one = [(5.0, 5.0, 1.0, 1.0)]
    assert distribute_items(one, DISTRIBUTE_HORIZONTAL) == [(5.0, 5.0)]

    two = [(0.0, 0.0, 1.0, 1.0), (100.0, 0.0, 1.0, 1.0)]
    assert distribute_items(two, DISTRIBUTE_HORIZONTAL) == [(0.0, 0.0), (100.0, 0.0)]


# ------------------------------------------------------------
# distribute_items -- regressão direta do caso relatado: 3 botões
# de volume/power na Esquerda, precisam ficar igualmente espaçados
# ao longo da altura (Y)
# ------------------------------------------------------------

def test_distribute_vertical_keeps_extremes_fixed_and_spaces_the_middle_evenly():
    items = [
        (0.0, 0.0, 3.0, 3.0),     # extremo de cima -- fica fixo
        (0.0, 37.0, 3.0, 3.0),    # do meio -- vai ser reposicionado
        (0.0, 100.0, 3.0, 3.0),   # extremo de baixo -- fica fixo
    ]

    result = distribute_items(items, DISTRIBUTE_VERTICAL)

    # extremos inalterados
    assert result[0] == (0.0, 0.0)
    assert result[2] == (0.0, 100.0)

    # vão total = (100-3) - (0+3) = 94; menos os dois "meios raio"
    # dos extremos (3+3=6) já contabilizados na borda -> distância
    # entre bordas internas = 100-3 - (0+3) = 94; tamanho do item
    # do meio = 6; sobra 88 dividida em 2 vãos iguais = 44 cada.
    top_edge_of_first = 0.0 + 3.0
    gap = 44.0
    expected_middle_y = top_edge_of_first + gap + 3.0
    assert close(result[1][1], expected_middle_y)
    assert close(result[1][0], 0.0)  # X não muda numa distribuição vertical


def test_distribute_horizontal_produces_equal_gaps_for_any_item_count():
    items = [
        (0.0, 5.0, 2.0, 2.0),
        (10.0, 5.0, 1.0, 1.0),
        (40.0, 5.0, 4.0, 4.0),
        (100.0, 5.0, 2.0, 2.0),
    ]

    result = distribute_items(items, DISTRIBUTE_HORIZONTAL)

    order = sorted(range(len(items)), key=lambda i: items[i][0])
    gaps = []
    for a, b in zip(order, order[1:]):
        left_edge_b = result[b][0] - items[b][2]
        right_edge_a = result[a][0] + items[a][2]
        gaps.append(left_edge_b - right_edge_a)

    for g in gaps[1:]:
        assert close(g, gaps[0])

    # Y nunca muda numa distribuição horizontal
    for (new_x, new_y), (orig_x, orig_y, hw, hh) in zip(result, items):
        assert close(new_y, orig_y)


def test_distribute_allows_negative_gap_when_items_dont_fit():
    # três itens grandes demais para o espaço entre as extremidades
    items = [(0.0, 0.0, 20.0, 1.0), (50.0, 0.0, 20.0, 1.0), (100.0, 0.0, 20.0, 1.0)]
    result = distribute_items(items, DISTRIBUTE_HORIZONTAL)
    # não deve levantar exceção nem travar -- só reflete a
    # sobreposição de forma consistente (item do meio continua
    # exatamente entre os dois extremos)
    assert close(result[1][0], 50.0)


def test_distribute_unknown_axis_raises():
    items = [(0, 0, 1, 1), (1, 1, 1, 1), (2, 2, 1, 1)]
    try:
        distribute_items(items, "diagonal")
        assert False, "deveria ter levantado ValueError"
    except ValueError:
        pass


# ---- alinhar/distribuir em relação à base do aparelho (referência fixa)

from geometry.align import align_to_reference, distribute_within  # noqa: E402

BASE = (0.0, 0.0, 100.0, 200.0)   # left, top, right, bottom


def test_align_to_reference_edges_and_center():
    items = [(30.0, 40.0, 5.0, 10.0), (60.0, 150.0, 8.0, 4.0)]
    assert align_to_reference(items, BASE, "left") == [(5.0, 40.0), (8.0, 150.0)]
    assert align_to_reference(items, BASE, "right") == [(95.0, 40.0), (92.0, 150.0)]
    assert align_to_reference(items, BASE, "h_center") == [(50.0, 40.0), (50.0, 150.0)]
    assert align_to_reference(items, BASE, "top") == [(30.0, 10.0), (60.0, 4.0)]
    assert align_to_reference(items, BASE, "bottom") == [(30.0, 190.0), (60.0, 196.0)]
    assert align_to_reference(items, BASE, "v_center") == [(30.0, 100.0), (60.0, 100.0)]


def test_align_to_reference_works_with_a_single_item():
    assert align_to_reference([(10.0, 10.0, 2.0, 2.0)], BASE, "h_center") == [(50.0, 10.0)]


def test_distribute_within_equal_gaps_including_base_edges():
    # 3 itens de 10 de largura em 100: vãos = (100 - 30) / 4 = 17,5
    items = [(90.0, 10.0, 5.0, 5.0), (10.0, 20.0, 5.0, 5.0), (50.0, 30.0, 5.0, 5.0)]
    result = distribute_within(items, BASE, "horizontal")
    xs = sorted(x for x, _ in result)
    assert xs == [22.5, 50.0, 77.5]
    # ordem de entrada preservada, y intacto
    assert [y for _, y in result] == [10.0, 20.0, 30.0]
    assert result[1][0] == 22.5 and result[2][0] == 50.0 and result[0][0] == 77.5


def test_distribute_within_single_item_is_centered():
    assert distribute_within([(3.0, 7.0, 4.0, 4.0)], BASE, "vertical") == [(3.0, 100.0)]
