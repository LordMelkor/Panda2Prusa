"""GTK 4 / libadwaita window for Linux desktops (GNOME, Omarchy/Hyprland, ...).

Native Wayland, the desktop's fonts, light/dark style and file chooser, and files
dropped from the file manager. All conversion logic lives in ``gui_core``; this is
only the window. Needs GTK >= 4.6 and libadwaita >= 1.2 (``gui_launch`` checks), so
it uses no newer widgets. Import it only after ``gui_launch.load_gtk()`` succeeded.
"""

from __future__ import annotations

import os
import threading
from typing import List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import prusaslicer_app  # noqa: E402
from .convert import (  # noqa: E402
    PRINTER_AUTO,
    PRINTER_BAMBU,
    current_printer,
    describe,
    installed_printers,
    locate_prusaslicer,
    suggest_extruder_map,
    used_filaments,
)
from .gui_core import (  # noqa: E402
    SETTINGS_BAMBU,
    SETTINGS_NONE,
    SETTINGS_PRESETS,
    ConvertRequest,
    filament_summary,
    needs_mapping,
    output_after_input_change,
    parse_plates,
    run_conversion,
)

APP_ID = "io.github.CupsOhJoe.Panda2Prusa"

# (mode, menu label, what it does)
_SETTINGS = (
    (SETTINGS_PRESETS, "My PrusaSlicer presets",
     "Your print and filament presets, with the Bambu colours, painting, text and per-part settings"),
    (SETTINGS_BAMBU, "Bambu Studio's settings", "Bambu's process and filament settings become project presets"),
    (SETTINGS_NONE, "Geometry only", "No slicer settings, only the models, colours and painting"),
)


def _home(path: str) -> str:
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path.startswith(home + os.sep) else path


_DOT_CSS = """
.p2p-dot { min-width: 14px; min-height: 14px; border-radius: 9999px;
           box-shadow: inset 0 0 0 1px alpha(currentColor, 0.3); }
"""
_dot_classes: set = set()  # hex colours with a CSS class
_css = None


