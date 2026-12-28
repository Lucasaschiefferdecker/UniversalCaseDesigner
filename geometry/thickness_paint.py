"""
Cores de destaque configuráveis (sem Qt). A pintura em si é o campo 3D de geometry/paint_field.py.

    parse_color("#ff0000") -> (r, g, b) em 0..1
"""

import re

DEFAULT_COLOR = "#ff0000"
_HEX = re.compile(r"^#?([0-9a-fA-F]{6})$")


def normalize_color(text, default=DEFAULT_COLOR):
    """'#FF0000' / 'ff0000' -> '#ff0000'; qualquer coisa inválida volta ao padrão."""
    m = _HEX.match(str(text).strip()) if isinstance(text, str) else None
    return "#" + m.group(1).lower() if m else default


def parse_color(text):
    h = normalize_color(text)[1:]
    return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
