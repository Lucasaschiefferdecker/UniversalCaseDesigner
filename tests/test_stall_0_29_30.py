"""0_29_30: nenhuma tarefa isolada pode esperar para sempre."""
import os
import sys
import time
import unittest
from unittest import mock

from engine import isolated

_HANG = "import pickle,sys,time,faulthandler; faulthandler.dump_traceback_later(1); " \
        "sys.stdout.buffer.write(pickle.dumps(('progresso', 18, 'Estimando o tamanho da malha'))); " \
        "sys.stdout.flush(); time.sleep(600)"
_REPEAT = "import pickle,sys,time\nwhile True:\n sys.stdout.buffer.write(pickle.dumps(('progresso',18,'x')))\n" \
          " sys.stdout.flush()\n time.sleep(0.2)"


class StallTest(unittest.TestCase):
    def _run(self, code):
        start = time.monotonic()
        with mock.patch.object(isolated, "_command", lambda: [sys.executable, "-c", code]), \
                mock.patch.object(isolated, "_save_report", lambda _t: ""), \
                mock.patch.dict(os.environ, {"UCD_STALL_LIMIT_S": "3"}):
            with self.assertRaises(isolated.WorkerStalled) as ctx:
                isolated.run_isolated("case_stl", ({},))
        self.assertLess(time.monotonic() - start, 30)
        return str(ctx.exception)

    def test_hang_vira_erro_com_etapa_e_pilha(self):
        message = self._run(_HANG)
        self.assertIn("Estimando", message)
        self.assertIn("most recent call first", message)

    def test_mesma_etapa_repetida_nao_adia_o_prazo(self):
        self._run(_REPEAT)

    def test_estimativa_tem_prazo_curto(self):
        self.assertLessEqual(isolated.stall_limit("Estimando o tamanho da malha (1/6)"), 120)


if __name__ == "__main__":
    unittest.main()
