"""
Persistência da disposição das abas (docks) do editor em disco.

Guarda (e depois recarrega) o layout do QMainWindow interno usado
pelo editor (`EditorPage.dock_area`) numa pasta "data", criada ao
lado dos próprios arquivos do programa — e não na pasta de dados
do usuário/SO usada pelo SaveManager para o Auto Save. Assim, quem
copiar a pasta do programa para outro lugar (ou outro computador)
leva a interface salva junto.

Este módulo não conhece a interface gráfica além do tipo
QByteArray: só sabe gravar/ler o "estado" que o próprio Qt já sabe
gerar (QMainWindow.saveState()/restoreState()). Quem decide o que
fazer com o resultado (avisar o usuário, aplicar automaticamente
ao abrir o editor etc.) é a camada de UI (EditorPage).
"""

import os

from PySide6.QtCore import QByteArray

from app_paths import data_dir


# Nome do arquivo onde a disposição das abas fica salva.
INTERFACE_LAYOUT_FILENAME = "interface_layout.dat"


def get_interface_layout_path():

    return os.path.join(
        data_dir(),
        INTERFACE_LAYOUT_FILENAME
    )


def save_interface_layout(state):
    """
    Salva em disco o estado atual das abas (posição, tamanho e
    visibilidade). `state` é o QByteArray retornado por
    QMainWindow.saveState().

    Levanta OSError em caso de falha; quem chama decide como
    avisar o usuário.
    """

    path = get_interface_layout_path()

    with open(path, "wb") as f:

        f.write(
            bytes(state)
        )


def load_interface_layout():
    """
    Lê do disco a última disposição de abas salva pelo usuário.

    Retorna um QByteArray pronto para ser usado em
    QMainWindow.restoreState(), ou None se nunca houve nada salvo
    (ou o arquivo estiver ilegível).
    """

    path = get_interface_layout_path()

    if not os.path.exists(path):
        return None

    try:

        with open(path, "rb") as f:
            data = f.read()

    except OSError:

        return None

    if not data:
        return None

    return QByteArray(data)
