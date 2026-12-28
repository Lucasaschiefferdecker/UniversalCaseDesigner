"""Progresso de tarefas longas: duas barras + ETA claro.

- Barra 1 (etapa): andamento DENTRO da etapa atual (não só "passou de item"): anda suave enquanto a etapa roda.
- Barra 2 (tarefa): % total da execução, com "faltam X%".
- ETA: "Faltam ~1 min 20 s", tempo decorrido e hora prevista de término.

0_28_40: o tempo restante aprende a forma da tarefa (data/progress_history.json: a cada execução concluída guarda em que
fração do tempo total cada percentual foi alcançado; usa a mediana das últimas execuções).

0_28_42: ESTIMADOR POR ETAPA. O modelo antigo dividia o tempo decorrido pela fração "esperada" e, quando a tarefa ficava
parada numa etapa pesada (remalhagem), esse atraso inflava o total de TUDO (inclusive das etapas seguintes, que depois
andavam normalmente): o tempo restante só crescia. Agora:
  - o tempo restante = o que falta da ETAPA ATUAL + o que falta das etapas SEGUINTES, calculados separados;
  - a etapa atual usa a duração esperada dela (aprendida) e, se passar do esperado, só ela "estica" (nunca as seguintes);
  - as etapas seguintes são escaladas pela velocidade MEDIANA das etapas já concluídas (uma etapa que travou é exceção
    e não contamina as outras);
  - a primeira estimativa é propositalmente ALTA (pessimista) e vai caindo; a hora de término mostrada só cede aos
    poucos para cima, então o número desce com o tempo em vez de subir.
Sem histórico usa um formato padrão que pesa as etapas finais (a remalhagem e o relevo vêm depois das etapas rápidas).

`ProgressEstimator` não depende de Qt (testável); `TaskProgressWidget` usa PySide6 só quando instanciado.
"""

import json
import math
import os
import time

# Marcos de percentual que o motor costuma emitir; servem para saber "até onde" a etapa atual pode ir.
DEFAULT_MILESTONES = (0, 1, 6, 9, 10, 11, 14, 16, 21, 30, 42, 48, 58, 65, 66, 68, 70, 76, 80, 84, 91, 94, 95, 99, 100)
MIN_SECONDS_FOR_ETA = 3.0       # antes disso a estimativa seria chute
MIN_PERCENT_FOR_ETA = 2.0
MIN_PERCENT_FOR_EXTRAPOLATION = 4.0   # sem histórico: só extrapola o total a partir daqui
MIN_FRACTION_FOR_EXTRAPOLATION = 0.005
CREEP_MAX_PERCENT = 3.0         # parado numa etapa, a barra "anda sozinha" no máximo isto (para não prometer demais)
HISTORY_RUNS = 6                # execuções guardadas por tipo de tarefa
MAX_POINTS = 240                # pontos (percentual, fração do tempo) guardados por execução
KNOTS = tuple(range(0, 101, 2))

PRIOR_EXPONENT = 1.5            # sem histórico: fração do tempo = (percentual/100) ** 1.5 (o trabalho pesado vem depois)
PESSIMISM_PRIOR = 0.35          # folga inicial sobre as etapas que faltam sem histórico (vai a zero até o fim)
PESSIMISM_HISTORY = 0.15        # idem, com histórico
OVERRUN_SHARE = 0.12            # etapa que passou do esperado: ainda falta ~25% do tempo que ela já levou...
OVERRUN_MIN_SECONDS = 2.0       # ...e nunca menos que isto
STALL_FACTOR = 3.0              # etapa concluída com total implícito > 3x o das outras = travada: ignorada
PRIOR_CAP = 3.0                 # sem histórico: a 1ª previsão não passa de 3x a extrapolação linear
PRIOR_QUANTILE = 0.65           # sem histórico: quantil dos totais implícitos (>0.5 = pessimista)
SPEED_MIN, SPEED_MAX = 0.2, 12.0
RISE_EASE = 0.5                 # a hora de término mostrada sobe devagar (metade da diferença por consulta)...
FALL_EASE = 0.35                # ...e desce suavemente


