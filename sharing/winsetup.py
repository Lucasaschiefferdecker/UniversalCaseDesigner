"""
Integração do módulo P2P com o Windows (sem Qt).

Três coisas, e só estas (a lista é mostrada ao usuário ANTES do pedido de administrador; veja
`preconfig_changes()` e `admin_preconfig_text()`):

1. REGRA DE FIREWALL de entrada para o programa (perfis Privado e Domínio). Exige administrador, então é feita
   por um processo auxiliar ELEVADO (o próprio programa com `--elevated-firewall-setup`), iniciado com UM único
   pedido do UAC. O auxiliar só roda `netsh advfirewall` e termina; nada fica residente com privilégio.
2. PRIVACIDADE IPv6: `netsh interface ipv6 set privacy state=disabled`. Desliga os endereços IPv6 "temporários" do
   Windows (que mudam de tempo em tempo), para o endereço IPv6 do computador/servidor ficar estável e os outros nós
   conseguirem achá-lo. É feito pelo mesmo auxiliar elevado (e, se só ele faltar, por um auxiliar só dele). O estado
   é conferido sem administrador (`netsh interface ipv6 show privacy`); o comando só é repetido se voltou a "enabled".
3. INICIALIZAÇÃO AUTOMÁTICA do módulo em segundo plano pelo AGENDADOR DE TAREFAS do Windows (como o Chrome faz):
   uma tarefa "ao fazer logon" do usuário atual, sem privilégio elevado (`RunLevel=LeastPrivilege`). Nunca um
   serviço oculto. Primeiro tenta criar/remover a tarefa sem administrador; se o Windows negar, usa o mesmo
   auxiliar elevado do firewall (`--elevated-task-setup`). A entrada antiga do Registro (`...\\Run`, usada na
   primeira versão da Fase 14) é removida ao registrar e ao desregistrar.

No Linux só existe a inicialização automática (XDG autostart, `LinuxIntegration`); nos demais sistemas
`default_integration()` devolve uma integração nula que não faz nada.
Todas as chamadas ao sistema passam por funções pequenas e substituíveis, para testar sem Windows.
"""

import logging
import os
import subprocess
import sys
from dataclasses import dataclass

log = logging.getLogger("ucd.sharing.winsetup")

APP_NAME = "Universal Case Designer"
FIREWALL_RULE_NAME = f"{APP_NAME} - Rede P2P"
TASK_NAME = f"{APP_NAME} - Rede P2P"
# Entrada do Registro usada antes (só é apagada, nunca mais criada).
AUTOSTART_VALUE_NAME = "UniversalCaseDesignerP2P"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

BACKGROUND_FLAG = "--p2p-background"
ELEVATED_FIREWALL_FLAG = "--elevated-firewall-setup"
ELEVATED_TASK_FLAG = "--elevated-task-setup"   # seguido de `create <arquivo.xml>` ou `delete`
ELEVATED_IPV6_FLAG = "--elevated-ipv6-setup"   # auxiliar com administrador: só o comando de privacidade IPv6
ELEVATED_UPDATE_FLAG = "--elevated-update"     # atualização automática (updates/apply.py)
WAIT_PID_FLAG = "--wait-pid"                   # espera um processo terminar antes de abrir (reinício pós-atualização)

ERROR_CANCELLED = 1223   # o usuário recusou o UAC

# Comando mostrado ao usuário (transparência) e executado com administrador.
IPV6_PRIVACY_COMMAND = ["netsh", "interface", "ipv6", "set", "privacy", "state=disabled"]
IPV6_PRIVACY_TEXT = "netsh interface ipv6 set privacy state=disabled"
IPV6_PRIVACY_SHOW_COMMAND = ["netsh", "interface", "ipv6", "show", "privacy"]

# Pedaços de palavra (sem acento, para sobreviver à codificação do console) que dizem "desligado" / "ligado" na
# saída de `netsh interface ipv6 show privacy`, em vários idiomas. "Desligado" é testado primeiro.
_DISABLED_WORDS = ("disabl", "desabil", "desativ", "deshabil", "desactiv", "sactiv", "deaktiv")
_ENABLED_WORDS = ("enabl", "habilit", "ativad", "activ", "aktiv")


@dataclass
class SetupResult:
    ok: bool
    message: str = ""
    cancelled: bool = False   # o usuário recusou a permissão de administrador


# --------------------------------------------------------------------------
# Como o programa é iniciado
# --------------------------------------------------------------------------

