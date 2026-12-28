"""
Mostrar um arquivo no gerenciador de arquivos do sistema (botão "Ver" dos projetos recentes). Sem Qt.

Windows: Explorer com o arquivo selecionado; macOS: Finder (open -R); Linux: abre a pasta (xdg-open).
"""

import os
import subprocess
import sys


def reveal_command(path, platform=None):
    """Lista de argumentos que abre o local do arquivo `path` já com ele marcado (quando o sistema permite)."""
    platform = platform or sys.platform
    full = os.path.abspath(path)
    if platform.startswith("win"):
        return ["explorer", f"/select,{os.path.normpath(full)}"]
    if platform == "darwin":
        return ["open", "-R", full]
    return ["xdg-open", os.path.dirname(full)]


def reveal_in_file_manager(path, platform=None, runner=None):
    """Abre o explorador no arquivo. Devolve True se o comando foi disparado, False se falhou."""
    try:
        (runner or subprocess.Popen)(reveal_command(path, platform))
        return True
    except (OSError, ValueError):
        return False