# 0_29_10: opção global "Calcular tempo para finalizar texturização 3D" (Configurações Globais; padrão DESLIGADO). Desligada, NADA do
# estimador roda (nem o histórico em disco) e as telas mostram só um contador da etapa atual: "4/50 - texto".
STEP_TOTAL = 50                 # o contador divide a tarefa em 50 passos iguais (cada passo = 2% do andamento)
_eta_enabled = False


def configure(eta_enabled):
    """Liga/desliga o cálculo e a exibição do tempo restante (chamado por EditorPage.apply_app_settings)."""
    global _eta_enabled
    _eta_enabled = bool(eta_enabled)


def eta_enabled():
    return _eta_enabled


def step_number(percent):
    """Passo atual (1..STEP_TOTAL) para um andamento de 0 a 100 %."""
    try:
        value = float(percent)
    except (TypeError, ValueError):
        value = 0.0
    return int(min(STEP_TOTAL, max(1, int(max(0.0, value) * STEP_TOTAL / 100.0) + 1)))


def step_text(percent, text=""):
    """'4/50 - remalhando tal parte' (sem o texto: só '4/50')."""
    text = str(text or "").strip().rstrip(".…").strip()
    head = "%d/%d" % (step_number(percent), STEP_TOTAL)
    return "%s - %s" % (head, text) if text else head


def format_duration(seconds):
    """'45 s', '1 min 20 s', '1 h 05 min'."""
    s = int(round(max(0.0, float(seconds))))
    if s < 60:
        return "%d s" % s
    m, s = divmod(s, 60)
    if m < 60:
        return "%d min %02d s" % (m, s)
    h, m = divmod(m, 60)
    return "%d h %02d min" % (h, m)