def _main_script():
    main_module = sys.modules.get("__main__")
    path = getattr(main_module, "__file__", None)
    if path:
        return os.path.abspath(path)
    return os.path.abspath("main.py")


def program_paths():
    """Executáveis que precisam de regra de firewall (empacotado: 1; código-fonte: python e pythonw)."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    paths = [sys.executable]
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if os.path.isfile(pythonw) and pythonw not in paths:
        paths.append(pythonw)
    return paths


def launch_args(*flags, windowless=False):
    """Linha de comando (lista) que inicia o programa com `flags`."""
    if getattr(sys, "frozen", False):
        return [sys.executable, *flags]
    exe = sys.executable
    if windowless and os.name == "nt":
        pythonw = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.isfile(pythonw):
            exe = pythonw
    return [exe, _main_script(), *flags]


def autostart_command_line():
    return subprocess.list2cmdline(launch_args(BACKGROUND_FLAG, windowless=True))


# --------------------------------------------------------------------------
# Comandos (funções puras)
# --------------------------------------------------------------------------

def firewall_commands(programs=None, rule_name=FIREWALL_RULE_NAME):
    """Lista de comandos `netsh`: apaga regras antigas de mesmo nome (idempotente) e cria uma por programa."""
    programs = list(programs if programs is not None else program_paths())
    commands = [["netsh", "advfirewall", "firewall", "delete", "rule", f"name={rule_name}"]]
    for program in programs:
        commands.append([
            "netsh", "advfirewall", "firewall", "add", "rule",
            f"name={rule_name}", "dir=in", "action=allow", f"program={program}",
            "enable=yes", "profile=private,domain", "protocol=any",
        ])
    return commands


def current_user_id():
    """DOMINIO\\usuario (ou só o usuário) da conta que está usando o programa."""
    user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    domain = os.environ.get("USERDOMAIN") or ""
    return f"{domain}\\{user}" if domain and user else user


def task_xml(command_args=None, user_id=None):
    """XML da tarefa agendada: ao fazer logon, só para este usuário, sem privilégio elevado, uma instância."""
    from xml.sax.saxutils import escape

    args = list(command_args if command_args is not None else launch_args(BACKGROUND_FLAG, windowless=True))
    user = escape(user_id if user_id is not None else current_user_id())
    command = escape(args[0])
    arguments = escape(subprocess.list2cmdline(args[1:]))
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        f"  <RegistrationInfo><Description>{escape(APP_NAME)}: módulo da rede P2P em segundo plano."
        "</Description></RegistrationInfo>\n"
        f"  <Triggers><LogonTrigger><Enabled>true</Enabled><UserId>{user}</UserId></LogonTrigger></Triggers>\n"
        f'  <Principals><Principal id="Author"><UserId>{user}</UserId>'
        "<LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>\n"
        "  <Settings>\n"
        "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n"
        "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n"
        "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n"
        "    <StartWhenAvailable>true</StartWhenAvailable>\n"
        "    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>\n"
        "    <Enabled>true</Enabled>\n"
        "  </Settings>\n"
        f'  <Actions Context="Author"><Exec><Command>{command}</Command>'
        f"<Arguments>{arguments}</Arguments></Exec></Actions>\n"
        "</Task>\n"
    )


def task_create_command(xml_path, task_name=TASK_NAME):
    return ["schtasks", "/Create", "/TN", task_name, "/XML", xml_path, "/F"]


def task_delete_command(task_name=TASK_NAME):
    return ["schtasks", "/Delete", "/TN", task_name, "/F"]


def task_query_command(task_name=TASK_NAME):
    return ["schtasks", "/Query", "/TN", task_name]


def parse_ipv6_privacy_output(text):
    """
    Lê a saída de `netsh interface ipv6 show privacy`. True = endereços temporários DESLIGADOS (o que queremos),
    False = ligados, None = não deu para entender (quem chama trata como "ainda precisa aplicar").
    A primeira linha "campo : valor" cujo valor é ligado/desligado é a de "Usar endereços temporários".
    """
    for line in str(text or "").splitlines():
        if ":" not in line:
            continue
        value = line.split(":", 1)[1].strip().lower()
        if not value or value[0].isdigit():
            continue
        if any(w in value for w in _DISABLED_WORDS):
            return True
        if any(w in value for w in _ENABLED_WORDS):
            return False
    return None


def preconfig_changes(firewall=True, ipv6=True, autostart=False, programs=None):
    """
    Lista (texto pronto para o usuário) das alterações que a pré-configuração faz com administrador.
    O mesmo texto serve à interface, ao terminal do servidor e à documentação (docs/usuario/PRE_CONFIGURACAO_ADMIN.md).
    """
    changes = []
    if firewall:
        names = ", ".join(os.path.basename(p) for p in (programs if programs is not None else program_paths()))
        changes.append(
            f'Firewall do Windows: criar a regra de ENTRADA "{FIREWALL_RULE_NAME}" (perfis Privado e Domínio) '
            f"para {names}, para outros computadores conseguirem se conectar à rede P2P. "
            f"Comando: netsh advfirewall firewall add rule name=\"{FIREWALL_RULE_NAME}\" dir=in action=allow ..."
        )
    if ipv6:
        changes.append(
            "Privacidade IPv6: desativar os endereços IPv6 temporários do Windows, para o endereço IPv6 deste "
            f"computador ficar estável e a rede conseguir encontrá-lo. Comando: {IPV6_PRIVACY_TEXT}"
        )
    if autostart:
        changes.append(
            f'Inicialização automática: criar a tarefa "{TASK_NAME}" no Agendador de Tarefas (ao fazer logon, '
            "sem privilégios elevados) para o módulo da rede iniciar em segundo plano."
        )
    return changes


def admin_preconfig_text(changes):
    """Texto da caixa de pergunta que aparece ANTES do pedido de administrador (UAC)."""
    lines = [
        "Deseja permitir execução administrativa para pré-configuração do servidor e rede P2P?",
        "",
        "As seguintes alterações serão efetuadas para que a rede possa funcionar em sua máquina:",
        "",
    ]
    lines += [f"• {c}" for c in changes]
    lines += [
        "",
        "O Windows vai pedir a sua confirmação (UAC) e só então elas são aplicadas. Nada fica rodando com "
        "privilégio de administrador depois disso. Você pode recusar: o CAD continua funcionando, mas a rede "
        "pode não funcionar direito.",
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Auxiliar elevado (roda COM administrador, dentro do processo `--elevated-firewall-setup`)
# --------------------------------------------------------------------------

def run_elevated_firewall_helper(run=None, programs=None):
    """
    Executa, COM administrador, a pré-configuração: regra de firewall e, em seguida, a privacidade IPv6
    (`netsh interface ipv6 set privacy state=disabled`). Retorna 0 se o FIREWALL deu certo. A exclusão inicial pode
    falhar (regra inexistente). O comando de IPv6 é de melhor esforço: se falhar, o estado é conferido de novo
    depois (sem administrador) e a rede segue funcionando.
    """
    run = run or _run_hidden
    for index, command in enumerate(firewall_commands(programs)):
        code = run(command)
        if code != 0 and index > 0:
            return code
    run(IPV6_PRIVACY_COMMAND)
    return 0


def run_elevated_ipv6_helper(run=None):
    """Roda COM administrador só o comando de privacidade IPv6. 0 = sucesso."""
    return (run or _run_hidden)(IPV6_PRIVACY_COMMAND)


def run_elevated_task_helper(argv, run=None):
    """Roda COM administrador: `create <arquivo.xml>` registra a tarefa; `delete` a remove. 0 = sucesso."""
    run = run or _run_hidden
    if len(argv) >= 2 and argv[0] == "create":
        return run(task_create_command(argv[1]))
    if argv and argv[0] == "delete":
        return run(task_delete_command())
    return 2


def _capture_hidden(command):
    """Roda `command` sem janela e devolve (código, saída de texto). Nunca levanta."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        done = subprocess.run(command, capture_output=True, creationflags=flags, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return done.returncode, (done.stdout or b"").decode("utf-8", errors="replace")


