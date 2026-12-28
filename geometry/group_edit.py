"""
Edição em conjunto de objetos IGUAIS (item 4 das correções 0.26), sem Qt.

Quando os objetos selecionados têm a mesma forma e a mesma dimensão (ex.: 3
círculos de mesmo diâmetro), o painel de propriedades passa a tratá-los "como se
fossem um só": cada campo mostra o valor comum, ou fica em branco (\"vários\")
quando os valores diferem, e editar um campo aplica o valor a TODOS. Só o nome
não é editável em conjunto.

Este módulo só decide QUAIS objetos formam um conjunto homogêneo e qual é o valor
comum de cada propriedade; quem aplica é o painel (ui/property_panel.py).
"""

# Dois tamanhos que diferem menos que isto (mm) são tratados como iguais.
SIZE_TOLERANCE_MM = 0.005

# Propriedades que definem a "dimensão" de cada forma.
_SIZE_KEYS = {
    "rectangle": ("largura", "altura"),
    "circle": ("raio",),
}


def common_value(values, tolerance=1e-6):
    """
    Valor comum de uma lista, ou None se os valores diferem (\"vários\").

    Números são comparados com tolerância; qualquer outro tipo, por igualdade.
    Lista vazia também devolve None.
    """

    values = list(values)

    if not values:
        return None

    first = values[0]

    for value in values[1:]:
        if isinstance(first, (int, float)) and isinstance(value, (int, float)) \
                and not isinstance(first, bool) and not isinstance(value, bool):
            if abs(float(first) - float(value)) > tolerance:
                return None
        elif value != first:
            return None

    return first


def is_homogeneous(props_list, tolerance=SIZE_TOLERANCE_MM):
    """
    True se há 2 ou mais objetos e todos têm a mesma forma ("tipo") e a mesma
    dimensão (largura/altura do retângulo ou raio do círculo).

    `props_list`: lista de dicts de get_properties().
    """

    props_list = list(props_list)

    if len(props_list) < 2:
        return False

    shape = props_list[0].get("tipo")

    if shape not in _SIZE_KEYS:
        return False

    if any(props.get("tipo") != shape for props in props_list):
        return False

    for key in _SIZE_KEYS[shape]:
        values = [props.get(key) for props in props_list]

        if any(not isinstance(v, (int, float)) for v in values):
            return False

        if common_value(values, tolerance) is None:
            return False

    return True


def parse_number(text):
    """Converte o texto de um campo em float (aceita vírgula). None se vazio/inválido."""

    if text is None:
        return None

    text = str(text).strip().replace(",", ".")

    if not text:
        return None

    try:
        value = float(text)
    except ValueError:
        return None

    if value != value or value in (float("inf"), float("-inf")):
        return None

    return value


def diameter_from_radius(radius):
    """Diâmetro (mm) mostrado na interface a partir do raio guardado no objeto."""
    return float(radius) * 2.0


def radius_from_diameter(diameter):
    """Raio guardado no objeto a partir do diâmetro digitado na interface."""
    return float(diameter) / 2.0
