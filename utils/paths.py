"""
utils/paths.py

Manejador central de rutas para el proyecto `sysusage-tracker`.
Proporciona rutas estándar (data, cache, samples, exports, logs, config)
respetando XDG base dirs y permitiendo override mediante la variable
de entorno `SYSUSAGE_HOME`.

No crea estructuras complejas adicionales — solo funciones auxiliares para
obtener paths y asegurarse de que existen.

Uso:
    from utils.paths import PROJECT_ROOT, DATA_DIR, ensure_dirs, path_for

    ensure_dirs()
    print(DATA_DIR)

"""
from __future__ import annotations

import os
from pathlib import Path
import platform
from typing import Iterable

# Environment override: if set, use this as base instead of XDG or project root
_ENV_BASE = os.environ.get("SYSUSAGE_HOME")

# Default project root: parent of this file's parent (i.e. repository root)
# If this file is installed as a package, fallback to user's home directory.
_file = Path(__file__).resolve()
try:
    PROJECT_ROOT: Path = _file.parent.parent
    # if running as installed package, project root might be inside site-packages
    # allow environment override in that case
    if not (PROJECT_ROOT / "pyproject.toml").exists() and not _ENV_BASE:
        # fallback to ~/.local/share/sysusage-tracker when not in repo
        PROJECT_ROOT = Path.home() / ".local" / "share" / "sysusage-tracker"
except Exception:
    PROJECT_ROOT = Path.home() / ".local" / "share" / "sysusage-tracker"

# Respect XDG base dirs when available
_XDG_DATA_HOME = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
_XDG_CACHE_HOME = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
_XDG_CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))

# Base directory resolution order:
# 1. SYSUSAGE_HOME env var
# 2. PROJECT_ROOT (repo or fallback)
# 3. XDG locations under user home
if _ENV_BASE:
    BASE_DIR = Path(_ENV_BASE).expanduser().resolve()
else:
    # Prefer project root inside repo; otherwise place under XDG_DATA_HOME
    if (PROJECT_ROOT / "pyproject.toml").exists():
        BASE_DIR = PROJECT_ROOT
    else:
        BASE_DIR = _XDG_DATA_HOME / "sysusage-tracker"

# Standard directories used by the application
DATA_DIR: Path = BASE_DIR / "data"
CACHE_DIR: Path = DATA_DIR / "cache"
SAMPLES_DIR: Path = DATA_DIR / "samples"
EXPORTS_DIR: Path = DATA_DIR / "exports"
LOG_DIR: Path = DATA_DIR / "logs"
CONFIG_DIR: Path = Path(os.environ.get("SYSUSAGE_CONFIG_DIR", _XDG_CONFIG_HOME / "sysusage-tracker"))

# Optional system locations (for daemon mode outputs)
SYSTEM_LOG_DIR: Path = Path(os.environ.get("SYSUSAGE_SYSTEM_LOG_DIR", "/var/log/sysusage-tracker"))

# Filenames commonly used
SAMPLES_FILE_NAME = "samples.jsonl"
SNAPSHOT_FILE_NAME = "app_usage_system_report.json"
PACKAGE_CACHE_FILE = CACHE_DIR / "package_owner_index.json"

# Helper to ensure directories exist (mode: 0o755)
def ensure_dirs(dirs: Iterable[Path] | None = None) -> None:
    """Create necessary directories if they don't exist.

    By default creates the core set: DATA_DIR, CACHE_DIR, SAMPLES_DIR, EXPORTS_DIR, LOG_DIR, CONFIG_DIR.
    """
    targets = list(dirs) if dirs else [DATA_DIR, CACHE_DIR, SAMPLES_DIR, EXPORTS_DIR, LOG_DIR, CONFIG_DIR]
    for p in targets:
        try:
            p = Path(p)
            p.mkdir(parents=True, exist_ok=True)
            # set permissive but not world-writable
            try:
                p.chmod(0o755)
            except Exception:
                # on some systems (e.g., mounted filesystems) chmod may fail — ignore
                pass
        except Exception:
            # best-effort: ignore failures here, caller may handle exceptions if needed
            continue

def path_for(name: str) -> Path:
    """Get a canonical Path for a given logical name.

    Supported names: 'data', 'cache', 'samples', 'exports', 'logs', 'config', 'system_log',
    'package_cache', 'snapshot'.
    """
    mapping = {
        "data": DATA_DIR,
        "cache": CACHE_DIR,
        "samples": SAMPLES_DIR,
        "exports": EXPORTS_DIR,
        "logs": LOG_DIR,
        "config": CONFIG_DIR,
        "system_log": SYSTEM_LOG_DIR,
        "package_cache": PACKAGE_CACHE_FILE,
        "snapshot": BASE_DIR / SNAPSHOT_FILE_NAME,
    }
    try:
        return mapping[name]
    except KeyError:
        raise KeyError(f"Unknown path name: {name}")

# Convenience: default ensure on import (only create user-writable dirs)
try:
    # only create if running interactively (not during packaging/install)
    if os.environ.get("SYSUSAGE_AUTO_INIT", "1") == "1":
        ensure_dirs()
except Exception:
    pass

# Export list for `from utils.paths import *`
__all__ = [
    "PROJECT_ROOT",
    "BASE_DIR",
    "DATA_DIR",
    "CACHE_DIR",
    "SAMPLES_DIR",
    "EXPORTS_DIR",
    "LOG_DIR",
    "CONFIG_DIR",
    "SYSTEM_LOG_DIR",
    "SAMPLES_FILE_NAME",
    "SNAPSHOT_FILE_NAME",
    "PACKAGE_CACHE_FILE",
    "ensure_dirs",
    "path_for",
]
