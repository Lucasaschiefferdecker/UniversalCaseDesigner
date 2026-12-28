"""
Universal Case Designer — versão SEM INTERFACE, só para servidores.

Mantém um nó da rede P2P ligado (ponto de entrada, hospedagem de pacotes e, se quiser, relay), lendo tudo de um
arquivo de configuração. Não abre janela e NÃO importa Qt: roda em Linux/Windows sem ambiente gráfico.

    python main_terminal.py --write-example server_config.json     # cria um arquivo de exemplo
    python main_terminal.py --check -c server_config.json          # só valida
    python main_terminal.py --show-id -c server_config.json        # id do nó e convite(s) para divulgar
    python main_terminal.py -c server_config.json                  # roda (Ctrl+C / SIGTERM encerram com calma)

A aplicação com interface continua sendo `main.py`. Detalhes: docs/usuario/SERVIDOR_TERMINAL.md e sharing/headless.py.
"""

import sys

# Auxiliar com administrador (o servidor pede o UAC e reabre este arquivo só para isto): roda
# `netsh interface ipv6 set privacy state=disabled` e termina. Veja sharing/winsetup.py.
if "--elevated-ipv6-setup" in sys.argv:

    from sharing.winsetup import run_elevated_ipv6_helper

    sys.exit(run_elevated_ipv6_helper())

from sharing.headless import main

if __name__ == "__main__":
    sys.exit(main())
