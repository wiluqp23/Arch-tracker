#!/usr/bin/env python3
"""
Module to create cache of package ownership for filesystem paths.
core/packagemap.py

Utilities to map filesystem paths -> owning package (best-effort) on Arch-like systems.
- Builds an index (package -> files) by calling `pacman -Ql <pkg>` for all packages (expensive once).
- Caches the resulting file->package map on disk for fast lookup.
- Provides fallbacks using `pacman -Qo <file>` and `yay -Qo <file>` if installed.
- Heuristic detection for Flatpak files (returns "flatpak" or "flatpak:<ref>").
- API:
    init_cache(force=False)
    map_file(path) -> package or None
    map_files(iterable_of_paths) -> dict(path->package_or_None)
    clear_cache()
    cache_stats() -> dict
"""

from pathlib import Path
import json
import subprocess
import shutil
import os
import time
from typing import Optional, Dict, Iterable

CACHE_DIR = Path.home() / ".cache" / "sysusage"
CACHE_FILE = CACHE_DIR / "packagemap.json"
INDEX_META = CACHE_DIR / "packagemap_meta.json"
DEFAULT_CACHE_TTL = 60 * 60 * 24  # 1 day

# in-memory cache
_file_to_pkg = None  # type: Optional[Dict[str, str]]
_index_built_at = None  # timestamp

# Helpers
def _run_cmd_lines(cmd):
    try:
        out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL).decode(errors="ignore").splitlines()
        return out
    except Exception:
        return []

def _ensure_cache_dir():
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

# Pacman / yay helpers
def _pacman_installed():
    return shutil.which("pacman") is not None

def _yay_installed():
    return shutil.which("yay") is not None

def _pacman_list_packages():
    return _run_cmd_lines(["pacman", "-Qq"]) if _pacman_installed() else []

def _pacman_list_files_for_pkg(pkg):
    # returns list of files for a single package
    return _run_cmd_lines(["pacman", "-Ql", pkg]) if _pacman_installed() else []

def _pacman_qo(path: str) -> Optional[str]:
    if not _pacman_installed():
        return None
    try:
        out = subprocess.check_output(["pacman", "-Qo", path], stderr=subprocess.DEVNULL).decode(errors="ignore")
        # out example: /usr/bin/ls is owned by coreutils 8.32-1
        if "is owned by" in out:
            pkg = out.split("is owned by", 1)[1].strip().split()[0]
            return pkg
    except Exception:
        return None
    return None

def _yay_qo(path: str) -> Optional[str]:
    if not _yay_installed():
        return None
    try:
        out = subprocess.check_output(["yay", "-Qo", path], stderr=subprocess.DEVNULL).decode(errors="ignore")
        if "is owned by" in out:
            pkg = out.split("is owned by", 1)[1].strip().split()[0]
            return pkg
    except Exception:
        return None
    return None

# Flatpak heuristic
def _flatpak_detect(path: str) -> Optional[str]:
    p = Path(path)
    s = str(p)
    # common flatpak locations
    if "/var/lib/flatpak" in s or "/.local/share/flatpak" in s or "/usr/lib/flatpak" in s:
        # try to provide a more specific label if possible
        parts = s.split(os.sep)
        # Return a heuristic using a nearby part if available
        # e.g., /var/lib/flatpak/app/org.gnome.Platform/... -> flatpak:org.gnome.Platform
        try:
            if "flatpak" in parts:
                idx = parts.index("flatpak")
                # attempt to get the next two components if present
                if len(parts) > idx + 2:
                    return f"flatpak:{parts[idx+2]}"
        except Exception:
            pass
        return "flatpak"
    # runtime paths heuristics
    if "/app/" in s and "flatpak" in s:
        return "flatpak"
    return None

