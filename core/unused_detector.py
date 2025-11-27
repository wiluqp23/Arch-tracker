"""
Detect unused packages by comparing system packages against active usage.
"""

import logging
import subprocess
from typing import Set, List, Dict
from collections import defaultdict

from core.package_dependency_resolver import PackageDependencyResolver
import os
import time
from collections import Counter
from datetime import datetime

logger = logging.getLogger(__name__)


class UnusedDetector:
    """Detect unused packages on the system."""
    
    def __init__(self, min_days_threshold: int = 7):
        """
        Initialize detector.
        
        Args:
            min_days_threshold: Days without activity to mark as unused
        """
        self.min_days_threshold = min_days_threshold
        self.system_packages: Set[str] = set()
        self.used_packages: Set[str] = set()
        self.package_cache: Dict[str, int] = {}
        self.dependency_resolver = PackageDependencyResolver()
    
    def get_all_system_packages(self) -> Set[str]:
        """
        Get ALL installed packages on system.
        Detects package manager and retrieves complete list.
        """
        try:
            # Try pacman first (Arch-based)
            result = subprocess.run(
                ["pacman", "-Q"],
                capture_output=True,
                text=True,
                timeout=30
            )
            if result.returncode == 0:
                packages = {line.split()[0] for line in result.stdout.strip().split('\n') if line}
                logger.info(f"Found {len(packages)} pacman packages")
                return packages
        except (FileNotFoundError, subprocess.TimeoutExpired) as e:
            logger.debug(f"Pacman check failed: {e}")
        
        try:
            # Try dnf (Fedora-based)
            result = subprocess.run(
                ["dnf", "list", "installed"],
                capture_output=True,
                text=True,
                timeout=30
            )
            if result.returncode == 0:
                packages = {line.split()[0].split('.')[0] for line in result.stdout.strip().split('\n')[1:] if line}
                logger.info(f"Found {len(packages)} dnf packages")
                return packages
        except (FileNotFoundError, subprocess.TimeoutExpired) as e:
            logger.debug(f"DNF check failed: {e}")
        
        try:
            # Try apt (Debian-based)
            result = subprocess.run(
                ["apt", "list", "--installed"],
                capture_output=True,
                text=True,
                timeout=30
            )
            if result.returncode == 0:
                packages = {line.split('/')[0] for line in result.stdout.strip().split('\n') if line}
                logger.info(f"Found {len(packages)} apt packages")
                return packages
        except (FileNotFoundError, subprocess.TimeoutExpired) as e:
            logger.debug(f"APT check failed: {e}")
        
        try:
            # Try zypper (openSUSE-based)
            result = subprocess.run(
                ["zypper", "se", "-i"],
                capture_output=True,
                text=True,
                timeout=30
            )
            if result.returncode == 0:
                packages = {line.split()[0] for line in result.stdout.strip().split('\n')[3:] if line and '|' in line}
                logger.info(f"Found {len(packages)} zypper packages")
                return packages
        except (FileNotFoundError, subprocess.TimeoutExpired) as e:
            logger.debug(f"Zypper check failed: {e}")
        
        logger.warning("Could not detect system packages - no supported package manager found")
        return set()
    
    def get_flatpak_packages(self) -> Set[str]:
        """Get all installed Flatpak applications."""
        try:
            result = subprocess.run(
                ["flatpak", "list", "--app", "--columns=application"],
                capture_output=True,
                text=True,
                timeout=10
            )
            if result.returncode == 0:
                flatpaks = {line.strip() for line in result.stdout.strip().split('\n')[1:] if line.strip()}
                logger.info(f"Found {len(flatpaks)} flatpak apps")
                return flatpaks
        except (FileNotFoundError, subprocess.TimeoutExpired) as e:
            logger.debug(f"Flatpak check failed: {e}")
        return set()
    
    def get_snap_packages(self) -> Set[str]:
        """Get all installed Snap packages."""
        try:
            result = subprocess.run(
                ["snap", "list"],
                capture_output=True,
                text=True,
                timeout=10
            )
            if result.returncode == 0:
                snaps = {line.split()[0] for line in result.stdout.strip().split('\n')[1:] if line}
                logger.info(f"Found {len(snaps)} snap packages")
                return snaps
        except (FileNotFoundError, subprocess.TimeoutExpired) as e:
            logger.debug(f"Snap check failed: {e}")
        return set()
    
    def find_unused_packages(self, used_packages: Set[str]) -> Dict:
        """
        Find unused packages by comparing system vs used.
        
        Args:
            used_packages: Set of actively used package names
        
        Returns:
            Dict with categories of unused packages
        """
        self.system_packages = self.get_all_system_packages()
        self.system_packages.update(self.get_flatpak_packages())
        self.system_packages.update(self.get_snap_packages())
        self.used_packages = used_packages
        
        unused = self.system_packages - self.used_packages
        
        # Try to filter out critical/dependency packages
        critical = self._get_critical_packages()
        dependencies = unused & critical
        optional_unused = unused - dependencies
        
        return {
            "completely_unused": sorted(list(optional_unused)),
            "rarely_used": [],
            "dependencies": sorted(list(dependencies)),
            "total_system": len(self.system_packages),
            "total_used": len(self.used_packages),
            "total_unused": len(unused)
        }
    
    def _get_critical_packages(self) -> Set[str]:
        """
        Get packages that are critical/dependencies.
        These shouldn't be removed even if unused.
        """
        critical_keywords = {
            "linux", "systemd", "glibc", "gcc", "bash", "coreutils",
            "util-linux", "filesystem", "kernel", "openssl",
            "curl", "wget", "git", "sudo", "grep", "sed", "awk",
            "find", "tar", "zip", "base", "grub", "dracut", "lvm2",
            "python", "perl", "ruby", "node", "java", "lib", "gnu",
            "xorg", "wayland", "dbus", "polkit", "pam"
        }
        
        critical = set()

        # quick keyword-based pass
        for pkg in self.system_packages:
            if any(keyword in pkg.lower() for keyword in critical_keywords):
                critical.add(pkg)

        # best-effort: consult package manager flags in parallel for packages not already flagged
        import shutil
        import subprocess

        candidates = [p for p in self.system_packages if p not in critical]

        def _check_pkg(pkg: str) -> bool:
            # return True if package should be considered critical
            try:
                # Debian/Ubuntu: dpkg-query can indicate Essential:
                if shutil.which("dpkg-query"):
                    r = subprocess.run(["dpkg-query", "-W", "-f=${Essential}", pkg], capture_output=True, text=True, timeout=3)
                    if r.returncode == 0:
                        out = r.stdout.strip().lower()
                        if out in ("yes", "1", "true"):
                            return True
                # pacman: check group membership for core/base
                if shutil.which("pacman"):
                    r = subprocess.run(["pacman", "-Qi", pkg], capture_output=True, text=True, timeout=3)
                    if r.returncode == 0:
                        for line in r.stdout.splitlines():
                            if line.lower().startswith("group"):
                                grp = line.split(":", 1)[1].strip().lower()
                                if any(g in grp for g in ("core", "base", "base-devel")):
                                    return True
                # rpm: check group field
                if shutil.which("rpm"):
                    r = subprocess.run(["rpm", "-q", "--queryformat", "%{GROUP}", pkg], capture_output=True, text=True, timeout=3)
                    if r.returncode == 0:
                        grp = r.stdout.strip().lower()
                        if any(g in grp for g in ("system", "core", "base")):
                            return True
            except Exception:
                return False
            return False

        # parallelize checks but limit workers to avoid too many subprocesses
        try:
            import concurrent.futures
            cpu = os.cpu_count() or 2
            workers = max(2, min(8, cpu))
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as exc:
                futs = {exc.submit(_check_pkg, pkg): pkg for pkg in candidates}
                for fut in concurrent.futures.as_completed(futs):
                    try:
                        is_crit = fut.result()
                    except Exception:
                        is_crit = False
                    if is_crit:
                        critical.add(futs[fut])
        except Exception:
            # if parallel check fails, fall back to no-op
            pass

        return critical
    
    def get_package_size(self, package: str) -> int:
        """Get package size in bytes (if available)."""
        if package in self.package_cache:
            return self.package_cache[package]
        
        try:
            result = subprocess.run(
                ["pacman", "-Qi", package],
                capture_output=True,
                text=True,
                timeout=5
            )
            if result.returncode == 0:
                for line in result.stdout.split('\n'):
                    if 'Installed Size' in line:
                        size_str = line.split(':')[1].strip()
                        size_bytes = self._parse_size(size_str)
                        self.package_cache[package] = size_bytes
                        return size_bytes
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass
        
        self.package_cache[package] = 0
        return 0
    
    def _parse_size(self, size_str: str) -> int:
        """Parse size string like '1.2 MiB' to bytes."""
        units = {"B": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3}
        try:
            parts = size_str.strip().split()
            value = float(parts[0])
            unit = parts[1] if len(parts) > 1 else "B"
            return int(value * units.get(unit, 1))
        except (ValueError, IndexError):
            return 0
    
    def estimate_disk_savings(self, unused_packages: List[str]) -> int:
        """Estimate total disk space that could be freed."""
        total = 0
        for pkg in unused_packages:
            total += self.get_package_size(pkg)
        return total
    
    def get_unused_by_size(self, unused_packages: List[str], top_n: int = 50) -> List[tuple]:
        """Get unused packages sorted by size (largest first)."""
        package_sizes = []
        for pkg in unused_packages:
            size = self.get_package_size(pkg)
            if size > 0:
                package_sizes.append((pkg, size))
        
        # Sort by size descending
        package_sizes.sort(key=lambda x: x[1], reverse=True)
        return package_sizes[:top_n]

    # ----------------- Binary / History helpers -----------------
    def list_installed_binaries(self, extra_paths: List[str] | None = None) -> Set[str]:
        """List installed binaries on standard system paths and PATH.

        Returns a set of absolute paths to executable files.
        """
        bins = set()
        path_env = os.environ.get("PATH", "")
        paths = path_env.split(":") if path_env else []
        # add common locations
        common = ["/bin", "/usr/bin", "/sbin", "/usr/sbin", "/usr/local/bin", "/opt"]
        paths = list(dict.fromkeys((paths + common + (extra_paths or []))))

        for p in paths:
            try:
                if not os.path.isdir(p):
                    continue
                for entry in os.listdir(p):
                    full = os.path.join(p, entry)
                    try:
                        if os.path.isfile(full) and os.access(full, os.X_OK):
                            bins.add(full)
                    except Exception:
                        continue
            except Exception:
                continue

        # also scan /opt/*/bin
        try:
            for opt in os.listdir("/opt") if os.path.isdir("/opt") else []:
                optbin = os.path.join("/opt", opt, "bin")
                if os.path.isdir(optbin):
                    for f in os.listdir(optbin):
                        full = os.path.join(optbin, f)
                        if os.path.isfile(full) and os.access(full, os.X_OK):
                            bins.add(full)
        except Exception:
            pass

        return bins

    def bucket_samples_by_interval(self, samples: List[dict], interval: str = "daily") -> Dict[str, Counter]:
        """Bucket samples by 'daily'|'weekly'|'monthly' and aggregate exe usage.

        Returns dict mapping bucket_key -> Counter(executable -> count)
        """
        buckets: Dict[str, Counter] = {}

        for s in samples:
            ts = s.get("ts") or s.get("timestamp") or None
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

            exe_list = s.get("exe_usage") or s.get("exe_counts") or []
            # exe_list may be list of [exe, count] or dict-like
            counter = buckets.setdefault(key, Counter())
            if isinstance(exe_list, dict):
                counter.update(exe_list)
            else:
                for item in exe_list:
                    try:
                        if isinstance(item, (list, tuple)) and len(item) >= 2:
                            exe, cnt = item[0], int(item[1])
                            counter[exe] += cnt
                        elif isinstance(item, str):
                            counter[item] += 1
                    except Exception:
                        continue

        return buckets

    def find_unused_binaries(self, samples: List[dict], unused_days_threshold: int = 7, interval: str = "daily") -> Dict:
        """Find installed binaries on the system that have no usage in the recent threshold.

        Args:
            samples: list of historical sample dicts (must include 'ts' and 'exe_usage')
            unused_days_threshold: number of recent days (or interval units) with no usage to consider as unused
            interval: bucketing interval - 'daily'|'weekly'|'monthly'

        Returns:
            Dict containing unused binaries, mapping to packages, and protected/system lists
        """
        # bucket samples
        buckets = self.bucket_samples_by_interval(samples, interval=interval)

        # compute last-seen timestamps for executables and libraries
        last_seen = self._last_seen_from_samples(samples)

        # sort bucket keys chronologically
        keys = sorted(buckets.keys())
        if not keys:
            return {"unused_binaries": [], "by_package": {}, "protected": [], "buckets": buckets}

        # consider last N buckets
        recent_keys = keys[-unused_days_threshold:]

        # aggregate exe usage for recent buckets
        recent_counts = Counter()
        for k in recent_keys:
            recent_counts.update(buckets.get(k, Counter()))

        # installed bins - do a fast directory walk (no sudo) to enumerate binaries
        installed_bins = self.list_installed_binaries()

        # Try to build a file->owner index once to avoid many per-file queries
        try:
            self.dependency_resolver.build_file_owner_index()
        except Exception:
            # best-effort: if we cannot build the index, fall back to per-file resolution
            pass

        # map installed basenames to full paths (use first match)
        basename_map = {}
        for p in installed_bins:
            b = os.path.basename(p)
            if b not in basename_map:
                basename_map[b] = p

        unused = []
        protected = []
        by_package = {}

        critical = self._get_critical_packages()
        now_ts = time.time()
        cutoff_ts = now_ts - (unused_days_threshold * 86400)

        for bname, full in basename_map.items():
            # determine usage status via last_seen (prefer basename key)
            ls = None
            if bname in last_seen:
                ls = last_seen[bname]
            elif full in last_seen:
                ls = last_seen[full]

            # resolve package for this binary using fast file->owner map first
            pkg = None
            try:
                # check in-memory owner map built by build_file_owner_index
                owner_map = getattr(self.dependency_resolver, "_file_owner_map", None)
                if owner_map and full in owner_map:
                    pkg = owner_map.get(full)
                elif owner_map and bname in owner_map:
                    pkg = owner_map.get(bname)
            except Exception:
                pkg = None

            if not pkg:
                pkg = self.dependency_resolver.find_root_package(full) or self.dependency_resolver.find_root_package(bname)

            # If package is critical, mark protected
            if pkg and pkg in critical:
                protected.append({"binary": full, "package": pkg, "status": "protected", "last_seen": ls})
                by_package.setdefault(pkg, []).append(full)
                continue

            # If never seen in samples -> never used
            if ls is None:
                status = "never_seen"
                unused.append({"binary": full, "package": pkg, "status": status, "last_seen": None})
                if pkg:
                    by_package.setdefault(pkg, []).append(full)
                continue

            # If last seen older than cutoff -> stale
            if ls < cutoff_ts:
                status = "stale"
                unused.append({"binary": full, "package": pkg, "status": status, "last_seen": ls})
                if pkg:
                    by_package.setdefault(pkg, []).append(full)
                continue

            # If it's been seen but rarely (low counts in recent_counts)
            bcount = 0
            # recent_counts keys may be full paths or basenames; check both
            bcount += sum(v for k, v in recent_counts.items() if os.path.basename(k) == bname or k == full)
            if bcount <= 1:
                status = "rarely_used"
                unused.append({"binary": full, "package": pkg, "status": status, "last_seen": ls, "recent_count": bcount})
                if pkg:
                    by_package.setdefault(pkg, []).append(full)
                continue

            # otherwise considered used
            # Do not include in unused lists

        return {
            "unused_binaries": unused,
            "by_package": by_package,
            "protected": protected,
            "buckets": buckets,
            "recent_keys": recent_keys,
            "recent_counts_sample": dict(recent_counts.most_common(50)),
            "last_seen_map": last_seen,
        }

    def _last_seen_from_samples(self, samples: List[dict]) -> Dict[str, float]:
        """Return a map of executable basename or path -> last seen timestamp (ts).

        Scans provided samples (which should include 'ts' and 'exe_usage' or 'exe_counts')
        and records the most recent timestamp where each executable or library appeared.
        """
        last = {}
        for s in samples:
            ts = s.get("ts") or s.get("timestamp") or None
            if not ts:
                continue
            tsf = float(ts)
            exe_list = s.get("exe_usage") or s.get("exe_counts") or {}
            # exe_list may be list of [exe, count] or dict-like
            if isinstance(exe_list, dict):
                for exe in exe_list.keys():
                    key = exe
                    last[key] = max(last.get(key, 0), tsf)
                    last[os.path.basename(exe)] = max(last.get(os.path.basename(exe), 0), tsf)
            else:
                for item in exe_list:
                    try:
                        if isinstance(item, (list, tuple)) and len(item) >= 1:
                            exe = item[0]
                            last[exe] = max(last.get(exe, 0), tsf)
                            last[os.path.basename(exe)] = max(last.get(os.path.basename(exe), 0), tsf)
                        elif isinstance(item, str):
                            exe = item
                            last[exe] = max(last.get(exe, 0), tsf)
                            last[os.path.basename(exe)] = max(last.get(os.path.basename(exe), 0), tsf)
                    except Exception:
                        continue
        return last
    
    "is this function still used?"
    def consolidate_by_master_package(self, unused_packages: List[str]) -> Dict:
        """
        Consolidate unused packages by their master/root package.
        
        Groups related executables, libraries, and sub-packages under their
        main/master package for better organization and cleanup.
        
        Args:
            unused_packages: List of unused package names
        
        Returns:
            Dict with master packages and their related components
        """
        removal_groups = self.dependency_resolver.get_removal_groups(unused_packages)
        
        consolidated = {
            "removal_groups": [],
            "total_groups": len(removal_groups),
            "space_opportunity": "Group packages to remove all related components at once"
        }
        
        for group in removal_groups:
            main_pkg = group["main"]
            related_pkgs = list(group["related"])
            
            # Calculate total size for the group
            total_size = sum(self.get_package_size(pkg) for pkg in related_pkgs)
            
            consolidated["removal_groups"].append({
                "master": main_pkg,
                "related": related_pkgs,
                "related_count": len(related_pkgs),
                "total_size_mb": total_size / (1024 ** 2),
                "can_remove_together": len(related_pkgs) > 0
            })
        
        return consolidated

    def verify_unused_packages(self, packages: List[str]) -> Dict:
        """Verify unused package candidates with stronger heuristics.

        For each package, this does best-effort checks:
        - reverse-dependency queries (pacman/apt/dnf)
        - whether package provides systemd units or files in system dirs
        - whether package is critical (from _get_critical_packages)

        Returns a dict with keys:
        - confirmed_unused: list of packages safe to remove
        - blocked_by_reverse: dict pkg -> list of blockers
        - has_system_files: dict pkg -> list of important files
        - protected: list of packages marked critical
        - unknown: list of packages that couldn't be determined
        """
        import shutil
        import subprocess
        from collections import defaultdict

        confirmed = []
        blocked_by_reverse = {}
        has_system_files = {}
        protected = []
        unknown = []

        critical = self._get_critical_packages()

        # detect available managers
        mgr_pacman = shutil.which("pacman") is not None
        mgr_apt = shutil.which("apt-cache") is not None or shutil.which("apt") is not None
        mgr_dnf = shutil.which("dnf") is not None

        for pkg in packages:
            try:
                if pkg in critical:
                    protected.append(pkg)
                    continue

                # check package components/files
                comps = self.dependency_resolver._get_package_components(pkg) or set()
                sys_files = [p for p in comps if p.startswith("/lib/systemd") or p.startswith("/usr/lib/systemd") or p.startswith("/etc/systemd")]
                bin_files = [p for p in comps if p.startswith("/usr/bin") or p.startswith("/bin") or p.startswith("/sbin") or p.startswith("/usr/sbin")]
                if sys_files:
                    has_system_files[pkg] = sys_files[:5]
                # reverse dependency checks
                blockers = set()
                if mgr_pacman:
                    try:
                        r = subprocess.run(["pacman", "-Qi", pkg], capture_output=True, text=True, timeout=4)
                        if r.returncode == 0:
                            for line in r.stdout.splitlines():
                                if line.strip().startswith("Required By"):
                                    # format: Required By : pkg1 pkg2
                                    parts = line.split(':', 1)
                                    if len(parts) > 1:
                                        val = parts[1].strip()
                                        if val and val.lower() != "(none)" and val != "None":
                                            # pacman may list multiple packages separated by spaces
                                            for item in val.split():
                                                if item and item != "=" and item != "None":
                                                    blockers.add(item)
                    except Exception:
                        pass

                if mgr_apt and not blockers:
                    try:
                        # use apt-cache rdepends
                        r = subprocess.run(["apt-cache", "rdepends", pkg], capture_output=True, text=True, timeout=4)
                        if r.returncode == 0:
                            # apt-cache prints a header; collect lines that look like package names
                            for line in r.stdout.splitlines():
                                line = line.strip()
                                if line and not line.startswith("Reverse Depends") and not line.startswith(pkg):
                                    # simple heuristic: non-empty lines are dependers
                                    blockers.add(line.split()[0])
                    except Exception:
                        pass

                if mgr_dnf and not blockers:
                    try:
                        r = subprocess.run(["dnf", "repoquery", "--whatrequires", pkg], capture_output=True, text=True, timeout=6)
                        if r.returncode == 0:
                            for line in r.stdout.splitlines():
                                line = line.strip()
                                if line:
                                    blockers.add(line.split()[0])
                    except Exception:
                        pass

                if blockers:
                    blocked_by_reverse[pkg] = sorted(list(blockers))
                    continue

                # if package has system files or bins and no blockers, treat cautiously: mark as unknown if system files exist
                if sys_files:
                    unknown.append(pkg)
                    continue

                # if package owns bin files but no blockers and not critical, we can consider it removable (but user may want confirm)
                if bin_files:
                    confirmed.append(pkg)
                    continue

                # If package has no components recorded, mark unknown
                if not comps:
                    unknown.append(pkg)
                    continue

                # default: if we reach here and not blocked, confirm
                confirmed.append(pkg)

            except Exception:
                unknown.append(pkg)

        return {
            "confirmed_unused": sorted(confirmed),
            "blocked_by_reverse": blocked_by_reverse,
            "has_system_files": has_system_files,
            "protected": sorted(protected),
            "unknown": sorted(unknown)
        }
    
    def analyze_with_hierarchy(self, unused_packages: List[str]) -> Dict:
        """
        Analyze unused packages with full dependency hierarchy.
        
        Maps executables and libraries to their master packages,
        showing which main package owns all the dynamic names and components.
        
        Args:
            unused_packages: List of unused package names
        
        Returns:
            Dict with hierarchical analysis
        """
        hierarchy = self.dependency_resolver.analyze_unused_with_hierarchy(unused_packages)
        
        # Add size information
        hierarchy["packages_with_sizes"] = []
        
        for pkg in unused_packages:
            size = self.get_package_size(pkg)
            hierarchy["packages_with_sizes"].append({
                "package": pkg,
                "size_mb": size / (1024 ** 2),
                "is_related": False
            })
        
        # Mark related packages
        for master_info in hierarchy.get("master_packages", []):
            master_name = master_info["name"]
            for related in master_info.get("total_related", []):
                for pkg_info in hierarchy["packages_with_sizes"]:
                    if pkg_info["package"] == related:
                        pkg_info["is_related"] = True
                        pkg_info["master"] = master_name
        
        return hierarchy
