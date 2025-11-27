# ui/actions.py
"""
Acciones de UI reutilizables para el tracker.

Este módulo exporta la clase `Actions` que encapsula todas las acciones
que puede invocar la interfaz (refresh, export, marcar para revisión,
desinstalar paquetes, abrir archivo de configuración, etc.)

La clase está pensada para recibir referencias a:
 - window: instancia de Gtk.Window (para diálogos / parent)
 - scanner: módulo/objeto con método `scan_system_once()` o callable similar
 - aggregator: callable `aggregate_usage(scan_data)` (opcional)
 - ui_updater: callable que actualiza la UI con scan_data (opcional)
 - config: objeto con rutas / opciones (opcional)

Forma de uso (ejemplo):
    actions = Actions(window, scanner=core.scanner.scan_system_once,
                      aggregator=core.aggregator.aggregate_usage,
                      ui_updater=ui.app_window.update_from_scan,
                      config=myconfig)
    btn_refresh.connect("clicked", lambda w: actions.refresh_async())

Nota: las operaciones costosas se ejecutan en threads de background y
actualizan la UI mediante GLib.idle_add para evitar bloquear el hilo GTK.
"""

from __future__ import annotations
import threading
import json
import time
import shutil
import subprocess
from pathlib import Path
from typing import Callable, Optional, Any, Dict

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib

# --------- Helpers internos ----------
def _run_in_thread(func: Callable, on_done: Optional[Callable] = None) -> None:
    """Lanza func() en un thread daemon y llama on_done(result) en el hilo GTK (si se da)."""
    def worker():
        try:
            res = func()
            if on_done:
                GLib.idle_add(on_done, res)
        except Exception as e:
            if on_done:
                GLib.idle_add(on_done, e)
    t = threading.Thread(target=worker, daemon=True)
    t.start()

def _which_any(*bins):
    for b in bins:
        if shutil.which(b):
            return b
    return None

