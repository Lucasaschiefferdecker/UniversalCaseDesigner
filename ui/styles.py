# Estilos QSS compartilhados entre as abas dock (Projeto, Formas
# rápidas, Conjuntos salvos, Propriedades), para manter fonte,
# peso e espaçamento consistentes em toda a interface, em vez de
# cada aba definir o seu próprio tamanho "no olho".

# Título de seção dentro de uma aba (ex.: "Faces do aparelho",
# "Objetos", "Formas rápidas", "Conjuntos salvos").
SECTION_TITLE_STYLE = """
    font-weight:bold;
    font-size:12px;
"""

# Texto secundário/informativo, discreto (ex.: marca/modelo do
# aparelho na aba Projeto).
SECONDARY_LABEL_STYLE = """
    color:gray;
    font-size:11px;
"""

# Margens e espaçamento internos padrão de uma aba dock.
PANEL_MARGINS = (8, 8, 8, 8)
PANEL_SPACING = 6

# Painel de Propriedades: bem mais compacto que os demais, pois tem muitos
# campos empilhados (margens e espaçamento menores = mais campos visíveis
# sem precisar rolar).
PROPERTY_PANEL_MARGINS = (6, 4, 6, 4)
PROPERTY_PANEL_SPACING = 1
