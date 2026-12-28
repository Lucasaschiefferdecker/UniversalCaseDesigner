"""
Ranking e filtros da busca da Comunidade (sem Qt, sem rede).

Cada resultado já chega "decorado" pelo serviço com:
  origin     "local" (feito por mim), "downloaded" (baixado de outro usuário) ou "remote" (para baixar)
  rating     resumo das estrelas (ou None); usa a nota suavizada `score`
  comments   quantidade de avaliações com comentário
  seeds      nº de SEMENTES: nós distintos que têm o arquivo e o servem agora (não é contagem de downloads)
  timestamp  data de modificação do pacote (AAAA-MM-DDTHH:MM:SSZ)

Ordem padrão ("relevância"): uma pontuação ponderada, NÃO uma ordem rígida. Os pesos seguem a prioridade pedida
(nome > avaliação > situação local/baixado/para baixar > sementes > comentários) e uma parcela pequena de
"tendência" (novidade) deixa o resultado dinâmico. Quem quiser uma ordem fixa usa `sort=` (data, avaliação,
sementes, comentários), e a relevância desempata.

Compatibilidade: o que já está neste computador (feito ou baixado) E é compatível com a marca/modelo buscados
ganha a maior parcela da situação; o que não é compatível ganha só uma fração.
"""

import math
import re
import time

from sharing.catalog import _field_score, _fold, _words

ORIGINS = ("local", "downloaded", "remote")

WEIGHTS = {
    "name": 0.38,
    "rating": 0.22,
    "origin": 0.16,
    "seeds": 0.10,
    "comments": 0.06,
    "trend": 0.08,
}

TREND_HALF_LIFE_DAYS = 30.0
INCOMPATIBLE_ORIGIN_FACTOR = 0.4
UNRATED_VALUE = 0.5              # sem avaliação: neutro (nem premia nem pune)

SORTS = (
    "relevance",
    "date_desc", "date_asc",
    "rating_desc", "rating_asc",
    "seeds_desc", "seeds_asc",
    "comments_desc",
)
# nomes antigos (quando o contador era de downloads) continuam valendo
SORT_ALIASES = {"downloads_desc": "seeds_desc", "downloads_asc": "seeds_asc"}

_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# --------------------------------------------------------------------------
# Compatibilidade marca / modelo
# --------------------------------------------------------------------------

def _brand_aliases(brand):
    """'Redmi/Xiaomi' -> {'redmi', 'xiaomi'}; 'Samsung' -> {'samsung'}."""
    folded = _fold(brand)
    parts = {p.strip() for p in re.split(r"[/,;]", folded) if p.strip()}
    return parts or ({folded.strip()} if folded.strip() else set())


def brand_matches(entry_brand, wanted_brand):
    wanted = _brand_aliases(wanted_brand)
    if not wanted:
        return True
    return bool(wanted & _brand_aliases(entry_brand))


def model_strength(entry_model, wanted_model):
    """1.0 = mesmo modelo; 0.8 = todas as palavras buscadas aparecem (ex.: 'A06' em 'Galaxy A06'); 0 = não casa.
    Sem modelo buscado devolve 1.0 (tudo serve)."""
    wanted = _fold(wanted_model).strip()
    if not wanted:
        return 1.0
    have = _fold(entry_model).strip()
    if not have:
        return 0.0
    if have == wanted:
        return 1.0
    have_words = set(_words(have))
    wanted_words = _words(wanted)
    if wanted_words and all(w in have_words for w in wanted_words):
        return 0.8
    return 0.0


def is_compatible(entry, brand=None, model=None):
    """Compatível com a marca E o modelo buscados (o que não foi informado não restringe)."""
    return brand_matches(entry.get("brand", ""), brand or "") and model_strength(entry.get("model", ""), model or "") > 0


# --------------------------------------------------------------------------
# Pontuação
# --------------------------------------------------------------------------

def name_score(entry, tokens, model=None):
    """0..1: quão bem o NOME (título, modelo, marca, tags) casa com o texto buscado; sem texto, usa o modelo pedido."""
    best_model = model_strength(entry.get("model", ""), model or "") if model else 0.0
    if not tokens:
        return best_model
    fields = (
        (_fold(entry.get("title", "")), 3),
        (_fold(entry.get("brand", "")), 3),
        (_fold(entry.get("model", "")), 3),
    ) + tuple((_fold(t), 2) for t in entry.get("tags", ()))
    total = 0
    for token in tokens:
        best = max((_field_score(token, f, w) for f, w in fields), default=0)
        total += best
    text = min(1.0, total / (9.0 * len(tokens)))
    return max(text, best_model)


def _age_days(timestamp, now):
    try:
        then = time.mktime(time.strptime(timestamp, _TIMESTAMP_FORMAT)) - time.timezone
    except (TypeError, ValueError, OverflowError):
        return None
    return max(0.0, (now - then) / 86400.0)


def trend_score(timestamp, now=None):
    """0..1: 1 para o que acabou de ser modificado, cai pela metade a cada TREND_HALF_LIFE_DAYS."""
    age = _age_days(timestamp, time.time() if now is None else now)
    if age is None:
        return 0.0
    return 0.5 ** (age / TREND_HALF_LIFE_DAYS)


def _rating_value(row):
    summary = row.get("rating")
    if not summary:
        return UNRATED_VALUE
    return max(0.0, min(1.0, float(summary.get("score", summary.get("average", 0.0))) / 5.0))


