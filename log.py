"""Logger compartido: cada script pide su logger y todo cae en logs/<script>.log.

Convenciones:
- WARNING/ERROR → archivo rotativo (logs/<script>.log, 2 MB × 3 backups)
- ERROR también va a stderr (visible si corrés el script a mano)
- DEBUG/INFO → solo archivo (subí el level si los necesitás)

Uso:
    from log import get_logger
    log = get_logger("assist")
    log.error("mmx falló: %s", err)
"""
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

HERE = Path(__file__).parent
LOGS = HERE / "logs"
LOGS.mkdir(exist_ok=True)

_FMT = "%(asctime)s %(levelname)-7s %(name)s | %(message)s"
_DATEFMT = "%Y-%m-%d %H:%M:%S"

_configured: set[str] = set()


def get_logger(name: str) -> logging.Logger:
    if name in _configured:
        return logging.getLogger(name)
    logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    fh = RotatingFileHandler(
        LOGS / f"{name}.log",
        maxBytes=2_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    fh.setLevel(logging.WARNING)
    fh.setFormatter(logging.Formatter(_FMT, _DATEFMT))
    logger.addHandler(fh)

    sh = logging.StreamHandler(sys.stderr)
    sh.setLevel(logging.ERROR)
    sh.setFormatter(logging.Formatter(_FMT, _DATEFMT))
    logger.addHandler(sh)

    _configured.add(name)
    return logger
