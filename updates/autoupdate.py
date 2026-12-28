"""
Atualização sem perguntas (sem Qt): servidor, tarefa agendada (`--auto-update`) e trava entre processos.
"""

import logging
import os
import sys

import app_version
from updates import apply, github, installer
from updates.errors import UpdateError
from updates.github import CheckResult

log = logging.getLogger("ucd.updates.auto")

UPDATED, CURRENT, SKIPPED, FAILED = "updated", "current", "skipped", "failed"


def disabled():
    """Só vale rodando do código-fonte (desenvolvimento)."""
    return not getattr(sys, "frozen", False) and os.environ.get("UCD_DISABLE_UPDATE_CHECK") == "1"


def configured():
    dev = github.dev_overrides_allowed() and os.environ.get("UCD_UPDATE_API_URL")
    return bool(app_version.repo_configured() or dev)


def lock(name):
    """Trava de processo em data/updates/<nome>. Devolve a trava ou None se outro processo a detém."""
    from sharing.instance import ROLE_GUI, InstanceLock
    held = InstanceLock(os.path.join(installer.state_dir(), name), ROLE_GUI)
    return held if held.acquire() else None


def update_now(cancelled=None):
    """
    Confere, baixa e instala sem interação e sem pedir administrador. Devolve (resultado, texto).
    Não mexe nos arquivos enquanto a janela do programa estiver aberta nesta pasta.
    """
    if disabled() or not configured():
        return SKIPPED, "atualização desligada ou repositório não configurado (app_version.py)"
    try:
        apply.cleanup_leftovers(installer.install_dir())
        result = github.check_latest(installer.effective_version())
        if result.status == CheckResult.UP_TO_DATE:
            return CURRENT, "já está na versão mais recente"
        if result.status != CheckResult.AVAILABLE:
            return FAILED, result.message
        target = installer.install_dir()
        setup = github.is_setup_name(result.release.asset_name)
        if not installer.can_write(target):
            return SKIPPED, f"sem permissão de escrita em {target}; a versão {result.release.version} não foi instalada"
        gui = lock("gui")
        if gui is None:
            return SKIPPED, "a janela do programa está aberta; ela mesma cuida da atualização"
        updating = lock("install")
        if updating is None:
            gui.release()
            return SKIPPED, "outra atualização já está em andamento"
        try:
            base = os.path.join(installer.state_dir(), "download")
            path, digest, sig_path = installer.download_release(result.release, cancelled=cancelled, base=base)
            if setup:                                  # o próprio Setup grava a versão instalada
                installer.run_setup(path, digest, sig_path, result.release.tag, visible=False, relaunch=False,
                                    keep_pid=os.getpid())
                return UPDATED, f"atualizado para a versão {result.release.version}"
            with open(path, "rb") as f:
                data = f.read()
            signature = None
            if sig_path:
                with open(sig_path, "rb") as f:
                    signature = f.read()
            apply.verify_package(data, digest, signature, app_version.UPDATE_PUBLIC_KEY_HEX)
            apply.install_data(data, target, bool(getattr(sys, "frozen", False)))
            installer.record_installed(result.release.tag)
        finally:
            updating.release()
            gui.release()
        return UPDATED, f"atualizado para a versão {result.release.version}"
    except (UpdateError, OSError) as exc:
        return FAILED, str(exc)


def run_scheduled():
    """Ponto de entrada de `main.py --auto-update` (Agendador de Tarefas / systemd / cron)."""
    from settings_manager import load_app_settings

    logging.basicConfig(filename=os.path.join(installer.state_dir(), "auto_update.log"), level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", encoding="utf-8")
    if not load_app_settings().auto_update_enabled:
        log.info("atualização automática desativada nas configurações")
        return 0
    status, text = update_now()
    log.info("%s: %s", status, text)
    return 1 if status == FAILED else 0