def _dot(colour: Optional[str]) -> Gtk.Widget:
    """A filament colour swatch: a filled circle with a faint outline, so white shows."""
    global _css
    if _css is None:
        _css = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), _css, 600)
    dot = Gtk.Box(valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
    dot.add_css_class("p2p-dot")
    hex6 = colour[1:7].lower() if colour and colour.startswith("#") and len(colour) >= 7 else ""
    if hex6 and all(c in "0123456789abcdef" for c in hex6):
        name = "p2p-dot-" + hex6
        if hex6 not in _dot_classes:
            _dot_classes.add(hex6)
            css = _DOT_CSS + "".join(f".p2p-dot-{h} {{ background-color: #{h}; }}\n" for h in sorted(_dot_classes))
            if hasattr(_css, "load_from_string"):  # GTK 4.12+
                _css.load_from_string(css)
            else:
                _css.load_from_data(css, -1)
        dot.add_css_class(name)
    return dot


class Window(Adw.ApplicationWindow):
    """Job lifecycle as in the Tk window: idle --Convert--> running --done--> idle; while
    running the Convert button is insensitive and ``convert``/``_start`` do nothing."""

    def __init__(self, app: Optional[Adw.Application] = None):
        super().__init__(application=app, title="Panda2Prusa")
        self.set_default_size(640, 780)
        self.running = False
        self.input_path = ""
        self.output_path = ""
        self.project = None
        self.used: List[int] = []
        self.spins: dict = {}
        self.printer_file: Optional[str] = None

        self.prusa_found = locate_prusaslicer()
        self.prusa_config_dir = self.prusa_found.config_dir
        self.flatpak = prusaslicer_app.config_is_flatpak(self.prusa_config_dir)

        self.toasts = Adw.ToastOverlay()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="Panda2Prusa", subtitle="Bambu Studio to PrusaSlicer"))
        open_button = Gtk.Button(icon_name="document-open-symbolic", tooltip_text="Open a Bambu Studio project")
        open_button.connect("clicked", lambda *_: self.choose_input())
        header.pack_start(open_button)
        box.append(header)
        self.stack = Gtk.Stack(vexpand=True, transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stack.add_named(self._empty_page(), "empty")
        self.stack.add_named(self._form_page(), "form")
        box.append(self.stack)
        self.toasts.set_child(box)
        self.set_content(self.toasts)

        drop = Gtk.DropTarget.new(Gio.File, Gdk.DragAction.COPY)
        drop.connect("drop", self._dropped)
        self.add_controller(drop)
        self._log(self.prusa_found.describe())
        if self.prusa_found.note():
            self._log(f"note: {self.prusa_found.note()}")

    # -- pages ----------------------------------------------------------------
    def _empty_page(self) -> Gtk.Widget:
        page = Adw.StatusPage(
            icon_name="document-open-symbolic",
            title="Convert a Bambu Studio project",
            description="Drop a .3mf file here, or choose one.",
        )
        button = Gtk.Button(label="Choose File…", halign=Gtk.Align.CENTER)
        button.add_css_class("pill")
        button.add_css_class("suggested-action")
        button.connect("clicked", lambda *_: self.choose_input())
        page.set_child(button)
        return page

    def _form_page(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()

        project = Adw.PreferencesGroup()
        self.file_row = Adw.ActionRow(title="", subtitle="")
        self.file_row.add_prefix(Gtk.Image(icon_name="document-open-symbolic"))
        project.add(self.file_row)
        self.filaments_row = Adw.ActionRow(title="Filaments")
        self.filament_dots = Gtk.Box(spacing=6)
        self.filaments_row.add_suffix(self.filament_dots)
        project.add(self.filaments_row)
        page.add(project)

        self.mapping_group = Adw.PreferencesGroup(
            title="Extruders", description="The Prusa tool that prints each Bambu filament"
        )
        keep = Gtk.Button(label="Use Bambu numbers", valign=Gtk.Align.CENTER)
        keep.add_css_class("flat")
        keep.connect("clicked", lambda *_: [s.set_value(f) for f, s in self.spins.items()])
        self.mapping_group.set_header_suffix(keep)
        self.mapping_rows: List[Gtk.Widget] = []
        page.add(self.mapping_group)

        conversion = Adw.PreferencesGroup(title="Conversion")
        self.printer_row = Adw.ComboRow(title="Printer", use_subtitle=True)
        self.printer_row.connect("notify::selected", self._printer_selected)
        conversion.add(self.printer_row)
        self.settings_row = Adw.ComboRow(title="Settings", use_subtitle=True)
        self.settings_row.set_model(Gtk.StringList.new([t for _, t, _ in _SETTINGS]))
        self.settings_row.connect("notify::selected", self._settings_selected)
        self._settings_selected()
        conversion.add(self.settings_row)
        self.plates_row = Adw.EntryRow(title="Plates (all, or numbers like 1, 3)", text="all")
        conversion.add(self.plates_row)
        self.beds_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.beds_row = Adw.ActionRow(
            title="All plates in one file", subtitle="Each plate on its own PrusaSlicer bed (2.9 or newer)",
            activatable_widget=self.beds_switch,
        )
        self.beds_row.add_suffix(self.beds_switch)
        conversion.add(self.beds_row)
        page.add(conversion)

        output = Adw.PreferencesGroup(title="Output")
        self.output_row = Adw.ActionRow(title="Save as")
        change = Gtk.Button(label="Change…", valign=Gtk.Align.CENTER)
        change.connect("clicked", lambda *_: self.choose_output())
        self.output_row.add_suffix(change)
        output.add(self.output_row)
        self.open_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.open_row = Adw.ActionRow(title="Open in PrusaSlicer when done", activatable_widget=self.open_switch)
        self.open_row.add_suffix(self.open_switch)
        if prusaslicer_app.find_command([], self.flatpak):
            self.open_switch.set_active(True)
        else:
            self.open_row.set_sensitive(False)
            self.open_row.set_subtitle("PrusaSlicer was not found")
        output.add(self.open_row)
        page.add(output)

        actions = Adw.PreferencesGroup()
        button_box = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        self.spinner = Gtk.Spinner()
        self.convert_button = Gtk.Button(label="Convert")
        self.convert_button.add_css_class("pill")
        self.convert_button.add_css_class("suggested-action")
        self.convert_button.connect("clicked", lambda *_: self.convert())
        button_box.append(self.spinner)
        button_box.append(self.convert_button)
        actions.add(button_box)
        page.add(actions)

        self.notes_group = Adw.PreferencesGroup(title="Notes")
        self.note_rows: List[Gtk.Widget] = []
        self.notes_group.set_visible(False)
        page.add(self.notes_group)

        details = Adw.PreferencesGroup()
        self.details = Gtk.Expander(label="Details")
        self.log = Gtk.TextView(editable=False, cursor_visible=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        self.log.add_css_class("card")
        self.log.set_top_margin(8)
        self.log.set_bottom_margin(8)
        self.log.set_left_margin(8)
        self.log.set_right_margin(8)
        self.details.set_child(self.log)
        details.add(self.details)
        page.add(details)

        self._fill_printers()
        return page

    # -- helpers --------------------------------------------------------------
    def _log(self, msg: str) -> None:
        buf = self.log.get_buffer()
        buf.insert(buf.get_end_iter(), msg + "\n")

    def log_text(self) -> str:
        buf = self.log.get_buffer()
        return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)

    def _toast(self, title: str, button: Optional[str] = None, action=None) -> None:
        toast = Adw.Toast(title=title, timeout=6)
        if button and action:
            toast.set_button_label(button)
            toast.connect("button-clicked", lambda *_: action())
        self.toasts.add_toast(toast)

    def _fill_printers(self) -> None:
        self.printer_specs: List[str] = []
        labels: List[str] = []
        cur = current_printer(self.prusa_config_dir) if self.prusa_config_dir else None
        self.prusa_installed = bool(cur)
        if cur:
            labels.append(f"{cur} (selected in PrusaSlicer)")
            self.printer_specs.append(PRINTER_AUTO)
        try:
            names = installed_printers(self.prusa_config_dir) if self.prusa_config_dir else []
        except Exception:
            names = []
        for name in names:
            if name != cur:
                labels.append(name)
                self.printer_specs.append(name)
        labels.append("Bambu Lab printer as-is")
        self.printer_specs.append(PRINTER_BAMBU)
        labels.append("Choose a printer profile file…")
        self.printer_specs.append("")
        self.printer_row.set_model(Gtk.StringList.new(labels))
        self.printer_row.set_selected(0)

    def _printer_selected(self, *_args) -> None:
        spec = self.printer_specs[self.printer_row.get_selected()] if self.printer_specs else PRINTER_AUTO
        if spec == "":
            self._choose_file("PrusaSlicer printer profile", False, self._printer_file_chosen,
                              [("PrusaSlicer config or project", ["*.ini", "*.3mf"])])
            return
        if spec == PRINTER_BAMBU and self.prusa_installed:
            self.printer_row.add_css_class("warning")
            self._toast("Bambu's printer will not print correctly on a Prusa as-is")
        else:
            self.printer_row.remove_css_class("warning")

    def _printer_file_chosen(self, path: Optional[str]) -> None:
        if not path:
            self.printer_row.set_selected(0)
            return
        self.printer_file = path
        labels = [self.printer_row.get_model().get_string(i) for i in range(len(self.printer_specs))]
        labels.insert(-1, f"File: {os.path.basename(path)}")
        self.printer_specs.insert(-1, path)
        self.printer_row.set_model(Gtk.StringList.new(labels))
        self.printer_row.set_selected(len(labels) - 2)

    def _settings_selected(self, *_args) -> None:
        mode = _SETTINGS[self.settings_row.get_selected()][0]
        self.settings_row.set_tooltip_text(_SETTINGS[self.settings_row.get_selected()][2])
        self.printer_row.set_sensitive(mode != SETTINGS_NONE)

    def settings_mode(self) -> str:
        return _SETTINGS[self.settings_row.get_selected()][0]

    def set_settings_mode(self, mode: str) -> None:
        self.settings_row.set_selected([m for m, _, _ in _SETTINGS].index(mode))

    def printer_spec(self) -> str:
        return self.printer_specs[self.printer_row.get_selected()] or PRINTER_AUTO

    # -- files ----------------------------------------------------------------
    def _choose_file(self, title: str, save: bool, done, patterns, initial: Optional[str] = None) -> None:
        filters = Gio.ListStore.new(Gtk.FileFilter)
        for name, globs in patterns:
            f = Gtk.FileFilter(name=name)
            for g in globs:
                f.add_suffix(g[2:])  # matches any letter case, unlike a pattern
            filters.append(f)
        if hasattr(Gtk, "FileDialog"):  # GTK 4.10+
            dialog = Gtk.FileDialog(title=title, modal=True, filters=filters)
            if initial:
                dialog.set_initial_file(Gio.File.new_for_path(initial))

            def finish(d, result):
                try:
                    gfile = (d.save_finish if save else d.open_finish)(result)
                except GLib.Error:
                    gfile = None
                done(gfile.get_path() if gfile else None)

            (dialog.save if save else dialog.open)(self, None, finish)
            return
        action = Gtk.FileChooserAction.SAVE if save else Gtk.FileChooserAction.OPEN
        native = Gtk.FileChooserNative.new(title, self, action, None, None)
        for i in range(filters.get_n_items()):
            native.add_filter(filters.get_item(i))
        if initial:
            native.set_current_name(os.path.basename(initial))

        def respond(n, response):
            gfile = n.get_file() if response == Gtk.ResponseType.ACCEPT else None
            done(gfile.get_path() if gfile else None)

        native.connect("response", respond)
        native.show()
        self._native = native  # keep it alive until it answers

    def choose_input(self) -> None:
        self._choose_file("Open a Bambu Studio project", False, lambda p: p and self.load_input(p),
                          [("3MF projects", ["*.3mf"])])

    def choose_output(self) -> None:
        def chosen(path):
            if path:
                self.output_path = path if path.lower().endswith(".3mf") else path + ".3mf"
                self.output_row.set_subtitle(_home(self.output_path))

        self._choose_file("Save the PrusaSlicer project", True, chosen, [("3MF projects", ["*.3mf"])],
                          self.output_path or None)

    def _dropped(self, _target, value, _x, _y) -> bool:
        path = value.get_path() if isinstance(value, Gio.File) else None
        if not path or not path.lower().endswith(".3mf"):
            self._toast("Drop a .3mf file")
            return False
        self.load_input(path)
        return True

    def load_input(self, path: str) -> None:
        try:
            project = describe(path)
        except Exception as exc:
            self._toast(f"Cannot read {os.path.basename(path)}")
            self._log(f"Could not inspect {path}: {exc}")
            return
        self.output_path = output_after_input_change(self.output_path, self.input_path, path)
        self.input_path = path
        self.project = project
        self.used = used_filaments(project)
        plates = project.plate_ids or []
        self._log(f"Loaded: {os.path.basename(path)}")

        bits = [project.producer or "unknown producer"]
        if len(plates) > 1:
            bits.append(f"{len(plates)} plates")
        self.file_row.set_title(GLib.markup_escape_text(os.path.basename(path)))
        self.file_row.set_subtitle(GLib.markup_escape_text(" · ".join(bits)))
        self.output_row.set_subtitle(_home(self.output_path))
        self.plates_row.set_visible(len(plates) > 1)
        self.beds_row.set_visible(len(plates) > 1)
        self.plates_row.set_text("all")

        child = self.filament_dots.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.filament_dots.remove(child)
            child = nxt
        for f in self.used:
            self.filament_dots.append(_dot(self._colour(f)))
        self.filaments_row.set_subtitle(filament_summary([self._filament_name(f) for f in self.used]))

        for row in self.mapping_rows:
            self.mapping_group.remove(row)
        self.mapping_rows, self.spins = [], {}
        if needs_mapping(self.used):
            suggestion = suggest_extruder_map(self.used)
            for f in self.used:
                row = Adw.ActionRow(title=self._filament_name(f), subtitle=f"Bambu filament {f}")
                row.add_prefix(_dot(self._colour(f)))
                spin = Gtk.SpinButton.new_with_range(1, 32, 1)
                spin.set_value(suggestion[f])
                spin.set_valign(Gtk.Align.CENTER)
                row.add_suffix(spin)
                self.mapping_group.add(row)
                self.mapping_rows.append(row)
                self.spins[f] = spin
        self.mapping_group.set_visible(bool(self.spins))
        self._show_notes([])
        self.stack.set_visible_child_name("form")

    def _colour(self, f: int) -> Optional[str]:
        colours = self.project.filament_colors if self.project else []
        return colours[f - 1] if 0 < f <= len(colours) else None

    def _filament_name(self, f: int) -> str:
        types = self.project.filament_types if self.project else []
        return types[f - 1] if 0 < f <= len(types) and types[f - 1] else f"Filament {f}"

    # -- converting -----------------------------------------------------------
    def convert(self) -> None:
        if self.running or not self.input_path:
            return
        try:
            plates = parse_plates(self.plates_row.get_text()) if self.plates_row.get_visible() else None
        except ValueError:
            self.plates_row.add_css_class("error")
            self._toast("Plates must be 'all' or numbers like 1, 3")
            return
        self.plates_row.remove_css_class("error")
        mapping = {f: int(s.get_value()) for f, s in self.spins.items()} if self.spins else None
        self._start(ConvertRequest(
            self.input_path, self.output_path, plates=plates, extruder_map=mapping,
            settings=self.settings_mode(), printer=self.printer_spec(), beds=self.beds_switch.get_active(),
            prusa_config_dir=self.prusa_config_dir,
        ))

    def _start(self, request: ConvertRequest) -> None:
        if self.running:
            return
        self.running = True
        self.convert_button.set_sensitive(False)
        self.convert_button.set_label("Converting…")
        self.spinner.start()
        self._log(f"Converting → {os.path.basename(request.output_path)} …")
        try:
            threading.Thread(target=self._run, args=(request,), daemon=True).start()
        except Exception as exc:
            self._finished(False, [f"ERROR: {exc}"], [], [])

    def _run(self, request: ConvertRequest) -> None:
        outcome = run_conversion(request)
        GLib.idle_add(self._finished, outcome.ok, outcome.lines, outcome.outputs, outcome.notes)

    def _finished(self, ok: bool, lines: List[str], outputs: List[str], notes: List[str]) -> bool:
        self._log("\n".join(lines))
        self.running = False
        self.convert_button.set_sensitive(True)
        self.convert_button.set_label("Convert")
        self.spinner.stop()
        self._show_notes(notes)
        if not ok:
            self.details.set_expanded(True)
            self._toast("Conversion failed: see Details")
            return False
        name = os.path.basename(outputs[0]) if outputs else ""
        more = f" and {len(outputs) - 1} more" if len(outputs) > 1 else ""
        if outputs and self.open_switch.get_active() and self.open_row.get_sensitive():
            opened = prusaslicer_app.open_in_prusaslicer([outputs[0]], self.flatpak)
            self._toast(f"Opened {name} in PrusaSlicer{more}" if opened else "Could not start PrusaSlicer")
        elif outputs:
            self._toast(f"Saved {name}{more}", "Open",
                        lambda: prusaslicer_app.open_in_prusaslicer([outputs[0]], self.flatpak))
        return False

    def _show_notes(self, notes: List[str]) -> None:
        for row in self.note_rows:
            self.notes_group.remove(row)
        self.note_rows = []
        for note in notes:
            row = Adw.ActionRow(title=GLib.markup_escape_text(note))
            row.set_title_lines(0)  # wrap, never ellipsize
            row.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic"))
            self.notes_group.add(row)
            self.note_rows.append(row)
        self.notes_group.set_visible(bool(notes))


class Application(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_OPEN)
        self.connect("activate", lambda app: self._window().present())
        self.connect("open", self._open)

    def _window(self) -> Window:
        return self.get_active_window() or Window(self)

    def _open(self, _app, files, _n, _hint) -> None:
        window = self._window()
        paths = [f.get_path() for f in files if f.get_path()]
        if paths:
            window.load_input(paths[0])
        window.present()


def main(argv=None) -> int:
    """``panda2prusa-gui [INPUT.3mf]``: a second launch hands its file to the open window."""
    args = list(argv or [])
    return Application().run(["panda2prusa-gui", *args])
