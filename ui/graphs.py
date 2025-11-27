import gi
from gi.repository import Gtk, Gio

class ProcessGraphs(Gtk.Box):
    """
    Widget responsable de mostrar graficos simples
    o indicadores de uso (CPU, memoria, apps activas, etc.).
    No contiene logica de obtención de datos, solo los muestra.
    """

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.set_margin_top(10)
        self.set_margin_bottom(10)
        self.set_margin_start(10)
        self.set_margin_end(10)

        # Título
        title = Gtk.Label(label="Uso del Sistema")
        title.get_style_context().add_class("title-2")
        self.append(title)

        # Contenedor de gráficos
        self.graph_area = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.append(self.graph_area)

        # Inicializa widgets vacíos
        self.cpu_label = Gtk.Label(label="CPU: ...")
        self.mem_label = Gtk.Label(label="Memoria: ...")
        self.app_label = Gtk.Label(label="Aplicaciones Activas: ...")

        for w in (self.cpu_label, self.mem_label, self.app_label):
            w.set_xalign(0)
            self.graph_area.append(w)

    # ==== METODOS DE ACTUALIZACION ==== #

    def update_cpu(self, percent: float):
        self.cpu_label.set_text(f"CPU: {percent:.1f}%")

    def update_memory(self, used: float, total: float):
        self.mem_label.set_text(f"Memoria: {used:.1f} / {total:.1f} GB")

    def update_active_apps(self, apps: list[str]):
        joined = ", ".join(apps) if apps else "Ninguna"
        self.app_label.set_text(f"Aplicaciones Activas: {joined}")
