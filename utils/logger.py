# utils/logger.py
"""
Simple logging helper for sysusage-tracker.

Características:
- get_logger(name) -> retorna un logger configurado.
- setup_logger(...) -> configura la salida global (console + archivo rotativo diario).
- Usa TimedRotatingFileHandler para mantener logs por día.
- Nivel por defecto configurable vía LOG_LEVEL env var.
- Formato: ISO timestamp, nivel, pid, thread, módulo:mensaje
- Consola coloreada cuando es TTY.
"""

from __future__ import annotations
import logging
import logging.handlers
import os
import sys
from pathlib import Path
from typing import Optional

# Colores ANSI simples
_COLORS = {
    'DEBUG': '\033[37m',    # light gray
    'INFO': '\033[36m',     # cyan
    'WARNING': '\033[33m',  # yellow
    'ERROR': '\033[31m',    # red
    'CRITICAL': '\033[41m', # red background
}
_RESET = '\033[0m'

# Defaults
DEFAULT_LOG_DIR = Path(os.environ.get("SYSUSAGE_LOG_DIR", "/var/log/app_tracker"))
DEFAULT_LOG_FILE = "sysusage-tracker.log"
DEFAULT_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()


class _ColoredFormatter(logging.Formatter):
    def __init__(self, fmt: str, use_colors: bool = True):
        super().__init__(fmt)
        self.use_colors = use_colors and sys.stdout.isatty()

    def format(self, record: logging.LogRecord) -> str:
        msg = super().format(record)
        if self.use_colors:
            color = _COLORS.get(record.levelname, '')
            return f"{color}{msg}{_RESET}"
        return msg


def _ensure_log_dir(log_dir: Path) -> None:
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        # ensure writable - if not, fallback handled in setup_logger
    except Exception:
        # ignore; fallback to home directory
        pass


def setup_logger(
    *,
    name: str = "sysusage-tracker",
    level: Optional[str] = None,
    log_dir: Optional[Path] = None,
    log_file: Optional[str] = None,
    console: bool = True,
    file_rotate_when: str = "midnight",
    file_backup_count: int = 14,
) -> logging.Logger:
    """
    Configura logging globalmente y devuelve el logger principal.

    Parámetros:
    - name: nombre del logger raíz del proyecto.
    - level: nivel (DEBUG/INFO/WARNING/ERROR/CRITICAL). Si None, usa env LOG_LEVEL o INFO.
    - log_dir: Path del directorio de logs. Si None, usa DEFAULT_LOG_DIR o ~/logs fallback.
    - log_file: nombre del archivo de log.
    - console: habilitar salida por consola.
    - file_rotate_when: criterio de rotación (por defecto 'midnight').
    - file_backup_count: cuántos archivos rotados retener.
    """
    lvl = (level or DEFAULT_LEVEL).upper()
    numeric_level = getattr(logging, lvl, logging.INFO)

    # Resolve log directory: prefer provided, else DEFAULT, else user home fallback
    log_dir = Path(log_dir) if log_dir else DEFAULT_LOG_DIR
    _ensure_log_dir(log_dir)
    # If we can't write to default dir (e.g., no root), fallback to user log dir
    test_file = log_dir / ".writetest"
    try:
        with open(test_file, "w") as f:
            f.write("ok")
        test_file.unlink(missing_ok=True)
    except Exception:
        # fallback to home
        log_dir = Path.home() / ".local" / "share" / "sysusage-tracker" / "logs"
        _ensure_log_dir(log_dir)

    log_file = log_file or DEFAULT_LOG_FILE
    log_path = log_dir / log_file

    # Create logger
    logger = logging.getLogger(name)
    logger.setLevel(numeric_level)
    # Avoid duplicated handlers if setup_logger called multiple times
    if getattr(logger, "_configured_by_utils_logger", False):
        return logger

    # Formatter
    fmt = "%(asctime)s %(levelname)s [pid:%(process)d tid:%(thread)d] %(name)s:%(module)s:%(lineno)d - %(message)s"
    datefmt = "%Y-%m-%dT%H:%M:%S%z"

    # Console handler
    if console:
        ch = logging.StreamHandler(sys.stdout)
        ch.setLevel(numeric_level)
        ch.setFormatter(_ColoredFormatter(fmt, use_colors=True))
        logger.addHandler(ch)

    # File handler (timed rotating)
    try:
        fh = logging.handlers.TimedRotatingFileHandler(
            filename=str(log_path),
            when=file_rotate_when,
            backupCount=file_backup_count,
            encoding="utf-8",
        )
        fh.setLevel(logging.DEBUG)  # keep verbose logs in file
        fh.setFormatter(logging.Formatter(fmt, datefmt=datefmt))
        logger.addHandler(fh)
    except Exception:
        # If we can't write to the chosen location, try a per-user fallback
        fallback = Path.home() / ".local" / "share" / "sysusage-tracker" / "logs" / log_file
        fallback.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.TimedRotatingFileHandler(
            filename=str(fallback),
            when=file_rotate_when,
            backupCount=file_backup_count,
            encoding="utf-8",
        )
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(logging.Formatter(fmt, datefmt=datefmt))
        logger.addHandler(fh)

    # Prevent propagation to root logger (avoid double logs)
    logger.propagate = False
    logger._configured_by_utils_logger = True
    logger.debug("Logger initialized (level=%s, file=%s)", logging.getLevelName(numeric_level), log_path)

    return logger


def get_logger(name: Optional[str] = None) -> logging.Logger:
    """
    Obtiene un logger en cascada dentro del namespace 'sysusage-tracker'
    Ej: get_logger(__name__)
    """
    base = "sysusage-tracker"
    if name:
        full = f"{base}.{name}"
    else:
        full = base
    return logging.getLogger(full)


# If the module is imported directly, ensure there's a default logger configured.
_default_logger = setup_logger()