def _seeds_of(row):
    """Sementes da linha (aceita o nome antigo `downloads`, de quando o contador era outro)."""
    value = row.get("seeds")
    if value is None:
        value = row.get("downloads")
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _log_norm(value, top):
    return math.log1p(max(0, value)) / math.log1p(top) if top > 0 else 0.0


def origin_value(origin, compatible):
    base = {"local": 1.0, "downloaded": 0.9}.get(origin, 0.0)
    return base if compatible else base * INCOMPATIBLE_ORIGIN_FACTOR


def rank(rows, query_tokens=(), *, brand=None, model=None, sort="relevance", now=None, weights=None):
    """
    Pontua e ordena `rows` (dicts decorados; veja o topo do módulo). Cada linha ganha `rank_score` (0..1) e
    `compatible`. Devolve uma lista nova, sem alterar a ordem de entrada de linhas empatadas (desempate estável
    por data e hash, para ser determinístico).
    """
    sort = SORT_ALIASES.get(sort, sort)
    if sort not in SORTS:
        raise ValueError(f"Ordenação desconhecida: {sort!r}.")
    w = dict(WEIGHTS, **(weights or {}))
    now = time.time() if now is None else now
    top_seeds = max((_seeds_of(r) for r in rows), default=0)
    top_comments = max((int(r.get("comments") or 0) for r in rows), default=0)

    for row in rows:
        compatible = is_compatible(row, brand, model)
        row["compatible"] = compatible
        row["rank_score"] = round(
            w["name"] * name_score(row, query_tokens, model)
            + w["rating"] * _rating_value(row)
            + w["origin"] * origin_value(row.get("origin"), compatible)
            + w["seeds"] * _log_norm(_seeds_of(row), top_seeds)
            + w["comments"] * _log_norm(int(row.get("comments") or 0), top_comments)
            + w["trend"] * trend_score(row.get("timestamp"), now),
            6,
        )

    out = sorted(rows, key=lambda r: r["hash"])
    out.sort(key=lambda r: (r["rank_score"], r.get("timestamp", "")), reverse=True)
    if sort == "relevance":
        return out

    def rating_key(r):
        s = r.get("rating")
        return float(s["score"]) if s else -1.0   # sem nota fica por último em "maior nota"

    keys = {
        "date_desc": (lambda r: r.get("timestamp", ""), True),
        "date_asc": (lambda r: r.get("timestamp", ""), False),
        "rating_desc": (rating_key, True),
        "rating_asc": (lambda r: float(r["rating"]["score"]) if r.get("rating") else 6.0, False),
        "seeds_desc": (_seeds_of, True),
        "seeds_asc": (_seeds_of, False),
        "comments_desc": (lambda r: int(r.get("comments") or 0), True),
    }
    key, reverse = keys[sort]
    # sort estável: a ordem por relevância (acima) vira o desempate
    out.sort(key=key, reverse=reverse)
    return out


# --------------------------------------------------------------------------
# Filtros
# --------------------------------------------------------------------------

def _valid_date(value, field):
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not _DATE_RE.match(value):
        raise ValueError(f"{field} deve estar no formato AAAA-MM-DD.")
    try:
        time.strptime(value, "%Y-%m-%d")
    except ValueError:
        raise ValueError(f"{field} não é uma data válida.") from None
    return value


def apply_filters(rows, *, origins=None, min_rating=None, min_seeds=None, min_comments=None,
                  date_from=None, date_to=None, only_compatible=False, min_downloads=None):
    """
    origins        conjunto de "local" / "downloaded" / "remote" (None = todos)
    min_rating     média mínima (0..5); sem avaliação só passa se for 0/None
    min_seeds / min_comments   mínimos (`min_downloads` é o nome antigo de `min_seeds`)
    date_from / date_to   "AAAA-MM-DD", inclusive, sobre a data de modificação
    only_compatible       mantém só `compatible` (rank() precisa ter rodado antes)
    """
    if origins is not None:
        origins = set(origins)
        if not origins <= set(ORIGINS):
            raise ValueError("Situação inválida no filtro.")
    date_from = _valid_date(date_from, "Data inicial")
    date_to = _valid_date(date_to, "Data final")
    if date_from and date_to and date_from > date_to:
        raise ValueError("A data inicial é depois da data final.")
    try:
        min_rating = float(min_rating) if min_rating not in (None, "") else 0.0
        min_seeds = int((min_seeds if min_seeds is not None else min_downloads) or 0)
        min_comments = int(min_comments or 0)
    except (TypeError, ValueError):
        raise ValueError("Valor de filtro inválido.") from None
    if not 0.0 <= min_rating <= 5.0:
        raise ValueError("A nota mínima deve estar entre 0 e 5.")

    out = []
    for row in rows:
        if origins is not None and row.get("origin") not in origins:
            continue
        if min_rating > 0:
            summary = row.get("rating")
            if not summary or float(summary["average"]) < min_rating:
                continue
        if _seeds_of(row) < min_seeds:
            continue
        if int(row.get("comments") or 0) < min_comments:
            continue
        day = str(row.get("timestamp", ""))[:10]
        if date_from and day < date_from:
            continue
        if date_to and day > date_to:
            continue
        if only_compatible and not row.get("compatible", True):
            continue
        out.append(row)
    return out
