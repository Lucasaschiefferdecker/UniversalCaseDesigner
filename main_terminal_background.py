"""Inicializador Windows sem janela para o nó terminal do Universal Case Designer.
Ao abrir o EXE, cria server_config.json se necessário e mantém o servidor em background.
Logs ficam em server.log, ao lado do executável.
"""
import json
import os
import sys
import traceback
from pathlib import Path

from console_io import attach_parent_console
from sharing.headless import example_config, main


def app_dir():
    # PyInstaller onefile: sys.executable aponta para o EXE real.
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent


def main_background():
    base = app_dir()
    os.chdir(base)
    from updates.installer import can_write

    if not can_write(str(base)):             # instalado em Arquivos de Programas: só data/ é gravável
        base = base / "data"
        base.mkdir(exist_ok=True)
        os.chdir(base)
    config_path = base / "server_config.json"
    log_path = base / "server-startup-error.log"
    try:
        if not config_path.exists():
            cfg = example_config()
            cfg.setdefault("logging", {})["console"] = False
            cfg["logging"]["file"] = "server.log"
            config_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        else:
            # O EXE foi pensado para background: não escreve em console inexistente.
            cfg = json.loads(config_path.read_text(encoding="utf-8"))
            cfg.setdefault("logging", {})["console"] = False
            cfg["logging"]["file"] = cfg.get("logging", {}).get("file") or "server.log"
            config_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return main(["--config", str(config_path)])
    except BaseException:
        try:
            log_path.write_text(traceback.format_exc(), encoding="utf-8")
        except OSError:
            pass
        return 1


def run(argv):
    """Sem opções: modo oculto (cria a configuração se faltar). Com opções: as mesmas de main_terminal.py."""
    if not argv:
        return main_background()
    attach_parent_console()     # o .exe não tem console próprio: mostra a resposta no terminal que o chamou
    return main(list(argv))


if __name__ == "__main__":
    # Auxiliar com administrador: o servidor pede o UAC e reabre este executável só para isto.
    if "--elevated-ipv6-setup" in sys.argv:
        from sharing.winsetup import run_elevated_ipv6_helper

        raise SystemExit(run_elevated_ipv6_helper())
    raise SystemExit(run(sys.argv[1:]))