# Cache management
def load_cache(force: bool = False, ttl_seconds: int = DEFAULT_CACHE_TTL):
    """
    Load cache from disk into memory if exists and not expired (unless force=True).
    Returns True if cache loaded, False otherwise.
    """
    global _file_to_pkg, _index_built_at
    _ensure_cache_dir()
    if not CACHE_FILE.exists():
        _file_to_pkg = {}
        _index_built_at = None
        return False
    try:
        meta = {}
        if INDEX_META.exists():
            try:
                meta = json.loads(INDEX_META.read_text())
            except Exception:
                meta = {}
        built_at = meta.get("built_at")
        if not force and built_at:
            age = time.time() - float(built_at)
            if age > ttl_seconds:
                # expired
                _file_to_pkg = {}
                _index_built_at = None
                return False
        # load file
        data = json.loads(CACHE_FILE.read_text())
        if isinstance(data, dict):
            _file_to_pkg = data
            _index_built_at = built_at
            return True
    except Exception:
        _file_to_pkg = {}
        _index_built_at = None
        return False
    return False

def save_cache():
    _ensure_cache_dir()
    global _file_to_pkg, _index_built_at
    if _file_to_pkg is None:
        _file_to_pkg = {}
    CACHE_FILE.write_text(json.dumps(_file_to_pkg))
    meta = {"built_at": _index_built_at or time.time()}
    INDEX_META.write_text(json.dumps(meta))

def clear_cache():
    global _file_to_pkg, _index_built_at
    _file_to_pkg = {}
    _index_built_at = None
    try:
        if CACHE_FILE.exists():
            CACHE_FILE.unlink()
        if INDEX_META.exists():
            INDEX_META.unlink()
    except Exception:
        pass

def cache_stats():
    global _file_to_pkg, _index_built_at
    if _file_to_pkg is None:
        return {"loaded": False, "size": 0, "built_at": _index_built_at}
    return {"loaded": True, "size": len(_file_to_pkg), "built_at": _index_built_at}

# Index building
def build_index(progress_callback=None, packages_limit: Optional[int] = None):
    """
    Build a full file->package index by iterating installed pacman packages and running `pacman -Ql pkg`.
    This can be slow on systems with many packages. The resulting map is stored in memory and saved to disk.
    progress_callback(optional): function(steps_done, total) for UI progress updates.
    packages_limit: if set, only process the first N packages (useful for testing).
    """
    global _file_to_pkg, _index_built_at
    _file_to_pkg = {}
    pkgs = _pacman_list_packages()
    total = len(pkgs)
    if packages_limit:
        pkgs = pkgs[:packages_limit]
        total = len(pkgs)
    for idx, pkg in enumerate(pkgs, start=1):
        # progress update
        if progress_callback:
            try:
                progress_callback(idx, total)
            except Exception:
                pass
        lines = _pacman_list_files_for_pkg(pkg)
        # pacman -Ql prints lines like: "pkg /path/to/file"
        for line in lines:
            try:
                # split only first token (pkg) and rest (path)
                parts = line.split(None, 1)
                if len(parts) == 2:
                    _, fpath = parts
                elif len(parts) == 1:
                    # sometimes output might be just path (rare), handle
                    fpath = parts[0]
                else:
                    continue
                if fpath:
                    _file_to_pkg[fpath] = pkg
            except Exception:
                continue
    _index_built_at = time.time()
    try:
        save_cache()
    except Exception:
        pass
    return True

# Primary mapping API
def init_cache(force: bool = False, ttl_seconds: int = DEFAULT_CACHE_TTL):
    """
    Initialize in-memory cache. If cache exists on disk and valid, loads it.
    If not present (or force=True), tries to build index (if pacman exists).
    Returns True if ready (cache loaded or built), False otherwise.
    """
    loaded = load_cache(force=force, ttl_seconds=ttl_seconds)
    if loaded:
        return True
    # if pacman available, build index (best-effort)
    if _pacman_installed():
        try:
            build_index()
            return True
        except Exception:
            return False
    # fallback: empty map but usable (we will use pacman -Qo per-file as fallback)
    global _file_to_pkg
    _file_to_pkg = {}
    return False

