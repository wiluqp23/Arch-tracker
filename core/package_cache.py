"""
Persistent package owner cache using SQLite.
Stores mapping from file path or basename to owning package name.
"""
from __future__ import annotations
import sqlite3
from pathlib import Path
import time
from typing import Optional, Dict, Iterable
from utils.paths import CACHE_DIR

DB_NAME = "package_owner_index.db"

_conn: sqlite3.Connection | None = None


def _db_path(path: str | None = None) -> Path:
    if path:
        return Path(path)
    return CACHE_DIR / DB_NAME


def init_db(path: str | None = None) -> sqlite3.Connection:
    global _conn
    if _conn is not None:
        return _conn
    p = _db_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS owners (
            key TEXT PRIMARY KEY,
            owner TEXT,
            updated_ts REAL
        )
        """
    )
    cur.execute("CREATE INDEX IF NOT EXISTS idx_owners_updated ON owners(updated_ts)")
    conn.commit()
    _conn = conn
    return conn


def _get_conn(path: str | None = None) -> sqlite3.Connection:
    global _conn
    if _conn is None:
        _conn = init_db(path)
    return _conn


def get_owner(key: str, path: str | None = None) -> Optional[str]:
    conn = _get_conn(path)
    cur = conn.cursor()
    cur.execute("SELECT owner FROM owners WHERE key = ?", (key,))
    row = cur.fetchone()
    if row:
        return row["owner"]
    return None


def set_owner(key: str, owner: str, path: str | None = None) -> None:
    conn = _get_conn(path)
    ts = time.time()
    cur = conn.cursor()
    cur.execute("REPLACE INTO owners (key, owner, updated_ts) VALUES (?, ?, ?)", (key, owner, ts))
    conn.commit()


def bulk_get(keys: Iterable[str], path: str | None = None) -> Dict[str, str]:
    conn = _get_conn(path)
    cur = conn.cursor()
    placeholder = ",".join(["?" for _ in keys]) if keys else "''"
    if not keys:
        return {}
    cur.execute(f"SELECT key, owner FROM owners WHERE key IN ({placeholder})", tuple(keys))
    rows = cur.fetchall()
    return {r["key"]: r["owner"] for r in rows}


def clear_cache(path: str | None = None) -> None:
    conn = _get_conn(path)
    cur = conn.cursor()
    cur.execute("DELETE FROM owners")
    conn.commit()


def delete_key(key: str, path: str | None = None) -> None:
    conn = _get_conn(path)
    cur = conn.cursor()
    cur.execute("DELETE FROM owners WHERE key = ?", (key,))
    conn.commit()
