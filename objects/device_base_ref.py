"""
Marcador (sentinela) usado para representar a BASE do aparelho
quando ela é selecionada na interface.

A base NÃO é um objeto comum da cena: ela não tem ``object_type``,
não fica na lista ``GraphicsView.selected_items`` e não guarda
nenhum dado próprio — os dados reais continuam vivendo unicamente
em ``Project.device_height_mm`` / ``device_width_mm`` /
``device_thickness_mm`` / ``device_corner_radius_mm`` (ver
project/project.py), a mesma fonte já usada por
"Dimensões do Aparelho..." (ui/device_dimensions_dialog.py).

Este módulo existe só para dar ao ``GraphicsView`` uma forma de
avisar o ``PropertyPanel`` (através do sinal ``object_selected``,
que já aceita qualquer objeto) de que a seleção atual é a base, e
não um retângulo/círculo qualquer — sem precisar de uma segunda
fonte de dados nem de transformar a base num objeto arrastável/
copiável/excluível da cena.
"""


class DeviceBaseSelection:
    """Classe marcadora; propositalmente não guarda nenhum estado."""
    pass


# Instância única (sentinela) compartilhada por toda a aplicação.
DEVICE_BASE_SELECTION = DeviceBaseSelection()
