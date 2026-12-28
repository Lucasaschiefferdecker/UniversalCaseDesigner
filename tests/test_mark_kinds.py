"""Item 11: máscara dos tipos de destaque (vermelho/amarelo = espessura, azul = saliências)."""

from geometry.paint_field import mark_kind_mask


def test_mask_all_on_by_default():
    assert mark_kind_mask() == (1.0, 1.0, 1.0)


def test_mask_hides_red_and_yellow_together():
    assert mark_kind_mask(show_red=False, show_blue=True) == (0.0, 0.0, 1.0)


def test_mask_hides_only_blue():
    assert mark_kind_mask(show_red=True, show_blue=False) == (1.0, 1.0, 0.0)


def test_mask_all_off():
    assert mark_kind_mask(False, False) == (0.0, 0.0, 0.0)
