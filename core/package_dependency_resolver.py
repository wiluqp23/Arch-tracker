"""
Package Dependency Resolver - Find root/master packages that control executables and libraries.

This module maps executables, libraries, and dynamic names to their master/root packages
to optimize cleanup by identifying the actual parent package that owns all related files.
"""

import subprocess
import logging
from typing import Set, List, Dict, Tuple, Optional
from pathlib import Path
from collections import defaultdict

logger = logging.getLogger(__name__)


class PackageDependencyResolver:
    """Resolve executables and libraries to their root/master packages."""
    
    def __init__(self):
        """Initialize resolver."""
        self.exe_to_package: Dict[str, str] = {}
        self.lib_to_package: Dict[str, str] = {}
        self.package_hierarchy: Dict[str, Set[str]] = defaultdict(set)
        self.cache: Dict[str, str] = {}
        # persistent cache for package owners
        try:
            from core.package_cache import get_owner, set_owner, bulk_get, clear_cache
            self._cache_get = get_owner
            self._cache_set = set_owner
            self._cache_bulk = bulk_get
            self._cache_clear = clear_cache
        except Exception:
            self._cache_get = lambda k: None
            self._cache_set = lambda k, v: None
            self._cache_bulk = lambda keys: {}
            self._cache_clear = lambda: None
        # in-memory file->owner map built from package DBs (fast lookup)
        self._file_owner_map: Dict[str, str] = {}
    
    def find_root_package(self, executable_or_lib: str) -> Optional[str]:
        """
        Find the root/master package that owns this executable or library.
        
        Args:
            executable_or_lib: Path to executable or library file
        
        Returns:
            Root package name or None
        """
        # Check in-memory cache first
        if executable_or_lib in self.cache:
            return self.cache[executable_or_lib]

        # Check persistent cache next (by full path and basename)
        try:
            owner = self._cache_get(executable_or_lib)
            if owner:
                self.cache[executable_or_lib] = owner
                return owner
            # try basename
            import os
            owner = self._cache_get(os.path.basename(executable_or_lib))
            if owner:
                self.cache[executable_or_lib] = owner
                return owner
        except Exception:
            pass
        
        # Try pacman first
        root_pkg = self._find_package_pacman(executable_or_lib)
        if root_pkg:
            self.cache[executable_or_lib] = root_pkg
            return root_pkg
        
        # Try dnf
        root_pkg = self._find_package_dnf(executable_or_lib)
        if root_pkg:
            self.cache[executable_or_lib] = root_pkg
            return root_pkg
        
        # Try apt
        root_pkg = self._find_package_apt(executable_or_lib)
        if root_pkg:
            self.cache[executable_or_lib] = root_pkg
            try:
                self._cache_set(executable_or_lib, root_pkg)
                import os
                self._cache_set(os.path.basename(executable_or_lib), root_pkg)
            except Exception:
                pass
            return root_pkg
        
        return None

    def clear_cache(self) -> None:
        """Clear persistent and in-memory cache."""
        self.cache.clear()
        try:
            self._cache_clear()
        except Exception:
            pass
    
    def _find_package_pacman(self, file_path: str) -> Optional[str]:
        """Find package owner using pacman -Qo."""
        try:
            result = subprocess.run(
                ["pacman", "-Qo", file_path],
                capture_output=True,
                text=True,
                timeout=5
            )
            if result.returncode == 0:
                # Output: "path is owned by package version"
                parts = result.stdout.strip().split()
                if len(parts) >= 4:
                    return parts[3]
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass
        return None
    
    def _find_package_dnf(self, file_path: str) -> Optional[str]:
        """
            Find package owner using dnf provides.
            Only for fedora distributions.
        """
        try:
            result = subprocess.run(
                ["dnf", "provides", file_path],
                capture_output=True,
                text=True,
                timeout=5
            )
            if result.returncode == 0:
                lines = result.stdout.strip().split('\n')
                for line in lines:
                    if ':' in line and line.startswith('Repo '):
                        # Extract package name
                        pkg_part = line.split(':')[-1].strip()
                        if pkg_part:
                            return pkg_part.split()[0]
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass
        return None
    
    def _find_package_apt(self, file_path: str) -> Optional[str]:
        """Find package owner using dpkg -S. Ubuntu/Debian only."""
        try:
            result = subprocess.run(
                ["dpkg", "-S", file_path],
                capture_output=True,
                text=True,
                timeout=5
            )
            if result.returncode == 0:
                # Output: "package: /path/to/file"
                pkg = result.stdout.strip().split(':')[0]
                return pkg
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass
        return None
    
    def map_executables_to_packages(self, executables: Set[str]) -> Dict[str, str]:
        """
        Map a set of executables to their root packages.
        
        Args:
            executables: Set of executable paths
        
        Returns:
            Dict mapping executable -> root package
        """
        mapping = {}
        for exe in executables:
            pkg = self.find_root_package(exe)
            if pkg:
                mapping[exe] = pkg
                self.exe_to_package[exe] = pkg
        return mapping
    
    def map_libraries_to_packages(self, libraries: Set[str]) -> Dict[str, str]:
        """
        Map a set of libraries to their root packages.
        
        Args:
            libraries: Set of library paths
        
        Returns:
            Dict mapping library -> root package
        """
        mapping = {}
        for lib in libraries:
            pkg = self.find_root_package(lib)
            if pkg:
                mapping[lib] = pkg
                self.lib_to_package[lib] = pkg
        return mapping
    
    def get_package_hierarchy(self, packages: Set[str]) -> Dict[str, Set[str]]:
        """
        Get the hierarchy of packages: master packages and their related executables/libs.
        
        Args:
            packages: Set of package names
        
        Returns:
            Dict mapping master package -> set of related files/components
        """
        hierarchy = defaultdict(set)
        
        # For each package, find all its related components
        for pkg in packages:
            related = self._get_package_components(pkg)
            if related:
                hierarchy[pkg] = related
        
        return hierarchy
    
    def _get_package_components(self, package_name: str) -> Set[str]:
        """Get all components (files) owned by a package."""
        components = set()
        
        try:
            # Try pacman
            result = subprocess.run(
                ["pacman", "-Ql", package_name],
                capture_output=True,
                text=True,
                timeout=10
            )
            if result.returncode == 0:
                for line in result.stdout.strip().split('\n'):
                    if line:
                        # Output: "package /path/to/file"
                        parts = line.split(None, 1)
                        if len(parts) > 1:
                            components.add(parts[1])
                return components
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass
        
        try:
            # Try dpkg
            result = subprocess.run(
                ["dpkg", "-L", package_name],
                capture_output=True,
                text=True,
                timeout=10
            )
            if result.returncode == 0:
                components = set(result.stdout.strip().split('\n'))
                return components
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass
        
        return components

    def build_file_owner_index(self) -> None:
        """Build a file->package index by reading package manager DB files.

        This attempts to populate the persistent cache in one pass to avoid
        calling `pacman -Qo` or `dpkg -S` for every file.

        Supports:
         - pacman: reads `/var/lib/pacman/local/<pkg>/files`
         - dpkg: reads `/var/lib/dpkg/info/<pkg>.list`

        This function is best-effort: if files/dirs are not present it will
        silently skip them and leave the fallback lookup methods intact.
        """
        import os
        # pacman local DB
        pacman_local = Path("/var/lib/pacman/local")
        try:
            if pacman_local.is_dir():
                for entry in pacman_local.iterdir():
                    # each entry is <pkg>-<version>
                    files_path = entry / "files"
                    if files_path.exists():
                        pkg_name = entry.name.split('-')[0]
                        try:
                            text = files_path.read_text(errors='ignore')
                            for ln in text.splitlines():
                                ln = ln.strip()
                                if not ln:
                                    continue
                                # entries in pacman files are absolute paths
                                self._file_owner_map[ln] = pkg_name
                                try:
                                    self._cache_set(ln, pkg_name)
                                    self._cache_set(os.path.basename(ln), pkg_name)
                                except Exception:
                                    pass
                        except Exception:
                            continue
        except Exception:
            pass

        # dpkg info lists
        dpkg_info_dir = Path("/var/lib/dpkg/info")
        try:
            if dpkg_info_dir.is_dir():
                for info in dpkg_info_dir.glob("*.list"):
                    pkg_name = info.stem
                    try:
                        text = info.read_text(errors='ignore')
                        for ln in text.splitlines():
                            ln = ln.strip()
                            if not ln:
                                continue
                            self._file_owner_map[ln] = pkg_name
                            try:
                                self._cache_set(ln, pkg_name)
                                self._cache_set(os.path.basename(ln), pkg_name)
                            except Exception:
                                pass
                    except Exception:
                        continue
        except Exception:
            pass

        # Note: RPM/dnf databases are not handled here due to RPM DB binary format.
        # Fallbacks will use provider queries when needed.
    
    def consolidate_unused_packages(self, unused_packages: List[str]) -> Dict[str, Dict]:
        """
        Consolidate unused packages by grouping related ones under master packages.
        
        Args:
            unused_packages: List of unused package names
        
        Returns:
            Dict mapping master package -> details about related packages
        """
        consolidated = {}
        processed = set()
        
        for pkg in unused_packages:
            if pkg in processed:
                continue
            
            # Find all related packages
            related = self._find_related_packages(pkg, unused_packages)
            
            # Use the "largest" or "main" package as master
            master_pkg = max(related, key=lambda p: len(self._get_package_components(p)))
            
            consolidated[master_pkg] = {
                "master": master_pkg,
                "related_packages": list(related),
                "total_components": len(self._get_all_components(related)),
                "reason": "Multiple unused packages with same root"
            }
            
            processed.update(related)
        
        return consolidated
    
    def _find_related_packages(self, package: str, candidates: List[str]) -> Set[str]:
        """Find packages that are related (same master package)."""
        related = {package}
        
        # Check if packages share common prefixes or are clearly related
        pkg_parts = package.split('-')
        
        for other in candidates:
            if other == package:
                continue
            
            other_parts = other.split('-')
            
            # If they share the first part, they're likely related
            if len(pkg_parts) > 0 and len(other_parts) > 0:
                if pkg_parts[0] == other_parts[0]:
                    # Check if one is a suffix of the other (e.g., package vs package-docs)
                    if package in other or other in package:
                        related.add(other)
        
        return related
    
    def _get_all_components(self, packages: Set[str]) -> Set[str]:
        """Get all components from a set of packages."""
        all_components = set()
        for pkg in packages:
            all_components.update(self._get_package_components(pkg))
        return all_components
    
    def analyze_unused_with_hierarchy(self, unused_packages: List[str]) -> Dict:
        """
        Analyze unused packages and return with hierarchy information.
        
        Args:
            unused_packages: List of unused package names
        
        Returns:
            Dict with master packages and their related packages
        """
        result = {
            "master_packages": [],
            "related_packages": {},
            "total_saved_packages": 0,
            "consolidation_opportunity": False
        }
        
        if not unused_packages:
            return result
        
        # Group packages by their "master"
        master_groups = self._group_packages_by_master(unused_packages)
        
        for master, related_list in master_groups.items():
            if len(related_list) > 1:
                result["consolidation_opportunity"] = True
            
            result["master_packages"].append({
                "name": master,
                "related_count": len(related_list),
                "total_related": related_list
            })
            
            result["related_packages"][master] = related_list
        
        result["total_saved_packages"] = len(unused_packages)
        
        return result
    
    def _group_packages_by_master(self, packages: List[str]) -> Dict[str, List[str]]:
        """Group packages by their master/root package."""
        groups = defaultdict(list)
        
        for pkg in packages:
            # Try to find if this is a related/sub package
            master = self._find_master_package(pkg, packages)
            groups[master].append(pkg)
        
        return groups
    
    def _find_master_package(self, package: str, candidates: List[str]) -> str:
        """Find the master package for a given package."""
        # If no clear master, the package itself is the master
        master = package
        
        # Check if there's a "parent" package
        for candidate in candidates:
            if candidate != package and package.startswith(candidate + '-'):
                # package might be a sub-package of candidate
                if len(candidate) > len(master) - len(package):
                    master = candidate
        
        return master
    
    def get_removal_groups(self, unused_packages: List[str]) -> List[Dict]:
        """
        Get logical groupings of packages to remove together.
        
        Packages are grouped if removing one requires removing related ones.
        
        Args:
            unused_packages: List of unused package names
        
        Returns:
            List of removal groups, each with main package and related packages
        """
        removal_groups = []
        processed = set()
        
        for pkg in unused_packages:
            if pkg in processed:
                continue
            
            # Find all related packages
            group = {
                "main": pkg,
                "related": self._find_related_packages(pkg, unused_packages),
                "reason": "Unused package group"
            }
            
            removal_groups.append(group)
            processed.update(group["related"])
        
        # Sort by group size (remove larger groups first)
        removal_groups.sort(key=lambda x: len(x["related"]), reverse=True)
        
        return removal_groups
