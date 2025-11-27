# core/scanner.py
"""
Scanner de sistema (core)

Funcionalidad principal:
- scan_system_once(...) -> escanea procesos del sistema (o solo del usuario)
  y devuelve:
    {
      "file_counts": {path: count, ...},
      "file_pids": {path: [pid,...], ...},
      "exe_counts": {exe_path: count, ...},
      "file_to_pkg": {path: "pkgname" or "flatpak:...", ...},
      "errors": [...],
      "timestamp": 1234567890.0
    }

- scan_process(pid) -> escanea un proceso individual y devuelve
  mapas de memoria y exe (maneja AccessDenied/NoSuchProcess).

- helpers: pacman_qo(), yay_qo(), flatpak_detect(), map_files_to_packages()

Notas:
- Para cobertura completa se recomienda ejecutar con privilegios root (sudo),
  porque psutil puede devolver AccessDenied para procesos ajenos.
- El mapeo archivo->paquete es costoso si hay muchos archivos (usa pacman -Qo
  por archivo). Puedes acelerar añadiendo un cache en otro módulo (cache.py).
"""
from __future__ import annotations
import psutil
import subprocess
import shutil
import os
import time
from pathlib import Path
from collections import Counter, defaultdict
import concurrent.futures
import threading
import math

try:
    from core import package_cache as _package_cache
except Exception:
    _package_cache = None
from typing import Dict, List, Set, Tuple, Optional

# --- Configuration (ajustable desde fuera si quieres) ---
RELEVANT_PATH_KEYWORDS = ("/lib", "/bin/", "/usr/", "/opt/", "/sbin/", "/var/lib/flatpak")
LIB_EXTENSIONS = (".so", ".so.0")  # includes common so suffix
# --- End config ---


def _safe_check_exe(proc: psutil.Process) -> Optional[str]:
    """Devuelve la ruta al ejecutable del proceso o None si no es accesible."""
    try:
        exe = proc.exe()
        if exe:
            return exe
    except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
        return None
    except Exception:
        return None
    return None


def scan_process(pid: int) -> Dict[str, object]:
    """
    Escanea un proceso específico:
      - devuelve {'exe': exe_path or None,
                  'mapped_files': set(paths),
                  'pid': pid}
    Maneja AccessDenied y NoSuchProcess.
    """
    result = {"pid": pid, "exe": None, "mapped_files": set(), "error": None}
    try:
        p = psutil.Process(pid)
    except psutil.NoSuchProcess:
        result["error"] = "NoSuchProcess"
        return result
    except Exception as e:
        result["error"] = f"proc_lookup_error:{e}"
        return result

    # exe
    try:
        exe = _safe_check_exe(p)
        result["exe"] = exe
    except Exception:
        result["exe"] = None

    # memory maps
    try:
        for m in p.memory_maps():
            path = m.path
            if not path:
                continue
            # filter relevant paths early
            if _is_relevant_path(path):
                result["mapped_files"].add(path)
    except (psutil.AccessDenied, psutil.NoSuchProcess):
        # no permission to read memory maps
        result["error"] = "AccessDenied_memory_maps"
    except Exception as e:
        result["error"] = f"memory_maps_error:{e}"

    return result


def _is_relevant_path(path: str) -> bool:
    """Heurístico para decidir si un path es relevante (libs, binarios, flatpak, usr, opt)."""
    if any(kw in path for kw in RELEVANT_PATH_KEYWORDS):
        return True
    if path.endswith(LIB_EXTENSIONS):
        return True
    # include common binary dirs
    if path.startswith("/usr/bin") or path.startswith("/bin") or path.startswith("/sbin") or path.startswith("/usr/sbin"):
        return True
    return False


