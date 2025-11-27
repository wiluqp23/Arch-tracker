"""
core/cache.py

Cache manager for sysusage-tracker.

Responsibilities:
- Persistent cache on disk for file -> package mappings and package index
- Thread-safe access
- TTL based invalidation
- Optional on-demand building of package index (pacman -Ql) to accelerate lookups

This module is intentionally standalone and keeps a small, well-documented API so other
modules (packagemap.py, scanner.py) can use it without circular imports.

Usage example:
    from core.cache import CacheManager
    cache = CacheManager(data_dir=Path.home()/".local/share/sysusage-tracker")
    cache.get_package_for_file('/usr/lib/libc.so.6', fallback_resolver=my_resolver)

Note: fallback_resolver should be a callable(file_path) -> package_name or None.
If not provided, the module will attempt a best-effort resolution using pacman/yay
(if available on the system).
"""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Dict, Optional

DEFAULT_TTL = 60 * 60 * 24 * 7  # 7 days


class CacheManager:
    def __init__(self, data_dir: Path | str = None, ttl: int = DEFAULT_TTL):
        self.data_dir = Path(data_dir) if data_dir else Path.home() / ".local/share/sysusage-tracker"
        self.cache_file = self.data_dir / "cache_file_to_pkg.json"
        self.pkg_index_file = self.data_dir / "package_index.json"
        self.meta_file = self.data_dir / "cache_meta.json"
        self.ttl = ttl
        self._lock = threading.RLock()

        self._file_to_pkg: Dict[str, str] = {}
        self._pkg_index: Dict[str, str] = {}  # file_path -> package (from pacman -Ql index)
        self._meta: Dict[str, float] = {}

        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._load()

    # ---------------- persistence ----------------
    def _load(self):
        with self._lock:
            if self.cache_file.exists():
                try:
                    self._file_to_pkg = json.loads(self.cache_file.read_text(encoding="utf-8"))
                except Exception:
                    self._file_to_pkg = {}
            if self.pkg_index_file.exists():
                try:
                    self._pkg_index = json.loads(self.pkg_index_file.read_text(encoding="utf-8"))
                except Exception:
                    self._pkg_index = {}
            if self.meta_file.exists():
                try:
                    self._meta = json.loads(self.meta_file.read_text(encoding="utf-8"))
                except Exception:
                    self._meta = {}

    def save(self) -> None:
        """Persist caches to disk (atomic)."""
        with self._lock:
            tmp = self.cache_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._file_to_pkg, indent=2), encoding="utf-8")
            tmp.replace(self.cache_file)

            tmp2 = self.pkg_index_file.with_suffix(".tmp")
            tmp2.write_text(json.dumps(self._pkg_index, indent=2), encoding="utf-8")
            tmp2.replace(self.pkg_index_file)

            tmp3 = self.meta_file.with_suffix(".tmp")
            tmp3.write_text(json.dumps(self._meta, indent=2), encoding="utf-8")
            tmp3.replace(self.meta_file)

    # ---------------- cache API ----------------
    def get_package_for_file(self, file_path: str, fallback_resolver: Optional[Callable[[str], Optional[str]]] = None) -> Optional[str]:
        """
        Return package name for file_path using cache, pkg_index and optional fallback_resolver.

        Order of resolution:
        1. cached mapping (if not expired)
        2. package index (package -> files index built via build_package_index)
        3. fallback_resolver(file_path) if provided
        4. local pacman/yay best-effort resolver

        If a package is found it will be cached and persisted lazily.
        """
        file_path = str(Path(file_path))
        now = time.time()
        with self._lock:
            # cached and not expired
            if file_path in self._file_to_pkg:
                ts = self._meta.get(file_path, 0)
                if (now - ts) < self.ttl:
                    return self._file_to_pkg[file_path]

            # check package index
            if file_path in self._pkg_index:
                pkg = self._pkg_index[file_path]
                self._file_to_pkg[file_path] = pkg
                self._meta[file_path] = now
                return pkg

        # not found in cache/index, try fallback
        pkg = None
        if fallback_resolver:
            try:
                pkg = fallback_resolver(file_path)
            except Exception:
                pkg = None

        # fallback to local resolvers
        if not pkg:
            pkg = self._local_resolve(file_path)

        # store if found
        if pkg:
            with self._lock:
                self._file_to_pkg[file_path] = pkg
                self._meta[file_path] = now
        return pkg

    def set_package_for_file(self, file_path: str, package: str) -> None:
        with self._lock:
            self._file_to_pkg[str(Path(file_path))] = package
            self._meta[str(Path(file_path))] = time.time()

    def invalidate(self, file_path: Optional[str] = None) -> None:
        """Invalidate a single entry or entire cache."""
        with self._lock:
            if file_path:
                file_path = str(Path(file_path))
                self._file_to_pkg.pop(file_path, None)
                self._meta.pop(file_path, None)
            else:
                self._file_to_pkg.clear()
                self._meta.clear()

    # ---------------- package index builder ----------------
    def build_package_index(self, pacman_binary: str = "pacman") -> int:
        """
        Build a file->package index by running `pacman -Ql` once and parsing output.
        This is expensive but speeds up lookups immensely.

        Returns number of indexed files.
        """
        if not shutil.which(pacman_binary):
            return 0
        # run pacman -Ql for all packages (one-shot)
        # output lines: pkgname /path/to/file
        try:
            proc = subprocess.Popen([pacman_binary, "-Ql"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        except Exception:
            return 0

        count = 0
        new_index: Dict[str, str] = {}
        if not proc.stdout:
            return 0
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            # split into package and path
            # careful: package names have no spaces; path is separated by first space
            try:
                pkg, path = line.split(None, 1)
                path = path.strip()
                if path:
                    new_index[path] = pkg
                    count += 1
            except ValueError:
                continue

        with self._lock:
            self._pkg_index = new_index
            self._meta["pkg_index_built_at"] = time.time()
        # persist
        self.save()
        return count

    def lookup_index(self, file_path: str) -> Optional[str]:
        with self._lock:
            return self._pkg_index.get(str(Path(file_path)))

    # ---------------- local resolvers (best-effort) ----------------
    def _local_resolve(self, file_path: str) -> Optional[str]:
        """Try pacman -Qo, then yay -Qo (if available).
        This is relatively expensive per-file so prefer build_package_index when possible.
        """
        if shutil.which("pacman"):
            try:
                out = subprocess.check_output(["pacman", "-Qo", file_path], stderr=subprocess.DEVNULL).decode()
                if "is owned by" in out:
                    pkg = out.split("is owned by", 1)[1].strip().split()[0]
                    return pkg
            except Exception:
                pass
        if shutil.which("yay"):
            try:
                out = subprocess.check_output(["yay", "-Qo", file_path], stderr=subprocess.DEVNULL).decode()
                if "is owned by" in out:
                    pkg = out.split("is owned by", 1)[1].strip().split()[0]
                    return pkg
            except Exception:
                pass
        # heuristics for flatpak
        if "/var/lib/flatpak" in file_path or ".local/share/flatpak" in file_path:
            return "flatpak"
        return None


# Convenience singleton
_default_cache: Optional[CacheManager] = None


def get_default_cache() -> CacheManager:
    global _default_cache
    if _default_cache is None:
        _default_cache = CacheManager()
    return _default_cache


# Small CLI for debugging
if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--build-index", action="store_true", help="Build package index (pacman -Ql)")
    p.add_argument("file", nargs="?", help="File path to resolve")
    args = p.parse_args()
    cm = CacheManager()
    if args.build_index:
        n = cm.build_package_index()
        print("Indexed files:", n)
    if args.file:
        print(args.file, "->", cm.get_package_for_file(args.file))
