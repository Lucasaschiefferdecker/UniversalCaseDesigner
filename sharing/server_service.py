"""
Servidor no arranque do Windows (só o UCD-Servidor.exe compilado, sem Qt).

Pede administrador UMA vez: copia o servidor para %ProgramData%\\UCD-Servidor, libera o firewall, desativa os
endereços IPv6 temporários e cria uma tarefa que roda no arranque, sem ninguém logado. A tarefa usa a conta
restrita "Serviço local" (não é administrador), que só pode alterar a própria pasta: é o suficiente para a
atualização automática, e uma falha no servidor não dá controle do computador.

O painel (UCD-Painel) vem embutido no executável do servidor e é gravado na mesma pasta dele (`sync_panel`),
por isso é sempre da mesma versão, inclusive depois de uma atualização automática.
"""
import filecmp
import os
import shutil
import subprocess
import sys
import tempfile
from xml.sax.saxutils import escape

import app_version
from sharing import winsetup
from updates.versioning import is_newer

PANEL_NAME = "UCD-Painel" + (".exe" if os.name == "nt" else "")
SHORTCUT_NAME = "UCD - Painel do servidor.lnk"
TASK_NAME = "UCD-Servidor"
RULE_NAME = "UCD-Servidor"
INSTALL_FLAG = "--install-service"
UNINSTALL_FLAG = "--uninstall-service"
SERVICE_FLAG = "--service-run"
NO_SERVICE_FLAG = "--no-service"
ELEVATED_FLAG = "--elevated-service-setup"      # seguido de `install` ou `uninstall`
MARKER = "servico.instalado"
# SIDs (valem em qualquer idioma do Windows)
SYSTEM, ADMINS, LOCAL_SERVICE, USERS = "S-1-5-18", "S-1-5-32-544", "S-1-5-19", "S-1-5-32-545"


def service_dir():
    return os.path.join(os.environ.get("ProgramData") or r"C:\ProgramData", "UCD-Servidor")


def installed():
    # Um arquivo, e não `schtasks /Query`: sem administrador a tarefa pode nem ser visível.
    return os.path.isfile(os.path.join(service_dir(), MARKER))


def embedded_panel():
    """Painel embutido no executável compilado (ver build/servidor.spec), ou None."""
    base = getattr(sys, "_MEIPASS", None)
    path = os.path.join(base, "painel", "UCD-Painel.bin") if base else ""
    return path if os.path.isfile(path) else None


def _replace_file(source, target):
    """Troca `target` por uma cópia de `source`, mesmo com o destino em execução (Windows: renomeia o antigo)."""
    tmp, old = target + ".ucd-new", target + ".ucd-old"
    shutil.copy2(source, tmp)
    os.chmod(tmp, 0o755)
    try:
        os.replace(tmp, target)
    except OSError:
        if os.path.exists(old):
            os.remove(old)
        os.replace(target, old)
        os.replace(tmp, target)


def sync_panel(folder, source=None):
    """Grava/atualiza o painel em `folder`. Nunca impede o servidor de subir."""
    source = source or embedded_panel()
    if not source:
        return False
    target = os.path.join(folder, PANEL_NAME)
    try:
        if os.path.isfile(target) and filecmp.cmp(source, target, shallow=False):
            return False
        _replace_file(source, target)
    except OSError:
        return False
    return True


def needs_reinstall(exe=None, folder=None):
    """
    True se `exe` (o que o usuário acabou de abrir) deve substituir o servidor já instalado: é outro conteúdo e
    não é de versão mais antiga. Vale também para uma Release relançada com o mesmo número.
    """
    exe = exe or sys.executable
    folder = folder or service_dir()
    target = os.path.join(folder, "UCD-Servidor.exe")
    try:
        if os.path.normcase(os.path.abspath(exe)) == os.path.normcase(os.path.abspath(target)):
            return False
        with open(os.path.join(folder, MARKER), encoding="utf-8") as f:
            installed_version = f.read().strip()
        if is_newer(installed_version, app_version.APP_VERSION):
            return False
        return not os.path.isfile(target) or not filecmp.cmp(exe, target, shallow=False)
    except OSError:
        return False


def shortcut_path():
    base = os.environ.get("ProgramData") or r"C:\ProgramData"
    return os.path.join(base, "Microsoft", "Windows", "Start Menu", "Programs", SHORTCUT_NAME)


def shortcut_command(folder):
    """Atalho no Menu Iniciar (todos os usuários) para o painel."""
    def quoted(text):
        return "'" + text.replace("'", "''") + "'"

    script = (f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut({quoted(shortcut_path())}); "
              f"$s.TargetPath = {quoted(os.path.join(folder, 'UCD-Painel.exe'))}; "
              f"$s.WorkingDirectory = {quoted(folder)}; $s.Save()")
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]


