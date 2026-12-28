"""0_28_40: barra de progresso - tempo restante aprendido, plano de etapas da capinha e progresso interno da textura."""
import numpy as np

from ui.task_progress import KNOTS, ProgressEstimator, ProgressHistory


def make(history=None, key=None):
    t = [0.0]
    return t, ProgressEstimator(clock=lambda: t[0], history_key=key, history=history)


def _run(t, e, plan):
    """plan: [(segundos_ate_aqui, percentual)] - reproduz uma execução."""
    for sec, pct in plan:
        t[0] = sec
        e.update(pct, "etapa %d" % pct)


# execução típica: etapas rápidas no começo e a texturização (20% -> 80%) levando ~90% do tempo
SHAPE = [(2, 5), (4, 10), (6, 20), (30, 40), (60, 60), (95, 80), (100, 95), (102, 99)]


def test_without_history_first_estimate_is_pessimistic_and_never_below_the_stall_bound():
    t, e = make()
    _run(t, e, [(6, 20)])
    assert e.eta_seconds() > 24.0                      # 0_28_42: o linear daria 24 s; a 1ª estimativa é mais alta
    t[0] = 200                                          # parado: o tempo restante nunca cai a zero nem some
    assert e.eta_seconds() > 0


def test_learned_curve_gives_a_realistic_eta_from_the_first_fast_stages(tmp_path):
    hist = ProgressHistory(str(tmp_path / "h.json"))
    t, e = make(hist, "k")
    _run(t, e, SHAPE)
    t[0] = 102; e.update(100, "fim")
    e.finish()
    assert len(hist.runs("k")) == 1 and len(hist.runs("k")[0]["curve"]) == len(KNOTS)

    t2, e2 = make(hist, "k")
    _run(t2, e2, [(2, 5), (4, 10), (6, 20)])            # mesmo começo rápido
    eta = e2.eta_seconds()
    assert 80 <= eta <= 110, eta                        # a textura pesada ainda vem: ~96 s (e não ~24 s)
    assert make()[1].eta_seconds() is None


def test_eta_does_not_keep_growing_when_the_run_matches_the_history(tmp_path):
    hist = ProgressHistory(str(tmp_path / "h.json"))
    t, e = make(hist, "k")
    _run(t, e, SHAPE); t[0] = 102; e.update(100, "fim"); e.finish()
    t2, e2 = make(hist, "k")
    totals = []
    for sec, pct in SHAPE:
        t2[0] = sec; e2.update(pct, "x")
        if e2.eta_seconds() is not None:
            totals.append(sec + e2.eta_seconds())       # duração total prevista a cada passo
    assert max(totals) - min(totals) < 0.2 * 102, totals


def test_finish_without_reaching_the_end_does_not_teach_anything(tmp_path):
    hist = ProgressHistory(str(tmp_path / "h.json"))
    t, e = make(hist, "k")
    _run(t, e, [(2, 5), (4, 10)])
    e.finish()
    assert hist.runs("k") == []


def test_broken_history_file_is_ignored(tmp_path):
    p = tmp_path / "h.json"
    p.write_text("{não é json")
    hist = ProgressHistory(str(p))
    assert hist.runs("k") == []
    t, e = make(hist, "k")
    _run(t, e, [(6, 20)])
    assert e.eta_seconds() is not None


def test_creep_is_capped_to_a_few_percent():
    t, e = make()
    _run(t, e, [(6, 20)])
    t[0] = 3000
    assert e.smooth_percent() <= 23.0 + 1e-9


def _builder(before):
    from engine.case_builder import CaseBuilder
    b = object.__new__(CaseBuilder)
    b.data = {"texture": {"enabled": True, "settings": {"before_cuts": before}}}
    b.cp = {"include_cutters": True}
    seen = []
    b.progress = lambda pct, txt: seen.append((pct, txt))
    b._progress_max = 0.0
    b._stage_last = None
    b._plan_override = None
    return b, seen


