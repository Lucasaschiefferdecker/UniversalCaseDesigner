"""
Agenda `--auto-update` no sistema (sem Qt): Agendador de Tarefas no Windows; timer systemd do usuário
(ou crontab) no Linux. Tudo sem administrador, só para o usuário atual.
"""

import logging
import os
import shutil
import subprocess
import tempfile
from xml.sax.saxutils import escape

from sharing import winsetup

log = logging.getLogger("ucd.updates.scheduler")

AUTO_UPDATE_FLAG = "--auto-update"
TASK_NAME = f"{winsetup.APP_NAME} - Atualizacao"
UNIT = "ucd-update"
CRON_MARK = "# ucd-auto-update"


def _command():
    return winsetup.launch_args(AUTO_UPDATE_FLAG, windowless=True)


def _run(command, text=None):
    try:
        done = subprocess.run(command, input=text, capture_output=True, text=True, errors="replace", timeout=60,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return done.returncode, done.stdout if done.returncode == 0 else done.stderr


# ------------------------------------------------------------------- Windows

def task_xml(hours, args=None, user=None):
    args = list(args or _command())
    user = escape(user if user is not None else winsetup.current_user_id())
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        "  <Triggers><TimeTrigger><StartBoundary>2020-01-01T00:00:00</StartBoundary><Enabled>true</Enabled>"
        f"<Repetition><Interval>PT{int(hours)}H</Interval></Repetition></TimeTrigger></Triggers>\n"
        f'  <Principals><Principal id="Author"><UserId>{user}</UserId>'
        "<LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>\n"
        "  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>"
        "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>"
        "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><StartWhenAvailable>true</StartWhenAvailable>"
        "<RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>"
        "<ExecutionTimeLimit>PT1H</ExecutionTimeLimit><Enabled>true</Enabled></Settings>\n"
        f'  <Actions Context="Author"><Exec><Command>{escape(args[0])}</Command>'
        f"<Arguments>{escape(subprocess.list2cmdline(args[1:]))}</Arguments></Exec></Actions>\n"
        "</Task>\n"
    )


def _windows_set(enabled, hours):
    if not enabled:
        if _run(winsetup.task_query_command(TASK_NAME))[0] != 0:
            return True, ""
        code, out = _run(winsetup.task_delete_command(TASK_NAME))
        return code == 0, "" if code == 0 else out
    fd, path = tempfile.mkstemp(suffix=".xml")
    try:
        with os.fdopen(fd, "w", encoding="utf-16") as f:
            f.write(task_xml(hours))
        code, out = _run(winsetup.task_create_command(path, TASK_NAME))
    finally:
        os.remove(path)
    return code == 0, "" if code == 0 else out


# --------------------------------------------------------------------- Linux

def _systemd_quote(arg):
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$") + '"'


def systemd_units(hours, args=None):
    line = " ".join(_systemd_quote(a) for a in (args or _command()))
    service = f"[Unit]\nDescription={winsetup.APP_NAME} - atualização\n\n[Service]\nType=oneshot\nExecStart={line}\n"
    timer = (f"[Unit]\nDescription={winsetup.APP_NAME} - atualização periódica\n\n[Timer]\nOnStartupSec=5min\n"
             f"OnUnitActiveSec={int(hours)}h\n\n[Install]\nWantedBy=timers.target\n")
    return service, timer


def _unit_dir():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "systemd", "user")


def cron_line(hours, args=None):
    import shlex
    line = " ".join(shlex.quote(a) for a in (args or _command())).replace("%", r"\%")
    when = "0 3 * * *" if hours >= 24 else f"0 */{int(hours)} * * *"
    return f"{when} {line} {CRON_MARK}"


def _cron_set(enabled, hours):
    if not shutil.which("crontab"):
        return (True, "") if not enabled else (False, "nem systemd de usuário nem crontab disponíveis")
    code, out = _run(["crontab", "-l"])
    if code != 0 and "no crontab" not in out.lower():
        return False, out                      # não sobrescreve um crontab que não conseguiu ler
    lines = [l for l in (out.splitlines() if code == 0 else []) if CRON_MARK not in l]
    if enabled:
        lines.append(cron_line(hours))
    code, out = _run(["crontab", "-"], "\n".join(lines) + "\n")
    return code == 0, "" if code == 0 else out


def _linux_set(enabled, hours):
    folder = _unit_dir()
    paths = [os.path.join(folder, UNIT + ext) for ext in (".service", ".timer")]
    systemd = bool(shutil.which("systemctl")) and _run(["systemctl", "--user", "show-environment"])[0] == 0
    if systemd and enabled:
        os.makedirs(folder, exist_ok=True)
        for path, text in zip(paths, systemd_units(hours)):
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        _run(["systemctl", "--user", "daemon-reload"])
        _run(["systemctl", "--user", "enable", UNIT + ".timer"])
        code, out = _run(["systemctl", "--user", "restart", UNIT + ".timer"])
        if code == 0:
            _cron_set(False, hours)
            return True, ""
    if systemd:
        _run(["systemctl", "--user", "disable", "--now", UNIT + ".timer"])
    for path in paths:
        if os.path.exists(path):
            os.remove(path)
    return _cron_set(enabled, hours)


def set_auto_update(enabled, hours=6):
    """Cria/atualiza ou remove o agendamento. Devolve (ok, mensagem de erro)."""
    hours = max(1, min(24, int(hours)))
    try:
        ok, message = (_windows_set if os.name == "nt" else _linux_set)(enabled, hours)
    except OSError as exc:
        ok, message = False, str(exc)
    if not ok:
        log.warning("não foi possível ajustar o agendamento: %s", message)
    return ok, message
