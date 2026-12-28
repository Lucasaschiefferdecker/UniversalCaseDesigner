"""Helpers independentes de UI para snap CAD."""

SNAP_PRECISIONS_MM = (1.0, 0.5, 0.1)


def normalize_precision_mm(value):
    value = float(value)
    if value <= 0:
        raise ValueError("Precisão de snap deve ser maior que zero.")
    return value


def snap_mm(value_mm, precision_mm):
    precision = normalize_precision_mm(precision_mm)
    return round(round(float(value_mm) / precision) * precision, 10)


# ==========================================================
# Ímã geométrico (régua de alinhamento) — matemática pura
# ==========================================================

DEFAULT_RELEASE_FACTOR = 1.5
_TIE_EPS = 1e-6


def kind_priority(kind):
    """Linhas de objetos/aparelho valem mais que as do canvas em empate."""

    return 1 if str(kind).startswith("canvas") else 0


def item_rect(x, y, half_w, half_h):
    """(esquerda, topo, direita, base) EXATOS de um item centrado em (x, y).

    Não usa sceneBoundingRect: o contorno (pen) infla a caixa do Qt e
    desalinhava as bordas em relação à guia do aparelho.
    """

    return (x - half_w, y - half_h, x + half_w, y + half_h)


def rect_anchors(rect_lo, rect_hi):
    """As 3 referências de um eixo: início, centro e fim."""

    return (rect_lo, (rect_lo + rect_hi) / 2.0, rect_hi)


def pick_axis_snap(anchors, candidates, threshold, sticky_target=None,
                   release_factor=DEFAULT_RELEASE_FACTOR):
    """
    Escolhe a melhor linha de alinhamento em UM eixo.

    anchors     posições (já movidas) das bordas/centros dos itens
    candidates  [(posição_alvo, tipo)]
    threshold   distância de entrada do ímã
    sticky_target  alvo do quadro anterior: o ímã "segura" o objeto até
                   ele se afastar threshold*release_factor (histerese;
                   evita o salto entre duas linhas próximas e o "pega e
                   solta" que fazia o alinhamento parecer aleatório).

    Devolve (correção, alvo, tipo) ou None.
    """

    best = None  # (|corr|, prioridade, corr, alvo, tipo)

    for value in anchors:
        for target, kind in candidates:
            corr = target - value
            dist = abs(corr)
            if dist > threshold:
                continue
            key = (dist, kind_priority(kind))
            if best is None or (key[0] < best[0] - _TIE_EPS) or (
                abs(key[0] - best[0]) <= _TIE_EPS and key[1] < best[1]
            ):
                best = (dist, key[1], corr, target, kind)

    if sticky_target is not None:
        release = threshold * release_factor
        held = None
        for value in anchors:
            dist = abs(sticky_target - value)
            if dist <= release and (held is None or dist < held[0]):
                held = (dist, sticky_target - value)
        if held is not None:
            kind = next(
                (k for t, k in candidates if abs(t - sticky_target) <= _TIE_EPS),
                None,
            )
            if kind is not None and (
                best is None
                or abs(best[3] - sticky_target) <= _TIE_EPS
                or held[0] <= best[0] + threshold * 0.5
            ):
                return (held[1], sticky_target, kind)

    if best is None:
        return None
    return (best[2], best[3], best[4])