def test_stage_plan_gives_the_texture_most_of_the_bar_and_never_goes_back():
    for before, order in ((False, ["shell", "solids", "envelope", "holes", "convert", "correct_before", "texture",
                                   "correct_after", "check"]),
                          (True, ["shell", "solids", "envelope", "correct_before", "texture", "holes", "convert",
                                  "correct_after", "check"])):
        b, seen = _builder(before)
        for name in order:
            b._stage(name, name)
        percents = [p for p, _t in seen]
        assert percents == sorted(percents), (before, percents)
        lo, hi = b._PLANS["before" if before else "after"]["texture"]
        assert hi - lo >= 50                                # a etapa mais demorada ocupa a maior parte da barra




def test_fallback_to_after_cuts_keeps_the_bar_moving_forward():
    b, seen = _builder(True)
    for name in ("shell", "solids", "envelope", "holes", "convert"):       # o modo antes falhou e o casco foi furado
        b._stage(name, name)
    b._plan_override = "after"
    before = b._progress_max
    for name in ("correct_before", "texture", "correct_after", "check"):
        b._stage(name, name, 0.5)
    percents = [p for p, _t in seen]
    assert percents == sorted(percents)
    assert b._progress_max >= before


def _predicted_ends(plan, hist=None, key=None, step=5):
    t = [0.0]
    e = ProgressEstimator(clock=lambda: t[0], history_key=key, history=hist)
    events = sorted(plan)
    total = events[-1][0]
    out, i, now = [], 0, 0
    while now <= total:
        while i < len(events) and events[i][0] <= now:
            t[0] = now
            e.update(events[i][1], "x")
            i += 1
        t[0] = now
        eta = e.eta_seconds()
        if eta is not None:
            out.append((now, now + eta))
        now += step
    t[0] = total
    e.update(100, "fim")
    e.finish()
    return out, total


def _shape(stall):
    # etapas rápidas, remalhagem (21% -> 30%) travada `stall` s, depois tudo anda normalmente
    return [(2, 5), (4, 10), (6, 21), (6 + stall, 30), (30 + stall, 60), (50 + stall, 80), (62 + stall, 95), (66 + stall, 100)]


def test_first_estimate_starts_high_and_comes_down_not_the_opposite():
    plan = [(i * 3, i) for i in range(1, 101)]               # ritmo constante: 300 s no total
    ends, total = _predicted_ends(plan)
    assert ends[0][1] >= total * 1.2                         # chuta alto...
    firsts, lasts = ends[len(ends) // 4][1], ends[-3][1]
    assert firsts > lasts and lasts <= total * 1.1           # ...e vai diminuindo até o fim real


def test_a_stall_in_one_stage_does_not_inflate_the_stages_after_it(tmp_path):
    hist = ProgressHistory(str(tmp_path / "h.json"))
    _predicted_ends(_shape(200), hist, "k")                  # aprende a forma (remalhagem pesada)
    ends, total = _predicted_ends(_shape(400), hist, "k")    # desta vez a remalhagem leva o dobro
    after = [end for now, end in ends if now >= 6 + 400]     # etapa pesada concluída: o resto anda normalmente
    assert after and max(after) <= total * 1.2, (after, total)


def test_history_run_with_matching_shape_is_stable_through_the_stall(tmp_path):
    hist = ProgressHistory(str(tmp_path / "h.json"))
    _predicted_ends(_shape(200), hist, "k")
    ends, total = _predicted_ends(_shape(200), hist, "k")
    assert all(abs(end - total) <= 0.15 * total for _now, end in ends), ends


def test_history_keeps_exact_stage_boundaries_for_later_runs(tmp_path):
    hist = ProgressHistory(str(tmp_path / "h.json"))
    _predicted_ends(_shape(200), hist, "k")
    run = hist.runs("k")[0]
    assert (21.0, 6 / 266.0) in [(p, round(f * 266.0, 0) / 266.0) for p, f in run["points"]] or any(
        abs(p - 21.0) < 1e-6 for p, _f in run["points"])
