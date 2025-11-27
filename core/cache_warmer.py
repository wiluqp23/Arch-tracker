"""
Cache warmer CLI for package owner cache.

Usage:
    uv run python core/cache_warmer.py --help

Features:
 - Scans installed binaries (PATH + common dirs) or accepts explicit paths
 - Resolves owning package using PackageDependencyResolver
 - Stores owner in `core.package_cache` (SQLite)
 - Parallel lookups with ThreadPoolExecutor
 - Dry-run mode to preview work
 - Option to only resolve missing keys (skip already-cached)
"""
from __future__ import annotations
import argparse
import concurrent.futures
import time
import logging
from typing import Iterable, List, Optional
import os

from core.package_dependency_resolver import PackageDependencyResolver
from core.package_cache import set_owner, get_owner, bulk_get
from core.unused_detector import UnusedDetector

logger = logging.getLogger(__name__)


def _resolve_and_store(path: str, resolver: PackageDependencyResolver, dry_run: bool = False) -> Optional[tuple]:
    """Resolve package owner for a single path and store it in cache.

    Returns tuple (key, owner) on success, None on failure.
    """
    try:
        owner = resolver.find_root_package(path)
        if owner:
            if not dry_run:
                try:
                    set_owner(path, owner)
                    set_owner(os.path.basename(path), owner)
                except Exception:
                    # best-effort
                    pass
            return (path, owner)
    except Exception:
        return None
    return None


def warm_cache(paths: Iterable[str], parallel: int = 8, dry_run: bool = False, only_missing: bool = True) -> List[tuple]:
    """Warm the package owner cache for given paths.

    Returns list of (path, owner) tuples for resolved owners.
    """
    resolver = PackageDependencyResolver()
    keys = list(dict.fromkeys(list(paths)))

    # If only_missing, ask bulk_get for existing keys by basename and full path
    to_resolve = []
    if only_missing:
        # check both full path and basenames
        existing = bulk_get([k for k in keys])
        basenames = [os.path.basename(k) for k in keys]
        existing_base = bulk_get(basenames)
        for k in keys:
            if k in existing or os.path.basename(k) in existing_base:
                logger.debug(f"Skipping cached: {k}")
            else:
                to_resolve.append(k)
    else:
        to_resolve = keys

    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=parallel) as ex:
        futs = {ex.submit(_resolve_and_store, p, resolver, dry_run): p for p in to_resolve}
        for fut in concurrent.futures.as_completed(futs):
            p = futs[fut]
            try:
                res = fut.result()
                if res:
                    results.append(res)
                    logger.info(f"Resolved {res[0]} -> {res[1]}")
                else:
                    logger.debug(f"No owner found for {p}")
            except Exception as e:
                logger.debug(f"Error resolving {p}: {e}")
    return results


def discover_system_binaries(extra_paths: Optional[List[str]] = None) -> List[str]:
    ud = UnusedDetector()
    bins = ud.list_installed_binaries(extra_paths)
    # return sorted basenames with full path
    return sorted(bins)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="core/cache_warmer.py", description="Warm the package-owner cache")
    parser.add_argument("--paths", "-p", nargs="*", help="Specific binary paths to resolve (absolute) or basenames")
    parser.add_argument("--discover", "-d", action="store_true", help="Discover system binaries and warm cache for them")
    parser.add_argument("--parallel", type=int, default=8, help="Number of parallel workers")
    parser.add_argument("--dry-run", action="store_true", help="Do not write to cache, only preview")
    parser.add_argument("--only-missing", action="store_true", default=True, help="Only resolve keys not present in cache")
    parser.add_argument("--limit", type=int, default=0, help="Limit number of paths to resolve (0 = no limit)")
    parser.add_argument("--verbose", "-v", action="store_true", help="Verbose output")

    args = parser.parse_args(argv)

    if args.verbose:
        logging.basicConfig(level=logging.DEBUG)
    else:
        logging.basicConfig(level=logging.INFO)

    paths = []
    if args.discover:
        paths = discover_system_binaries()
    if args.paths:
        paths.extend(args.paths)

    if not paths:
        logger.error("No paths provided or discovered. Use --discover or --paths")
        return 2

    if args.limit and args.limit > 0:
        paths = paths[: args.limit]

    start = time.time()
    resolved = warm_cache(paths, parallel=args.parallel, dry_run=args.dry_run, only_missing=args.only_missing)
    elapsed = time.time() - start

    logger.info(f"Finished warming cache: resolved={len(resolved)} elapsed={elapsed:.2f}s")
    if args.dry_run:
        for p, o in resolved:
            print(f"{p} -> {o}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
