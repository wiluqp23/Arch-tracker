"""
core/config.py
Configuración central y utilidades para el proyecto sysusage-tracker.

Este módulo expone:
- valores por defecto (constantes)
- rutas (XDG) y creación de directorios necesarios
- funciones para cargar/guardar configuración en JSON (user config)

No crear subestructuras adicionales aquí: solo contenido autocontenido.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, asdict
from pathlib import Path
import os
from typing import Any, Dict

from utils.paths import (
    CONFIG_DIR,
    CACHE_DIR,
    SAMPLES_DIR,
    EXPORTS_DIR,
    ensure_dirs as ensure_app_dirs,
)

# ----------------- Defaults -----------------
APP_NAME = "sysusage-tracker"
APP_VENDOR = "local"

# Sampling defaults
DEFAULT_SAMPLE_INTERVAL = 60  # segundos (daemon)
DEFAULT_DAEMON_OUT = "/var/log/sysusage-tracker/samples.jsonl"
DEFAULT_TOP_N = 12

# Package manager commands to try (in order). Puedes extenderlo en runtime.
DEFAULT_PACKAGE_MANAGERS = [
    {
        "name": "pacman",
        "which": "pacman",
        "qo_cmd": ["pacman", "-Qo"],
        "ql_cmd": ["pacman", "-Ql"] 
    }
]

# ----------------- Dataclass Config -----------------
@dataclass
class Config:
    # runtime
    sample_interval: int = DEFAULT_SAMPLE_INTERVAL
    daemon_out: str = DEFAULT_DAEMON_OUT
    top_n: int = DEFAULT_TOP_N

    # paths
    config_dir: str = str(CONFIG_DIR)
    cache_dir: str = str(CACHE_DIR)
    samples_dir: str = str(SAMPLES_DIR)
    exports_dir: str = str(EXPORTS_DIR)

    # feature toggles
    use_package_cache: bool = True
    package_managers: list = None  # se inicializa en post init

    # logging / behavior
    log_level: str = "INFO"
    require_root_for_full_scan: bool = True

    def __post_init__(self):
        if self.package_managers is None:
            # valor por defecto simple: pacman, yay, flatpak heuristics
            self.package_managers = [
                {"name": "pacman", "which": "pacman", "qo_cmd": ["pacman", "-Qo"], "ql_cmd": ["pacman", "-Ql"]},
                {"name": "yay", "which": "yay", "qo_cmd": ["yay", "-Qo"], "ql_cmd": ["yay", "-Ql"]},
            ]

# ----------------- Config IO -----------------
CONFIG_FILENAME = "config.json"


def _config_file_path() -> Path:
    return Path(CONFIG_DIR) / CONFIG_FILENAME


def load_config() -> Config:
    """Carga configuración desde el fichero de usuario; devuelve Config con valores por defecto si no existe."""
    p = _config_file_path()
    if not p.exists():
        cfg = Config()
        ensure_app_dirs()
        save_config(cfg)
        return cfg
    try:
        raw = json.loads(p.read_text())
        cfg = Config(**raw)
        ensure_app_dirs()
        return cfg
    except Exception:
        # en caso de error, devolver la configuración por defecto
        cfg = Config()
        ensure_app_dirs()
        return cfg


def save_config(cfg: Config) -> None:
    """Guarda la configuración actual en el directorio XDG config del usuario."""
    p = _config_file_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(asdict(cfg), indent=2))


# ----------------- Utilidades -----------------

def is_root() -> bool:
    return os.geteuid() == 0


def require_root_or_warn():
    if not is_root() and Config().require_root_for_full_scan:
        # no lanzar excepción; devolvemos False para que el caller decida
        return False
    return True


# ----------------- Short example usage -----------------
if __name__ == "__main__":
    cfg = load_config()
    print("Config dirs:", cfg.config_dir, cfg.cache_dir, cfg.samples_dir)
    print("Run as root:", is_root())
