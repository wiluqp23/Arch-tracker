#!/usr/bin/env python3
"""
app_tracker_system.py
Dashboard GTK (PyGObject) — versión Sistema Completo

Características:
- Escanea procesos de todo el sistema (sin filtrar por usuario) para obtener:
  * ejecutables (exe)
  * librerías mapeadas (.so / rutas relevantes)
- Intenta mapear archivos a paquetes usando pacman, yay (si existen) y detecta Flatpaks.
- Agrega conteos por archivo y agrega por paquete / ejecutable.
- Interfaz GTK con pestañas: Activos, Paquetes, Flatpaks, Historial de comandos, Gráficos.
- Gráficos embebidos con matplotlib (3 gráficos: top packages, top executables, top libs).
- Modo --daemon para muestrear periódicamente y guardar histórico JSON.

Ejecutar como root para cubrir TODO el sistema:
  sudo ./app_tracker_system.py
"""

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GObject, GLib

import psutil
import subprocess
import json
import os
from pathlib import Path
from collections import Counter, defaultdict
import threading
import time
import argparse
import shutil

# matplotlib embed
import matplotlib
matplotlib.use("GTK3Agg")
from matplotlib.figure import Figure
from matplotlib.backends.backend_gtk3agg import FigureCanvasGTK3Agg as FigureCanvas

# ---------------- Helpers ----------------
def run_cmd_lines(cmd):
    try:
        out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL).decode().splitlines()
        return out
    except Exception:
        return []

# package owner resolution helpers (best-effort)
def pacman_qo(path):
    if not shutil.which("pacman"):
        return None
    try:
        out = subprocess.check_output(["pacman", "-Qo", path], stderr=subprocess.DEVNULL).decode()
        if "is owned by" in out:
            return out.split("is owned by",1)[1].strip().split()[0]
    except Exception:
        return None
    return None

def yay_qo(path):
    # yay wraps pacman but some systems may have it
    if not shutil.which("yay"):
        return None
    try:
        out = subprocess.check_output(["yay", "-Qo", path], stderr=subprocess.DEVNULL).decode()
        if "is owned by" in out:
            return out.split("is owned by",1)[1].strip().split()[0]
    except Exception:
        return None
    return None

def flatpak_detect(path):
    # heuristics: files under /var/lib/flatpak, ~/.local/share/flatpak or runtime paths
    p = Path(path)
    parts = str(p).split(os.sep)
    if "/var/lib/flatpak" in str(p) or "/var/lib/flatpak" in str(path) or "/.local/share/flatpak" in str(p):
        return "flatpak"
    # also check runtimes typical names
    if "/app/" in str(p) and "flatpak" in str(p):
        return "flatpak"
    return None

# ---------------- Scanning core ----------------
def scan_system_once(map_execs=True, map_libs=True):
    """
    Scanea procesos y devuelve:
    - file_counts: Counter(file_path -> times mapped)
    - file_pids: {file: set(pids)}
    - exe_counts: Counter(exe_path -> times executed)
    - file_to_pkg: map file -> package (best-effort using pacman/yay)
    - flatpak_files: set(files detected under flatpak dirs)
    """
    file_counts = Counter()
    file_pids = defaultdict(set)
    exe_counts = Counter()
    file_to_pkg = {}

    for p in psutil.process_iter(['pid','name','username']):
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
        except (psutil.AccessDenied, psutil.NoSuchProcess, Exception):
            pass

        # memory maps (libs)
        try:
            for m in p.memory_maps():
                path = m.path
                if not path:
                    continue
                # filter to relevant system paths and libs
                if (path.endswith(".so") or "/lib" in path or "/bin/" in path or "/usr/" in path or "/opt/" in path or "/var/lib/flatpak" in path):
                    file_counts[path] += 1
                    file_pids[path].add(pid)
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            continue

    # attempt mapping files to packages (best-effort, expensive)
    for f in list(file_counts.keys()):
        pkg = None
        # first pacman
        pkg = pacman_qo(f)
        if not pkg:
            pkg = yay_qo(f)
        if not pkg:
            # heuristics for flatpak
            if flatpak_detect(f):
                pkg = "flatpak:" + str(Path(f).parts[2]) if len(Path(f).parts) > 2 else "flatpak"
        if pkg:
            file_to_pkg[f] = pkg

    return {
        "file_counts": dict(file_counts),
        "file_pids": {k: list(v) for k,v in file_pids.items()},
        "exe_counts": dict(exe_counts),
        "file_to_pkg": file_to_pkg
    }

# ---------------- Aggregation ----------------
def aggregate_usage(scan_data):
    file_counts = Counter(scan_data.get("file_counts", {}))
    file_to_pkg = scan_data.get("file_to_pkg", {})

    pkg_usage = Counter()
    for f, cnt in file_counts.items():
        pkg = file_to_pkg.get(f)
        if pkg:
            pkg_usage[pkg] += cnt

    # normalize exe usage from exe_counts (files that are executables)
    exe_counts = Counter(scan_data.get("exe_counts", {}))

    # top libs
    libs_usage = file_counts

    return {
        "pkg_usage": pkg_usage,
        "exe_usage": exe_counts,
        "libs_usage": libs_usage
    }

