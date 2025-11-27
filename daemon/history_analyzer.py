#!/usr/bin/env python3
"""
daemon/history_analyzer.py

Analiza un fichero JSONL con muestras generadas por el sampler (samples.jsonl).
Cada línea del JSONL debe tener la estructura (ejemplo):
{
  "ts": 169..., 
  "pkg_usage": [["pkg.name", count], ...],
  "exe_usage": [["/usr/bin/foo", count], ...],
  "libs_top": [["/usr/lib/libX.so", count], ...]
}

Funciones principales:
- load_samples(path, since_days=None): carga muestras (opcionalmente limitadas por días)
- aggregate_samples(samples): devuelve Counters agregados para pkgs/exes/libs
- find_unused_packages(samples, threshold_days): detecta paquetes no vistos en últimos N días
- generate_report(...): crea un dict con resumen y puede exportarlo a JSON.

CLI:
  python3 history_analyzer.py --input /var/log/app_tracker/samples.jsonl --since-days 30 --unused-days 14 --top-n 20 --export report.json

"""

from pathlib import Path
import json
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import math
from typing import List, Dict, Tuple, Any

from core.unused_detector import UnusedDetector


ISO_FMT = "%Y-%m-%dT%H:%M:%S"

def parse_line(line: str) -> dict:
    try:
        return json.loads(line)
    except Exception:
        return {}

