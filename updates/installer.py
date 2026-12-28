"""
Orquestração da atualização no lado do programa comum (sem Qt):

    baixar -> pedir administrador (UAC) -> auxiliar elevado instala -> reabrir o programa

O programa comum PERMANECE ABERTO enquanto o auxiliar elevado instala (arquivos em uso são renomeados, não
apagados) e só depois abre a versão nova SEM privilégios de administrador (`--wait-pid` espera esta janela sair).
O módulo P2P em segundo plano não é tocado: continua rodando.
"""

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time

import app_version
from updates import github
from updates.apply import EXIT_APPLY, EXIT_OK, EXIT_VERIFY, verify_package
from updates.errors import PermissionRefused, UpdateError
from updates.versioning import parse_version

log = logging.getLogger("ucd.updates.installer")

STATE_FILENAME = "update_state.json"
ELEVATION_TIMEOUT_MS = 15 * 60 * 1000


def state_dir():
    """Estado da atualização: data/updates (o que ficava em ~/.universal_case_designer é movido uma vez)."""
    from app_paths import data_dir, migrate_legacy_dir
    path = os.path.join(data_dir(), "updates")
    if not os.path.isdir(path):
        legacy = os.path.join(os.path.expanduser("~"), ".universal_case_designer")
        for name in (STATE_FILENAME,):
            old = os.path.join(legacy, name)
            if os.path.isfile(old):
                os.makedirs(path, exist_ok=True)
                try:
                    shutil.move(old, os.path.join(path, name))
                except OSError:
                    pass
    os.makedirs(path, exist_ok=True)
    return path


def work_dir():
    """Pasta de trabalho da atualização (temporários): data/temp/update."""
    from app_paths import temp_dir
    return temp_dir("update")


def install_dir():
    from sharing.winsetup import _main_script
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(_main_script())


# --------------------------------------------------- versão efetivamente instalada

def effective_version(directory=None):
    """
    A maior entre a versão do código e a última Release instalada por esta rotina. Evita um laço infinito de
    atualização se alguém publicar a tag nova sem aumentar APP_VERSION.
    """
    from updates import github
    current = github.current_version()
    try:
        with open(os.path.join(directory or state_dir(), STATE_FILENAME), encoding="utf-8") as f:
            tag = str(json.load(f).get("installed_tag", ""))
    except (OSError, ValueError, AttributeError):
        return current
    a, b = parse_version(tag), parse_version(current)
    if a is not None and b is not None and a > b:
        log.warning("APP_VERSION (%s) está atrás da última Release instalada (%s)", current, tag)
        return tag
    return current


def record_installed(tag, directory=None):
    d = directory or state_dir()
    try:
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, STATE_FILENAME), "w", encoding="utf-8") as f:
            json.dump({"installed_tag": tag}, f)
    except OSError:
        log.warning("não foi possível gravar o estado da atualização", exc_info=True)


# ---------------------------------------------------------------------- download

def download_release(release, progress=None, cancelled=None, base=None):
    """Baixa e confere. Devolve (caminho do zip, sha256, caminho da assinatura ou '')."""
    base = base or work_dir()
    shutil.rmtree(base, ignore_errors=True)
    os.makedirs(base, exist_ok=True)
    is_exe = release.asset_name.lower().endswith(".exe")      # o Setup precisa da extensão .exe para rodar
    zip_path = os.path.join(base, "update.exe" if is_exe else "update.zip")
    digest = github.download(release, zip_path, progress, cancelled)
    sig_path = ""
    if app_version.UPDATE_PUBLIC_KEY_HEX:
        if not release.signature_url:
            raise UpdateError("A Release não tem o arquivo de assinatura exigido.")
        sig_path = os.path.join(base, "update.sig")
        with open(sig_path, "wb") as f:
            f.write(github.fetch_bytes(release.signature_url, 4096))
    return zip_path, digest, sig_path


# ------------------------------------------------------------------- instalador

def can_write(directory):
    """Teste real de escrita (no Windows, os.access não considera as permissões da pasta)."""
    try:
        with tempfile.TemporaryFile(dir=directory):
            return True
    except OSError:
        return False


def setup_args(path, tag, *, visible, relaunch, keep_pid=None):
    args = [path, "/SILENT" if visible else "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-",
            f"/TAG={tag}", f"/RELAUNCH={int(relaunch)}"]
    if keep_pid:
        args.append(f"/KEEPPID={keep_pid}")
    return args


