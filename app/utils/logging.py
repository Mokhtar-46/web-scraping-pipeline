import logging
import os
import time
from typing import Optional


LOG_FORMAT = "%(asctime)sZ | %(levelname)s | %(name)s | %(message)s"
DATE_FORMAT = "%Y-%m-%dT%H:%M:%S"


def _resolve_level(level_name: Optional[str]) -> int:
    if not level_name:
        return logging.INFO
    normalized = level_name.upper()
    return getattr(logging, normalized, logging.INFO)


def configure_logging(default_level: str = "INFO") -> logging.Logger:
    """
    Configure un unique logger racine avec timestamps en UTC.
    """
    level = _resolve_level(os.getenv("LOG_LEVEL", default_level))

    root_logger = logging.getLogger()
    # Nettoie les handlers précédents pour éviter les doublons lors
    # d'exécutions répétées (tests / recharges module).
    while root_logger.handlers:
        root_logger.handlers.pop()

    handler = logging.StreamHandler()
    formatter = logging.Formatter(LOG_FORMAT, DATE_FORMAT)
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)

    root_logger.addHandler(handler)
    root_logger.setLevel(level)
    root_logger.propagate = False

    return root_logger


def get_logger(name: str) -> logging.Logger:
    if not logging.getLogger().handlers:
        configure_logging()
    return logging.getLogger(name)
