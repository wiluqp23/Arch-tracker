"""
ui/tables.py

Módulo responsable de crear las tablas (TreeViews) usadas en la UI.
Cada función devuelve un Gtk.ScrolledWindow que contiene un Gtk.TreeView
preconfigurado junto con su Gtk.ListStore (modelo). Esto facilita que
`app_window` importe y añada los widgets directamente al layout.

No se añade lógica de negocio aquí: solo la creación de vistas y modelos.

Requisitos: PyGObject (gi) con Gtk 3.0
"""
from typing import Tuple
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk


def _create_treeview_with_model(columns: list, types: list) -> Tuple[Gtk.ScrolledWindow, Gtk.ListStore]:
    """Helper: crea un Gtk.ListStore y un Gtk.TreeView con columnas.

    Args:
        columns: lista de títulos de columna (str)
        types: lista de tipos para el ListStore (ej. [str,int,str])

    Returns:
        (scrolled_window, liststore)
    """
    store = Gtk.ListStore(*types)
    tree = Gtk.TreeView(model=store)

    for i, title in enumerate(columns):
        renderer = Gtk.CellRendererText()
        col = Gtk.TreeViewColumn(title, renderer, text=i)
        # permitir expandir columnas largas
        col.set_resizable(True)
        col.set_expand(True if i == 0 else False)
        tree.append_column(col)

    sw = Gtk.ScrolledWindow()
    sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
    sw.add(tree)
    return sw, store


# ---------------- Public API: tablas concretas ----------------

def create_active_table() -> Tuple[Gtk.ScrolledWindow, Gtk.ListStore]:
    """Tabla de 'Activos' — archivos mapeados como librerías/binarios.

    Columnas: Archivo (str), Veces mapeado (int), Paquete (str)
    """
    cols = ["Archivo", "Veces mapeado", "Paquete"]
    types = [str, int, str]
    return _create_treeview_with_model(cols, types)


def create_packages_table() -> Tuple[Gtk.ScrolledWindow, Gtk.ListStore]:
    """Tabla de Paquetes.

    Columnas: Paquete (str), Uso (int)
    """
    # Expand packages table to include category, size and status
    cols = ["Paquete", "Uso (conteo)", "Categoría", "Tamaño (MB)", "Estado"]
    types = [str, int, str, str, str]
    return _create_treeview_with_model(cols, types)


def create_flatpaks_table() -> Tuple[Gtk.ScrolledWindow, Gtk.ListStore]:
    """Tabla de Flatpaks (heurística).

    Columnas: Flatpak (str)
    """
    cols = ["Flatpak (heurístico)"]
    types = [str]
    return _create_treeview_with_model(cols, types)


def create_executables_table() -> Tuple[Gtk.ScrolledWindow, Gtk.ListStore]:
    """Tabla de ejecutables detectados.

    Columnas: Ejecutable (str), Uso (int)
    """
    cols = ["Ejecutable", "Uso (conteo)"]
    types = [str, int]
    return _create_treeview_with_model(cols, types)


def create_history_table() -> Tuple[Gtk.ScrolledWindow, Gtk.ListStore]:
    """Tabla de historial de comandos.

    Columnas: Comando (str), Frecuencia (int)
    """
    cols = ["Comando", "Frecuencia"]
    types = [str, int]
    return _create_treeview_with_model(cols, types)
    


# ---------------- Utilidades pequeñas ----------------

def clear_store(store: Gtk.ListStore) -> None:
    """Vacía un Gtk.ListStore de forma segura desde cualquier hilo (sin bloquear UI).

    Nota: las modificaciones del modelo deben ocurrir en el hilo principal, así
    usamos Gtk.idle_add si detectamos que ya no estamos en el hilo principal.
    """
    # Gtk.ListStore puede ser modificado solo desde hilo principal. Usar idle_add.
    def _clear():
        store.clear()
        return False
    Gtk.idle_add(_clear)


def append_rows_safe(store: Gtk.ListStore, rows: list) -> None:
    """Añade múltiples filas al ListStore de forma segura (usando idle_add).

    Args:
        store: Gtk.ListStore
        rows: lista de tuplas/iterables que correspondan a las columnas
    """
    def _append():
        for r in rows:
            store.append(list(r))
        return False
    Gtk.idle_add(_append)