def is_windows_admin():
    """True se este processo já roda como administrador (Windows). Fora do Windows: False."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def _run_hidden(command):
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        return subprocess.run(command, capture_output=True, creationflags=flags, timeout=60).returncode
    except (OSError, subprocess.SubprocessError):
        return 1


# --------------------------------------------------------------------------
# Pedido de elevação (UAC)
# --------------------------------------------------------------------------

def _shell_execute_runas(args, timeout_ms=120_000):
    """
    Inicia `args` elevado (UAC), espera terminar e devolve o código de saída.
    Levanta PermissionError se o usuário recusar o UAC e OSError em outras falhas.
    """
    import ctypes
    from ctypes import wintypes

    SEE_MASK_NOCLOSEPROCESS = 0x00000040
    SW_HIDE = 0

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG), ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD), ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE),
        ]

    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = SEE_MASK_NOCLOSEPROCESS
    info.lpVerb = "runas"
    info.lpFile = args[0]
    info.lpParameters = subprocess.list2cmdline(args[1:])
    info.nShow = SW_HIDE
    shell32, kernel32 = ctypes.windll.shell32, ctypes.windll.kernel32
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        if ctypes.GetLastError() == ERROR_CANCELLED:
            raise PermissionError("O pedido de permissão de administrador foi recusado.")
        raise OSError(f"Não foi possível pedir permissão de administrador (erro {ctypes.GetLastError()}).")
    try:
        kernel32.WaitForSingleObject(info.hProcess, timeout_ms)
        code = wintypes.DWORD(1)
        kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
        return int(code.value)
    finally:
        kernel32.CloseHandle(info.hProcess)


# --------------------------------------------------------------------------
# Registro (inicialização automática)
# --------------------------------------------------------------------------

def _winreg():
    import winreg
    return winreg


# --------------------------------------------------------------------------
# Integrações
# --------------------------------------------------------------------------

class NullIntegration:
    """Sistemas sem firewall do Windows: nada a configurar."""

    needs_admin = False
    supports_autostart = False
    manages_ipv6_privacy = False

    def is_admin(self):
        return False

    def ipv6_privacy_disabled(self):
        return True

    def configure_ipv6_privacy(self):
        return SetupResult(True)

    def firewall_rule_exists(self):
        return True

    def configure_firewall(self):
        return SetupResult(True)

    def register_autostart(self):
        return SetupResult(True)

    def unregister_autostart(self):
        return SetupResult(True)

    def autostart_registered(self):
        return False


class WindowsIntegration:

    needs_admin = True
    supports_autostart = True
    manages_ipv6_privacy = True

    def __init__(self, elevate=None, run=None, winreg=None, capture=None, admin_check=None):
        self._elevate = elevate or _shell_execute_runas
        self._run = run or _run_hidden
        self._capture = capture or _capture_hidden
        self._admin_check = admin_check or is_windows_admin
        self._winreg_override = winreg

    # ---- administrador e privacidade IPv6 ---------------------------------

    def is_admin(self):
        return bool(self._admin_check())

    def ipv6_privacy_disabled(self):
        """True = já desligada; False = ainda ligada; None = não deu para saber. Não exige administrador."""
        code, out = self._capture(IPV6_PRIVACY_SHOW_COMMAND)
        if code != 0:
            return None
        return parse_ipv6_privacy_output(out)

    def configure_ipv6_privacy(self):
        """Aplica `netsh interface ipv6 set privacy state=disabled`: direto se já é administrador, senão com UAC."""
        if self.is_admin():
            code = self._run(IPV6_PRIVACY_COMMAND)
        else:
            try:
                code = self._elevate(launch_args(ELEVATED_IPV6_FLAG))
            except PermissionError as exc:
                return SetupResult(False, str(exc), cancelled=True)
            except OSError as exc:
                return SetupResult(False, str(exc))
        if code != 0:
            return SetupResult(False, f"O Windows não conseguiu aplicar: {IPV6_PRIVACY_TEXT}")
        return SetupResult(True)

    def _reg(self):
        return self._winreg_override or _winreg()

    # ---- firewall -------------------------------------------------------

    def firewall_rule_exists(self):
        """Consulta (não exige administrador)."""
        return self._run(["netsh", "advfirewall", "firewall", "show", "rule", f"name={FIREWALL_RULE_NAME}"]) == 0

    def configure_firewall(self):
        """UM pedido de administrador, só para criar a regra de firewall."""
        try:
            code = self._elevate(launch_args(ELEVATED_FIREWALL_FLAG))
        except PermissionError as exc:
            return SetupResult(False, str(exc), cancelled=True)
        except OSError as exc:
            return SetupResult(False, str(exc))
        if code != 0:
            return SetupResult(False, "O Windows não conseguiu criar a regra de firewall do programa.")
        return SetupResult(True)

    # ---- inicialização automática (Agendador de Tarefas) ------------------

    def _remove_legacy_run_value(self):
        """Apaga a entrada antiga do Registro (primeira versão da Fase 14), se existir. Nunca falha."""
        try:
            reg = self._reg()
            with reg.OpenKey(reg.HKEY_CURRENT_USER, RUN_KEY, 0, reg.KEY_SET_VALUE) as key:
                reg.DeleteValue(key, AUTOSTART_VALUE_NAME)
        except (OSError, ImportError):
            pass

    def _legacy_run_value_exists(self):
        try:
            reg = self._reg()
            with reg.OpenKey(reg.HKEY_CURRENT_USER, RUN_KEY, 0, reg.KEY_READ) as key:
                reg.QueryValueEx(key, AUTOSTART_VALUE_NAME)
            return True
        except (OSError, ImportError):
            return False

    def register_autostart(self):
        """Cria a tarefa \"ao fazer logon\". Tenta sem administrador; se o Windows negar, usa o auxiliar elevado."""
        import tempfile

        fd, xml_path = tempfile.mkstemp(suffix=".xml", prefix="ucd_task_")
        try:
            with os.fdopen(fd, "w", encoding="utf-16") as f:
                f.write(task_xml())
            if self._run(task_create_command(xml_path)) != 0:
                try:
                    code = self._elevate(launch_args(ELEVATED_TASK_FLAG, "create", xml_path))
                except PermissionError as exc:
                    return SetupResult(False, str(exc), cancelled=True)
                except OSError as exc:
                    return SetupResult(False, str(exc))
                if code != 0:
                    return SetupResult(False, "O Windows não conseguiu criar a tarefa de inicialização automática.")
        except OSError as exc:
            return SetupResult(False, f"Não foi possível registrar a inicialização automática: {exc}")
        finally:
            try:
                os.remove(xml_path)
            except OSError:
                pass
        self._remove_legacy_run_value()
        return SetupResult(True)

    def unregister_autostart(self):
        """Remove a tarefa (e a entrada antiga do Registro). Tarefa inexistente conta como sucesso."""
        self._remove_legacy_run_value()
        if self._run(task_query_command()) != 0:
            return SetupResult(True)   # já não existia
        if self._run(task_delete_command()) == 0:
            return SetupResult(True)
        try:
            code = self._elevate(launch_args(ELEVATED_TASK_FLAG, "delete"))
        except PermissionError as exc:
            return SetupResult(False, str(exc), cancelled=True)
        except OSError as exc:
            return SetupResult(False, f"Não foi possível remover a inicialização automática: {exc}")
        if code != 0:
            return SetupResult(False, "O Windows não conseguiu remover a tarefa de inicialização automática.")
        return SetupResult(True)

    def autostart_registered(self):
        return self._run(task_query_command()) == 0


