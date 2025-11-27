# utils/helpers.py

import subprocess
from pathlib import Path
from typing import List, Dict


def run_command(cmd: List[str]) -> str:
    """Run a shell command and return its output as text."""
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return result.stdout.strip()


def read_file(path: str) -> str:
    """Read a file and return its content. Returns empty string if not found."""
    p = Path(path)
    if p.exists():
        return p.read_text(errors="ignore")
    return ""


def get_home() -> Path:
    """Return the user's home directory as Path."""
    return Path.home()


def safe_split_lines(text: str) -> List[str]:
    """Split lines safely, ignoring None inputs."""
    return text.splitlines() if text else []


def detect_package_manager() -> str:
    """Detect a common Linux package manager."""
    managers = {
        "pacman": "pacman",  # Arch
        "dnf": "dnf",        # Fedora
        "apt": "apt",        # Debian/Ubuntu
        "zypper": "zypper",  # openSUSE
    }

    for name, cmd in managers.items():
        if Path(f"/usr/bin/{cmd}").exists():
            return name
    return "unknown"


def flatten_dict(d: Dict, parent_key: str = "", sep: str = ".") -> Dict:
    """Flatten a nested dictionary using dot notation."""
    items = {}
    for k, v in d.items():
        new_key = f"{parent_key}{sep}{k}" if parent_key else k
        if isinstance(v, dict):
            items.update(flatten_dict(v, new_key, sep=sep))
        else:
            items[new_key] = v
    return items
