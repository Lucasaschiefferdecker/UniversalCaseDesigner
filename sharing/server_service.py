"""
Servidor no arranque do Windows (só o UCD-Servidor.exe compilado, sem Qt).

Pede administrador UMA vez: copia o servidor para %ProgramData%\\UCD-Servidor, libera o firewall, desativa os
endereços IPv6 temporários e cria uma tarefa que roda no arranque, sem ninguém logado. A tarefa usa a conta
restrita "Serviço local" (não é administrador), que só pode alterar a própria pasta: é o suficiente para a
atualização automática, e uma falha no servidor não dá controle do computador.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from xml.sax.saxutils import escape

from sharing import winsetup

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
        shutil.copy2(source_exe, target)
    from glob import escape as glob_escape, glob
    panel = next(iter(sorted(glob(os.path.join(glob_escape(origin), "UCD-Painel*.exe")))), "")
    if panel and os.path.normcase(origin) != os.path.normcase(folder):
        shutil.copy2(panel, os.path.join(folder, "UCD-Painel.exe"))
    for name in ("server_config.json", "reference_nodes.json", "LICENSE.txt", "data"):
        src, dst = os.path.join(origin, name), os.path.join(folder, name)
        if os.path.exists(dst) or not os.path.exists(src):
            continue
        (shutil.copytree if os.path.isdir(src) else shutil.copy2)(src, dst)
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
        return code
    if argv[:1] != ["install"]:
        return 2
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
        f.write(TASK_NAME)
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
