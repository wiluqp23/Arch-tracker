#!/usr/bin/env python3
"""
daemon/sampler.py

Daemon sampler independiente para el proyecto `sysusage-tracker`.

Características:
- Modo daemon que toma muestras periódicas del sistema (ejecutables, librerías mapeadas, procesos)
- Guarda muestras en formato JSONL (una muestra por línea)
- Intenta usar `core.scanner.scan_system_once()` si está disponible (integración futura),
  si no, usa una implementación embebida "best-effort" basada en psutil
- Opciones de línea de comandos: --interval, --out, --once, --pidfile, --user-drop
- Manejo simple de logs y rotación por tamaño (rolling basic)

Uso:
  sudo ./sampler.py --interval 60 --out /var/log/app_tracker/samples.jsonl
  ./sampler.py --once --out ./sample.jsonl

Nota: para muestrear todo el sistema (procesos de otros usuarios y mapeos) se requiere
privilegios (root). Si no ejecutas como root, el sampler seguirá funcionando pero verá
menos procesos y menos mapeos (por restricciones del kernel).

"""

from __future__ import annotations
import argparse
import json
import time
import os
from pathlib import Path
from collections import Counter, defaultdict
import psutil
import subprocess
import shutil
import logging
import logging.handlers
import pwd
import grp
import signal
from typing import Dict, Any

# ------------------ Config / Defaults ------------------
DEFAULT_INTERVAL = 60
DEFAULT_OUT = "/var/log/app_tracker/samples.jsonl"
DEFAULT_PIDFILE = "/var/run/app_tracker_sampler.pid"
LOGFILE = "/var/log/app_tracker/sampler.log"
MAX_LOG_BYTES = 5 * 1024 * 1024
BACKUP_COUNT = 3

# ------------------ Helpers ------------------

def setup_logging(logfile: str = LOGFILE):
    Path(logfile).parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("sampler")
    logger.setLevel(logging.INFO)
    handler = logging.handlers.RotatingFileHandler(logfile, maxBytes=MAX_LOG_BYTES, backupCount=BACKUP_COUNT)
    fmt = logging.Formatter("%(asctime)s %(levelname)s: %(message)s")
    handler.setFormatter(fmt)
    logger.addHandler(handler)
    # also print to stdout briefly
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    logger.addHandler(sh)
    return logger


def pacman_qo(path: str) -> str | None:
    """Best-effort: pacman -Qo"""
    if not shutil.which("pacman"):
        return None
    try:
        out = subprocess.check_output(["pacman","-Qo",path], stderr=subprocess.DEVNULL).decode()
        if "is owned by" in out:
            return out.split("is owned by",1)[1].strip().split()[0]
    except Exception:
        return None
    return None


def yay_qo(path: str) -> str | None:
    if not shutil.which("yay"):
        return None
    try:
        out = subprocess.check_output(["yay","-Qo",path], stderr=subprocess.DEVNULL).decode()
        if "is owned by" in out:
            return out.split("is owned by",1)[1].strip().split()[0]
    except Exception:
        return None
    return None


def flatpak_detect(path: str) -> bool:
    p = Path(path)
    s = str(p)
    if "/var/lib/flatpak" in s or ".local/share/flatpak" in s or "/app/" in s and "flatpak" in s:
        return True
    return False

# ------------------ Scanning (embedded best-effort) ------------------

def scan_system_once() -> Dict[str, Any]:
    """Escaneo 'best-effort' del sistema.
    Retorna un dict con keys: file_counts, file_pids, exe_counts, file_to_pkg
    """
    file_counts = Counter()
    file_pids = defaultdict(set)
    exe_counts = Counter()
    file_to_pkg: Dict[str,str] = {}

    for p in psutil.process_iter(['pid','name']):
        try:
            pid = p.info['pid']
        except Exception:
            continue

        # exe (puede lanzar AccessDenied para procesos de otros users)
        try:
            exe = p.exe()
            if exe:
                exe_counts[exe] += 1
                file_counts[exe] += 1
                file_pids[exe].add(pid)
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            pass

        # memory maps
        try:
            for mm in p.memory_maps(grouped=False):
                path = mm.path
                if not path:
                    continue
                # filtro a rutas relevantes
                if path.endswith('.so') or '/lib' in path or '/bin/' in path or '/usr/' in path or '/opt/' in path or '/var/lib/flatpak' in path:
                    file_counts[path] += 1
                    file_pids[path].add(pid)
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            continue

    # intento mapear archivos a paquetes (costoso, best-effort)
    for f in list(file_counts.keys()):
        pkg = pacman_qo(f)
        if not pkg:
            pkg = yay_qo(f)
        if not pkg and flatpak_detect(f):
            pkg = "flatpak"  # heurística simple
        if pkg:
            file_to_pkg[f] = pkg

    return {
        'file_counts': dict(file_counts),
        'file_pids': {k: list(v) for k,v in file_pids.items()},
        'exe_counts': dict(exe_counts),
        'file_to_pkg': file_to_pkg,
    }


