#!/usr/bin/env python3
"""Ventana de conversación del asistente: escribe o habla, y ve el hilo.

Muestra generated/history.json (lo escribe assist.py en cada turno) y se
refresca sola. Escribir + Enter manda la pregunta por `simple-stt ask`
(mismo cerebro que el dictado); 🎙 conmuta la grabación por micrófono
(`simple-stt assist`) y ✋ detiene todo.

Instancia única vía GtkApplication: abrirla otra vez solo trae la ventana
al frente.
"""
import html
import json
import os
import shutil
import signal
import subprocess
import time
from datetime import datetime
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk, Pango  # noqa: E402

from log import get_logger

log = get_logger("chat")

HERE = Path(__file__).parent
HISTORY = HERE / "generated" / "history.json"
CONVS = HERE / "generated" / "conversations"
# alias amigables: {"<stem>": "nombre", "active": "nombre de la conversación viva"}
NAMES = HERE / "generated" / "conv-names.json"


def load_names():
    try:
        return json.loads(NAMES.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_names(names):
    NAMES.parent.mkdir(exist_ok=True)
    NAMES.write_text(json.dumps(names, ensure_ascii=False))
BIN = shutil.which("simple-stt") or str(Path.home() / ".local/bin/simple-stt")

CSS = b"""
#user      { background: #2b5278; color: #f0f0f0; border-radius: 12px; padding: 8px 12px; }
#assistant { background: #3a3a44; color: #f0f0f0; border-radius: 12px; padding: 8px 12px; }
#pending   { color: #999999; font-style: italic; padding: 4px 12px; }
"""


class ChatWin(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Simple STT — Conversación")
        self.set_default_size(440, 560)

        css = Gtk.CssProvider()
        css.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            self.get_screen(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        root.set_margin_top(8)
        root.set_margin_bottom(8)
        root.set_margin_start(8)
        root.set_margin_end(8)
        self.add(root)

        self.scroll = Gtk.ScrolledWindow()
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.msgs = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.scroll.add(self.msgs)
        root.pack_start(self.scroll, True, True, 0)

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.entry = Gtk.Entry()
        self.entry.set_placeholder_text("Escribe tu pregunta y Enter…")
        self.entry.connect("activate", self.send)
        bar.pack_start(self.entry, True, True, 0)
        for icon, tip, cb in (
            ("🎙", "Hablar por micrófono (empieza/termina la grabación)", self.mic),
            ("✋", "Detener todo (grabación o respuesta)", self.stop),
            ("➕", "Nueva conversación (la actual queda en el historial 🕘)", self.new_conv),
            ("🕘", "Conversaciones anteriores (retomar una con su contexto)", self.conversations),
            ("🗑", "Borrar la conversación (este contexto deja de enviarse a MiniMax)", self.clear),
        ):
            b = Gtk.Button(label=icon)
            b.set_tooltip_text(tip)
            b.connect("clicked", cb)
            bar.pack_start(b, False, False, 0)
        root.pack_start(bar, False, False, 0)

        self.shown = None  # último contenido pintado, para no repintar igual
        self.refresh()
        GLib.timeout_add(700, self.refresh)
        self.show_all()
        self.entry.grab_focus()

    def cmd(self, *args):
        try:
            subprocess.Popen([BIN, *args])
        except FileNotFoundError:
            log.error("BIN no encontrado · %s", BIN)
        except Exception as e:
            log.exception("cmd(%s) Popen crasheó: %s", args, e)

    def send(self, _entry):
        text = self.entry.get_text().strip()
        if text:
            self.cmd("ask", text)
            self.entry.set_text("")

    def mic(self, _btn):
        self.cmd("assist")

    def stop(self, _btn):
        self.stop_say()
        self.cmd("stop")

    def say_msg(self, text):
        """Vuelve a leer un mensaje con speak.py (usa el servidor warm si está).
        Grupo de procesos propio para poder cortarlo con ✋."""
        self.stop_say()
        try:
            self.say = subprocess.Popen(
                [str(HERE / "speak.py"), text], start_new_session=True
            )
        except FileNotFoundError as e:
            log.error("speak.py no encontrado · %s", e)
        except Exception as e:
            log.exception("say_msg Popen crasheó: %s", e)

    def stop_say(self):
        p = getattr(self, "say", None)
        if p and p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except OSError:
                pass
        self.say = None

    def clear(self, _btn):
        """Vacía history.json: es el contexto que assist.py manda al router
        de MiniMax, así que borrarlo corta esa memoria de verdad."""
        HISTORY.parent.mkdir(exist_ok=True)
        HISTORY.write_text("[]")
        self.refresh()

    def new_conv(self, _btn):
        """Empieza una conversación nueva sin esperar el TTL: la actual se
        archiva (retomable desde 🕘) y el contexto queda vacío."""
        self.archive_current()
        HISTORY.write_text("[]")
        self.refresh()

    def archive_current(self):
        """Archiva la conversación activa. Nombre = ts del último turno, así
        re-archivar (aquí o en assist.py) sobreescribe en vez de duplicar."""
        try:
            turns = json.loads(HISTORY.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return
        if not turns:
            return
        CONVS.mkdir(parents=True, exist_ok=True)
        stamp = datetime.fromtimestamp(turns[-1].get("ts", 0)).strftime("%Y%m%d_%H%M%S")
        (CONVS / f"{stamp}.json").write_text(json.dumps(turns, ensure_ascii=False))
        names = load_names()
        if names.get("active"):  # el alias sigue a la conversación al archivo
            names[stamp] = names.pop("active")
            save_names(names)

    def conversations(self, _btn):
        """Diálogo con todas las conversaciones: buscador, retomar (clic),
        renombrar (✏) y eliminar (🗑). Escala a cientos (lista con scroll)."""
        dlg = Gtk.Dialog(title="Conversaciones", transient_for=self, modal=True)
        dlg.set_default_size(430, 480)
        dlg.add_button("Cerrar", Gtk.ResponseType.CLOSE)
        dlg.connect("response", lambda d, _r: d.destroy())
        area = dlg.get_content_area()
        area.set_spacing(6)
        search = Gtk.SearchEntry()
        search.set_placeholder_text("Filtrar por nombre o contenido…")
        area.pack_start(search, False, False, 0)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        lb = Gtk.ListBox()
        lb.set_activate_on_single_click(False)  # doble clic retoma
        scroll.add(lb)
        area.pack_start(scroll, True, True, 0)

        def conv_files():
            if not CONVS.is_dir():
                return []
            return sorted(CONVS.glob("*.json"), reverse=True)

        def fill(*_a):
            for c in lb.get_children():
                lb.remove(c)
            q = search.get_text().lower()
            names = load_names()
            for f in conv_files():
                try:
                    turns = json.loads(f.read_text())
                except (OSError, json.JSONDecodeError):
                    continue
                first = next(
                    (t.get("content", "") for t in turns if t.get("role") == "usuario"),
                    "…",
                )
                try:
                    when = datetime.strptime(f.stem, "%Y%m%d_%H%M%S").strftime("%d/%m %H:%M")
                except ValueError:
                    when = f.stem
                alias = names.get(f.stem, "")
                title = alias or f"{when} — {first[:48]}"
                sub = f"{when} · {first[:60]}" if alias else ""
                if q and q not in title.lower() and q not in first.lower():
                    continue
                row = Gtk.ListBoxRow()
                row.path = f
                h = Gtk.Box(spacing=4)
                v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
                t1 = Gtk.Label(label=title, xalign=0)
                t1.set_ellipsize(Pango.EllipsizeMode.END)
                v.pack_start(t1, False, False, 0)
                if sub:
                    t2 = Gtk.Label(label=sub, xalign=0)
                    t2.set_ellipsize(Pango.EllipsizeMode.END)
                    t2.get_style_context().add_class("dim-label")
                    v.pack_start(t2, False, False, 0)
                h.pack_start(v, True, True, 4)
                for icon, tip, cb in (
                    ("✏", "Ponerle nombre", self._rename_conv),
                    ("🗑", "Eliminar esta conversación", self._delete_conv),
                ):
                    b = Gtk.Button(label=icon)
                    b.set_relief(Gtk.ReliefStyle.NONE)
                    b.set_tooltip_text(tip)
                    b.connect("clicked", lambda _b, p=f, cb=cb: cb(dlg, p, fill))
                    h.pack_start(b, False, False, 0)
                row.add(h)
                lb.add(row)
            if not lb.get_children():
                row = Gtk.ListBoxRow()
                row.path = None
                row.add(Gtk.Label(label="(sin conversaciones)"))
                lb.add(row)
            lb.show_all()

        def activated(_lb, row):
            if row.path:
                self.resume(row.path)
                dlg.destroy()

        lb.connect("row-activated", activated)
        search.connect("search-changed", fill)
        fill()
        dlg.show_all()

    def _rename_conv(self, parent, path, done):
        names = load_names()
        d = Gtk.Dialog(title="Nombre de la conversación", transient_for=parent, modal=True)
        d.add_button("Cancelar", Gtk.ResponseType.CANCEL)
        d.add_button("Guardar", Gtk.ResponseType.OK)
        d.set_default_response(Gtk.ResponseType.OK)
        e = Gtk.Entry()
        e.set_text(names.get(path.stem, ""))
        e.set_activates_default(True)
        e.set_margin_top(8)
        e.set_margin_bottom(8)
        e.set_margin_start(8)
        e.set_margin_end(8)
        d.get_content_area().pack_start(e, False, False, 0)
        d.show_all()
        if d.run() == Gtk.ResponseType.OK:
            name = e.get_text().strip()
            if name:
                names[path.stem] = name
            else:
                names.pop(path.stem, None)  # vacío = volver al nombre automático
            save_names(names)
            done()
        d.destroy()

    def _delete_conv(self, parent, path, done):
        d = Gtk.MessageDialog(
            transient_for=parent,
            modal=True,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.YES_NO,
            text="¿Eliminar esta conversación?",
        )
        d.format_secondary_text("Se borra del disco; no se puede deshacer.")
        if d.run() == Gtk.ResponseType.YES:
            path.unlink(missing_ok=True)
            names = load_names()
            if names.pop(path.stem, None) is not None:
                save_names(names)
            done()
        d.destroy()

    def resume(self, path):
        """Retoma una conversación archivada: la actual se archiva y esta
        vuelve a ser el contexto vivo (ts renovados para que no caduque ya)."""
        try:
            turns = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            return
        names = load_names()
        alias = names.pop(path.stem, None)
        save_names(names)
        self.archive_current()  # mueve el alias "active" actual a su archivo
        names = load_names()
        if alias:
            names["active"] = alias  # la retomada conserva su nombre
        else:
            names.pop("active", None)
        save_names(names)
        now = time.time()
        for t in turns:
            t["ts"] = now
        HISTORY.write_text(json.dumps(turns, ensure_ascii=False))
        path.unlink(missing_ok=True)  # vuelve a estar activa; caducará con ts nuevo
        self.refresh()

    def refresh(self):
        try:
            turns = json.loads(HISTORY.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            turns = []
        key = json.dumps(turns)
        if key == self.shown:
            return True
        self.shown = key
        for c in self.msgs.get_children():
            self.msgs.remove(c)
        for t in turns:
            self.bubble(t)
        if turns and turns[-1].get("role") == "usuario":
            lbl = Gtk.Label(name="pending", label="pensando…")
            lbl.set_halign(Gtk.Align.START)
            self.msgs.pack_start(lbl, False, False, 0)
        self.msgs.show_all()
        GLib.idle_add(self.scroll_bottom)
        return True  # repetir el timeout

    def bubble(self, turn):
        user = turn.get("role") == "usuario"
        lbl = Gtk.Label(name="user" if user else "assistant")
        lbl.set_markup(html.escape(turn.get("content", "")))
        lbl.set_line_wrap(True)
        lbl.set_max_width_chars(46)
        lbl.set_selectable(True)
        lbl.set_xalign(0)
        btns = []
        for icon, tip, cb in (
            ("🔊", "Leer este mensaje en voz alta", lambda _b: self.say_msg(turn.get("content", ""))),
            ("✕", "Borrar solo este mensaje del contexto", lambda _b: self.delete_turn(turn)),
        ):
            b = Gtk.Button(label=icon)
            b.set_relief(Gtk.ReliefStyle.NONE)
            b.set_tooltip_text(tip)
            b.connect("clicked", cb)
            btns.append(b)
        row = Gtk.Box(spacing=2)
        if user:
            row.pack_end(lbl, False, False, 0)
            for b in btns:
                row.pack_end(b, False, False, 0)
        else:
            row.pack_start(lbl, False, False, 0)
            for b in btns:
                row.pack_start(b, False, False, 0)
        self.msgs.pack_start(row, False, False, 0)

    def delete_turn(self, turn):
        """Quita SOLO ese turno de history.json (el contexto que va a MiniMax);
        relee el archivo por si assist.py escribió mientras tanto."""
        try:
            turns = json.loads(HISTORY.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return
        turns = [t for t in turns if t != turn]
        HISTORY.write_text(json.dumps(turns, ensure_ascii=False))
        self.refresh()

    def scroll_bottom(self):
        adj = self.scroll.get_vadjustment()
        adj.set_value(adj.get_upper() - adj.get_page_size())
        return False


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="dev.simplestt.chat")
        self.win = None

    def do_activate(self):
        if not self.win:
            self.win = ChatWin(self)
        self.win.present()


if __name__ == "__main__":
    App().run()