def format_clock(seconds):
    s = int(max(0, seconds))
    return "%d:%02d" % (s // 60, s % 60)


class ProgressHistory:
    """Curvas (fração do tempo total em cada percentual) das últimas execuções, por tipo de tarefa. Falha de disco = sem histórico."""

    def __init__(self, path=None):
        self.path = path

    def _file(self):
        if self.path:
            return self.path
        try:
            import app_paths
            return os.path.join(app_paths.data_dir(), "progress_history.json")
        except Exception:  # noqa: BLE001
            return None

    def _read(self):
        path = self._file()
        if not path or not os.path.isfile(path):
            return {}
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def runs(self, key):
        out = []
        for run in self._read().get(key, []):
            try:
                curve = [float(v) for v in run["curve"]]
                if len(curve) == len(KNOTS) and float(run["total"]) > 0:
                    item = {"total": float(run["total"]), "curve": curve}
                    points = []
                    for pt in run.get("points") or ():
                        points.append((float(pt[0]), float(pt[1])))
                    if len(points) >= 2:
                        item["points"] = points
                    out.append(item)
            except (KeyError, TypeError, ValueError, IndexError):
                continue
        return out

    def add(self, key, run):
        path = self._file()
        if not path:
            return
        try:
            data = self._read()
            data[key] = (list(data.get(key, [])) + [run])[-HISTORY_RUNS:]
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            os.replace(tmp, path)
        except (OSError, TypeError, ValueError):
            pass


_default_history = None


def default_history():
    global _default_history
    if _default_history is None:
        _default_history = ProgressHistory()
    return _default_history


def _interp(points, x):
    """Interpolação linear em `points` = [(x, y)] ordenados por x (fora da faixa: extremos)."""
    if x <= points[0][0]:
        return points[0][1]
    if x >= points[-1][0]:
        return points[-1][1]
    lo, hi = 0, len(points) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if points[mid][0] <= x:
            lo = mid
        else:
            hi = mid
    x0, y0 = points[lo]
    x1, y1 = points[hi]
    if x1 <= x0:
        return y1
    return y0 + (y1 - y0) * (x - x0) / (x1 - x0)


def _wquantile(pairs, q):
    """Quantil ponderado de [(valor, peso)]."""
    pairs = sorted(pairs)
    total = sum(w for _v, w in pairs)
    if total <= 0:
        return pairs[-1][0]
    target, acc = total * q, 0.0
    for value, weight in pairs:
        acc += weight
        if acc >= target:
            return value
    return pairs[-1][0]


def _median(values):
    v = sorted(values)
    return v[len(v) // 2] if v else 0.0


class ProgressEstimator:
    """Recebe (percent, text) e responde: % suave, % da etapa, % que falta, ETA (por etapa, pessimista e que só desce)."""

    def __init__(self, milestones=DEFAULT_MILESTONES, clock=time.monotonic, history_key=None, history=None):
        self._clock = clock
        self._milestones = sorted(set(float(m) for m in milestones))
        self._key = history_key
        self._history_store = history if history is not None else (default_history() if history_key else None)
        self.reset()

    def reset(self):
        self.t0 = self._clock()
        self.percent = 0.0
        self.text = ""
        self.stage_index = 0
        self.stage_start_percent = 0.0
        self.stage_start_time = self.t0
        self.last_change_time = self.t0
        self._history = [(self.t0, 0.0)]
        self._samples = [(0.0, 0.0)]                   # (segundos desde o início, percentual) a cada avanço
        self._seen = set([0.0])
        self._shown_end = None                         # hora (relógio) de término mostrada: só cede aos poucos
        self._pts = None                               # [(percentual, fração do tempo)] aprendido (None = formato padrão)
        self._t_ref = None                             # duração total típica das execuções anteriores (s)
        self._grid = []                                # percentuais que o motor realmente emitiu nas execuções anteriores
        self._learn()

    # ---- aprendizado ----
    def _learn(self):
        if self._history_store is None or not self._key:
            return
        try:
            runs = self._history_store.runs(self._key)
        except Exception:  # noqa: BLE001
            return
        if not runs:
            return
        curves = []
        for r in runs:
            pts = r.get("points")
            if not pts:                                   # histórico antigo (só os 51 pontos fixos)
                pts = [(float(k), float(v)) for k, v in zip(KNOTS, r["curve"])]
            pts = sorted(pts)
            curves.append(pts)
        grid = sorted({round(p, 3) for pts in curves for p, _f in pts} | {0.0, 100.0})
        if len(grid) > 2 * MAX_POINTS:
            step = len(grid) / float(2 * MAX_POINTS)
            grid = sorted({grid[int(i * step)] for i in range(2 * MAX_POINTS)} | {0.0, 100.0})
        med = []
        for g in grid:
            med.append((g, _median([_interp(c, g) for c in curves])))
        mono = []
        for g, f in med:                                  # nunca decresce; começa em 0 e termina em 1
            mono.append((g, min(1.0, max(f, mono[-1][1] if mono else 0.0))))
        mono[0] = (0.0, 0.0)
        mono[-1] = (100.0, 1.0)
        self._pts = mono
        self._grid = grid
        self._t_ref = _median([r["total"] for r in runs])

    def _frac(self, percent):
        """Fração do tempo total que o percentual costuma representar (aprendida ou padrão)."""
        p = max(0.0, min(100.0, float(percent)))
        if self._pts is None:
            return (p / 100.0) ** PRIOR_EXPONENT
        return _interp(self._pts, p)

    def finish(self):
        """Grava a forma desta execução (só quando ela chegou perto do fim): as próximas estimativas usam isso."""
        if self._history_store is None or not self._key or self.percent < 90.0:
            return
        total = max(1e-3, self.elapsed())
        pts = list(self._samples) + [(total, 100.0)]
        curve = []
        for k in KNOTS:
            t_k = 0.0
            for t, p in pts:
                if p >= k:
                    t_k = t
                    break
            curve.append(min(1.0, t_k / total))
        points = []                                        # onde cada percentual foi realmente alcançado (limites de etapa exatos)
        for t, p in pts:
            f = min(1.0, t / total)
            if points and abs(points[-1][0] - p) < 1e-9:
                continue
            points.append([round(p, 3), round(f, 5)])
        if len(points) > MAX_POINTS:
            step = len(points) / float(MAX_POINTS)
            points = [points[int(i * step)] for i in range(MAX_POINTS)] + [points[-1]]
        try:
            self._history_store.add(self._key, {"total": total, "curve": curve, "points": points})
        except Exception:  # noqa: BLE001
            pass

    # ---- entrada ----
    def update(self, percent, text=""):
        now = self._clock()
        p = max(0.0, min(100.0, float(percent)))
        p = max(p, self.percent)                       # nunca volta atrás
        if p > self.percent or (text and text != self.text):
            if p > self.percent:
                self._history.append((now, p))
                self._history = self._history[-40:]
                self._samples.append((max(0.0, now - self.t0), p))
                self._seen.add(p)
            if p > self.percent or p != self.stage_start_percent:
                self.stage_index += 1
                self.stage_start_percent = p
                self.stage_start_time = now
            self.last_change_time = now
        self.percent = p
        if text:
            self.text = str(text)

    # ---- consultas ----
    def elapsed(self):
        return max(0.0, self._clock() - self.t0)

    def stage_elapsed(self):
        return max(0.0, self._clock() - self.stage_start_time)

    def _next_milestone(self):
        known = set(self._seen)
        known |= set(self._grid) if self._grid else set(self._milestones)
        for m in sorted(known):
            if m > self.percent + 1e-9:
                return m
        return 100.0

    def _implied_totals(self):
        """[(duração total implícita, peso)] de cada etapa já CONCLUÍDA: o tempo que ela levou dividido pela fração do
        total que ela costuma ocupar. Etapa que travou dá um total enorme e vira exceção (tratada por quantil)."""
        out = []
        for (t0, p0), (t1, p1) in zip(self._samples, self._samples[1:]):
            weight = self._frac(p1) - self._frac(p0)
            if weight < 0.002 or (t1 - t0) <= 0.0:
                continue
            out.append(((t1 - t0) / weight, weight))
        for _ in range(2):                         # descarta a(s) etapa(s) que travaram (muito acima das demais)
            if len(out) < 3:
                break
            out.sort()
            rest = _wquantile(out[:-1], 0.5)
            if out[-1][0] > STALL_FACTOR * rest:
                out.pop()
            else:
                break
        return out

    def _reference_total(self):
        """Duração total de referência (s) para as etapas que FALTAM, ou None sem base para estimar.
        Com histórico: mediana ponderada dos totais implícitos das etapas concluídas (limitada em torno da duração
        típica); uma etapa que travou é exceção e não contamina as outras. Sem histórico: quantil alto (pessimista),
        que cai conforme as etapas mais pesadas vão concluindo."""
        implied = self._implied_totals()
        if self._t_ref:
            if not implied:
                return self._t_ref
            q = _wquantile(implied, 0.5)
            return max(self._t_ref * SPEED_MIN, min(self._t_ref * SPEED_MAX, q))
        t_adv, p_adv = self._samples[-1]
        if (p_adv < MIN_PERCENT_FOR_EXTRAPOLATION or self._frac(p_adv) < MIN_FRACTION_FOR_EXTRAPOLATION
                or t_adv < MIN_SECONDS_FOR_ETA or not implied):
            return None
        f_adv = self._frac(p_adv)
        guess = _wquantile(implied, PRIOR_QUANTILE * (1.0 - f_adv) + 0.25 * f_adv)   # pessimista no começo, realista no fim
        linear = self.elapsed() / max(1e-6, self.percent / 100.0)      # ritmo médio até agora (cresce se travar)
        return min(guess, PRIOR_CAP * linear)                          # alto, mas nunca absurdo (<= 3x o ritmo médio)

    def _model(self):
        """(restante da etapa atual, restante das seguintes, duração esperada da etapa atual) em s, ou None."""
        if self.percent >= 100.0:
            return 0.0, 0.0, 0.0
        if self.elapsed() < MIN_SECONDS_FOR_ETA or self.percent < MIN_PERCENT_FOR_ETA and self._t_ref is None:
            return None
        t_ref = self._reference_total()
        if t_ref is None:
            return None
        speed = 1.0
        t_adv, p_adv = self._samples[-1]
        nxt = self._next_milestone()
        f_adv, f_nxt = self._frac(p_adv), self._frac(nxt)
        expected_stage = max(0.0, f_nxt - f_adv) * t_ref * speed
        in_stage = max(0.0, self.elapsed() - t_adv)
        if in_stage < expected_stage:
            rest_stage = expected_stage - in_stage
        else:                                              # passou do esperado: só ESTA etapa estica
            rest_stage = max(OVERRUN_MIN_SECONDS, OVERRUN_SHARE * in_stage)
        pess = 1.0 + (PESSIMISM_HISTORY if self._t_ref else PESSIMISM_PRIOR) * (1.0 - f_adv)
        rest_future = max(0.0, 1.0 - f_nxt) * t_ref * speed * pess
        return rest_stage, rest_future, expected_stage

    def raw_eta_seconds(self):
        """Tempo restante bruto (s), sem a suavização da hora de término mostrada."""
        model = self._model()
        if model is None:
            return None
        return max(0.0, model[0] + model[1])

    def _total_estimate(self):
        raw = self.raw_eta_seconds()
        return None if raw is None else self.elapsed() + raw

    def rate(self):
        """Percentual por segundo (None = ainda sem base); 100 / duração total estimada."""
        total = self._total_estimate()
        if total is None or total <= 0:
            return None
        return 100.0 / total

    def smooth_percent(self):
        """% total 'vivo': avança com desaceleração dentro da etapa e nunca passa do próximo marco (nem de +3%)."""
        model = self._model()
        if model is None or self.percent >= 100.0:
            return self.percent
        dt = max(0.0, self._clock() - self.last_change_time)
        gap = max(0.0, self._next_milestone() - self.percent)
        span = min(gap, CREEP_MAX_PERCENT)
        if span <= 0:
            return self.percent
        expected = model[2]
        r = (gap / expected) if expected > 0.5 else (self.rate() or 0.0)      # % por segundo NESTA etapa
        if r <= 0:
            return self.percent
        return self.percent + 0.95 * span * (1.0 - math.exp(-r * dt / span))

    def stage_fraction(self):
        """0..1 de andamento da etapa atual (suave, nunca chega a 1 antes de a etapa realmente acabar)."""
        nxt = self._next_milestone()
        span = max(1e-9, nxt - self.stage_start_percent)
        return max(0.0, min(0.97, (self.smooth_percent() - self.stage_start_percent) / span))

    def remaining_percent(self):
        return max(0.0, 100.0 - self.smooth_percent())

    def eta_seconds(self):
        """Tempo restante mostrado: a hora de término prevista cede aos poucos (sobe devagar, desce suave), então o
        número desce com o tempo em vez de pular para cima a cada atraso."""
        raw = self.raw_eta_seconds()
        if raw is None:
            return None
        now = self._clock()
        raw_end = now + raw
        if self.percent >= 100.0 or self._shown_end is None:
            self._shown_end = raw_end
        else:
            gap = raw_end - self._shown_end
            self._shown_end += (RISE_EASE if gap > 0 else FALL_EASE) * gap
            self._shown_end = max(self._shown_end, now + 0.6 * raw)       # consulta atrasada: nunca fica para trás do real
        return max(0.0, self._shown_end - now)

    # ---- texto ----
    def eta_text(self):
        eta = self.eta_seconds()
        if self.percent >= 100.0:
            return "Concluído em %s" % format_duration(self.elapsed())
        if eta is None:
            return "Calculando o tempo restante… (decorrido %s)" % format_clock(self.elapsed())
        end = time.strftime("%H:%M", time.localtime(time.time() + eta))
        return "Faltam ~%s  ·  decorrido %s  ·  termina por volta de %s" % (
            format_duration(eta), format_clock(self.elapsed()), end)


class TaskProgressWidget:  # substituída abaixo quando o Qt existe
    pass


try:
    from PySide6.QtCore import QTimer, Qt
    from PySide6.QtWidgets import QLabel, QProgressBar, QVBoxLayout, QWidget

    class TaskProgressWidget(QWidget):                      # noqa: F811
        """Rótulo da etapa + barra da etapa + barra da tarefa (% e quanto falta) + ETA."""

        def __init__(self, parent=None, history_key=None):
            super().__init__(parent)
            self._history_key = history_key
            self.est = None                      # 0_29_10: só existe com o cálculo de tempo ligado (start() cria)
            self._counter_mode = True
            self._active = False
            lay = QVBoxLayout(self)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(2)
            self.stage_label = QLabel("")
            self.stage_label.setWordWrap(True)
            self.stage_label.setStyleSheet("font-size:11px;")
            lay.addWidget(self.stage_label)
            self.stage_bar = QProgressBar()
            self.stage_bar.setRange(0, 100)
            self.stage_bar.setMaximumHeight(14)
            self.stage_bar.setToolTip("Andamento da etapa atual.")
            lay.addWidget(self.stage_bar)
            self.task_bar = QProgressBar()
            self.task_bar.setRange(0, 1000)
            self.task_bar.setToolTip("Andamento total da tarefa (% feito e % que falta).")
            lay.addWidget(self.task_bar)
            self.eta_label = QLabel("")
            self.eta_label.setStyleSheet("font-size:12px; font-weight:600;")
            lay.addWidget(self.eta_label)
            self._timer = QTimer(self)
            self._timer.setInterval(500)
            self._timer.timeout.connect(self._refresh)
            self.hide()

        def set_history_key(self, key):
            """Tipo de tarefa cujo histórico de tempos ensina o estimador (ex.: prévia rápida x cálculo completo)."""
            self._history_key = key

        def start(self, text="Preparando"):
            self._counter_mode = not eta_enabled()           # decidido AQUI: ligar/desligar no meio da tarefa não mexe nela
            self._active = True
            if self._counter_mode:                           # 0_29_10: só o contador da etapa; nenhum cálculo de tempo
                self.est = None
                self._timer.stop()
                self.stage_bar.hide()
                self.task_bar.hide()
                self.eta_label.hide()
                self.eta_label.setText("")
                self.stage_label.setText(step_text(0, text))
                self.show()
                return
            self.stage_bar.show()
            self.task_bar.show()
            self.eta_label.show()
            self.est = ProgressEstimator(history_key=self._history_key)     # relê o histórico a cada tarefa
            self.est.update(0, text)
            self._refresh()
            self._timer.start()
            self.show()

        def update_progress(self, percent, text=""):
            if not self._active:
                return                       # tarefa já terminou (sinal atrasado): não reabrir a barra
            if self._counter_mode:
                self.stage_label.setText(step_text(percent, text))
                return
            if not self._timer.isActive():
                return
            self.est.update(percent, text)
            self._refresh()

        def finish(self):
            if not self._counter_mode and self._timer.isActive() and self.est is not None:
                self.est.finish()                # grava a forma da tarefa (só se chegou perto do fim)
            self._active = False
            self._timer.stop()
            self.hide()

        def _refresh(self):
            e = self.est
            if e is None:
                return
            sp = e.smooth_percent()
            if e.text:                                       # 0_28_40: mostra há quanto tempo a etapa roda (prova de que está viva)
                self.stage_label.setText("%s…  (%s nesta etapa)" % (e.text, format_duration(e.stage_elapsed())))
            else:
                self.stage_label.setText("")
            self.stage_bar.setValue(int(round(e.stage_fraction() * 100)))
            self.stage_bar.setFormat("Etapa atual: %p%")
            self.task_bar.setValue(int(round(sp * 10)))
            self.task_bar.setFormat("Tarefa: %.0f%% feito  ·  faltam %.0f%%" % (sp, max(0.0, 100.0 - sp)))
            self.eta_label.setText(e.eta_text())
except ImportError:                                           # ambiente sem Qt (testes)
    pass
