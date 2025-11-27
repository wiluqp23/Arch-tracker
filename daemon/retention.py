"""
retention.py
Lógica para analizar el uso de aplicaciones/paquetes y decidir 
si deben ser marcados como "unused", "rarely used" o "active".
Este módulo debe mantenerse simple, enfocado y extensible.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import List, Dict, Optional


# ------------------------------------------------------------
# MODELOS DE DATOS
# ------------------------------------------------------------

@dataclass
class PackageUsage:
    name: str
    last_used: Optional[datetime]   # Puede ser None si nunca se usó
    launch_count: int = 0
    category: Optional[str] = None  # opcional, por si luego clasificas apps


@dataclass
class RetentionResult:
    unused: List[PackageUsage]
    rarely_used: List[PackageUsage]
    active: List[PackageUsage]


# ------------------------------------------------------------
# CONSTANTES (fácil de ajustar sin tocar el código)
# ------------------------------------------------------------

UNUSED_DAYS_THRESHOLD = 90
RARELY_USED_DAYS_THRESHOLD = 30


# ------------------------------------------------------------
# FUNCIONES PRINCIPALES DE RETENCIÓN
# ------------------------------------------------------------

def classify_package(pkg: PackageUsage) -> str:
    """
    Devuelve una etiqueta: "unused", "rarely_used", "active".
    """

    if pkg.last_used is None:
        return "unused"

    delta = datetime.now() - pkg.last_used

    if delta.days >= UNUSED_DAYS_THRESHOLD:
        return "unused"
    elif delta.days >= RARELY_USED_DAYS_THRESHOLD:
        return "rarely_used"
    
    return "active"


def classify_packages(packages: List[PackageUsage]) -> RetentionResult:
    """
    Procesa una lista de paquetes y los organiza por categoría de uso.
    """

    unused = []
    rarely_used = []
    active = []

    for pkg in packages:
        category = classify_package(pkg)

        if category == "unused":
            unused.append(pkg)
        elif category == "rarely_used":
            rarely_used.append(pkg)
        else:
            active.append(pkg)

    return RetentionResult(
        unused=unused,
        rarely_used=rarely_used,
        active=active,
    )


# ------------------------------------------------------------
# API SUPERIOR PARA EL DEMONIO
# ------------------------------------------------------------

def evaluate_retention(usage_data: List[Dict]) -> RetentionResult:
    """
    Convierte datos crudos → PackageUsage → clasificación.

    usage_data: lista de dicts tipo:
        {
            "name": "gcc",
            "last_used": "2024-10-01",
            "launch_count": 3
        }
    """

    packages = []

    for entry in usage_data:
        last_used_str = entry.get("last_used")

        last_used = (
            datetime.fromisoformat(last_used_str)
            if last_used_str else None
        )

        packages.append(
            PackageUsage(
                name=entry["name"],
                last_used=last_used,
                launch_count=entry.get("launch_count", 0),
                category=entry.get("category"),
            )
        )

    return classify_packages(packages)
