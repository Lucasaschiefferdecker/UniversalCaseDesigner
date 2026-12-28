"""
Vigia de travamento (0_28_10, sem Qt).

Se a geração da capinha ficar mais de `after_s` segundos na MESMA etapa (mesma porcentagem e mesma frase de progresso),
grava em `data/logs/travamento.log` o que cada thread estava fazendo (arquivo, linha e a pilha de chamadas). Com isso,
quando o programa parecer parado, o log mostra a linha exata onde ele está, sem precisar de depurador. O vigia só LÊ o
estado (sys._current_frames): nunca interrompe nem muda a geração, e roda numa thread daemon.

Uso (CaseBuilder.build faz isto sozinho):

    watch = start(lambda: (percent, texto), after_s=60)
    ...
    watch.stop()
"""

import os
import sys
import threading
import time
import traceback

DEFAULT_AFTER_S = 60.0           # parado na mesma etapa por mais que isto: grava a pilha
DEFAULT_REPEAT_S = 120.0         # e repete a cada tanto enquanto continuar parado
MAX_LOG_BYTES = 1_000_000        # passou disso o arquivo recomeça (nunca cresce sem limite)


def _log_path():
    try:
        from app_paths import data_dir
        return os.path.join(data_dir("logs"), "travamento.log")
    except Exception:  # noqa: BLE001 - sem pasta de dados (testes, execução avulsa): usa a pasta temporária
        import tempfile
        return os.path.join(tempfile.gettempdir(), "ucd_travamento.log")


def format_stacks(skip_ident=None):
    """Texto com a pilha de TODAS as threads do processo (menos a do próprio vigia)."""
    names = {t.ident: t.name for t in threading.enumerate()}
    out = []
    for ident, frame in sys._current_frames().items():
        if ident == skip_ident:
            continue
        out.append("--- thread %s (%s) ---" % (names.get(ident, "?"), ident))
        out.extend(line.rstrip("\n") for line in traceback.format_stack(frame))
    return "\n".join(out)


class StallWatch:
    def __init__(self, get_mark, after_s=DEFAULT_AFTER_S, repeat_s=DEFAULT_REPEAT_S, path=None, poll_s=5.0):
        self._get_mark = get_mark
        self.after_s, self.repeat_s, self.poll_s = float(after_s), float(repeat_s), float(poll_s)
        self.path = path
        self.dumps = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="ucd-stall-watch", daemon=True)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()

    def _write(self, mark, stalled_s):
        path = self.path or _log_path()
        try:
            if os.path.exists(path) and os.path.getsize(path) > MAX_LOG_BYTES:
                os.remove(path)
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            with open(path, "a", encoding="utf-8") as handle:
                handle.write("\n===== %s | parado há %.0f s na etapa: %r =====\n" % (stamp, stalled_s, mark))
                handle.write(format_stacks(skip_ident=threading.get_ident()))
                handle.write("\n")
            self.dumps += 1
        except Exception:  # noqa: BLE001 - o vigia nunca derruba a geração
            pass

    def _run(self):
        last_mark, since, last_dump = None, time.monotonic(), 0.0
        while not self._stop.wait(self.poll_s):
            try:
                mark = self._get_mark()
            except Exception:  # noqa: BLE001
                continue
            now = time.monotonic()
            if mark != last_mark:
                last_mark, since, last_dump = mark, now, 0.0
                continue
            stalled = now - since
            if stalled >= self.after_s and (last_dump == 0.0 or now - last_dump >= self.repeat_s):
                last_dump = now
                self._write(mark, stalled)


def start(get_mark, after_s=DEFAULT_AFTER_S, repeat_s=DEFAULT_REPEAT_S, path=None, poll_s=5.0):
    return StallWatch(get_mark, after_s, repeat_s, path, poll_s).start()
