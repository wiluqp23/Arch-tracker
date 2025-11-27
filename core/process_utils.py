#!/usr/bin/env python3
"""
core/process_utils.py

Utilities for safe process inspection across the system.
Designed to be robust when run as non-root or root. Provides helpers
for enumerating processes, reading executable paths, memory maps,
command lines and basic permission checks.

Dependencies: psutil
"""
from __future__ import annotations

import os
import pwd
import logging
from typing import Iterator, Dict, List, Optional, Set, Tuple

import psutil

logger = logging.getLogger(__name__)


def iter_processes(all_users: bool = True) -> Iterator[psutil.Process]:
    """Yield psutil.Process objects.

    If all_users is False, yields only processes owned by current user.
    This helper hides AccessDenied/NoSuchProcess exceptions.
    """
    cur_uid = os.geteuid()
    for p in psutil.process_iter(['pid', 'name', 'username', 'uids']):
        try:
            if not all_users:
                # prefer uids info if available
                uids = p.info.get('uids')
                if uids:
                    if getattr(uids, 'real', None) != cur_uid:
                        continue
                else:
                    # fallback to username -> uid
                    uname = p.info.get('username')
                    if uname and pwd.getpwnam(uname).pw_uid != cur_uid:
                        continue
            yield p
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue


def safe_exe_path(proc: psutil.Process) -> Optional[str]:
    """Return the absolute path to the process executable or None.

    Handles AccessDenied and NoSuchProcess gracefully.
    """
    try:
        exe = proc.exe()
        if exe:
            # normalize symlinks
            try:
                return os.path.realpath(exe)
            except Exception:
                return exe
    except (psutil.AccessDenied, psutil.NoSuchProcess, FileNotFoundError):
        return None
    except Exception as e:
        logger.debug("safe_exe_path unexpected error for %s: %s", getattr(proc, 'pid', '?'), e)
        return None


def safe_cmdline(proc: psutil.Process) -> List[str]:
    """Return the process cmdline (list of strings) or empty list on error."""
    try:
        return proc.cmdline() or []
    except (psutil.AccessDenied, psutil.NoSuchProcess):
        return []
    except Exception as e:
        logger.debug("safe_cmdline error for %s: %s", getattr(proc, 'pid', '?'), e)
        return []


def safe_username(proc: psutil.Process) -> Optional[str]:
    try:
        return proc.username()
    except (psutil.AccessDenied, psutil.NoSuchProcess):
        return None


def get_memory_maps(pid: int) -> List[Dict[str, str]]:
    """Return memory-mapped file entries for a PID.

    Uses psutil if available or falls back to parsing /proc/<pid>/maps on Linux.
    Returns a list of dicts: {'path': path, 'addr': addr, 'perms': perms}
    """
    maps = []
    try:
        p = psutil.Process(pid)
        for m in p.memory_maps():
            # psutil memory_map returns path, rss, size... we care about path
            path = getattr(m, 'path', None)
            if path and path != '' and path != "[heap]" and path != "[stack]":
                maps.append({'path': path, 'addr': '', 'perms': ''})
        return maps
    except (psutil.AccessDenied, psutil.NoSuchProcess):
        # try /proc fallback (linux only)
        maps_file = f"/proc/{pid}/maps"
        if not os.path.exists(maps_file):
            return maps
        try:
            with open(maps_file, 'r', errors='ignore') as fh:
                for line in fh:
                    parts = line.strip().split()
                    if len(parts) >= 6:
                        addr = parts[0]
                        perms = parts[1]
                        # filename is last part
                        path = parts[-1]
                        if path.startswith('/'):
                            maps.append({'path': path, 'addr': addr, 'perms': perms})
        except Exception:
            pass
        return maps
    except Exception as e:
        logger.debug("get_memory_maps unexpected error for pid %s: %s", pid, e)
        return maps


def get_open_files(pid: int) -> List[str]:
    """Return list of open file paths by PID. Uses psutil as primary source."""
    try:
        p = psutil.Process(pid)
        files = p.open_files()
        return [f.path for f in files if getattr(f, 'path', None)]
    except (psutil.AccessDenied, psutil.NoSuchProcess):
        return []
    except Exception as e:
        logger.debug("get_open_files error for %s: %s", pid, e)
        return []


def is_proc_accessible(pid: int) -> bool:
    """Return True if /proc/<pid> is readable by current user (best-effort)."""
    proc_dir = f"/proc/{pid}"
    return os.access(proc_dir, os.R_OK | os.X_OK)


def pid_from_path_or_int(val) -> Optional[int]:
    """Helper to coerce a pid-like value (str/int) to int or None."""
    try:
        return int(val)
    except Exception:
        return None


def collect_basic_proc_info(proc: psutil.Process) -> Dict[str, Optional[str]]:
    """Collect a compact dict of basic info for UI lists and logs."""
    try:
        pid = proc.pid
    except Exception:
        pid = None
    info = {
        'pid': pid,
        'name': None,
        'exe': None,
        'username': None,
        'cmdline': None,
    }
    try:
        info['name'] = proc.name()
    except Exception:
        pass
    info['exe'] = safe_exe_path(proc)
    info['username'] = safe_username(proc)
    cl = safe_cmdline(proc)
    info['cmdline'] = ' '.join(cl) if cl else None
    return info


# small utility for aggregating exe -> owner lookup (to be used by packagemap module)
def get_all_executables_from_proc(pid: int) -> Set[str]:
    """Return set of executable + mapped file paths for given pid."""
    out = set()
    try:
        p = psutil.Process(pid)
        exe = safe_exe_path(p)
        if exe:
            out.add(exe)
        for m in p.memory_maps():
            if getattr(m, 'path', None):
                out.add(m.path)
    except Exception:
        pass
    return out


# End of module
