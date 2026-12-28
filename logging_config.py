import logging
import os
from logging.handlers import RotatingFileHandler

LOGGER_NAME = "UniversalCaseDesigner"


def configure_logging():
    logger = logging.getLogger(LOGGER_NAME)
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    from app_paths import data_dir
    directory = data_dir("logs")        # tudo do programa mora em data/ (apagar data = estado de fábrica)
    handler = RotatingFileHandler(os.path.join(directory, "universal_case_designer.log"), maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logger.addHandler(handler)
    logger.propagate = False
    return logger
