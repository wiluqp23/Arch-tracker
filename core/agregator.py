# core/aggregator.py

from typing import List, Dict, Any
from core.interfaces.base_collector import BaseCollector
from collections import Counter


class Aggregator:
    """
    Aggregator central que importa todos los collectors activos,
    ejecuta su método `collect()` y une los resultados.
    """

    def __init__(self, collectors: List[BaseCollector]) -> None:
        self.collectors = collectors

    def add_collector(self, collector: BaseCollector) -> None:
        """
        Permite añadir dinámicamente nuevos collectors.
        """
        self.collectors.append(collector)

    def collect_all(self) -> Dict[str, Any]:
        """
        Ejecuta todos los collectors y retorna un único diccionario consolidado.
        Cada collector debe retornar un diccionario.
        """
        aggregated_data: Dict[str, Any] = {}

        for collector in self.collectors:
            try:
                name = collector.name
                aggregated_data[name] = collector.collect()

            except Exception as e:
                aggregated_data[name] = {
                    "error": str(e),
                    "status": "failed"
                }

        return aggregated_data

def aggregate_usage(scan_data):
    file_counts = Counter(scan_data.get("file_counts", {}))
    file_to_pkg = scan_data.get("file_to_pkg", {})
    pkg_usage = Counter()
    for f, cnt in file_counts.items():
        pkg = file_to_pkg.get(f)
        if pkg:
            pkg_usage[pkg] += cnt
    exe_usage = Counter(scan_data.get("exe_counts", {}))
    libs_usage = file_counts
    return {"pkg_usage": pkg_usage, "exe_usage": exe_usage, "libs_usage": libs_usage}