def load_samples(path: str, since_days: int = None) -> List[dict]:
    """
    Load JSONL samples from `path`. If since_days is provided, only load samples
    from the last `since_days` days.
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Samples file not found: {path}")

    cutoff_ts = None
    if since_days is not None:
        cutoff_ts = (datetime.now() - timedelta(days=since_days)).timestamp()

    samples = []
    with p.open("r", encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            data = parse_line(line)
            if not data:
                continue
            ts = float(data.get("ts", 0))
            if cutoff_ts is not None and ts < cutoff_ts:
                continue
            samples.append(data)
    return samples

def aggregate_samples(samples: List[dict]) -> Dict[str, Counter]:
    """
    Aggregate the provided samples into Counters:
    returns dict with keys: pkg_usage, exe_usage, libs_usage
    Each value is a collections.Counter.
    """
    pkg_c = Counter()
    exe_c = Counter()
    lib_c = Counter()

    for s in samples:
        for item in s.get("pkg_usage", []):
            # expected ["pkg.name", count]
            if not (isinstance(item, (list, tuple)) and len(item) >= 2):
                continue
            name, val = item[0], int(item[1])
            pkg_c[name] += val

        for item in s.get("exe_usage", []):
            if not (isinstance(item, (list, tuple)) and len(item) >= 2):
                continue
            name, val = item[0], int(item[1])
            exe_c[name] += val

        for item in s.get("libs_top", []):
            if not (isinstance(item, (list, tuple)) and len(item) >= 2):
                continue
            name, val = item[0], int(item[1])
            lib_c[name] += val

    return {
        "pkg_usage": pkg_c,
        "exe_usage": exe_c,
        "libs_usage": lib_c
    }

def last_seen_per_package(samples: List[dict]) -> Dict[str, float]:
    """
    Return a map package -> last_seen_ts (float seconds epoch)
    Based on sample entries; each sample includes pkg_usage list.
    """
    last = {}
    for s in samples:
        ts = float(s.get("ts", 0))
        for item in s.get("pkg_usage", []):
            if not (isinstance(item, (list, tuple)) and len(item) >= 1):
                continue
            name = item[0]
            prev = last.get(name, 0)
            if ts > prev:
                last[name] = ts
    return last

def find_unused_packages(samples: List[dict], unused_days_threshold: int = 30) -> List[Tuple[str, float]]:
    """
    Identify packages that were seen historically but NOT seen in the last `unused_days_threshold` days.
    Returns list of tuples (package, last_seen_ts) sorted by last_seen ascending (oldest first).
    If no samples exist, returns empty list.
    """
    if not samples:
        return []

    # get all unique packages ever observed in samples
    all_pkgs = set()
    for s in samples:
        for item in s.get("pkg_usage", []):
            if isinstance(item, (list, tuple)) and len(item) >= 1:
                all_pkgs.add(item[0])

    last = last_seen_per_package(samples)
    cutoff_ts = (datetime.now() - timedelta(days=unused_days_threshold)).timestamp()

    unused = []
    for pkg in all_pkgs:
        last_ts = last.get(pkg, 0)
        if last_ts == 0 or last_ts < cutoff_ts:
            unused.append((pkg, last_ts))
    unused_sorted = sorted(unused, key=lambda x: x[1] or 0)
    return unused_sorted

def find_system_unused_packages(samples: List[dict], unused_days_threshold: int = 7) -> Dict[str, Any]:
    """
    Find unused packages on the system by comparing all installed packages
    against actively used packages from samples.
    
    Returns:
        Dict with keys:
        - completely_unused: List of unused optional packages
        - dependencies: List of unused but critical packages (keep these)
        - total_system: Total packages on system
        - total_used: Packages seen in samples
        - total_unused: Total unused packages
        - disk_savings_mb: Estimated disk space that could be freed
        - summary: Human readable summary
    """
    if not samples:
        return {
            "completely_unused": [],
            "dependencies": [],
            "total_system": 0,
            "total_used": 0,
            "total_unused": 0,
            "disk_savings_mb": 0,
            "summary": "No samples available"
        }
    
    # Aggregate used packages from all samples
    used_packages = set()
    for sample in samples:
        if "pkg_usage" in sample:
            for item in sample.get("pkg_usage", []):
                if isinstance(item, (list, tuple)) and len(item) >= 1:
                    used_packages.add(item[0])
    
    # Detect unused
    detector = UnusedDetector(min_days_threshold=unused_days_threshold)
    result = detector.find_unused_packages(used_packages)
    
    # Calculate savings
    savings_bytes = detector.estimate_disk_savings(result["completely_unused"])
    result["disk_savings_mb"] = savings_bytes / (1024 ** 2)
    
    # Generate summary
    total_system = result["total_system"]
    total_used = result["total_used"]
    pct = 100 * total_used / max(1, total_system)
    result["summary"] = (
        f"System has {total_system} packages. "
        f"Using {total_used} ({pct:.1f}%). "
        f"Could free {result['disk_savings_mb']:.1f} MB by removing unused."
    )
    
    return result

def generate_report(samples: List[dict], top_n: int = 50) -> Dict[str, Any]:
    """
    Generate a comprehensive report dict summarizing:
      - top packages, executables, libs (aggregated)
      - totals and sample counts
      - time range covered
    """
    if not samples:
        return {
            "meta": {"samples": 0},
            "pkg_top": [],
            "exe_top": [],
            "libs_top": []
        }

    agg = aggregate_samples(samples)
    pkg_top = agg["pkg_usage"].most_common(top_n)
    exe_top = agg["exe_usage"].most_common(top_n)
    libs_top = agg["libs_usage"].most_common(top_n)

    ts_list = [float(s.get("ts", 0)) for s in samples if s.get("ts")]
    ts_min = min(ts_list) if ts_list else None
    ts_max = max(ts_list) if ts_list else None

    report = {
        "meta": {
            "samples": len(samples),
            "time_from": datetime.fromtimestamp(ts_min).isoformat() if ts_min else None,
            "time_to": datetime.fromtimestamp(ts_max).isoformat() if ts_max else None,
        },
        "pkg_top": pkg_top,
        "exe_top": exe_top,
        "libs_top": libs_top
    }
    return report

def human_readable_ts(ts: float) -> str:
    if not ts:
        return "never"
    return datetime.fromtimestamp(ts).isoformat()

def save_json(obj: dict, out_path: str):
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=2, ensure_ascii=False)

# ---------------- CLI ----------------
def parse_args():
    p = argparse.ArgumentParser(prog="history_analyzer.py", description="Analyze app usage samples JSONL")
    p.add_argument("--input", "-i", default=str(Path("/var/log/app_tracker/samples.jsonl")), help="Path to samples JSONL")
    p.add_argument("--since-days", type=int, default=None, help="Only load samples from the last N days (None = all)")
    p.add_argument("--unused-days", type=int, default=30, help="Treat package as unused if not seen in last N days")
    p.add_argument("--top-n", type=int, default=50, help="Top N items to include in report")
    p.add_argument("--export", "-o", default=None, help="Export full report JSON to this path")
    p.add_argument("--list-unused", action="store_true", help="Print list of packages considered unused")
    p.add_argument("--summary", action="store_true", help="Print a short summary to stdout")
    return p.parse_args()

def print_summary(report: dict):
    meta = report.get("meta", {})
    print("--- Usage Report Summary ---")
    print(f"Samples: {meta.get('samples')}")
    print(f"Range: {meta.get('time_from')} -> {meta.get('time_to')}")
    print("")
    print("Top packages:")
    for pkg, cnt in report.get("pkg_top", [])[:20]:
        print(f"  {pkg:50} {cnt}")
    print("")
    print("Top executables:")
    for exe, cnt in report.get("exe_top", [])[:20]:
        print(f"  {exe:60} {cnt}")
    print("")
    print("Top libs:")
    for lib, cnt in report.get("libs_top", [])[:20]:
        print(f"  {lib:80} {cnt}")

def main():
    args = parse_args()
    samples = load_samples(args.input, since_days=args.since_days)
    report = generate_report(samples, top_n=args.top_n)

    if args.export:
        save_json(report, args.export)
        print(f"Report exported to {args.export}")

    if args.summary or not args.export:
        print_summary(report)

    if args.list_unused:
        unused = find_unused_packages(samples, unused_days_threshold=args.unused_days)
        if not unused:
            print(f"No unused packages found (threshold {args.unused_days} days).")
            return
        print(f"\nPackages not seen in the last {args.unused_days} days (or never seen):\n")
        for pkg, last_ts in unused:
            print(f"{pkg:50} last_seen: {human_readable_ts(last_ts)}")

if __name__ == "__main__":
    main()
