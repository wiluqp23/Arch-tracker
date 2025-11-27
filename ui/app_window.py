#!/usr/bin/env python3
"""
ui/app_window.py

Interfaz principal GTK para el System Usage Tracker.

- Intenta importar `scan_system_once` y `aggregate_usage` desde `core.*`.
  Si no encuentra esos módulos, usa una implementación de reserva (lightweight)
  para que la UI funcione y puedas probarla inmediatamente.

- Provee:
  * Notebook con pestañas: Activos, Paquetes, Flatpaks, Ejecutables, Gráficos
  * Botones: Refrescar, Exportar JSON
  * Integración simple con matplotlib embebido
  * API para refrescar desde código (window.refresh())

Nota: Este archivo no crea otras subestructuras. Cuando agregues los módulos
`core/scanner.py` y `core/aggregator.py`, la UI usará automáticamente las funciones
reales si están disponibles.
"""

from __future__ import annotations
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib, GObject

import threading
import json
import time
from pathlib import Path
from collections import Counter, defaultdict
import shutil
import os

# matplotlib embed
import matplotlib
matplotlib.use("GTK3Agg")
from matplotlib.figure import Figure
from matplotlib.backends.backend_gtk3agg import FigureCanvasGTK3Agg as FigureCanvas
import seaborn as sns
import pandas as pd

# try to import core functions if they exist (preferred)
try:
    from core.scanner import scan_system_once  # type: ignore
    from core.agregator import aggregate_usage  # type: ignore
    CORE_AVAILABLE = True
except Exception:
    CORE_AVAILABLE = False

# try to import unused detector and history analyzer
try:
    from daemon.history_analyzer import find_system_unused_packages, load_samples  # type: ignore
    from core.unused_detector import UnusedDetector  # type: ignore
    UNUSED_DETECTOR_AVAILABLE = True
except Exception:
    UNUSED_DETECTOR_AVAILABLE = False

# fallback minimal implementations (best-effort, lightweight)
if not CORE_AVAILABLE:
    import psutil

    def scan_system_once(map_execs=True, map_libs=True):
        """
        Lightweight fallback scanner. Returns dict with:
        - file_counts, file_pids, exe_counts, file_to_pkg (empty)
        """
        file_counts = Counter()
        file_pids = defaultdict(set)
        exe_counts = Counter()
        file_to_pkg = {}

        for p in psutil.process_iter(['pid', 'name']):
            try:
                pid = p.info['pid']
            except Exception:
                continue
            # exe
            try:
                exe = p.exe()
                if exe:
                    exe_counts[exe] += 1
                    file_counts[exe] += 1
                    file_pids[exe].add(pid)
            except Exception:
                pass
            # memory maps
            try:
                for m in p.memory_maps():
                    path = m.path
                    if not path:
                        continue
                    if (path.endswith(".so") or "/lib" in path or "/bin/" in path or "/usr/" in path or "/opt/" in path):
                        file_counts[path] += 1
                        file_pids[path].add(pid)
            except Exception:
                pass

        return {
            "file_counts": dict(file_counts),
            "file_pids": {k: list(v) for k, v in file_pids.items()},
            "exe_counts": dict(exe_counts),
            "file_to_pkg": file_to_pkg
        }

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


# ---------- Utility helpers ----------
def safe_write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2))


