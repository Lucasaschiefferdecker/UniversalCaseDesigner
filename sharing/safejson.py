"""
JSON vindo da rede, com defesa contra aninhamento profundo (Fase 24).

`json.loads(b"[" * 30000)` estoura `RecursionError` (que NÃO é `ValueError`): escapava dos `except` que tratam
dado inválido e virava traceback no log. Aqui toda falha vira `ValueError`, como qualquer JSON malformado.
"""
import json

MAX_DEPTH = 64
PRECHECK_LIMIT = 64 * 1024   # acima disso o laço em Python custaria caro; vale só o `except RecursionError`


def _depth_ok(raw: bytes) -> bool:
    """Pré-checagem barata (sem alocar): profundidade máxima de [ e { fora de strings."""
    depth = 0
    in_str = esc = False
    for b in raw:
        if in_str:
            if esc:
                esc = False
            elif b == 0x5C:      # barra invertida
                esc = True
            elif b == 0x22:
                in_str = False
        elif b == 0x22:
            in_str = True
        elif b in (0x5B, 0x7B):  # [ {
            depth += 1
            if depth > MAX_DEPTH:
                return False
        elif b in (0x5D, 0x7D):  # ] }
            depth -= 1
    return True


def loads(data):
    """`json.loads` de bytes/str da rede. Levanta só `ValueError` (inclui `UnicodeDecodeError`)."""
    raw = bytes(data) if not isinstance(data, str) else data.encode("utf-8")
    if len(raw) <= PRECHECK_LIMIT and not _depth_ok(raw):
        raise ValueError("JSON profundo demais")
    try:
        return json.loads(raw.decode("utf-8"))
    except RecursionError:
        raise ValueError("JSON profundo demais") from None
