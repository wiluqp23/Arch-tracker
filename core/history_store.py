"""
SQLite history store for usage samples.

Provides: init_db(path), save_sample(sample_dict), query_aggregated(interval, since_days)

Schema:
 - samples(id INTEGER PRIMARY KEY, ts REAL, sample_json TEXT)

This module keeps snapshots (scan/agg) as JSON and offers helpers to aggregate
exe usage by day/week/month for analysis or ML features.
"""
from __future__ import annotations

import sqlite3
import json
from pathlib import Path
from typing import Dict, Any, List
from datetime import datetime, timezone
from collections import Counter, defaultdict

from utils.paths import DATA_DIR

DB_NAME = "usage_history.db"


def _db_path(path: str | None = None) -> Path:
    if path:
        return Path(path)
    return DATA_DIR / DB_NAME


def init_db(path: str | None = None) -> sqlite3.Connection:
    p = _db_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.row_factory = sqlite3.Row
    _ensure_schema(conn)
    return conn


def _ensure_schema(conn: sqlite3.Connection) -> None:
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS samples (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            sample_json TEXT NOT NULL
        )
        """
    )
    cur.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_samples_ts ON samples(ts);
        """
    )
    conn.commit()


# module-level connection cached
_conn: sqlite3.Connection | None = None


def _get_conn(path: str | None = None) -> sqlite3.Connection:
    global _conn
    if _conn is None:
        _conn = init_db(path)
    return _conn


def save_sample(sample: Dict[str, Any], path: str | None = None) -> int:
    """Save a snapshot sample to the DB.

    `sample` should be a dict containing at least a numeric `ts` timestamp and
    the aggregated fields like `pkg_usage`, `exe_usage`, `libs_top` (list or dict).

    Returns the new sample id.
    """
    conn = _get_conn(path)
    ts = float(sample.get("ts") or sample.get("timestamp") or sample.get("time") or datetime.now(tz=timezone.utc).timestamp())
    sj = json.dumps(sample, separators=(",", ":"), ensure_ascii=False)
    cur = conn.cursor()
    cur.execute("INSERT INTO samples (ts, sample_json) VALUES (?, ?)", (ts, sj))
    conn.commit()
    return cur.lastrowid


def load_samples_from_db(since_days: int = 30, path: str | None = None) -> List[Dict[str, Any]]:
    conn = _get_conn(path)
    cur = conn.cursor()
    cutoff_ts = datetime.now(tz=timezone.utc).timestamp() - (since_days * 86400)
    cur.execute("SELECT ts, sample_json FROM samples WHERE ts >= ? ORDER BY ts ASC", (cutoff_ts,))
    rows = cur.fetchall()
    out = []
    for r in rows:
        try:
            out.append(json.loads(r["sample_json"]))
        except Exception:
            continue
    return out


def query_aggregated(interval: str = "daily", since_days: int = 30, path: str | None = None) -> Dict[str, Counter]:
    """Aggregate exe usage by interval. interval in {daily, weekly, monthly}.

    Returns dict mapping bucket_key -> Counter(executable -> count).
    """
    samples = load_samples_from_db(since_days=since_days, path=path)
    buckets: Dict[str, Counter] = defaultdict(Counter)
    for s in samples:
        ts = s.get("ts") or s.get("timestamp") or s.get("time")
        if not ts:
            continue
        dt = datetime.fromtimestamp(float(ts))
        if interval == "daily":
            key = dt.strftime("%Y-%m-%d")
        elif interval == "weekly":
            key = f"{dt.isocalendar()[0]}-W{dt.isocalendar()[1]:02d}"
        elif interval == "monthly":
            key = dt.strftime("%Y-%m")
        else:
            key = dt.strftime("%Y-%m-%d")

        exe_list = s.get("exe_usage") or s.get("exe_counts") or {}
        if isinstance(exe_list, dict):
            for k, v in exe_list.items():
                buckets[key][k] += int(v)
        else:
            for item in exe_list:
                try:
                    if isinstance(item, (list, tuple)) and len(item) >= 2:
                        exe, cnt = item[0], int(item[1])
                        buckets[key][exe] += cnt
                    elif isinstance(item, str):
                        buckets[key][item] += 1
                except Exception:
                    continue
    return buckets


# small utility: get recent aggregated counts merged across last N intervals
def aggregated_recent_counts(interval: str = "daily", since_intervals: int = 7, path: str | None = None) -> Dict[str, int]:
    buckets = query_aggregated(interval=interval, since_days=since_intervals * (1 if interval=="daily" else 7), path=path)
    keys = sorted(buckets.keys())
    recent_keys = keys[-since_intervals:]
    acc = Counter()
    for k in recent_keys:
        acc.update(buckets.get(k, Counter()))
    return dict(acc)