# ---------- UI class ----------
class AppWindow(Gtk.Window):
    def __init__(self, title="System Usage Tracker (UI)", enable_daemon_buttons: bool = False):
        super().__init__(title=title)
        self.set_default_size(1200, 800)
        self.enable_daemon_buttons = enable_daemon_buttons

        # Set modern theme for plots
        sns.set_theme(style="whitegrid")

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.add(vbox)

        # toolbar
        toolbar = Gtk.Box(spacing=6)
        vbox.pack_start(toolbar, False, False, 4)

        btn_refresh = Gtk.Button(label="Refrescar")
        btn_refresh.connect("clicked", lambda *_: self.refresh_async())
        toolbar.pack_start(btn_refresh, False, False, 0)

        btn_warm = Gtk.Button(label="Warm Cache")
        btn_warm.connect("clicked", lambda *_: self._on_warm_cache_clicked())
        toolbar.pack_start(btn_warm, False, False, 0)

        # Close button (right-upper corner) - pack to end so it appears on the right
        btn_close = Gtk.Button(label="✕")
        btn_close.set_tooltip_text("Cerrar aplicación")
        btn_close.connect("clicked", lambda *_: self.destroy())
        toolbar.pack_end(btn_close, False, False, 0)

        btn_export = Gtk.Button(label="Exportar JSON")
        btn_export.connect("clicked", lambda *_: self.export_snapshot())
        toolbar.pack_start(btn_export, False, False, 0)

        if self.enable_daemon_buttons:
            btn_daemon = Gtk.Button(label="Iniciar muestreo (daemon)")
            btn_daemon.connect("clicked", lambda *_: self.start_daemon())
            toolbar.pack_start(btn_daemon, False, False, 0)

        # notebook
        self.nb = Gtk.Notebook()
        vbox.pack_start(self.nb, True, True, 6)

        # Tab: Activos (file, count, package)
        self.store_active = Gtk.ListStore(str, int, str)
        tv_active = Gtk.TreeView(model=self.store_active)
        for i, title in enumerate(["Archivo", "Veces mapeado", "Paquete"]):
            r = Gtk.CellRendererText()
            c = Gtk.TreeViewColumn(title, r, text=i)
            tv_active.append_column(c)
        sw = Gtk.ScrolledWindow()
        sw.add(tv_active)
        self.nb.append_page(sw, Gtk.Label(label="Activos"))

        # Tab: Paquetes (pkg, uso, categoría, tamaño, estado)
        # Columns: Paquete (str), Uso (int), Categoría (str), Tamaño (str), Estado (str)
        self.store_pkgs = Gtk.ListStore(str, int, str, str, str)
        tv_pkgs = Gtk.TreeView(model=self.store_pkgs)
        tv_pkgs.append_column(Gtk.TreeViewColumn("Paquete", Gtk.CellRendererText(), text=0))
        tv_pkgs.append_column(Gtk.TreeViewColumn("Uso (conteo)", Gtk.CellRendererText(), text=1))
        tv_pkgs.append_column(Gtk.TreeViewColumn("Categoría", Gtk.CellRendererText(), text=2))
        tv_pkgs.append_column(Gtk.TreeViewColumn("Tamaño (MB)", Gtk.CellRendererText(), text=3))
        tv_pkgs.append_column(Gtk.TreeViewColumn("Estado", Gtk.CellRendererText(), text=4))
        sw2 = Gtk.ScrolledWindow()
        sw2.add(tv_pkgs)
        self.nb.append_page(sw2, Gtk.Label(label="Paquetes"))

        # Tab: Paquetes No Usados (verified)
        self.store_verified_unused = Gtk.ListStore(str, str, str, str)
        tv_verified = Gtk.TreeView(model=self.store_verified_unused)
        tv_verified.append_column(Gtk.TreeViewColumn("Paquete", Gtk.CellRendererText(), text=0))
        tv_verified.append_column(Gtk.TreeViewColumn("Categoría", Gtk.CellRendererText(), text=1))
        tv_verified.append_column(Gtk.TreeViewColumn("Tamaño (MB)", Gtk.CellRendererText(), text=2))
        tv_verified.append_column(Gtk.TreeViewColumn("Estado", Gtk.CellRendererText(), text=3))
        sw_verified = Gtk.ScrolledWindow()
        sw_verified.add(tv_verified)
        self.nb.append_page(sw_verified, Gtk.Label(label="No Usados"))

        # Tab: Flatpaks (heurístico)
        self.store_flat = Gtk.ListStore(str)
        tv_flat = Gtk.TreeView(model=self.store_flat)
        tv_flat.append_column(Gtk.TreeViewColumn("Flatpak (heurístico)", Gtk.CellRendererText(), text=0))
        sw3 = Gtk.ScrolledWindow()
        sw3.add(tv_flat)
        self.nb.append_page(sw3, Gtk.Label(label="Flatpaks"))

        # Tab: Ejecutables (renamed to include binarios/libs)
        # Columns: Ejecutable (str), Uso (int), Paquete (str), Categoría (str), Estado (str)
        self.store_exe = Gtk.ListStore(str, int, str, str, str)
        tv_exe = Gtk.TreeView(model=self.store_exe)
        # Executable column with dynamic color based on category
        renderer_exec = Gtk.CellRendererText()
        col_exec = Gtk.TreeViewColumn("Ejecutable", renderer_exec, text=0)
        tv_exe.append_column(col_exec)

        # Usage column
        renderer_cnt = Gtk.CellRendererText()
        col_cnt = Gtk.TreeViewColumn("Uso (conteo)", renderer_cnt, text=1)
        tv_exe.append_column(col_cnt)

        # Package column
        renderer_pkg = Gtk.CellRendererText()
        col_pkg = Gtk.TreeViewColumn("Paquete", renderer_pkg, text=2)
        tv_exe.append_column(col_pkg)

        # Category column
        renderer_cat = Gtk.CellRendererText()
        col_cat = Gtk.TreeViewColumn("Categoría", renderer_cat, text=3)
        tv_exe.append_column(col_cat)

        # State column
        renderer_state = Gtk.CellRendererText()
        col_state = Gtk.TreeViewColumn("Estado", renderer_state, text=4)
        tv_exe.append_column(col_state)

        sw4 = Gtk.ScrolledWindow()
        sw4.add(tv_exe)
        self.nb.append_page(sw4, Gtk.Label(label="Ejecutables / Binarios"))

        # cell data func: color executables if they are system/protected
        def _exe_cell_data(column, cell, model, iter, data=None):
            try:
                category = model.get_value(iter, 3)
                if category == "System":
                    cell.set_property("foreground", "#6d6d6d")
                elif category == "Dependency":
                    cell.set_property("foreground", "#9a6d00")
                else:
                    cell.set_property("foreground", None)
            except Exception:
                cell.set_property("foreground", None)

        col_exec.set_cell_data_func(renderer_exec, _exe_cell_data)

        # Note: separate 'Paquetes No Usados' tab removed. Unused packages
        # are merged into the main 'Paquetes' tab and marked with category/state.

        # Tab: Graphs
        graph_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        graph_container.set_border_width(10)

        self.graph_stack = Gtk.Stack()
        self.graph_stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.graph_stack.set_transition_duration(500)

        stack_switcher = Gtk.StackSwitcher()
        stack_switcher.set_stack(self.graph_stack)
        graph_container.pack_start(stack_switcher, False, False, 0)
        graph_container.pack_start(self.graph_stack, True, True, 0)

        self.fig_pkg, self.ax_pkg, self.canvas_pkg = self._create_graph_tab("Top Paquetes")
        self.graph_stack.add_titled(self.canvas_pkg, "pkgs", "Paquetes")

        self.fig_exe, self.ax_exe, self.canvas_exe = self._create_graph_tab("Top Ejecutables")
        self.graph_stack.add_titled(self.canvas_exe, "exes", "Ejecutables")

        self.fig_lib, self.ax_lib, self.canvas_lib = self._create_graph_tab("Top Librerías")
        self.graph_stack.add_titled(self.canvas_lib, "libs", "Librerías")

        self.nb.append_page(graph_container, Gtk.Label(label="Gráficos"))

        # status bar
        self.status = Gtk.Label(label="Listo")
        vbox.pack_start(self.status, False, False, 4)

        # internal state
        self._last_scan = {}
        self._last_agg = {}
        self._daemon_thread = None
        self._daemon_stop = threading.Event()
        # cache warm button state
        self._warm_in_progress = False
        self._btn_warm = btn_warm
        self._btn_close = btn_close

        # initial scan
        self.refresh_async()

    def _create_graph_tab(self, title):
        fig = Figure(figsize=(10, 5), dpi=100)
        ax = fig.add_subplot(111)
        canvas = FigureCanvas(fig)
        return fig, ax, canvas

    # ---------- UI helpers ----------
    def set_status(self, text: str):
        GLib.idle_add(self.status.set_text, text)

    def refresh_async(self):
        """Run refresh in background thread to avoid blocking UI."""
        thr = threading.Thread(target=self._refresh_worker, daemon=True)
        thr.start()

    def _on_warm_cache_clicked(self):
        if self._warm_in_progress:
            self.set_status("Cache warm already in progress")
            return

        # ask confirmation
        dlg = Gtk.MessageDialog(transient_for=self,
                                flags=0,
                                message_type=Gtk.MessageType.QUESTION,
                                buttons=Gtk.ButtonsType.YES_NO,
                                text="Warm package-owner cache?")
        dlg.format_secondary_text("This will scan installed binaries and populate the package-owner cache. It may take a while.")
        rsp = dlg.run()
        dlg.destroy()
        if rsp != Gtk.ResponseType.YES:
            return

        # start background warm
        self._warm_in_progress = True
        self._btn_warm.set_sensitive(False)
        self.set_status("Warming package-owner cache...")
        t = threading.Thread(target=self._warm_cache_worker, daemon=True)
        t.start()

    def _warm_cache_worker(self):
        try:
            # import here to avoid overhead when not used
            from core.cache_warmer import discover_system_binaries, warm_cache
            paths = discover_system_binaries()
            # limit to reasonable amount to avoid long runs by default
            limit = 0
            if limit and len(paths) > limit:
                paths = paths[:limit]
            resolved = warm_cache(paths, parallel=8, dry_run=False, only_missing=True)
            # prepare message
            count = len(resolved)
            msg = f"Cache warm completed: resolved {count} owners"
        except Exception as e:
            msg = f"Cache warm failed: {e}"
        # update UI on main thread
        GLib.idle_add(self._on_warm_complete, msg)

    def _on_warm_complete(self, message: str):
        self._warm_in_progress = False
        try:
            self._btn_warm.set_sensitive(True)
        except Exception:
            pass
        self.set_status(message)
        # optionally show info dialog
        dlg = Gtk.MessageDialog(transient_for=self,
                                flags=0,
                                message_type=Gtk.MessageType.INFO,
                                buttons=Gtk.ButtonsType.OK,
                                text="Cache Warm Finished")
        dlg.format_secondary_text(message)
        dlg.run()
        dlg.destroy()

    def _refresh_worker(self):
        self.set_status("Escaneando sistema...")
        # call core if available
        try:
            scan_data = scan_system_once()
        except Exception as e:
            # fallback: attempt to call local fallback impl if present
            self.set_status(f"Escaneo: fallback (error core) ...")
            scan_data = scan_system_once()  # if fallback exists
        self.set_status("Agregando datos...")
        try:
            agg = aggregate_usage(scan_data)
        except Exception:
            agg = aggregate_usage(scan_data)  # fallback
        self._last_scan = scan_data
        self._last_agg = agg
        # persist snapshot to sqlite history store (non-blocking write)
        try:
            from core.history_store import save_sample
            # save aggregated snapshot (smaller) rather than full scan
            snapshot = {
                "ts": time.time(),
                "pkg_usage": agg.get("pkg_usage", Counter()).most_common(500),
                "exe_usage": agg.get("exe_usage", Counter()).most_common(500),
                "libs_top": Counter(agg.get("libs_usage", {})).most_common(500)
            }
            # run save in background thread to avoid blocking
            threading.Thread(target=lambda: save_sample(snapshot), daemon=True).start()
        except Exception:
            pass
        self.set_status("Actualizando UI...")
        GLib.idle_add(self._update_ui_from_scan, scan_data, agg)

    def _update_ui_from_scan(self, scan_data, agg):
        # Active files
        self.store_active.clear()
        file_counts = scan_data.get("file_counts", {})
        file_to_pkg = scan_data.get("file_to_pkg", {})
        for f, cnt in sorted(file_counts.items(), key=lambda x: -x[1])[:1500]:
            pkg = file_to_pkg.get(f, "")
            self.store_active.append([f, int(cnt), pkg or ""])

        # packages
        self.store_pkgs.clear()
        for pkg, cnt in agg.get("pkg_usage", Counter()).most_common(500):
            # store_pkgs columns: Paquete, Uso, Categoría, Tamaño, Estado
            self.store_pkgs.append([pkg, int(cnt), "", "", ""])

        # executables
        self.store_exe.clear()
        for exe, cnt in Counter(agg.get("exe_usage", {})).most_common(500):
            # store_exe columns: Ejecutable, Uso, Paquete, Categoría, Estado
            pkg = file_to_pkg.get(exe, "") if file_to_pkg else ""
            self.store_exe.append([exe, int(cnt), pkg or "", "", ""])

        # flatpaks heuristic
        self.store_flat.clear()
        flats = set()
        for f in file_counts:
            if "/var/lib/flatpak" in f or ".local/share/flatpak" in f:
                flats.add(f)
        for fp in sorted(flats)[:500]:
            self.store_flat.append([fp])

        # populate verified unused tab using scan/agg (works even if samples missing)
        try:
            from core.unused_detector import UnusedDetector
            detector = UnusedDetector()
            # build used package set from agg
            used_pkgs = set()
            pkg_usage = agg.get("pkg_usage") or {}
            if isinstance(pkg_usage, dict) or hasattr(pkg_usage, "keys"):
                used_pkgs = set(pkg_usage.keys())
            else:
                # pkg_usage may be list of tuples
                try:
                    used_pkgs = set(k for k, _ in pkg_usage)
                except Exception:
                    used_pkgs = set()

            # candidates = all system packages minus used
            try:
                system_pkgs = detector.get_all_system_packages()
            except Exception:
                system_pkgs = set()

            candidates = sorted(list(system_pkgs - used_pkgs))

            # if no system packages found, fallback to unused detected via samples (if any)
            if not candidates:
                # fallback: try existing samples path
                try:
                    from utils.paths import SAMPLES_DIR
                    from daemon.history_analyzer import load_samples, find_system_unused_packages
                    samples = load_samples(str(SAMPLES_DIR), since_days=30)
                    if samples:
                        res = find_system_unused_packages(samples, unused_days_threshold=7)
                        candidates = res.get("completely_unused", [])
                except Exception:
                    candidates = []

            # verify candidates in background to avoid blocking the UI
            self.store_verified_unused.clear()
            if candidates:
                # start a background thread to run verification
                self.set_status("Starting verification in background...")
                t = threading.Thread(target=self._verify_candidates_worker, args=(candidates,), daemon=True)
                t.start()
            else:
                self.store_verified_unused.append(["No candidates", "N/A", "N/A", "No data to verify"])            

        except Exception:
            # unable to import detector or perform verification
            try:
                self.store_verified_unused.clear()
                self.store_verified_unused.append(["Detector not available", "N/A", "N/A", "Install core.unused_detector"])            
            except Exception:
                pass

        # update unused packages (legacy/background samples-driven view)
        # Refresh unused-data analysis in background (may call package managers)
        threading.Thread(target=self._refresh_unused_data, daemon=True).start()

        # update graphs
        self._update_graphs(agg)

        self.set_status("Escaneo completo: %d paquetes, %d ejecutables, %d archivos activos" % (
            len(agg.get("pkg_usage", {})),
            len(agg.get("exe_usage", {})),
            len(file_counts)
        ))
        return False

    def _refresh_unused_data(self):
        """Refresh unused packages display in background."""
        # Run heavy unused-analysis in background to keep UI responsive
        if not UNUSED_DETECTOR_AVAILABLE:
            return False

        def _worker():
            try:
                from utils.paths import SAMPLES_DIR
                try:
                    samples = load_samples(str(SAMPLES_DIR), since_days=30)
                except Exception:
                    samples = []

                if not samples:
                    GLib.idle_add(self.set_status, "No samples: unable to analyze unused packages")
                    return

                result = find_system_unused_packages(samples, unused_days_threshold=7)
                detector = UnusedDetector()

                unused_list = result.get("completely_unused", [])

                pkg_rows = []
                exe_rows = []
                exe_protected = []

                if unused_list:
                    hierarchy = detector.analyze_with_hierarchy(unused_list)
                    for master_info in hierarchy.get("master_packages", [])[:200]:
                        master_name = master_info.get("name")
                        related = master_info.get("total_related", []) or master_info.get("related", [])
                        related_count = master_info.get("related_count", max(1, len(related) + 1))

                        group = detector.consolidate_by_master_package([master_name] + related)
                        if group.get("removal_groups"):
                            total_size_mb = group["removal_groups"][0].get("total_size_mb", 0.0)
                        else:
                            total_size_mb = detector.get_package_size(master_name) / (1024 ** 2)

                        if related_count > 1:
                            display_name = f"{master_name} (+{related_count-1})"
                            status = f"Remove group ({related_count} items)"
                            category = "Master"
                        else:
                            display_name = master_name
                            status = "Can remove"
                            category = "Single"

                        pkg_rows.append((display_name, 0, category, f"{total_size_mb:.1f}", status))

                    for pkg in result.get("dependencies", [])[:200]:
                        size = detector.get_package_size(pkg)
                        size_mb = size / (1024 ** 2)
                        pkg_rows.append((pkg, 0, "Dependency", f"{size_mb:.1f}", "Keep"))

                    consolidation = detector.consolidate_by_master_package(unused_list)
                    groups_count = consolidation.get("total_groups", 0)
                    summary = result.get("summary", "Análisis completo")
                    if groups_count > 0:
                        summary += f" | {groups_count} removal groups"

                    # analyze unused binaries
                    try:
                        bins_result = detector.find_unused_binaries(samples, unused_days_threshold=7, interval='daily')
                        for entry in bins_result.get("unused_binaries", [])[:500]:
                            full = entry.get("binary")
                            pkg = entry.get("package") or ""
                            status = entry.get("status") or "never_seen"
                            ls = entry.get("last_seen")
                            recent_count = entry.get("recent_count", 0)
                            bname = full and __import__('os').path.basename(full)
                            if status == 'never_seen':
                                state = 'Never used'
                                category = 'Unused'
                            elif status == 'stale':
                                try:
                                    state = f"Last used {datetime.fromtimestamp(ls).strftime('%Y-%m-%d')}"
                                except Exception:
                                    state = 'Stale'
                                category = 'Unused'
                            elif status == 'rarely_used':
                                state = f"Seen {recent_count} times"
                                category = 'Rare'
                            else:
                                state = str(status)
                                category = 'Unused'
                            exe_rows.append((bname or full, 0, pkg or "", category, state))

                        for p in bins_result.get("protected", [])[:500]:
                            full = p.get("binary")
                            pkg = p.get("package") or ""
                            bname = full and __import__('os').path.basename(full)
                            exe_protected.append((bname or full, 0, pkg or "", "System", "Protected"))
                    except Exception:
                        pass

                    GLib.idle_add(self._apply_unused_analysis_results, pkg_rows, exe_rows, exe_protected, summary)
                else:
                    GLib.idle_add(self.set_status, "No paquetes completamente sin uso detectados")

            except Exception as e:
                GLib.idle_add(self.set_status, f"Error analizando no usados: {e}")

        threading.Thread(target=_worker, daemon=True).start()
        return False

    def _verify_candidates_worker(self, candidates):
        """Background worker to verify candidates in batches and update UI incrementally.

        This processes candidates in small batches to avoid overwhelming package
        manager CLIs and to keep UI responsive. Each batch's results are applied
        to the `store_verified_unused` via `GLib.idle_add`.
        """
        detector = UnusedDetector()
        total = len(candidates)
        if total == 0:
            GLib.idle_add(self._on_verify_complete, {"confirmed_unused": [], "blocked_by_reverse": {}, "has_system_files": {}, "protected": []})
            return

        # clear store on main thread before starting
        GLib.idle_add(self.store_verified_unused.clear)

        batch_size = 30
        processed = 0
        try:
            for i in range(0, total, batch_size):
                chunk = candidates[i:i+batch_size]
                try:
                    verify = detector.verify_unused_packages(chunk)
                except Exception as e:
                    # report error and stop
                    GLib.idle_add(self._on_verify_complete, {"error": str(e)})
                    return

                # build rows for this batch
                rows = []
                for pkg in verify.get("confirmed_unused", []):
                    size = detector.get_package_size(pkg) / (1024 ** 2)
                    rows.append((pkg, "Confirmed", f"{size:.1f}", "Can remove"))
                for pkg, blockers in verify.get("blocked_by_reverse", {}).items():
                    size = detector.get_package_size(pkg) / (1024 ** 2)
                    rows.append((pkg, "Blocked", f"{size:.1f}", f"Blocked by: {', '.join(blockers[:3])}"))
                for pkg, files in verify.get("has_system_files", {}).items():
                    size = detector.get_package_size(pkg) / (1024 ** 2)
                    rows.append((pkg, "SystemFiles", f"{size:.1f}", f"Has system files ({len(files)})"))
                for pkg in verify.get("protected", [])[:200]:
                    size = detector.get_package_size(pkg) / (1024 ** 2)
                    rows.append((pkg, "Protected", f"{size:.1f}", "Protected/Critical"))

                # apply this batch to UI
                GLib.idle_add(self._apply_verify_batch, rows)

                processed += len(chunk)
                GLib.idle_add(self.set_status, f"Verification progress: {processed}/{total}")

                # small sleep to avoid hammering the system
                try:
                    time.sleep(0.08)
                except Exception:
                    pass

            GLib.idle_add(self.set_status, "Verification complete")
        except Exception as e:
            GLib.idle_add(self.set_status, f"Verification failed: {e}")

    def _on_verify_complete(self, verify: dict):
        """Apply verification results to the Verified tab (runs on main thread)."""
        try:
            self.store_verified_unused.clear()
            if verify.get("error"):
                self.store_verified_unused.append(["Verification error", "N/A", "N/A", verify.get("error")])
                self.set_status("Verification failed")
                return

            for pkg in verify.get("confirmed_unused", [])[:500]:
                size = UnusedDetector().get_package_size(pkg) / (1024 ** 2)
                self.store_verified_unused.append([pkg, "Confirmed", f"{size:.1f}", "Can remove"])
            for pkg, blockers in verify.get("blocked_by_reverse", {}).items():
                size = UnusedDetector().get_package_size(pkg) / (1024 ** 2)
                self.store_verified_unused.append([pkg, "Blocked", f"{size:.1f}", f"Blocked by: {', '.join(blockers[:3])}"])
            for pkg, files in verify.get("has_system_files", {}).items():
                size = UnusedDetector().get_package_size(pkg) / (1024 ** 2)
                self.store_verified_unused.append([pkg, "SystemFiles", f"{size:.1f}", f"Has system files ({len(files)})"])
            for pkg in verify.get("protected", [])[:200]:
                size = UnusedDetector().get_package_size(pkg) / (1024 ** 2)
                self.store_verified_unused.append([pkg, "Protected", f"{size:.1f}", "Protected/Critical"])

            self.set_status("Verification complete")
        except Exception as e:
            self.set_status(f"Error applying verification: {e}")

    def _apply_verify_batch(self, rows):
        """Append a batch of verification rows to the verified store (main thread)."""
        try:
            for pkg, cat, size_str, state in rows:
                try:
                    self.store_verified_unused.append([pkg, cat, size_str, state])
                except Exception:
                    continue
            return False
        except Exception as e:
            self.set_status(f"Error applying verify batch: {e}")
            return False

    def _apply_unused_analysis_results(self, pkg_rows, exe_rows, exe_protected, summary):
        """Apply results from background unused-analysis worker to UI stores."""
        try:
            # update packages table rows
            try:
                for row in pkg_rows:
                    # row is (display_name, 0, category, size_str, status)
                    self.store_pkgs.append(list(row))
            except Exception:
                pass

            # update executables
            try:
                # append exe rows
                for row in exe_rows:
                    self.store_exe.append(list(row))
                for row in exe_protected:
                    self.store_exe.append(list(row))
            except Exception:
                pass

            if summary:
                self.set_status(summary)
            return False
        except Exception as e:
            self.set_status(f"Error applying analysis results: {e}")
            return False

    def _update_graphs(self, agg):
        # packages
        self.ax_pkg.clear()
        top_pkgs = agg.get("pkg_usage", Counter()).most_common(15)
        if top_pkgs:
            df = pd.DataFrame(top_pkgs, columns=["Paquete", "Uso"])
            sns.barplot(x="Uso", y="Paquete", data=df, ax=self.ax_pkg, hue="Paquete", palette="viridis", legend=False)
            self.ax_pkg.set_title("Top 15 Paquetes por Uso de Archivos")
            self.ax_pkg.set_xlabel("Conteo de Archivos Mapeados")
            self.ax_pkg.set_ylabel("")
        else:
            self.ax_pkg.text(0.5, 0.5, "No hay datos de paquetes", ha="center")
        self.fig_pkg.tight_layout()
        self.canvas_pkg.draw()

        # executables
        self.ax_exe.clear()
        top_exe = Counter(agg.get("exe_usage", {})).most_common(15)
        if top_exe:
            df = pd.DataFrame(top_exe, columns=["Ejecutable", "Instancias"])
            sns.barplot(x="Instancias", y="Ejecutable", data=df, ax=self.ax_exe, hue="Ejecutable", palette="plasma", legend=False)
            self.ax_exe.set_title("Top 15 Ejecutables por Instancias")
            self.ax_exe.set_xlabel("Número de Procesos")
            self.ax_exe.set_ylabel("")
        else:
            self.ax_exe.text(0.5, 0.5, "No hay datos de ejecutables", ha="center")
        self.fig_exe.tight_layout()
        self.canvas_exe.draw()

        # libs
        self.ax_lib.clear()
        top_libs = Counter(agg.get("libs_usage", {})).most_common(15)
        if top_libs:
            # Truncate long library names for better visualization
            top_libs_short = [(Path(p).name, c) for p, c in top_libs]
            df = pd.DataFrame(top_libs_short, columns=["Librería", "Uso"])
            sns.barplot(x="Uso", y="Librería", data=df, ax=self.ax_lib, hue="Librería", palette="magma", legend=False)
            self.ax_lib.set_title("Top 15 Librerías Mapeadas")
            self.ax_lib.set_xlabel("Conteo de Archivos Mapeados")
            self.ax_lib.set_ylabel("")
        else:
            self.ax_lib.text(0.5, 0.5, "No hay datos de librerías", ha="center")
        self.fig_lib.tight_layout()
        self.canvas_lib.draw()

    # ---------- Export ----------
    def export_snapshot(self, dest: str | None = None):
        self.set_status("Exportando snapshot...")
        try:
            if not self._last_scan:
                # perform a quick scan if none present
                scan_data = scan_system_once()
                agg = aggregate_usage(scan_data)
            else:
                scan_data = self._last_scan
                agg = self._last_agg
            snapshot = {
                "timestamp": time.time(),
                "scan": scan_data,
                "agg": {
                    "pkg_usage": agg.get("pkg_usage", Counter()).most_common(500),
                    "exe_usage": agg.get("exe_usage", Counter()).most_common(500),
                    "libs_usage": Counter(agg.get("libs_usage", {})).most_common(1000)
                }
            }
            p = Path(dest) if dest else (Path.home() / "app_usage_system_report.json")
            safe_write_json(p, snapshot)
            self.set_status(f"Exportado JSON a {p}")
        except Exception as e:
            self.set_status(f"Error exportando JSON: {e}")

    # ---------- Daemon (simple) ----------
    def start_daemon(self, interval: int = 60, out: str | None = None):
        if self._daemon_thread and self._daemon_thread.is_alive():
            self.set_status("Daemon ya corriendo")
            return
        self._daemon_stop.clear()
        out_file = out or "/var/log/app_tracker/samples.jsonl"
        self._daemon_thread = threading.Thread(target=self._daemon_loop, args=(interval, out_file), daemon=True)
        self._daemon_thread.start()
        self.set_status(f"Iniciado daemon: {interval}s → {out_file}")

    def _daemon_loop(self, interval: int, out_file: str):
        Path(out_file).parent.mkdir(parents=True, exist_ok=True)
        with open(out_file, "a") as fh:
            while not self._daemon_stop.is_set():
                try:
                    s = scan_system_once()
                    a = aggregate_usage(s)
                    samp = {
                        "ts": time.time(),
                        "pkg_usage": a.get("pkg_usage", Counter()).most_common(200),
                        "exe_usage": a.get("exe_usage", Counter()).most_common(200),
                        "libs_top": Counter(a.get("libs_usage", {})).most_common(200)
                    }
                    fh.write(json.dumps(samp) + "\n")
                    fh.flush()
                except Exception:
                    pass
                self._daemon_stop.wait(interval)
        self.set_status("Daemon detenido")

    def stop_daemon(self):
        if self._daemon_thread and self._daemon_thread.is_alive():
            self._daemon_stop.set()
            self._daemon_thread.join(timeout=2)
            self.set_status("Daemon detenido")

    # ---------- Public API ----------
    def refresh(self):
        """Synchronous refresh (blocking)"""
        self._refresh_worker()

# ---------- Launch helper ----------
def run_app_window():
    win = AppWindow()
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()

if __name__ == "__main__":
    run_app_window()
