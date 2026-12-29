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
    if getattr(sys, "frozen", False):
        from sharing.server_service import sync_panel

        sync_panel(str(base))                # painel na mesma pasta, sempre da mesma versão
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


def _service_action(argv):
    """Windows, executável: instalação no arranque. Devolve o código de saída ou None para seguir normalmente."""
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return None
    from sharing import server_service as service

    if argv[:1] == [service.ELEVATED_FLAG]:
        return service.run_elevated(argv[1:])
    if argv == [service.UNINSTALL_FLAG]:
        return 0 if service.request("uninstall") else 1
    if argv == [service.INSTALL_FLAG]:
        return 0 if service.request("install") else 1
    if not argv:                             # padrão: instala no arranque; se recusar o UAC, roda só agora
        if service.installed():
            from sharing.winsetup import _run_hidden

            if service.needs_reinstall() and service.request("install"):
                return 0

            _run_hidden(["schtasks", "/Run", "/TN", service.TASK_NAME])
            return 0
        if service.request("install"):
            return 0
    return None


def run(argv):
    """Sem opções: modo oculto (cria a configuração se faltar). Com opções: as mesmas de main_terminal.py."""
    code = _service_action(list(argv))
    if code is not None:
        return code
    if not argv or list(argv) in (["--service-run"], ["--no-service"]):
        return main_background()
    attach_parent_console()     # o .exe não tem console próprio: mostra a resposta no terminal que o chamou
    return main(list(argv))


if __name__ == "__main__":
    # Auxiliar com administrador: o servidor pede o UAC e reabre este executável só para isto.
    if "--elevated-ipv6-setup" in sys.argv:
        from sharing.winsetup import run_elevated_ipv6_helper

        raise SystemExit(run_elevated_ipv6_helper())
    raise SystemExit(run(sys.argv[1:]))