def scan_system_once(sample_user_only: bool = False, pids: Optional[List[int]] = None, max_workers: Optional[int] = None) -> Dict[str, object]:
    """
    Escanea procesos del sistema y devuelve un resumen.
    - sample_user_only: si True solo procesa procesos del usuario actual (os.getlogin()).
    - pids: lista opcional de pids para escanear (ignora sample_user_only si se pasa).
    """
    file_counts: Counter = Counter()
    file_pids: Dict[str, Set[int]] = defaultdict(set)
    exe_counts: Counter = Counter()
    file_to_pkg: Dict[str, str] = {}
    errors: List[str] = []

    # decide la lista de procesos a iterar
    if pids:
        pid_iter = list(pids)
    else:
        try:
            pid_iter = [p.pid for p in psutil.process_iter(attrs=['pid', 'username'])]
        except Exception as e:
            # fallback safe: list /proc
            try:
                pid_iter = [int(p.name) for p in Path("/proc").iterdir() if p.name.isdigit()]
            except Exception:
                pid_iter = []

    current_user = None
    try:
        current_user = os.getlogin()
    except Exception:
        # os.getlogin puede fallar en algunos entornos; ignoramos
        current_user = None

    # Use a thread pool to scan processes in parallel but bounded to avoid resource exhaustion.
    # Default to min(32, cpu_count*2) workers unless caller provided max_workers.
    cpu = os.cpu_count() or 2
    default_workers = max(4, min(32, cpu * 2))
    workers = max_workers or default_workers

    # helper wrapper for processing a single pid
    def _process_pid(pid: int):
        try:
            p = psutil.Process(pid)
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            return None
        except Exception:
            return None

        if sample_user_only and current_user:
            try:
                if p.username() != current_user:
                    return None
            except Exception:
                pass

        res = {"pid": pid, "exe": None, "mapped": [] , "error": None}
        try:
            exe = _safe_check_exe(p)
            if exe:
                res["exe"] = exe
        except Exception as e:
            res["error"] = f"exe_error:{e}"

        try:
            for m in p.memory_maps():
                path = m.path
                if not path:
                    continue
                if _is_relevant_path(path):
                    res["mapped"].append(path)
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            res["error"] = "AccessDenied_memory_maps"
        except Exception as e:
            res["error"] = f"memory_maps_error:{e}"

        return res

    # submit tasks
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as exc:
        futures = {exc.submit(_process_pid, pid): pid for pid in pid_iter}
        for fut in concurrent.futures.as_completed(futures):
            try:
                item = fut.result()
            except Exception as e:
                errors.append(f"scan_thread_error:{e}")
                continue
            if not item:
                continue
            pid = item.get("pid")
            exe = item.get("exe")
            if exe:
                exe_counts[exe] += 1
                file_counts[exe] += 1
                file_pids[exe].add(pid)
            for path in item.get("mapped", []):
                file_counts[path] += 1
                file_pids[path].add(pid)
            if item.get("error"):
                errors.append(f"pid_{pid}:{item.get('error')}")

    # best-effort: mapear archivos detectados a paquetes (pacman/yay) y heurísticas de flatpak
    files = list(file_counts.keys())

    # Try to use persistent cache first (bulk GET)
    remaining = set(files)
    if _package_cache:
        try:
            cached = _package_cache.bulk_get(files)
            for k, v in cached.items():
                file_to_pkg[k] = v
                if k in remaining:
                    remaining.remove(k)
        except Exception:
            # ignore cache errors
            remaining = set(files)

    # Resolve remaining files in parallel with bounded workers
    if remaining:
        # limit mapping workers to avoid spawning too many pacman calls concurrently
        map_workers = max(2, min(8, math.ceil(workers / 2)))
        with concurrent.futures.ThreadPoolExecutor(max_workers=map_workers) as mexc:
            mfuts = {mexc.submit(map_file_to_package, f): f for f in remaining}
            for mf in concurrent.futures.as_completed(mfuts):
                fpath = mfuts[mf]
                try:
                    pkg = mf.result()
                except Exception:
                    pkg = None
                if pkg:
                    file_to_pkg[fpath] = pkg
                    # store in persistent cache for future runs
                    try:
                        if _package_cache:
                            _package_cache.set_owner(fpath, pkg)
                    except Exception:
                        pass

    return {
        "file_counts": dict(file_counts),
        "file_pids": {k: list(v) for k, v in file_pids.items()},
        "exe_counts": dict(exe_counts),
        "file_to_pkg": file_to_pkg,
        "errors": errors,
        "timestamp": time.time()
    }


