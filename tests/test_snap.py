from geometry.snap import snap_mm

def test_snap_precision():
    assert snap_mm(12.44, 0.5) == 12.5
    assert snap_mm(-8.24, 0.1) == -8.2


from geometry.snap import item_rect, rect_anchors, pick_axis_snap


def test_item_rect_is_exact_geometry():
    assert item_rect(10, 20, 4, 6) == (6, 14, 14, 26)
    assert rect_anchors(6, 14) == (6, 10.0, 14)


def test_pick_closest_within_threshold():
    cands = [(0.0, "object-left"), (10.0, "object-right")]
    assert pick_axis_snap([2.0], cands, 3.0) == (-2.0, 0.0, "object-left")
    assert pick_axis_snap([5.0], cands, 3.0) is None


def test_tie_prefers_object_over_canvas():
    cands = [(5.0, "canvas-center"), (5.0, "object-left")]
    assert pick_axis_snap([4.0], cands, 3.0)[2] == "object-left"


def test_any_anchor_can_snap():
    cands = [(100.0, "device-right")]
    # o centro está longe, mas a borda direita do item está a 1 da linha
    assert pick_axis_snap([80.0, 90.0, 99.0], cands, 3.0) == (1.0, 100.0, "device-right")


def test_hysteresis_holds_then_releases():
    cands = [(0.0, "object-center")]
    # fora da entrada (3), dentro da saída (4.5): segura
    assert pick_axis_snap([4.0], cands, 3.0) is None
    assert pick_axis_snap([4.0], cands, 3.0, sticky_target=0.0) == (-4.0, 0.0, "object-center")
    # além da saída: solta
    assert pick_axis_snap([5.0], cands, 3.0, sticky_target=0.0) is None


def test_hysteresis_does_not_block_much_closer_line():
    cands = [(0.0, "object-left"), (10.0, "object-right")]
    assert pick_axis_snap([9.9], cands, 3.0, sticky_target=0.0)[1] == 10.0