def _desktop_quote(arg):
    """Aspas do campo Exec de um arquivo .desktop (especificação freedesktop)."""
    for ch in ("\\", '"', "`", "$"):
        arg = arg.replace(ch, "\\" + ch)
    return '"' + arg.replace("\\", "\\\\").replace("%", "%%") + '"'


class LinuxIntegration(NullIntegration):
    """
    Linux: inicialização automática pelo padrão XDG (~/.config/autostart), só para o usuário atual e sem
    administrador. Firewall e privacidade IPv6 não são alterados pelo programa (veja docs/usuario/LINUX.md).
    """

    supports_autostart = True

    def __init__(self, config_home=None):
        self._config_home = config_home

    def autostart_path(self):
        base = (self._config_home or os.environ.get("XDG_CONFIG_HOME")
                or os.path.join(os.path.expanduser("~"), ".config"))
        return os.path.join(base, "autostart", "universal-case-designer-p2p.desktop")

    def register_autostart(self):
        line = " ".join(_desktop_quote(a) for a in launch_args(BACKGROUND_FLAG, windowless=True))
        text = ("[Desktop Entry]\nType=Application\n"
                f"Name={TASK_NAME}\nExec={line}\nTerminal=false\nNoDisplay=true\n")
        try:
            path = self.autostart_path()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        except OSError as exc:
            return SetupResult(False, f"Não foi possível registrar a inicialização automática: {exc}")
        return SetupResult(True)

    def unregister_autostart(self):
        try:
            os.remove(self.autostart_path())
        except FileNotFoundError:
            pass
        except OSError as exc:
            return SetupResult(False, f"Não foi possível remover a inicialização automática: {exc}")
        return SetupResult(True)

    def autostart_registered(self):
        return os.path.isfile(self.autostart_path())


def default_integration():
    if os.name == "nt":
        return WindowsIntegration()
    return LinuxIntegration() if sys.platform.startswith("linux") else NullIntegration()


# --------------------------------------------------------------------------
# Processo em segundo plano
# --------------------------------------------------------------------------

def spawn_background_module():
    """Inicia o módulo em segundo plano, desligado da janela (continua depois que ela fecha)."""
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(
            launch_args(BACKGROUND_FLAG, windowless=True),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, **kwargs,
        )
        return True
    except OSError:
        log.warning("não foi possível iniciar o módulo em segundo plano", exc_info=True)
        return False