def run_setup(path, sha256, sig_path, tag, *, visible, relaunch, keep_pid=None, run=subprocess.run):
    """
    Confere o Setup baixado e o executa em modo silencioso. Ele encerra o programa, instala na mesma pasta e,
    com `relaunch`, o reabre; por isso, na janela, esta chamada normalmente nem chega a voltar.
    """
    with open(path, "rb") as f:
        data = f.read()
    signature = None
    if sig_path:
        with open(sig_path, "rb") as f:
            signature = f.read()
    verify_package(data, sha256, signature, app_version.UPDATE_PUBLIC_KEY_HEX)
    args = setup_args(path, tag, visible=visible, relaunch=relaunch, keep_pid=keep_pid)
    try:
        code = run(args, cwd=os.path.dirname(path), env=restart_env(), timeout=ELEVATION_TIMEOUT_MS / 1000).returncode
    except (OSError, subprocess.SubprocessError) as exc:
        raise UpdateError(f"Não foi possível executar o instalador: {exc}") from exc
    if code != 0:
        raise UpdateError(f"O instalador não concluiu (código {code}): permissão recusada ou instalação cancelada.")


# --------------------------------------------------------------------- elevação

def _elevate(args):
    """Roda `args` com administrador e devolve o código de saída. PermissionError = usuário recusou."""
    if os.name == "nt":
        from sharing.winsetup import _shell_execute_runas
        return _shell_execute_runas(args, ELEVATION_TIMEOUT_MS)
    # Linux/macOS (desenvolvimento): tenta sem elevar; se a pasta não for gravável, usa pkexec quando existir.
    cmd = list(args)
    if not os.access(install_dir(), os.W_OK) and shutil.which("pkexec"):
        cmd = ["pkexec"] + cmd
    try:
        return subprocess.run(cmd, timeout=ELEVATION_TIMEOUT_MS / 1000).returncode
    except OSError as exc:
        raise PermissionError(str(exc)) from exc


def run_install(zip_path, sha256, sig_path="", elevate=None):
    """Pede a permissão de administrador e instala. Levanta PermissionRefused ou UpdateError."""
    from sharing.winsetup import ELEVATED_UPDATE_FLAG, launch_args
    elevate = elevate or _elevate
    extra = [sig_path] if sig_path else []
    args = launch_args(ELEVATED_UPDATE_FLAG, zip_path, sha256, install_dir(), *extra)
    try:
        code = elevate(args)
    except PermissionError as exc:
        raise PermissionRefused(str(exc)) from exc
    except OSError as exc:
        raise UpdateError(f"Não foi possível pedir a permissão de administrador: {exc}") from exc
    if code == EXIT_OK:
        return
    if code == EXIT_VERIFY:
        raise UpdateError("A conferência de segurança do pacote falhou. Nada foi alterado.")
    if code == EXIT_APPLY:
        raise UpdateError("Não foi possível instalar. Nada foi alterado; o programa continua na versão atual.")
    raise UpdateError(f"A instalação terminou com erro ({code}). Nada foi alterado.")


def cleanup_work_dir():
    shutil.rmtree(work_dir(), ignore_errors=True)


# --------------------------------------------------------------------- reinício

def relaunch(wait_pid=None):
    """Abre a versão nova (sem privilégios) depois que este processo sair."""
    from sharing.winsetup import WAIT_PID_FLAG, launch_args
    flags = [WAIT_PID_FLAG, str(wait_pid if wait_pid is not None else os.getpid())]
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 0x8)
                                   | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200))
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(launch_args(*flags), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True, cwd=install_dir(), env=restart_env(), **kwargs)


def restart_env():
    """O executável onefile que abre a si mesmo precisa extrair de novo (PyInstaller >= 6.9)."""
    return dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")


def wait_for_pid(pid, timeout=60.0, poll=0.2):
    """Espera o processo `pid` terminar (usado logo na abertura, antes do Qt)."""
    deadline = time.monotonic() + timeout
    if os.name == "nt":
        import ctypes
        SYNCHRONIZE = 0x00100000
        handle = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))
        if not handle:
            return True
        try:
            ctypes.windll.kernel32.WaitForSingleObject(handle, int(timeout * 1000))
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
        return True
    while time.monotonic() < deadline:
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
        time.sleep(poll)
    return False
