"""
Linhas de medidas (cotas) do CAD, sem Qt.

Entrada: retângulos de cena (mm; 1 unidade de cena = 1 mm; y cresce para
baixo) dos objetos da face e o retângulo da guia do aparelho. Saída: uma
lista de `Dimension` -- o espaço livre entre cada objeto e o vizinho mais
próximo (ou a borda da guia) nas 4 direções.

Editar um valor move UM objeto (`mover`): o objeto mais afastado da origem
no par (direita/baixo) ou o próprio objeto, quando a medida é até a borda.

Se há objetos SELECIONADOS, a edição move direto a seleção (`resolve_edit`):
o objeto selecionado que é uma das pontas da cota (e, junto com ele, os demais
selecionados, mantendo a posição relativa entre eles).
"""

from dataclasses import dataclass

EPS = 1e-6
MIN_GAP_MM = 0.0
MIN_OVERLAP_MM = 0.05
_GUIDE_MARKERS = ("L", "R", "T", "B")   # bordas da guia nas keys das cotas


@dataclass(frozen=True)
class Box:
    key: object
    left: float
    top: float
    right: float
    bottom: float

    @property
    def cx(self):
        return (self.left + self.right) / 2.0

    @property
    def cy(self):
        return (self.top + self.bottom) / 2.0


@dataclass(frozen=True)
class Dimension:
    key: tuple               # identificador estável (para o rótulo não "pular")
    axis: str                # "x" (cota horizontal) ou "y" (vertical)
    value_mm: float
    p1: tuple                # extremidades da linha (cena)
    p2: tuple
    mover: object            # key do Box que se move ao editar
    sign: int                # +1: aumentar o valor desloca o mover no sentido +eixo; -1: no -eixo


def _overlap(a_lo, a_hi, b_lo, b_hi):
    lo, hi = max(a_lo, b_lo), min(a_hi, b_hi)
    return lo, hi, hi - lo


def compute_dimensions(boxes, guide):
    """boxes: lista de Box; guide: Box da guia (key None). Retorna lista de Dimension."""
    dims = {}

    def add(dim):
        dims.setdefault(dim.key, dim)

    for a in boxes:
        # ---- direita
        best = None
        for b in boxes:
            if b is a or b.left < a.right - EPS:
                continue
            lo, hi, ov = _overlap(a.top, a.bottom, b.top, b.bottom)
            if ov < MIN_OVERLAP_MM:
                continue
            gap = b.left - a.right
            if best is None or gap < best[0]:
                best = (gap, b, (lo + hi) / 2.0)
        if best:
            gap, b, y = best
            add(Dimension(("x", a.key, b.key), "x", gap, (a.right, y), (b.left, y), b.key, +1))
        elif a.right <= guide.right + EPS:
            gap = guide.right - a.right
            add(Dimension(("x", a.key, "R"), "x", gap, (a.right, a.cy), (guide.right, a.cy), a.key, -1))

        # ---- esquerda (par já coberto pelo "direita" do vizinho)
        has_left = any(
            b is not a and b.right <= a.left + EPS
            and _overlap(a.top, a.bottom, b.top, b.bottom)[2] >= MIN_OVERLAP_MM
            for b in boxes
        )
        if not has_left and a.left >= guide.left - EPS:
            gap = a.left - guide.left
            add(Dimension(("x", "L", a.key), "x", gap, (guide.left, a.cy), (a.left, a.cy), a.key, +1))

        # ---- abaixo
        best = None
        for b in boxes:
            if b is a or b.top < a.bottom - EPS:
                continue
            lo, hi, ov = _overlap(a.left, a.right, b.left, b.right)
            if ov < MIN_OVERLAP_MM:
                continue
            gap = b.top - a.bottom
            if best is None or gap < best[0]:
                best = (gap, b, (lo + hi) / 2.0)
        if best:
            gap, b, x = best
            add(Dimension(("y", a.key, b.key), "y", gap, (x, a.bottom), (x, b.top), b.key, +1))
        elif a.bottom <= guide.bottom + EPS:
            gap = guide.bottom - a.bottom
            add(Dimension(("y", a.key, "B"), "y", gap, (a.cx, a.bottom), (a.cx, guide.bottom), a.key, -1))

        # ---- acima
        has_up = any(
            b is not a and b.bottom <= a.top + EPS
            and _overlap(a.left, a.right, b.left, b.right)[2] >= MIN_OVERLAP_MM
            for b in boxes
        )
        if not has_up and a.top >= guide.top - EPS:
            gap = a.top - guide.top
            add(Dimension(("y", "T", a.key), "y", gap, (a.cx, guide.top), (a.cx, a.top), a.key, +1))

    return list(dims.values())


def displacement_for_edit(dim, new_value_mm):
    """(dx, dy) em mm a aplicar ao `dim.mover` para a cota passar a valer new_value_mm."""
    new_value_mm = max(MIN_GAP_MM, float(new_value_mm))
    delta = (new_value_mm - dim.value_mm) * dim.sign
    return (delta, 0.0) if dim.axis == "x" else (0.0, delta)


def resolve_edit(dim, new_value_mm, selected=()):
    """
    Decide QUEM se move e quanto ao editar uma cota (item 5 das correções 0.26).

    Retorna (movers, dx, dy): a lista de keys que recebem o deslocamento (dx, dy) em mm.

    - Nenhuma ponta da cota está selecionada, ou as DUAS estão: comportamento
      antigo (move só `dim.mover`; mover a seleção inteira não mudaria a distância
      entre as duas pontas).
    - Exatamente UMA ponta está selecionada: ela é quem se move (se for a ponta
      contrária a `dim.mover` o sentido é invertido) e leva junto os outros objetos
      selecionados, para o grupo manter a forma.

    As pontas de objeto são as keys de `dim.key` que não são "L", "R", "T" ou "B"
    (esses marcam a borda da guia).
    """

    selected = list(selected)
    new_value_mm = max(MIN_GAP_MM, float(new_value_mm))

    ends = [k for k in dim.key[1:] if k is not None and k not in _GUIDE_MARKERS]
    selected_ends = [k for k in ends if any(k is s or k == s for s in selected)]

    if len(selected_ends) != 1:
        dx, dy = displacement_for_edit(dim, new_value_mm)
        return [dim.mover], dx, dy

    end = selected_ends[0]
    sign = dim.sign if (end is dim.mover or end == dim.mover) else -dim.sign
    delta = (new_value_mm - dim.value_mm) * sign
    dx, dy = (delta, 0.0) if dim.axis == "x" else (0.0, delta)

    movers = [end] + [s for s in selected if not (s is end or s == end)]
    return movers, dx, dy