def map_file(path: str) -> Optional[str]:
    """
    Map a single filesystem path to a package name (best-effort).
    Order:
      1. lookup in cached index
      2. pacman -Qo fallback
      3. yay -Qo fallback
      4. flatpak heuristic
      5. None
    """
    global _file_to_pkg
    if _file_to_pkg is None:
        init_cache()
    try:
        p = str(path)
        # direct exact match
        pkg = _file_to_pkg.get(p)
        if pkg:
            return pkg
        # try normalized forms: symlink resolution
        try:
            rp = str(Path(p).resolve())
            if rp != p:
                pkg = _file_to_pkg.get(rp)
                if pkg:
                    return pkg
        except Exception:
            pass
        # fallback pacman -Qo
        pkg = _pacman_qo(p)
        if pkg:
            return pkg
        # fallback yay
        pkg = _yay_qo(p)
        if pkg:
            return pkg
        # flatpak heuristic
        pkg = _flatpak_detect(p)
        if pkg:
            return pkg
    except Exception:
        return None
    return None

def map_files(paths: Iterable[str]) -> Dict[str, Optional[str]]:
    """
    Batch map multiple paths. Uses the cache and fallbacks.
    Returns dict path->package_or_None
    """
    res = {}
    for p in paths:
        try:
            res[p] = map_file(p)
        except Exception:
            res[p] = None
    return res

# small utility to pre-index pacman db into a faster-in-memory structure (optional)
def build_index_from_pacman_db(progress_callback=None):
    """
    Faster method (if available): parse pacman local DB.
    On Arch, pacman stores package metadata in /var/lib/pacman/local/<pkg>/files
    We'll iterate those directories if present.
    """
    global _file_to_pkg, _index_built_at
    _file_to_pkg = {}
    local_db = Path("/var/lib/pacman/local")
    if not local_db.exists():
        # fall back to build_index()
        return build_index(progress_callback=progress_callback)
    pkg_dirs = [d for d in local_db.iterdir() if d.is_dir()]
    total = len(pkg_dirs)
    for i, d in enumerate(pkg_dirs, start=1):
        if progress_callback:
            try:
                progress_callback(i, total)
            except Exception:
                pass
        files_list = d / "files"
        if files_list.exists():
            try:
                text = files_list.read_text(errors="ignore")
                pkgname = d.name.rsplit("-", 2)[0] if "-" in d.name else d.name
                # files list has lines with "/usr/bin/foo"
                for ln in text.splitlines():
                    ln = ln.strip()
                    if not ln:
                        continue
                    _file_to_pkg[ln] = pkgname
            except Exception:
                continue
    _index_built_at = time.time()
    try:
        save_cache()
    except Exception:
        pass
    return True

# small CLI for testing
def _cli_show_stats():
    init_cache()
    stats = cache_stats()
    print("Cache loaded:", stats)
    # sample check
    samples = ["/usr/bin/python3", "/usr/lib/libc.so.6"]
    for s in samples:
        print(s, "->", map_file(s))

if __name__ == "__main__":
    # simple CLI
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--rebuild", action="store_true", help="Force rebuild index from pacman")
    p.add_argument("--build-from-db", action="store_true", help="Build index from /var/lib/pacman/local (faster)")
    p.add_argument("--clear", action="store_true", help="Clear cache")
    p.add_argument("--stat", action="store_true", help="Show cache stats")
    p.add_argument("--test", action="store_true", help="Run quick test mappings")
    args = p.parse_args()
    if args.clear:
        clear_cache()
        print("Cleared cache")
    elif args.rebuild:
        print("Building full index (pacman -Ql for each pkg). This can take a while...")
        build_index()
        print("Done. saved to", CACHE_FILE)
    elif args.build_from_db:
        print("Building index from /var/lib/pacman/local ...")
        build_index_from_pacman_db()
        print("Done. saved to", CACHE_FILE)
    elif args.stat:
        init_cache()
        print(cache_stats())
    elif args.test:
        init_cache()
        _cli_show_stats()
    else:
        init_cache()
        print("packagemap ready. stats:", cache_stats())