# ---------------- GTK UI + Graphs ----------------
class SystemTrackerWindow(Gtk.Window):
    def __init__(self, sample_interval=0):
        Gtk.Window.__init__(self, title="System App/Package Usage Tracker")
        self.set_default_size(1100, 700)
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.add(self.box)

        # toolbar
        toolbar = Gtk.Box(spacing=6)
        self.box.pack_start(toolbar, False, False, 6)
        btn_refresh = Gtk.Button(label="Refrescar")
        btn_refresh.connect("clicked", lambda w: threading.Thread(target=self.refresh_worker, daemon=True).start())
        toolbar.pack_start(btn_refresh, False, False, 0)
        btn_export = Gtk.Button(label="Exportar JSON")
        btn_export.connect("clicked", self.on_export)
        toolbar.pack_start(btn_export, False, False, 0)

        # notebook
        self.nb = Gtk.Notebook()
        self.box.pack_start(self.nb, True, True, 6)

        # Active files tree
        self.store_active = Gtk.ListStore(str, int, str)
        tv_active = Gtk.TreeView(model=self.store_active)
        for i, title in enumerate(["Archivo", "Veces mapeado", "Paquete"]):
            renderer = Gtk.CellRendererText()
            col = Gtk.TreeViewColumn(title, renderer, text=i)
            tv_active.append_column(col)
        sw = Gtk.ScrolledWindow()
        sw.add(tv_active)
        self.nb.append_page(sw, Gtk.Label(label="Activos"))

        # Packages
        self.store_pkgs = Gtk.ListStore(str, int)
        tv_pkgs = Gtk.TreeView(model=self.store_pkgs)
        tv_pkgs.append_column(Gtk.TreeViewColumn("Paquete", Gtk.CellRendererText(), text=0))
        tv_pkgs.append_column(Gtk.TreeViewColumn("Uso (conteo)", Gtk.CellRendererText(), text=1))
        sw2 = Gtk.ScrolledWindow()
        sw2.add(tv_pkgs)
        self.nb.append_page(sw2, Gtk.Label(label="Paquetes"))

        # Flatpaks (simple list)
        self.store_flat = Gtk.ListStore(str)
        tv_flat = Gtk.TreeView(model=self.store_flat)
        tv_flat.append_column(Gtk.TreeViewColumn("Flatpak (heurístico)", Gtk.CellRendererText(), text=0))
        sw3 = Gtk.ScrolledWindow()
        sw3.add(tv_flat)
        self.nb.append_page(sw3, Gtk.Label(label="Flatpaks"))

        # Executables
        self.store_exe = Gtk.ListStore(str, int)
        tv_exe = Gtk.TreeView(model=self.store_exe)
        tv_exe.append_column(Gtk.TreeViewColumn("Ejecutable", Gtk.CellRendererText(), text=0))
        tv_exe.append_column(Gtk.TreeViewColumn("Uso (conteo)", Gtk.CellRendererText(), text=1))
        sw4 = Gtk.ScrolledWindow()
        sw4.add(tv_exe)
        self.nb.append_page(sw4, Gtk.Label(label="Ejecutables"))

        # Graphs tab
        graph_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        # Figure 1: top packages
        self.fig_pkg = Figure(figsize=(6,3))
        self.ax_pkg = self.fig_pkg.add_subplot(111)
        self.canvas_pkg = FigureCanvas(self.fig_pkg)
        graph_box.pack_start(self.canvas_pkg, True, True, 0)
        # Figure 2: top executables
        self.fig_exe = Figure(figsize=(6,3))
        self.ax_exe = self.fig_exe.add_subplot(111)
        self.canvas_exe = FigureCanvas(self.fig_exe)
        graph_box.pack_start(self.canvas_exe, True, True, 0)
        # Figure 3: top libs
        self.fig_lib = Figure(figsize=(6,3))
        self.ax_lib = self.fig_lib.add_subplot(111)
        self.canvas_lib = FigureCanvas(self.fig_lib)
        graph_box.pack_start(self.canvas_lib, True, True, 0)

        self.nb.append_page(graph_box, Gtk.Label(label="Gráficos"))

        # status
        self.status = Gtk.Label(label="Listo")
        self.box.pack_start(self.status, False, False, 6)

        # load initial
        self.refresh_worker()

    def set_status(self, text):
        GLib.idle_add(self.status.set_text, text)

    def refresh_worker(self):
        self.set_status("Escanenado sistema (puede tardar un poco)...")
        scan_data = scan_system_once()
        agg = aggregate_usage(scan_data)

        # update UI in main thread
        def update_ui():
            # Active
            self.store_active.clear()
            file_counts = scan_data.get("file_counts", {})
            file_to_pkg = scan_data.get("file_to_pkg", {})
            for f, cnt in sorted(file_counts.items(), key=lambda x: -x[1])[:1500]:
                pkg = file_to_pkg.get(f, "")
                self.store_active.append([f, int(cnt), pkg or ""])

            # packages
            self.store_pkgs.clear()
            for pkg, cnt in agg["pkg_usage"].most_common(500):
                self.store_pkgs.append([pkg, int(cnt)])

            # executables
            self.store_exe.clear()
            for exe, cnt in Counter(agg["exe_usage"]).most_common(500):
                self.store_exe.append([exe, int(cnt)])

            # flatpaks heuristic
            self.store_flat.clear()
            flats = set()
            for f in file_counts:
                if flatpak_detect(f):
                    flats.add(f)
            for fp in sorted(flats)[:500]:
                self.store_flat.append([fp])

            # graphs
            self.update_graphs(agg)

            self.set_status("Escaneo completo. Paquetes: %d, Ejecuciones únicas: %d, Archivos activos: %d" % (
                len(agg["pkg_usage"]), len(agg["exe_usage"]), len(file_counts)
            ))
        GLib.idle_add(update_ui)

    def update_graphs(self, agg):
        # top packages
        top_pkgs = agg["pkg_usage"].most_common(12)
        self.ax_pkg.clear()
        if top_pkgs:
            names = [p for p,_ in top_pkgs]
            vals = [int(v) for _,v in top_pkgs]  # careful: tuple order
            # fix order because most_common returns (pkg, cnt)
            names = [p for p,_ in top_pkgs]
            vals = [v for _,v in top_pkgs]
            self.ax_pkg.barh(range(len(names)), vals)
            self.ax_pkg.set_yticks(range(len(names)))
            self.ax_pkg.set_yticklabels(names)
            self.ax_pkg.invert_yaxis()
            self.ax_pkg.set_title("Top paquetes por uso (conteo de archivos mapeados)")
        else:
            self.ax_pkg.text(0.5,0.5,"No data",ha="center")
        self.canvas_pkg.draw()

        # top executables
        top_exe = agg["exe_usage"].most_common(12)
        self.ax_exe.clear()
        if top_exe:
            names = [p for p,_ in top_exe]
            vals = [v for _,v in top_exe]
            self.ax_exe.barh(range(len(names)), vals)
            self.ax_exe.set_yticks(range(len(names)))
            self.ax_exe.set_yticklabels(names)
            self.ax_exe.invert_yaxis()
            self.ax_exe.set_title("Top ejecutables por frecuencia (muestreo actual)")
        else:
            self.ax_exe.text(0.5,0.5,"No data",ha="center")
        self.canvas_exe.draw()

        # top libs
        top_libs = Counter(agg["libs_usage"]).most_common(12)
        self.ax_lib.clear()
        if top_libs:
            names = [p for p,_ in top_libs]
            vals = [v for _,v in top_libs]
            self.ax_lib.barh(range(len(names)), vals)
            self.ax_lib.set_yticks(range(len(names)))
            self.ax_lib.set_yticklabels(names)
            self.ax_lib.invert_yaxis()
            self.ax_lib.set_title("Top librerías mapeadas (conteo)")
        else:
            self.ax_lib.text(0.5,0.5,"No data",ha="center")
        self.canvas_lib.draw()

    def on_export(self, _):
        # re-scan and write a comprehensive JSON
        self.set_status("Exportando JSON (escaneo)...")
        data = scan_system_once()
        agg = aggregate_usage(data)
        out = {
            "scan": data,
            "aggregate": {
                "pkg_usage": agg["pkg_usage"].most_common(200),
                "exe_usage": agg["exe_usage"].most_common(200),
                "libs_usage": Counter(agg["libs_usage"]).most_common(500)
            },
            "timestamp": time.time()
        }
        p = Path.home() / "app_usage_system_report.json"
        p.write_text(json.dumps(out, indent=2))
        self.set_status(f"Exportado JSON a {p}")

