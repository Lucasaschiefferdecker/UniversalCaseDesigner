from ui.task_progress import ProgressEstimator, format_duration


def make():
    t = [0.0]
    return t, ProgressEstimator(clock=lambda: t[0])


def test_format_duration():
    assert format_duration(45) == "45 s"
    assert format_duration(80) == "1 min 20 s"
    assert format_duration(3900) == "1 h 05 min"


def test_no_eta_at_start_then_eta():
    t, e = make()
    assert e.eta_seconds() is None
    assert "Calculando" in e.eta_text()
    t[0] = 10; e.update(20, "a")
    assert e.eta_seconds() > 40                  # 0_28_42: 1ª estimativa pessimista (o linear daria 40 s), depois só desce


def test_percent_never_goes_back_and_reaches_done():
    t, e = make()
    t[0] = 5; e.update(40, "a")
    e.update(10, "b")
    assert e.percent == 40
    t[0] = 9; e.update(100, "fim")
    assert e.remaining_percent() == 0 and "Concluído" in e.eta_text()


def test_smooth_progress_moves_inside_stage_but_never_passes_next_milestone():
    t, e = make()
    t[0] = 25; e.update(70, "textura")
    seen = []
    for T in (30, 60, 120, 600):
        t[0] = T
        seen.append(e.smooth_percent())
    assert seen == sorted(seen)
    assert all(70 <= v < 91 for v in seen)
    assert 0 <= e.stage_fraction() < 1


def test_stalled_stage_stretches_only_itself_not_the_whole_estimate():
    t, e = make()
    t[0] = 25; e.update(70, "textura")
    t[0] = 26; a = e.raw_eta_seconds()
    t[0] = 400; b = e.raw_eta_seconds()
    assert b > 0
    assert b < a + 0.15 * 400                    # a etapa parada só soma ~12% do atraso; as seguintes não são infladas
    assert e.eta_seconds() > 0                   # e a barra nunca mostra "0 s" enquanto a tarefa não acabou
