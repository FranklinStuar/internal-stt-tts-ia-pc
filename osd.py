#!/usr/bin/env python3
"""Widget OSD del asistente: muestra etapa y texto, y desaparece al terminar.

Lee líneas "ms|título|cuerpo" del FIFO $XDG_RUNTIME_DIR/simple-stt-osd.fifo
(lo escriben el daemon Rust y assist.py). Reglas:
  - ms <= 10000  → se oculta solo tras ese tiempo (mensajes finales)
  - ms >  10000  → pegajoso: visible hasta el siguiente mensaje
  - línea "hide" → se oculta ya

GTK3 sobre XWayland (GDK_BACKEND=x11): en KDE Wayland una ventana nativa no
puede posicionarse ni quedar siempre encima sin layer-shell; por X11 sí.
"""
import fcntl
import os
import sys
import threading

os.environ["GDK_BACKEND"] = "x11"

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from log import get_logger

log = get_logger("osd")

FIFO = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "simple-stt-osd.fifo")

CSS = b"""
window { background: rgba(20, 20, 28, 0.94); border-radius: 16px; }
#title { color: #8ab4f8; font-size: 13px; font-weight: bold; }
#body  { color: #f0f0f0; font-size: 15px; }
"""


class Osd:
    def __init__(self):
        self.win = Gtk.Window(type=Gtk.WindowType.POPUP)
        self.win.set_decorated(False)
        self.win.set_keep_above(True)
        self.win.set_skip_taskbar_hint(True)
        self.win.set_skip_pager_hint(True)
        self.win.set_accept_focus(False)
        self.win.set_type_hint(Gdk.WindowTypeHint.NOTIFICATION)
        screen = self.win.get_screen()
        visual = screen.get_rgba_visual()
        if visual:
            self.win.set_visual(visual)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(14)
        box.set_margin_bottom(14)
        box.set_margin_start(26)
        box.set_margin_end(26)
        box.set_size_request(560, -1)  # ancho fijo tipo OSD; el alto crece con el texto
        self.title = Gtk.Label(name="title")
        self.body = Gtk.Label(name="body")
        for lbl in (self.title, self.body):
            lbl.set_line_wrap(True)
            lbl.set_max_width_chars(60)
            lbl.set_justify(Gtk.Justification.CENTER)
            box.pack_start(lbl, False, False, 0)
        self.win.add(box)

        css = Gtk.CssProvider()
        css.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            screen, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        self.hide_timer = None

    def place(self):
        display = Gdk.Display.get_default()
        monitor = display.get_primary_monitor() or display.get_monitor(0)
        geo = monitor.get_geometry()
        w, h = self.win.get_size()
        self.win.move(geo.x + (geo.width - w) // 2, geo.y + geo.height - h - 80)
        return False

    def show(self, ms, title, body):
        if self.hide_timer:
            GLib.source_remove(self.hide_timer)
            self.hide_timer = None
        self.title.set_text(title)
        self.body.set_text(body)
        # el popup no re-encoge solo: recrear tamaño al contenido actual
        self.win.hide()
        self.win.resize(1, 1)
        self.win.show_all()
        GLib.idle_add(self.place)  # tras el layout, con el tamaño real
        if 0 < ms <= 10_000:
            self.hide_timer = GLib.timeout_add(ms, self.hide)

    def hide(self):
        self.win.hide()
        self.hide_timer = None
        return False  # no repetir el timeout

    def handle(self, text):
        if text == "hide":
            self.hide()
        else:
            parts = text.split("|", 2)
            if len(parts) == 3:
                ms = int(parts[0]) if parts[0].isdigit() else 0
                self.show(ms, parts[1], parts[2])
            else:
                self.show(0, "Simple STT", text)
        return False  # idle_add: una sola vez


def reader(osd):
    """Hilo lector: open bloquea hasta que haya escritor; EOF → reabrir.

    (El watch de GLib sobre el fd del FIFO disparaba IO_IN en bucle con
    lecturas vacías; el hilo bloqueante es la semántica unix de siempre.)
    """
    while True:
        with open(FIFO, encoding="utf-8", errors="replace") as f:
            for line in f:
                text = line.strip()
                if text:
                    GLib.idle_add(osd.handle, text)


def main():
    # Instancia única: si el daemon se reinició sin matar al OSD viejo, dos
    # lectores se repartirían los mensajes del FIFO y el mensaje de cierre no
    # llegaría a la ventana con un mensaje pegajoso → overlay que no se oculta.
    # El lock (fd vivo mientras corra el proceso) deja pasar solo a uno.
    lock_path = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "simple-stt-osd.lock")
    lock_fd = open(lock_path, "w")  # noqa: SIM115 — vive todo el proceso a propósito
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log.info("ya hay un OSD corriendo; salgo")
        sys.exit(0)

    if not os.path.exists(FIFO):
        try:
            os.mkfifo(FIFO, 0o600)
        except OSError as e:
            log.error("mkfifo %s falló · %s", FIFO, e)
    try:
        osd = Osd()
    except Exception as e:
        log.exception("Osd() crasheó · %s", e)
        sys.exit(1)
    threading.Thread(target=reader, args=(osd,), daemon=True).start()
    Gtk.main()


if __name__ == "__main__":
    main()
