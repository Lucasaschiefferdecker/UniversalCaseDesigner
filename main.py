import sys

# Caixa de erro estilo Windows para qualquer erro não tratado (inclusive falha de importação de PySide6/scipy/numpy).
# PRIMEIRA coisa a rodar: precisa estar ativa antes de qualquer outra importação do programa. Veja error_dialog.py.
import error_dialog

error_dialog.install()

# Queda NATIVA (driver de vídeo, Qt, DLL): o Python não gera traceback e, sem console (pythonw), a janela some sem rastro.
# O faulthandler grava a pilha em data/logs/native_crash.log para sabermos onde foi.
try:
    import faulthandler
    import os as _os
    import app_paths as _app_paths

    _fh = open(_os.path.join(_app_paths.data_dir("logs"), "native_crash.log"), "a", encoding="utf-8")
    faulthandler.enable(file=_fh, all_threads=True)
except Exception:  # noqa: BLE001
    pass

# 0_46_2: threads escondidas do numpy/BLAS limitadas ANTES de importar numpy (deixa núcleos livres ao computador).
try:
    from engine import resource_guard as _resource_guard

    _resource_guard.limit_threads_in_this_process()
except Exception:  # noqa: BLE001
    pass

# Modos sem janela: precisam rodar ANTES de importar o Qt (não há interface).
#   --elevated-firewall-setup   auxiliar com administrador: só cria a regra de firewall e termina
#   --elevated-ipv6-setup       auxiliar com administrador: só `netsh interface ipv6 set privacy state=disabled`
#   --elevated-task-setup       auxiliar com administrador: cria/remove a tarefa de inicialização automática
#   --p2p-background            módulo P2P em segundo plano (veja sharing/background.py). NUNCA passa pela
#                               verificação de atualização e nunca é interrompido por ela.
#   --server [opções]           nó P2P de servidor, configurado por server_config.json (veja main_terminal.py)
#   --thickness-worker          processo auxiliar da análise de espessura (executável empacotado)
#   --elevated-update           auxiliar com administrador da atualização automática (veja updates/apply.py)
#   --wait-pid N                (reinício pós-atualização) espera o processo N sair antes de abrir a janela
if "--isolated-worker" in sys.argv:          # só no executável empacotado (do código-fonte usa -m)

    from console_io import ensure_std_streams

    ensure_std_streams()
    from engine.isolated_worker import main as _isolated_main

    _isolated_main()
    sys.exit(0)

if "--thickness-worker" in sys.argv:        # só no executável empacotado (do código-fonte usa -m)

    from console_io import ensure_std_streams

    ensure_std_streams()
    from engine.thickness_worker import main as _thickness_main

    _thickness_main()
    sys.exit(0)

if "--elevated-firewall-setup" in sys.argv:

    from sharing.winsetup import run_elevated_firewall_helper

    sys.exit(run_elevated_firewall_helper())

if "--elevated-ipv6-setup" in sys.argv:

    from sharing.winsetup import run_elevated_ipv6_helper

    sys.exit(run_elevated_ipv6_helper())

if "--elevated-task-setup" in sys.argv:

    from sharing.winsetup import run_elevated_task_helper

    sys.exit(run_elevated_task_helper(sys.argv[sys.argv.index("--elevated-task-setup") + 1:]))

if "--elevated-update" in sys.argv:

    from updates.helper_main import run as run_update_helper

    sys.exit(run_update_helper(sys.argv[sys.argv.index("--elevated-update") + 1:]))

if "--auto-update" in sys.argv:             # tarefa agendada: sem janela e sem Qt

    from console_io import ensure_std_streams

    ensure_std_streams()
    from updates.autoupdate import run_scheduled

    sys.exit(run_scheduled())

if "--p2p-background" in sys.argv:

    from sharing.background import run_background

    sys.exit(run_background())

# Servidor embutido no programa principal: mesmo comportamento do UCD-Servidor.exe (sem Qt).
#   --server                  usa (ou cria) server_config.json ao lado do programa
#   --server <opções>         opções de main_terminal.py: -c, --check, --show-id, --write-example, -v
if "--server" in sys.argv:

    from main_terminal_background import run as _run_server

    sys.exit(_run_server(sys.argv[sys.argv.index("--server") + 1:]))

