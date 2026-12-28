# Fase 24 — JSON profundo e justiça na descoberta

Novo: `sharing/safejson.py`, `tests/test_phase24.py`. Alterados: `node.py`, `discovery.py`, `package.py`.

| Achado (fase 23) | Correção |
|---|---|
| `json.loads(b"[" * 30000)` levantava `RecursionError` (não é `ValueError`) e escapava do tratamento de dado inválido | `safejson.loads`: pré-checagem de profundidade (teto 64, só até 64 KiB) + `except RecursionError`; tudo vira `ValueError`. Usado em `Node._parse`, `_handle_frame`, `parse_announce`, `package.parse` e `is_legacy_v1` |
| Balde de descoberta global: um vizinho barulhento abafava os demais | `BucketTable` por origem (IPv4 = IP; IPv6 = /64; 5/s, rajada 10) checado **antes** do teto global (100/s) |

Testes: `test_phase24` (6), mais `test_phase22/20`, `test_security_fase13`, `test_sharing`, `test_node`, `test_netsearch`, `test_headless` passando. A suíte inteira num só comando passou de 5 min no ambiente, então rodei por módulo.

## Continua pendente
Prova de trabalho/custo de identidade (Sybil), `SO_REUSEPORT` no furo de NAT, revisão dedicada de `transfer.py`, `relay.py`, `catalog.py`, `moderation.py`, `ratings.py`, `tempdb.py`, IPv6 em rede real e conferência do Noise com vetores oficiais.
