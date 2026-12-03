"""Logging configuration. Log lines never contain secret values (see cia.core.masking)."""

from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path

_CONFIGURED: set[str] = set()


def setup_logging(logs_dir: Path, name: str = "cia", level: int = logging.INFO, console: bool = True) -> logging.Logger:
    logger = logging.getLogger("cia")
    key = f"{logs_dir}:{name}"
    if key in _CONFIGURED:
        return logger
    logs_dir.mkdir(parents=True, exist_ok=True)
    logger.setLevel(level)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s [%(process)d] %(name)s: %(message)s")
    fh = logging.handlers.RotatingFileHandler(logs_dir / f"{name}.log", maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)
    if console and not any(isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler) for h in logger.handlers):
        ch = logging.StreamHandler()
        ch.setLevel(logging.WARNING)
        ch.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
        logger.addHandler(ch)
    _CONFIGURED.add(key)
    return logger


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"cia.{name}")
