"""
Execução ISOLADA da texturização/geração 3D (lado do programa principal, sem Qt).

Todo cálculo pesado roda em `python -m engine.isolated_worker`. Se esse processo fechar sozinho (violação de
acesso, falta de memória, DLL nativa...), a janela continua aberta e recebe `WorkerCrashed`, com o código do
erro, a última etapa, a saída de erro e a pilha do faulthandler. O relatório também é gravado em data/logs/.

REGRA: nunca refazer o trabalho dentro do processo da interface. Era isso que fazia o programa "voltar de etapa"
e depois ser fechado pelo Windows.
"""

import logging
import os
import pickle
import subprocess
import sys
import tempfile
import threading
import time

from engine import disk_guard

logger = logging.getLogger("UniversalCaseDesigner")

CRASH_MARKER = "O processo isolado fechou inesperadamente"
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TAIL_BYTES = 8000

_WINDOWS_CODES = {
    0xC0000005: "violação de acesso à memória (falha em biblioteca nativa)",
    0xC0000017: "o Windows não tinha memória suficiente",
    0xC000012D: "limite de memória virtual (arquivo de paginação) atingido",
    0xC00000FD: "estouro de pilha",
    0xC0000374: "memória corrompida (heap)",
    0xC0000409: "encerramento forçado pela biblioteca (abort; muitas vezes falta de memória)",
    0xC0000135: "uma DLL necessária não foi encontrada",
    0xC000001D: "instrução não suportada por este processador",
    0xE06D7363: "exceção C++ não tratada (muitas vezes falta de memória)",
    0xC000013A: "o processo foi interrompido",
}


class WorkerCrashed(RuntimeError):
    """O processo isolado morreu sem responder (ou não pôde ser iniciado)."""


class WorkerStalled(WorkerCrashed):
    """O processo ficou tempo demais sem avançar e foi encerrado (nunca se espera para sempre)."""


# 0_29_30: limites de espera. Só um AVANÇO (porcentagem ou frase diferente) reinicia a contagem.
STALL_DEFAULT_S = 900.0                          # qualquer etapa sem avançar
STALL_BY_STEP = (("Estimando", 120.0),           # leva segundos; 2 min parado = travado
                 ("Carregando bibliotecas", 120.0))
TOTAL_LIMIT_S = 4 * 3600.0                       # teto absoluto de uma tarefa
_SLEEP_GAP_S = 30.0                              # salto no relógio (PC suspenso): não conta como travamento


def stall_limit(text):
    """Segundos tolerados sem avanço na etapa `text`. UCD_STALL_LIMIT_S substitui todos os limites."""
    try:
        forced = float(os.environ.get("UCD_STALL_LIMIT_S", "0"))
    except ValueError:
        forced = 0.0
    if forced > 0:
        return forced
    for key, seconds in STALL_BY_STEP:
        if key in (text or ""):
            return seconds
    return STALL_DEFAULT_S


class WorkerCancelled(Exception):
    pass


class WorkerFailed(RuntimeError):
    """O processo respondeu com um erro do Python; `kind` é o nome da classe da exceção."""

    def __init__(self, kind, message, trace=""):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.trace = trace


def describe_exit(code):
    if code is None:
        return "o processo parou de responder"
    if code < 0:
        return "encerrado pelo sinal %d%s" % (-code, " (normalmente falta de memória)" if code == -9 else "")
    unsigned = code & 0xFFFFFFFF
    if unsigned in _WINDOWS_CODES:
        return "0x%08X: %s" % (unsigned, _WINDOWS_CODES[unsigned])
    return "código de saída %d (0x%08X)" % (code, unsigned)


def _command():
    if getattr(sys, "frozen", False):
        return [sys.executable, "--isolated-worker"]
    return [sys.executable, "-m", "engine.isolated_worker"]


def _tail(handle):
    try:
        handle.seek(0, os.SEEK_END)
        handle.seek(max(0, handle.tell() - _TAIL_BYTES))
        return handle.read().decode("utf-8", "replace").strip()
    except OSError:
        return ""


def _save_report(text):
    try:
        import app_paths
        path = os.path.join(app_paths.data_dir("logs"), "falha_isolada_%s_%d.log"
                            % (time.strftime("%Y%m%d_%H%M%S"), os.getpid()))
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return path
    except Exception:  # noqa: BLE001 - o relatório é um extra
        return ""