# --------- Clase Actions ----------
class Actions:
    def __init__(
        self,
        window: Gtk.Window,
        scanner: Optional[Callable[[], Dict[str, Any]]] = None,
        aggregator: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
        ui_updater: Optional[Callable[[Dict[str, Any]], None]] = None,
        config: Optional[Dict[str, Any]] = None,
        status_setter: Optional[Callable[[str], None]] = None,
    ):
        """
        Inicializa Actions.

        - window: Gtk.Window padre para diálogos.
        - scanner: función callable que escanea y retorna un dict (scan_system_once).
        - aggregator: función callable que agrega scan_data en métricas (aggregate_usage).
        - ui_updater: función callable que recibe scan_data o agg y actualiza la UI.
        - config: dict con rutas/valores (por ejemplo {'export_dir': '/home/user/...'}).
        - status_setter: función para actualizar etiqueta de estado en la UI (status text).
        """
        self.window = window
        self.scanner = scanner
        self.aggregator = aggregator
        self.ui_updater = ui_updater
        self.config = config or {}
        self.status_setter = status_setter or (lambda s: None)

        # detect available package managers
        self._pkg_manager = _which_any("pacman", "apt", "dnf", "paru", "yay")
        self._flatpak = shutil.which("flatpak") is not None

    # --------- Refresh / Scan ----------
    def refresh_async(self) -> None:
        """Lanza un escaneo en background y actualiza la UI cuando termina."""
        if not self.scanner:
            self._set_status("Scanner no disponible")
            return
        self._set_status("Iniciando escaneo...")
        def job():
            return self.scanner()
        def on_done(result):
            if isinstance(result, Exception):
                self._set_status(f"Error en escaneo: {result}")
                return
            # opcionalmente agregar agregación
            if self.aggregator:
                try:
                    agg = self.aggregator(result)
                except Exception as e:
                    agg = None
                    self._set_status(f"Error en agregación: {e}")
                if self.ui_updater:
                    try:
                        self.ui_updater(result, agg)
                    except Exception:
                        # fallback si ui_updater acepta solo scan_data
                        try:
                            self.ui_updater(result)
                        except Exception as e:
                            self._set_status(f"Error actualizando UI: {e}")
            else:
                if self.ui_updater:
                    try:
                        self.ui_updater(result)
                    except Exception as e:
                        self._set_status(f"Error actualizando UI: {e}")
            self._set_status("Escaneo completo")
        _run_in_thread(job, on_done)

    # --------- Export ----------
    def export_json_async(self, target: Optional[str] = None) -> None:
        """Exporta un snapshot (rescan) a JSON en background. target puede ser path."""
        target_path = Path(target) if target else Path(self.config.get("export_dir", Path.home())) / "app_usage_system_report.json"
        target_path.parent.mkdir(parents=True, exist_ok=True)
        self._set_status(f"Exportando JSON a {target_path} ...")

        def job():
            # intentar reusar scanner si existe
            if not self.scanner:
                raise RuntimeError("Scanner no configurado")
            scan_data = self.scanner()
            agg = None
            if self.aggregator:
                agg = self.aggregator(scan_data)
            out = {
                "timestamp": time.time(),
                "scan": scan_data,
                "aggregate": agg
            }
            target_path.write_text(json.dumps(out, indent=2))
            return str(target_path)

        def on_done(result):
            if isinstance(result, Exception):
                self._set_status(f"Error exportando JSON: {result}")
            else:
                self._set_status(f"Exportado JSON a {result}")

        _run_in_thread(job, on_done)

    # --------- Mark / review ----------
    def mark_for_review(self, package_name: str) -> None:
        """Marca un paquete para revisión (lo guarda en reviews.json en export_dir)."""
        export_dir = Path(self.config.get("export_dir", Path.home() / ".local" / "share" / "sysusage-tracker"))
        export_dir.mkdir(parents=True, exist_ok=True)
        reviews_file = export_dir / "reviews.json"
        try:
            reviews = json.loads(reviews_file.read_text()) if reviews_file.exists() else {}
        except Exception:
            reviews = {}
        reviews.setdefault("to_review", [])
        if package_name not in reviews["to_review"]:
            reviews["to_review"].append(package_name)
            reviews_file.write_text(json.dumps(reviews, indent=2))
            self._set_status(f"Marcado {package_name} para revisión")
        else:
            self._set_status(f"{package_name} ya estaba marcado")

    # --------- Uninstall (safe) ----------
    def _confirm_dialog(self, title: str, text: str) -> bool:
        """Muestra dialogo modal de confirmación. Devuelve True si el usuario confirma."""
        dlg = Gtk.MessageDialog(transient_for=self.window,
                                flags=0,
                                message_type=Gtk.MessageType.QUESTION,
                                buttons=Gtk.ButtonsType.YES_NO,
                                text=title)
        dlg.format_secondary_text(text)
        rsp = dlg.run()
        dlg.destroy()
        return rsp == Gtk.ResponseType.YES

    def uninstall_package_async(self, package_name: str, pkg_type: Optional[str] = None) -> None:
        """
        Intenta desinstalar un paquete / flatpak (seguro).
        - package_name: nombre del paquete o flatpak id
        - pkg_type: "pacman", "flatpak", "yay" (si no dado intenta detectar)
        IMPORTANTE: se solicita confirmación interactiva al usuario.
        """
        # detect type
        if not pkg_type:
            if ":" in package_name or (self._flatpak and package_name.startswith("org.")):
                pkg_type = "flatpak"
            else:
                # fallback a gestor detectado
                pkg_type = "pacman" if self._pkg_manager and "pacman" in self._pkg_manager else self._pkg_manager

        # build human text
        human = f"{pkg_type}: {package_name}"
        ok = self._confirm_dialog("Confirmar desinstalación", f"¿Desinstalar {human}? Se pedirá contraseña y confirmación.")
        if not ok:
            self._set_status("Desinstalación cancelada")
            return

        # background execute
        def job():
            try:
                if pkg_type == "flatpak" or (self._flatpak and package_name.startswith("org.")):
                    if not self._flatpak:
                        raise RuntimeError("flatpak no disponible")
                    # safe uninstall: --reinstall no, --delete-data requires care; we keep it conservative
                    cmd = ["flatpak", "uninstall", "-y", package_name]
                else:
                    # pacman / yay / paru
                    mgr = self._pkg_manager or "pacman"
                    if "pacman" in mgr:
                        cmd = ["sudo", "pacman", "-Rns", package_name]
                    elif "yay" in mgr or "paru" in mgr:
                        cmd = ["sudo", mgr, "-Rns", package_name]
                    elif "apt" in mgr:
                        cmd = ["sudo", "apt", "remove", "-y", package_name]
                    else:
                        raise RuntimeError(f"No known package manager to remove {package_name}")
                # run and capture
                proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                if proc.returncode != 0:
                    raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}")
                return proc.stdout
            except Exception as e:
                return e

        def on_done(result):
            if isinstance(result, Exception):
                self._set_status(f"Error desinstalando: {result}")
                # show error dialog
                dlg = Gtk.MessageDialog(transient_for=self.window,
                                        message_type=Gtk.MessageType.ERROR,
                                        buttons=Gtk.ButtonsType.OK,
                                        text="Error desinstalando paquete")
                dlg.format_secondary_text(str(result))
                dlg.run()
                dlg.destroy()
            else:
                self._set_status("Desinstalación completada")
                # Optionally refresh UI
                self.refresh_async()

        _run_in_thread(job, on_done)

    # --------- Utilities ----------
    def open_config_file(self, path: Optional[str] = None) -> None:
        """Abre el fichero de configuración en el editor por defecto (xdg-open)."""
        cfg = Path(path) if path else Path(self.config.get("config_file", Path.home() / ".config" / "sysusage-tracker" / "config.json"))
        if not cfg.exists():
            cfg.parent.mkdir(parents=True, exist_ok=True)
            cfg.write_text(json.dumps(self.config or {}, indent=2))
        try:
            subprocess.run(["xdg-open", str(cfg)], check=False)
            self._set_status(f"Abrir config: {cfg}")
        except Exception as e:
            self._set_status(f"No puedo abrir config: {e}")

    def refresh_unused_async(self) -> None:
        """Refresh unused packages detection in background."""
        self._set_status("Analizando paquetes no utilizados...")
        
        def job():
            try:
                from daemon.history_analyzer import find_system_unused_packages, load_samples
                from utils.paths import SAMPLES_DIR
                
                samples = load_samples(str(SAMPLES_DIR), since_days=30)
                if not samples:
                    return {"status": "no_samples"}
                
                result = find_system_unused_packages(samples, unused_days_threshold=7)
                return result
            except Exception as e:
                return {"status": "error", "error": str(e)}
        
        def on_done(result):
            if isinstance(result, Exception):
                self._set_status(f"Error analizando paquetes no usados: {result}")
            elif isinstance(result, dict):
                if result.get("status") == "no_samples":
                    self._set_status("No hay muestras disponibles para análisis")
                elif result.get("status") == "error":
                    self._set_status(f"Error: {result.get('error')}")
                else:
                    summary = result.get("summary", "Análisis completado")
                    self._set_status(summary)
        
        _run_in_thread(job, on_done)

    def show_message(self, title: str, message: str, msg_type: Gtk.MessageType = Gtk.MessageType.INFO) -> None:
        dlg = Gtk.MessageDialog(transient_for=self.window,
                                message_type=msg_type,
                                buttons=Gtk.ButtonsType.OK,
                                text=title)
        dlg.format_secondary_text(message)
        dlg.run()
        dlg.destroy()

    def _set_status(self, text: str) -> None:
        """Actualiza la barra de estado (si se proporcionó status_setter)."""
        try:
            GLib.idle_add(self.status_setter, text)
        except Exception:
            try:
                self.status_setter(text)
            except Exception:
                # fallback: print
                print(text)
