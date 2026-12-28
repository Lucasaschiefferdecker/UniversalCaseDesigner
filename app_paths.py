"""
Caminhos de arquivos que ficam ao lado do próprio programa (pasta
"data"), em vez da pasta de dados do usuário/SO.

Diferente do Auto Save de projetos (project/save_manager.py), que
usa QStandardPaths.AppDataLocation de propósito (para não perder o
projeto do usuário se a pasta do programa for apagada/atualizada),
os itens deste módulo são configuração/conteúdo do próprio
programa: se alguém copiar a pasta do programa para outro lugar
(ou outro computador), esses arquivos vão junto.

REGRA: tudo o que o programa GRAVA de si mesmo mora em "data" (configurações do usuário, rede P2P, identidade,
Auto Save, logs, banco temporário, temporários, pacotes baixados, biblioteca...). Apagar a pasta "data" devolve o
programa ao estado de fábrica: ela é recriada sozinha, vazia, na próxima abertura.
Arquivos de configuração do DESENVOLVEDOR (não criados pelo usuário) ficam FORA de "data", na pasta raiz ao lado do
main.py: medidas_padrao.json (medidas padrão dos furos), reference_nodes.json (nós de referência) e
server_config.example.json.

Usado por:
- ui/layout_manager.py (disposição salva das abas do editor)
- library_manager.py (conjuntos salvos na aba "Conjuntos salvos")
- settings_manager.py, sharing/service.py (p2p), project/save_manager.py (autosave), logging_config.py
"""

import os
import shutil
import sys
import tempfile


def app_root_dir():
    """
    Pasta onde os arquivos do programa estão: a pasta do
    executável (quando empacotado, ex.: PyInstaller) ou a pasta do
    próprio script principal (main.py), quando rodando direto do
    código-fonte.
    """

    if getattr(sys, "frozen", False):

        return os.path.dirname(
            sys.executable
        )

    # Este módulo mora na raiz do programa. (Usar o __main__ criava "engine/data" nos processos auxiliares
    # abertos com "python -m engine....".)
    return os.path.dirname(
        os.path.abspath(__file__)
    )


def data_root():
    """
    Pasta "data" do programa. No Linux, um programa compilado instalado numa pasta só de leitura (ex.: /opt)
    usa ~/.local/share/universal-case-designer, porque ali não existe o "data" gravável que o Setup cria no Windows.
    """
    root = app_root_dir()
    local = os.path.join(root, "data")
    if os.name != "nt" and getattr(sys, "frozen", False):
        probe = local if os.path.isdir(local) else root
        if not os.access(probe, os.W_OK):
            base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
            return os.path.join(base, "universal-case-designer")
    return local


def data_dir(*subpaths):
    """
    Pasta "data" ao lado dos arquivos do programa, criando-a (e
    quaisquer subpastas pedidas em `subpaths`) se ainda não
    existir.

    Exemplo: data_dir("library", "sets") -> ".../data/library/sets"
    """

    path = os.path.join(
        data_root(),
        *subpaths
    )

    os.makedirs(
        path,
        exist_ok=True
    )

    return path


def temp_dir(*subpaths):
    """Pasta de temporários do programa: data/temp (recriada sozinha)."""
    return data_dir("temp", *subpaths)


def use_data_temp():
    """
    Faz `tempfile` (mkstemp, TemporaryDirectory...) usar data/temp em vez da pasta temporária do sistema, para que
    nenhum temporário fique fora de "data". Se a pasta não puder ser criada/gravada, o padrão do sistema continua.
    Devolve o caminho usado (ou None).
    """
    try:
        path = temp_dir()
        probe = tempfile.NamedTemporaryFile(dir=path, delete=True)
        probe.close()
    except OSError:
        return None
    tempfile.tempdir = path
    return path


def migrate_legacy_dir(old_dir, new_dir):
    """
    Uma vez só: MOVE (não copia) o que versões anteriores guardavam em `old_dir` (pasta do usuário/SO) para
    `new_dir` (dentro de data). Mover é de propósito: depois de apagar "data" o programa volta mesmo ao estado de
    fábrica, sem puxar de volta dados antigos de fora. Nunca sobrescreve nada. Devolve quantos itens moveu.
    """
    if not old_dir or not os.path.isdir(old_dir):
        return 0
    if os.path.abspath(old_dir) == os.path.abspath(new_dir):
        return 0
    moved = 0
    try:
        os.makedirs(new_dir, exist_ok=True)
        for name in os.listdir(old_dir):
            target = os.path.join(new_dir, name)
            if os.path.exists(target):
                continue
            try:
                shutil.move(os.path.join(old_dir, name), target)
                moved += 1
            except OSError:
                continue
        try:
            os.rmdir(old_dir)       # só se ficou vazia
        except OSError:
            pass
    except OSError:
        return moved
    return moved