# ------------------ Aggregation helper ------------------

def aggregate_usage(scan_data: Dict[str,Any]) -> Dict[str,Any]:
    file_counts = Counter(scan_data.get('file_counts', {}))
    file_to_pkg = scan_data.get('file_to_pkg', {})

    pkg_usage = Counter()
    for f, cnt in file_counts.items():
        pkg = file_to_pkg.get(f)
        if pkg:
            pkg_usage[pkg] += cnt

    exe_usage = Counter(scan_data.get('exe_counts', {}))
    libs_usage = file_counts

    return {
        'pkg_usage': pkg_usage,
        'exe_usage': exe_usage,
        'libs_usage': libs_usage,
    }

# ------------------ Daemon / JSONL writer ------------------

def write_sample(fpath: Path, sample: Dict[str,Any]):
    fpath.parent.mkdir(parents=True, exist_ok=True)
    with open(fpath, 'a') as fh:
        fh.write(json.dumps(sample, default=list) + "\n")


def daemon_loop(interval: int, out_file: Path, logger: logging.Logger, run_once: bool=False):
    logger.info("Starting sampler loop interval=%ds out=%s", interval, out_file)
    try:
        while True:
            ts = time.time()
            try:
                # prefer integration hook if core.scanner available
                try:
                    import core.scanner as cs
                    scan = cs.scan_system_once()
                except Exception:
                    scan = scan_system_once()
                agg = aggregate_usage(scan)
                sample = {
                    'ts': ts,
                    'scan': scan,
                    'aggregate': {
                        'pkg_usage': agg['pkg_usage'].most_common(200) if hasattr(agg['pkg_usage'],'most_common') else list(Counter(agg['pkg_usage']).most_common(200)),
                        'exe_usage': agg['exe_usage'].most_common(200) if hasattr(agg['exe_usage'],'most_common') else list(Counter(agg['exe_usage']).most_common(200)),
                        'libs_top': Counter(agg['libs_usage']).most_common(200) if hasattr(agg['libs_usage'],'most_common') else list(Counter(agg['libs_usage']).most_common(200))
                    }
                }
                write_sample(out_file, sample)
                logger.info("Wrote sample ts=%s entries=%d pkgs=%d", ts, len(sample['scan'].get('file_counts',{})), len(sample['aggregate']['pkg_usage']))
            except Exception as e:
                logger.exception("Error during sampling: %s", e)

            if run_once:
                logger.info("Run-once requested; exiting")
                break
            time.sleep(interval)
    except KeyboardInterrupt:
        logger.info("Sampler interrupted by user")

# ------------------ PIDfile & drop privileges ------------------

def write_pidfile(pidfile: str):
    p = Path(pidfile)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(str(os.getpid()))


def remove_pidfile(pidfile: str):
    try:
        p = Path(pidfile)
        if p.exists():
            p.unlink()
    except Exception:
        pass


def drop_privileges(user: str):
    try:
        pw = pwd.getpwnam(user)
        os.setgid(pw.pw_gid)
        os.setuid(pw.pw_uid)
    except Exception as e:
        raise RuntimeError(f"Failed to drop privileges to {user}: {e}")

# ------------------ CLI ------------------

def parse_args():
    parser = argparse.ArgumentParser(description="Daemon sampler for sysusage-tracker")
    parser.add_argument("--interval", "-i", type=int, default=DEFAULT_INTERVAL, help="Sample interval in seconds")
    parser.add_argument("--out", "-o", type=str, default=DEFAULT_OUT, help="Output JSONL file")
    parser.add_argument("--pidfile", type=str, default=DEFAULT_PIDFILE, help="PID file path")
    parser.add_argument("--once", action="store_true", help="Run a single sample and exit")
    parser.add_argument("--user", type=str, default=None, help="Drop root privileges to this user after binding resources")
    parser.add_argument("--log", type=str, default=LOGFILE, help="Log file path")
    return parser.parse_args()


def main():
    args = parse_args()
    logger = setup_logging(args.log)

    pidfile = args.pidfile
    try:
        write_pidfile(pidfile)
    except Exception as e:
        logger.warning("Could not write pidfile %s: %s", pidfile, e)

    # optionally drop privileges
    if args.user:
        try:
            drop_privileges(args.user)
            logger.info("Dropped privileges to user %s", args.user)
        except Exception as e:
            logger.error("Could not drop privileges: %s", e)

    try:
        out_file = Path(args.out)
        daemon_loop(args.interval, out_file, logger, run_once=args.once)
    finally:
        remove_pidfile(pidfile)


if __name__ == "__main__":
    main()
