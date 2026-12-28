"""Ponto de entrada do processo `--elevated-update` (com administrador, sem Qt): registra um log e instala."""

import logging
import os

from updates.apply import EXIT_APPLY, run_elevated_update_helper


def run(argv):
    try:
        from updates.installer import work_dir
        os.makedirs(work_dir(), exist_ok=True)
        logging.basicConfig(filename=os.path.join(work_dir(), "update_helper.log"), level=logging.INFO,
                            format="%(asctime)s %(levelname)s %(name)s: %(message)s", encoding="utf-8")
    except OSError:
        pass
    try:
        return run_elevated_update_helper(argv)
    except Exception:   # nunca deixa uma exceção solta num processo elevado sem registrar
        logging.getLogger("ucd.updates").exception("falha inesperada no auxiliar de atualização")
        return EXIT_APPLY