# ----------------- Package/file mapping helpers (best-effort) -----------------
def pacman_qo(path: str) -> Optional[str]:
    """Intentar resolver dueño del archivo vía pacman -Qo (Arch)."""
    if not shutil.which("pacman"):
        return None
    try:
        out = subprocess.check_output(["pacman", "-Qo", path], stderr=subprocess.DEVNULL, text=True).strip()
        # salida: "/usr/lib/... is owned by packagename-version"
        if "is owned by" in out:
            pkg = out.split("is owned by", 1)[1].strip().split()[0]
            return pkg
    except subprocess.CalledProcessError:
        return None
    except Exception:
        return None
    return None


def yay_qo(path: str) -> Optional[str]:
    """Intentar resolver con yay -Qo si existe (AUR helper)."""
    if not shutil.which("yay"):
        return None
    try:
        out = subprocess.check_output(["yay", "-Qo", path], stderr=subprocess.DEVNULL, text=True).strip()
        if "is owned by" in out:
            pkg = out.split("is owned by", 1)[1].strip().split()[0]
            return pkg
    except subprocess.CalledProcessError:
        return None
    except Exception:
        return None
    return None


def flatpak_detect(path: str) -> Optional[str]:
    """
    Heurística simple para detectar archivos pertenecientes a flatpak.
    Devuelve una cadena como 'flatpak' o 'flatpak:<possible-runtime>'.
    """
    p = Path(path)
    s = str(p)
    if "/var/lib/flatpak" in s or "/.local/share/flatpak" in s or "/app/" in s and "flatpak" in s:
        # extraer posible runtime o app base en path (mejorable)
        parts = s.split(os.sep)
        # try to get a meaningful token
        for token in parts:
            if token.startswith("runtime") or token.startswith("app") or token.startswith("org."):
                return "flatpak:" + token
        return "flatpak"
    return None


def map_file_to_package(path: str) -> Optional[str]:
    """
    Resolver archivo -> paquete:
      1) pacman -Qo
      2) yay -Qo (si yay existe)
      3) heurística flatpak
    (best-effort; lenta si se ejecuta para muchos archivos)
    """
    # quick checks
    if not path or path == "":
        return None
    # if file is in common runtime/flatpak area, tag quickly
    fp = flatpak_detect(path)
    if fp:
        return fp

    pkg = pacman_qo(path)
    if pkg:
        return pkg

    pkg = yay_qo(path)
    if pkg:
        return pkg

    return None


# ----------------- Utilities -----------------
def scan_paths_index(paths: List[str]) -> Dict[str, List[str]]:
    """
    Dado una lista de paths, agrupa por directorio padre.
    Útil para crear vistas rápidas antes de mapear con pacman.
    """
    out = defaultdict(list)
    for p in paths:
        try:
            parent = str(Path(p).parent)
            out[parent].append(p)
        except Exception:
            continue
    return dict(out)


# ----------------- Example usage helpers -----------------
if __name__ == "__main__":
    # modo rápido de prueba: escanear todo (requiere permisos para ver todo)
    print("Escaneando sistema (este script es de prueba). Ejecuta con sudo para cobertura completa.")
    data = scan_system_once(sample_user_only=False)
    print("Archivos activos (top 30):")
    from collections import Counter
    cc = Counter(data["file_counts"])
    for p, c in cc.most_common(30):
        print(f"{c:5d} {p} -> {data['file_to_pkg'].get(p, '')}")
    print("Ejecutables (top 20):")
    ce = Counter(data["exe_counts"])
    for e, c in ce.most_common(20):
        print(f"{c:5d} {e}")