def _relaunch_without_console():
    """Windows, código-fonte: reabre o programa com pythonw.exe (sem janela de terminal) e encerra
    este processo. Esconder a janela com ShowWindow não funciona no Windows Terminal (só minimiza a
    aba/janela); sem console, ela nem chega a existir. Use --show-console para manter o terminal
    (depuração). Nunca roda no executável empacotado nem nos modos auxiliares acima."""
    import os

    if sys.platform != "win32" or getattr(sys, "frozen", False):
        return
    if "--show-console" in sys.argv or os.environ.get("UCD_NO_RELAUNCH"):
        return
    exe = os.path.basename(sys.executable).lower()
    if exe == "pythonw.exe":
        return  # já está sem console
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.isfile(pythonw):
        return  # sem pythonw: cai no ShowWindow abaixo
    try:
        import subprocess

        env = dict(os.environ, UCD_NO_RELAUNCH="1")
        flags = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
        script = os.path.abspath(sys.argv[0])
        subprocess.Popen(
            [pythonw, script] + sys.argv[1:],
            cwd=os.getcwd(),
            env=env,
            creationflags=flags,
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:  # se falhar, segue normalmente (com o terminal)
        return
    sys.exit(0)


_relaunch_without_console()

# pythonw.exe não tem stdout/stderr: evita erro em print()/logging para console.
if sys.stdout is None or sys.stderr is None:
    import os as _os

    if sys.stdout is None:
        sys.stdout = open(_os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(_os.devnull, "w", encoding="utf-8")

if "--wait-pid" in sys.argv:

    _i = sys.argv.index("--wait-pid")
    try:
        from updates.installer import wait_for_pid

        wait_for_pid(int(sys.argv[_i + 1]))
    except (IndexError, ValueError):
        pass
    del sys.argv[_i:_i + 2]




def _hide_console_window():
    """Oculta a janela de terminal (só Windows) quando o programa é aberto com python main.py.
    Use --show-console para mantê-la visível (depuração)."""
    if sys.platform != "win32" or "--show-console" in sys.argv:
        return
    try:
        import ctypes

        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 0)  # SW_HIDE
    except Exception:  # nunca impede o programa de abrir
        pass


_hide_console_window()

if "--show-console" in sys.argv:
    sys.argv.remove("--show-console")

# Temporários (tempfile) dentro de data/temp: nada do programa fica fora da pasta "data".
try:
    from app_paths import use_data_temp

    use_data_temp()
except Exception:  # nunca impede o programa de abrir
    pass

# Cache do programa: apagada ao abrir e ao fechar. Só quando esta é a única janela aberta (trava em data/).
import os as _os
import app_paths as _app_paths
from PySide6.QtCore import QLockFile
from engine import disk_guard

_cache_lock = QLockFile(_os.path.join(_app_paths.data_dir(), "programa.lock"))
_cache_lock.setStaleLockTime(0)
if _cache_lock.tryLock(0):
    disk_guard.owner = True
    disk_guard.clear_cache(include_cache=False)     # a cache só sai depois de saber se há projeto a recuperar

# medidas_padrao.json (raiz do programa): recriado se não existir.
try:
    from geometry.default_sizes import ensure_default_sizes_file

    ensure_default_sizes_file()
except Exception:  # medidas padrão nunca impedem o programa de abrir
    pass

# GPU (0_28_36): escolha da placa/driver do OpenGL ANTES de existir o QApplication (variáveis de ambiente e preferência
# de GPU do Windows). Falhar aqui nunca impede o programa de abrir.
try:
    from gpu_accel import render as _gpu_render
    from settings_manager import load_app_settings as _load_gpu_settings

    _gpu_settings = _load_gpu_settings()
    _gpu_render.apply_startup(_gpu_settings)
    from gpu_accel.compute import gpu as _gpu_compute

    _gpu_compute.configure(_gpu_settings.gpu_compute_enabled, _gpu_settings.gpu_compute_device,
                           _gpu_settings.gpu_compute_min_points)
except Exception:  # noqa: BLE001
    pass

from PySide6.QtWidgets import QApplication

from ui.main_window import MainWindow
from logging_config import configure_logging


app = QApplication(sys.argv)
from PySide6.QtGui import QIcon
app.setWindowIcon(QIcon(_os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "assets", "icons", "app.png")))
error_dialog.attach_qt()        # erros de outras threads abrem a caixa na thread da interface
logger = configure_logging()
try:
    from ui.theme import apply_theme

    apply_theme(app)            # Linux: tema escuro e ícones (no Windows não muda nada)
except Exception:  # noqa: BLE001
    logger.exception("tema indisponível")
try:
    from ui import thread_guard

    thread_guard.install(app)      # 0_46_10: nenhuma QThread destruída rodando (queda c0000409) + log das mensagens do Qt
except Exception:  # noqa: BLE001
    logger.exception("thread_guard indisponível")
logger.info("Aplicação iniciada")

# Marca "janela aberta": a tarefa agendada e o servidor não trocam arquivos enquanto ela existir.
try:
    from updates.autoupdate import lock as _update_lock

    _gui_lock = _update_lock("gui")
except Exception:  # noqa: BLE001
    _gui_lock = None
    logger.exception("trava de atualização indisponível")

# Atualização: antes de abrir a janela do CAD. Sem internet (ou sem Release publicada) o programa
# abre normalmente, com alerta quando não foi possível conferir/instalar.
from ui.update_manager import run_startup_gate

startup_update = run_startup_gate(app)

if startup_update.exit_app:
    sys.exit(0)

from ui import disk_dialog

disk_dialog.install(app)        # disco quase cheio: congela tudo e avisa

window = MainWindow(startup_update=startup_update)
window.show()

_code = app.exec()
if _cache_lock.isLocked():
    try:
        _pending = window.editor_page.save_manager.check_recovery() is not None
    except Exception:  # noqa: BLE001
        _pending = False
    disk_guard.clear_cache(include_cache=not _pending)      # há o que recuperar: a cache fica para a próxima abertura
sys.exit(_code)
