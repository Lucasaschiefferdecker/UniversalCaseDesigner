# Linux

## Instalar
Por enquanto a distribuição oficial é o código Python: na página da Release baixe "Source code (zip)", descompacte e, na pasta:

    python3 -m venv .venv
    . .venv/bin/activate
    pip install -r requirements.txt
    python main.py

Só o servidor: `pip install cryptography` e `python main_terminal.py -c server_config.json`.

## Bibliotecas do sistema (Debian/Ubuntu)
    sudo apt install libgl1 libegl1 libxkbcommon-x11-0 libxcb-cursor0 libxcb-icccm4 libxcb-keysyms1 libfontconfig1 libdbus-1-3

Sem `libxcb-cursor0` a janela não abre no X11.

## Diferenças em relação ao Windows
| Recurso | Windows | Linux |
|---|---|---|
| Iniciar a rede com a sessão | Agendador de Tarefas | `~/.config/autostart` |
| Atualização automática agendada | Agendador de Tarefas | timer systemd do usuário ou crontab |
| Regra de firewall | criada pelo programa | **manual** (ex.: `sudo ufw allow 47778/tcp`) |
| Privacidade IPv6 | ajustada pelo programa | **não é alterada** |
| Preferência de placa de vídeo | registro do Windows | variáveis de ambiente |

A porta usada pela rede pode ser outra se a 47778 estiver ocupada.