# ---------------- Daemon mode (opcional) ----------------
def daemon_loop(interval, out_file):
    # writes incremental samples to JSONL
    Path(out_file).parent.mkdir(parents=True, exist_ok=True)
    with open(out_file, "a") as fh:
        while True:
            data = scan_system_once()
            agg = aggregate_usage(data)
            samp = {
                "ts": time.time(),
                "pkg_usage": agg["pkg_usage"].most_common(200),
                "exe_usage": agg["exe_usage"].most_common(200),
                "libs_top": Counter(agg["libs_usage"]).most_common(200)
            }
            fh.write(json.dumps(samp) + "\n")
            fh.flush()
            time.sleep(interval)

# ---------------- Main ----------------
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--daemon", action="store_true", help="Run in daemon sample mode (background JSONL)")
    parser.add_argument("--interval", type=int, default=60, help="Daemon sample interval (s)")
    parser.add_argument("--out", type=str, default=str(Path("/var/log/app_tracker") / "samples.jsonl"), help="Daemon output file")
    args = parser.parse_args()

    if args.daemon:
        # run as background loop (not GUI)
        print("Starting daemon sampling every %ds -> %s" % (args.interval, args.out))
        daemon_loop(args.interval, args.out)
        return

    # GUI mode
    win = SystemTrackerWindow()
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()

if __name__ == "__main__":
    main()