def task_xml(exe):
    """No arranque e a cada 5 minutos (reabre após atualização ou queda); com um em execução, ignora."""
    repeat = "<Repetition><Interval>PT5M</Interval></Repetition><Enabled>true</Enabled>"
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        f"  <Triggers><BootTrigger>{repeat}</BootTrigger>"
        f"<TimeTrigger>{repeat.replace('<Enabled>', '<StartBoundary>2020-01-01T00:00:00</StartBoundary><Enabled>')}"
        "</TimeTrigger></Triggers>\n"
        f'  <Principals><Principal id="Author"><UserId>{LOCAL_SERVICE}</UserId>'
        "<RunLevel>LeastPrivilege</RunLevel></Principal></Principals>\n"
        "  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>"
        "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>"
        "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><StartWhenAvailable>true</StartWhenAvailable>"
        "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit><Enabled>true</Enabled></Settings>\n"
        f'  <Actions Context="Author"><Exec><Command>{escape(exe)}</Command>'
        f"<Arguments>{SERVICE_FLAG}</Arguments>"
        f"<WorkingDirectory>{escape(os.path.dirname(exe))}</WorkingDirectory></Exec></Actions>\n"
        "</Task>\n")


def permission_command(folder):
    return ["icacls", folder, "/inheritance:r", "/grant:r", f"*{SYSTEM}:(OI)(CI)F", f"*{ADMINS}:(OI)(CI)F",
            f"*{LOCAL_SERVICE}:(OI)(CI)M", f"*{USERS}:(OI)(CI)RX"]


def firewall_commands(exe):
    delete, add = winsetup.firewall_commands([exe], RULE_NAME)
    return delete, [a if not a.startswith("profile=") else "profile=any" for a in add]


def _copy_files(source_exe, folder):
    """Copia o executável e, só se ainda não existirem no destino, a configuração e os dados ao lado dele."""
    os.makedirs(folder, exist_ok=True)
    target = os.path.join(folder, "UCD-Servidor.exe")
    origin = os.path.dirname(source_exe)
    if os.path.normcase(source_exe) != os.path.normcase(target):
        if os.path.exists(target):
            _replace_file(source_exe, target)
        else:
            shutil.copy2(source_exe, target)
    from glob import escape as glob_escape, glob
    panel = next(iter(sorted(glob(os.path.join(glob_escape(origin), "UCD-Painel*.exe")))), "")
    if panel and os.path.normcase(origin) != os.path.normcase(folder):
        _replace_file(panel, os.path.join(folder, "UCD-Painel.exe"))
    for name in ("server_config.json", "reference_nodes.json", "LICENSE.txt", "data"):
        src, dst = os.path.join(origin, name), os.path.join(folder, name)
        if os.path.exists(dst) or not os.path.exists(src):
            continue
        (shutil.copytree if os.path.isdir(src) else shutil.copy2)(src, dst)
    sync_panel(folder)                      # o painel embutido vale sobre um que estivesse ao lado
    return target


def run_elevated(argv, run=None, source=None, folder=None):
    """Roda COM administrador. 0 = sucesso."""
    run = run or winsetup._run_hidden
    folder = folder or service_dir()
    marker = os.path.join(folder, MARKER)
    if argv[:1] == ["uninstall"]:
        run(["schtasks", "/End", "/TN", TASK_NAME])
        code = run(winsetup.task_delete_command(TASK_NAME))
        run(firewall_commands(os.path.join(folder, "UCD-Servidor.exe"))[0])
        if code == 0 and os.path.exists(marker):
            os.remove(marker)
        try:
            os.remove(shortcut_path())
        except OSError:
            pass
        return code
    if argv[:1] != ["install"]:
        return 2
    if os.path.exists(marker):                  # reinstalação por cima: encerra o servidor antigo
        run(["schtasks", "/End", "/TN", TASK_NAME])
        run(["taskkill", "/F", "/IM", "UCD-Servidor.exe",
             "/FI", f"PID ne {os.getpid()}", "/FI", f"PID ne {os.getppid()}"])
    try:
        target = _copy_files(source or sys.executable, folder)
        fd, xml = tempfile.mkstemp(suffix=".xml")
        with os.fdopen(fd, "w", encoding="utf-16") as f:
            f.write(task_xml(target))
    except OSError:
        return 1
    try:
        delete, add = firewall_commands(target)
        run(delete)                                             # falha se a regra ainda não existe
        for command in (permission_command(folder), add, winsetup.task_create_command(xml, TASK_NAME)):
            code = run(command)
            if code != 0:
                return code
    finally:
        os.remove(xml)
    run(winsetup.IPV6_PRIVACY_COMMAND)                          # melhor esforço
    with open(marker, "w", encoding="utf-8") as f:
        f.write(app_version.APP_VERSION)
    if os.path.isfile(os.path.join(folder, "UCD-Painel.exe")):
        run(shortcut_command(folder))                       # melhor esforço
    run(["schtasks", "/Run", "/TN", TASK_NAME])
    return 0


def request(action, elevate=None):
    """Pede o UAC (se preciso) e instala/remove. False se recusado ou se falhou."""
    if winsetup.is_windows_admin():
        return run_elevated([action]) == 0
    try:
        return (elevate or winsetup._shell_execute_runas)(winsetup.launch_args(ELEVATED_FLAG, action)) == 0
    except OSError:                                             # inclui PermissionError (UAC recusado)
        return False