def _crash(task, reason, step, stderr_text, cls=WorkerCrashed):
    report = ("%s.\nTarefa: %s\nErro: %s\nÚltima etapa: %s\n\nSaída de erro do processo:\n%s\n"
              % (CRASH_MARKER, task, reason, step or "(antes da primeira etapa)", stderr_text or "(vazia)"))
    logger.error(report)
    path = _save_report(report)
    message = "%s.\nErro: %s\nÚltima etapa: %s" % (CRASH_MARKER, reason, step or "(antes da primeira etapa)")
    if path:
        message += "\nRelatório completo: %s" % path
    last = [line for line in (stderr_text or "").splitlines() if line.strip()][-6:]
    if last:
        message += "\n\n" + "\n".join(last)
    return cls(message)


def run_isolated(task, args, progress=None, cancel_check=None):
    """Executa `task` (veja isolated_worker.TASKS) em outro processo e devolve o resultado."""
    from engine import resource_guard
    env = resource_guard.limited_env(threads=resource_guard.auto_workers())
    env["PYTHONPATH"] = _ROOT + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    flags = 0x08000000 | 0x00004000 if os.name == "nt" else 0     # sem console + prioridade abaixo do normal

    with tempfile.TemporaryFile() as errors:                       # arquivo (não pipe): nunca trava o filho
        try:
            proc = subprocess.Popen(_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
                                    cwd=_ROOT, env=env, creationflags=flags)
        except OSError as exc:
            raise _crash(task, "não foi possível iniciar o processo (%s)" % exc, "", "")
        disk_guard.register(proc)

        result = {}
        state = {"step": "", "mark": None, "since": time.monotonic()}

        def talk():
            try:
                try:
                    pickle.dump((task, args), proc.stdin, protocol=pickle.HIGHEST_PROTOCOL)
                    proc.stdin.close()
                except OSError:
                    pass                                           # o filho já morreu: o código de saída explica
                while True:
                    reply = pickle.load(proc.stdout)
                    if reply[0] == "progresso":
                        state["step"] = "%d%% - %s" % (reply[1], reply[2])
                        if (reply[1], reply[2]) != state["mark"]:
                            state["mark"] = (reply[1], reply[2])
                            state["since"] = time.monotonic()
                        if progress is not None:
                            try:
                                progress(reply[1], reply[2])
                            except Exception:  # noqa: BLE001
                                pass
                        continue
                    result["reply"] = reply
                    return
            except Exception as exc:  # noqa: BLE001 - EOF/resposta cortada: tratado como queda
                result["io_error"] = "%s: %s" % (type(exc).__name__, exc)

        thread = threading.Thread(target=talk, name="ucd-isolated-io", daemon=True)
        code = None
        stalled = ""
        try:
            thread.start()
            started = last_tick = state["since"] = time.monotonic()
            while thread.is_alive():
                thread.join(0.1)
                disk_guard.wait_if_paused()                         # pausado não conta como travamento (salto no relógio)
                if disk_guard.paused():
                    continue
                if cancel_check is not None and cancel_check():
                    raise WorkerCancelled()
                now = time.monotonic()
                if now - last_tick > _SLEEP_GAP_S:
                    state["since"] += now - last_tick
                    started += now - last_tick
                last_tick = now
                limit = stall_limit(state["mark"][1] if state["mark"] else "")
                if now - state["since"] > limit:
                    stalled = "travou: %d s sem nenhum avanço, por isso foi encerrado" % limit
                elif now - started > TOTAL_LIMIT_S:
                    stalled = "passou do tempo máximo de %d h e foi encerrado" % (TOTAL_LIMIT_S // 3600)
                if stalled:
                    break
            if "reply" not in result and not stalled:
                try:
                    code = proc.wait(timeout=10)                   # antes do kill: preserva o código real da queda
                except subprocess.TimeoutExpired:
                    pass
        finally:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                pass
            thread.join(2)
            for stream in (proc.stdin, proc.stdout):
                try:
                    stream.close()
                except Exception:  # noqa: BLE001
                    pass

        if stalled and "reply" not in result:
            raise _crash(task, stalled, state["step"], _tail(errors), WorkerStalled)

        if "reply" not in result:
            reason = describe_exit(code)
            if code == 0 and result.get("io_error"):
                reason += " / " + result["io_error"]
            raise _crash(task, reason, state["step"], _tail(errors))

        reply = result["reply"]
        if reply[0] == "ok":
            return reply[1]
        _kind, name, message, trace = reply
        logger.warning("Tarefa isolada %s falhou: %s\n%s", task, message, trace)
        raise WorkerFailed(name, message, trace)
