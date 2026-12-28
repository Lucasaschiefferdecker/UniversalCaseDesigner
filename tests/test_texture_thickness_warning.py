"""Texturização (0_43_0): aviso de espessura mínima (sem Qt)."""

from texture_engine.quality import thickness_warning


def test_no_warning_when_wall_has_room():
    assert thickness_warning(0.30, 0.5, wall_mm=2.0, min_thickness_mm=1.0) is None


def test_no_warning_without_depressions():
    assert thickness_warning(0.30, 0.0, wall_mm=1.0, min_thickness_mm=1.0) is None


def test_warning_when_depth_exceeds_allowed():
    text = thickness_warning(0.50, 0.4, wall_mm=1.2, min_thickness_mm=1.0)
    assert text and "0.20 mm" in text and "limitadas" in text


def test_warning_when_no_room_at_all():
    text = thickness_warning(0.30, 0.4, wall_mm=1.0, min_thickness_mm=6.0)
    assert text and "não serão feitas" in text


def test_invalid_values_give_no_warning():
    assert thickness_warning(None, 0.4, 1.0, 1.0) is None
    assert thickness_warning(0.3, 0.4, 0.0, 1.0) is None


def test_warning_boundary_equal_is_ok():
    assert thickness_warning(0.30, 0.4, wall_mm=1.3, min_thickness_mm=1.0) is None
