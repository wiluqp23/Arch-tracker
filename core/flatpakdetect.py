# core/flatpakdetect.py
"""
Utilities to heuristically detect Flatpak-related files and map files -> Flatpak app IDs.

This module provides a *best-effort* approach: Flatpak does not expose a
reliable generic file -> app mapping for all cases, so we combine:
 - path heuristics (common Flatpak installation/runtime locations)
 - `flatpak list` to enumerate installed apps
 - `flatpak info --files <APPID>` (when available) to build an index
 - a simple on-disk cache to avoid expensive repeated `flatpak info` calls

Functions:
 - is_flatpak_path(path) -> bool
 - list_installed_flatpaks() -> list[str]
 - build_flatpak_index(force_refresh=False) -> dict[file_path -> app_id]
 - detect_flatpak_app_for_file(path) -> Optional[str]
 - clear_cache()

Cache location (per-user): ~/.cache/sysusage-tracker/flatpak_cache.json

Notes:
 - Run as non-root normally. If Flatpak is not installed, functions gracefully
   degrade and return empty results.
 - Indexing `flatpak info --files` can be slow; that's why we cache results.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Dict, Optional, List
import time

CACHE_DIR = Path.home() / ".cache" / "sysusage-tracker"
CACHE_FILE = CACHE_DIR / "flatpak_cache.json"
CACHE_TTL = 60 * 60 * 24  # 24 hours

# Common Flatpak-related paths heuristics
FLATPAK_SYSTEM_DIRS = (
    "/var/lib/flatpak",
    str(Path.home() / ".local" / "share" / "flatpak"),
    "/var/lib/flatpak/exports",
)
# Also runtimes may live under /var/lib/flatpak/runtime, etc. We'll test contains.


def _run_cmd_lines(cmd: List[str]) -> List[str]:
    try:
        out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL).decode(errors="ignore")
        return [line.strip() for line in out.splitlines() if line.strip()]
    except Exception:
        return []


def is_flatpak_available() -> bool:
    """Return True if `flatpak` binary exists on PATH."""
    return shutil.which("flatpak") is not None


def is_flatpak_path(path: str) -> bool:
    """
    Heuristic: is the given path inside typical Flatpak locations?
    This is a fast check and does not require running `flatpak`.
    """
    p = Path(path)
    s = str(p)
    for d in FLATPAK_SYSTEM_DIRS:
        if s.startswith(d):
            return True
    # Additional heuristic: many flatpak apps expose /app/ in their bundle paths
    if "/app/" in s and "flatpak" in s:
        return True
    return False


def list_installed_flatpaks() -> List[str]:
    """
    Return a list of installed Flatpak application IDs (app/org.*).
    Falls back to empty list if flatpak isn't available.
    """
    if not is_flatpak_available():
        return []
    # `flatpak list --app --columns=application` -> one app id per line
    return _run_cmd_lines(["flatpak", "list", "--app", "--columns=application"])


def _load_cache() -> Dict:
    try:
        if not CACHE_FILE.exists():
            return {}
        raw = json.loads(CACHE_FILE.read_text(encoding="utf-8", errors="ignore"))
        # validate basic shape
        if not isinstance(raw, dict):
            return {}
        return raw
    except Exception:
        return {}


def _save_cache(data: Dict) -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        CACHE_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        # best-effort cache, ignore failure
        pass


def clear_cache() -> None:
    """Remove cached index (if exists)."""
    try:
        if CACHE_FILE.exists():
            CACHE_FILE.unlink()
    except Exception:
        pass


def build_flatpak_index(force_refresh: bool = False) -> Dict[str, str]:
    """
    Build (or load from cache) an index mapping absolute file paths -> flatpak app id.

    Strategy:
      - If cache exists and is fresh, load it.
      - Otherwise:
          - enumerate installed flatpak apps
          - for each app try `flatpak info --show-location APPID` (gives file location)
            and `flatpak info --files APPID` (if supported) to list files (may be slow)
          - also fall back to mapping common runtime directories by app id substring
      - Cache result with timestamp.

    Returns:
      dict where keys are file paths (strings) and values are app ids (strings).
    """
    if not is_flatpak_available():
        return {}

    cache = _load_cache()
    now = int(time.time())
    if not force_refresh and cache.get("_meta", {}).get("ts") and (now - cache["_meta"]["ts"] < CACHE_TTL):
        # Return the cached index
        return cache.get("index", {})

    index: Dict[str, str] = {}
    apps = list_installed_flatpaks()
    for app in apps:
        # try `flatpak info --files <app>`
        files = _run_cmd_lines(["flatpak", "info", "--files", app])
        if files:
            for f in files:
                # `flatpak info --files` may produce relative paths; convert heuristically
                if f.startswith("/"):
                    path = f
                else:
                    # try to prefix typical paths
                    # primary candidates: ~/.local/share/flatpak or /var/lib/flatpak
                    # We keep both possibilities; mapping ambiguous local -> pick user path first
                    user_pref = str(Path.home() / ".local" / "share" / "flatpak" / app)
                    if (Path(f).is_absolute()):
                        path = f
                    else:
                        # best-effort: store both absolute guesses
                        guesses = [
                            str(Path.home() / ".local" / "share" / "flatpak" / f),
                            str(Path("/var/lib/flatpak") / f)
                        ]
                        for g in guesses:
                            index[g] = app
                        continue
                index[path] = app
            continue  # go to next app

        # if --files not supported or returned empty, try --show-location
        loc = _run_cmd_lines(["flatpak", "info", "--show-location", app])
        if loc:
            # show-location returns a base location where app data is stored
            base = loc[0].rstrip("/")
            # heuristically index base and several subpaths
            index[base] = app
            index[f"{base}/files"] = app
            index[f"{base}/app"] = app
            index[f"{base}/exports"] = app

    # Additional heuristic: map known runtime paths that include the app id
    # e.g. /var/lib/flatpak/app/<app>/<branch>/...
    for root in FLATPAK_SYSTEM_DIRS:
        try:
            proot = Path(root)
            if not proot.exists():
                continue
            # Walk limited depth (performance)
            for child in proot.glob("**/*"):
                try:
                    s = str(child)
                    for app in apps:
                        if app.replace(".", "-") in s or app.replace(".", "_") in s or app.split(".")[-1] in s:
                            # map the directory to app (best-effort)
                            index[s] = app
                except Exception:
                    continue
        except Exception:
            continue

    # Save cache
    cache = {"_meta": {"ts": now, "app_count": len(apps)}, "index": index}
    _save_cache(cache)
    return index


def detect_flatpak_app_for_file(path: str, refresh: bool = False) -> Optional[str]:
    """
    Return a flatpak app id if the given path appears to belong to a flatpak app,
    otherwise None.

    Uses:
      - quick path heuristic (is_flatpak_path)
      - index built by build_flatpak_index()
      - direct `flatpak info --files` lookup (best-effort, only if index fails)
    """
    p = Path(path)
    s = str(p)

    # Quick heuristic by path
    if is_flatpak_path(s):
        # build index (or load)
        idx = build_flatpak_index(force_refresh=refresh)
        # direct match: longest prefix match
        best_app = None
        best_len = 0
        for k, app in idx.items():
            if s.startswith(k) and len(k) > best_len:
                best_app = app
                best_len = len(k)
        if best_app:
            return best_app

        # fallback: try exact presence
        if s in idx:
            return idx[s]

        # last resort: try to find file listed by flatpak info --files for each app
        if is_flatpak_available():
            apps = list_installed_flatpaks()
            for app in apps:
                files = _run_cmd_lines(["flatpak", "info", "--files", app])
                for f in files:
                    # check absolute or basename match
                    if f == s or Path(f).name == p.name:
                        return app
    return None


# small demo helper if run as script
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(prog="flatpakdetect")
    parser.add_argument("path", nargs="?", help="path to test")
    parser.add_argument("--refresh", action="store_true", help="force refresh cache")
    args = parser.parse_args()

    print("flatpak available:", is_flatpak_available())
    print("installed apps:", len(list_installed_flatpaks()))
    if args.path:
        print("is_flatpak_path:", is_flatpak_path(args.path))
        app = detect_flatpak_app_for_file(args.path, refresh=args.refresh)
        print("detected flatpak app:", app)
    else:
        print("building index (this may take a while)...")
        idx = build_flatpak_index(force_refresh=args.refresh)
        print("indexed entries:", len(idx))
