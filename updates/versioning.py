"""Comparação de versões (sem Qt). Aceita "1.2.3", "v1.2", "1.2.3-beta.1"; pré-lançamento vale menos que a final."""

import re

_RE = re.compile(r"^\s*[vV]?(\d+(?:\.\d+){0,3})(?:[-+_.]?([0-9A-Za-z.\-+_]*))?\s*$")


def parse_version(text):
    """Devolve uma chave comparável ou None se o texto não for uma versão."""
    m = _RE.match(text or "")
    if not m:
        return None
    nums = [int(p) for p in m.group(1).split(".")]
    nums += [0] * (4 - len(nums))
    pre = (m.group(2) or "").strip(".-+_")
    if not pre:
        return (tuple(nums), 1, ())
    parts = []
    for p in re.split(r"[.\-+_]", pre):
        if not p:
            continue
        parts.append((0, int(p), "") if p.isdigit() else (1, 0, p.lower()))
    return (tuple(nums), 0, tuple(parts))


def is_newer(candidate, current):
    a, b = parse_version(candidate), parse_version(current)
    if a is None or b is None:
        return False
    return a > b


def display(tag):
    return (tag or "").strip().lstrip("vV")
