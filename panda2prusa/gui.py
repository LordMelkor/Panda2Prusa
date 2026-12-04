"""Minimal Tkinter GUI: python -m panda2prusa.gui

It inspects the file first (producer, plates, filaments, settings), lets you pick
which plate(s) to convert and which PrusaSlicer printer profile the converted
settings should target, asks how to map the filaments, and reports what was written.
"""

from __future__ import annotations

import os
import queue
import time
import zipfile
import sys
import threading
import traceback
from tkinter import (
    Tk,
    Toplevel,
    StringVar,
    BooleanVar,
    Frame,
    filedialog,
    messagebox,
    END,
    Text,
    DISABLED,
    NORMAL,
)
from tkinter import ttk

from .progress import Progress
from .convert import (
    coloured_part_objects,
    MAX_EXTRUDER,
    PRINTER_AUTO,
    PRINTER_BAMBU,
    current_printer,
    describe,
    filament_label,
    installed_printers,
    locate_prusaslicer,
    suggest_extruder_map,
    used_filaments,
)
from . import gui_style, prusaslicer_app
from .gui_core import (
    ConvertRequest,
    line_kind,
    needs_mapping,
    output_after_input_change,
    parse_plates,
    run_conversion,
    swatches,
)

_AUTO_LABEL = "Auto: printer currently selected in PrusaSlicer"
_BAMBU_LABEL = "Bambu Lab printer as-is (only if PrusaSlicer is not installed)"
_BROWSE_LABEL = "Browse for an exported .ini / PrusaSlicer .3mf…"
# Tk's own file dialog (Linux and other X11 systems) globs case-sensitively; give it
# character classes. Windows and macOS use native dialogs that ignore case already.
if sys.platform.startswith(("win", "darwin")):
    _3MF, _INI = "*.3mf", "*.ini"
else:
    _3MF, _INI = "*.[3][mM][fF]", "*.[iI][nN][iI]"
_3MF_TYPES = [("3mf files", _3MF)]
_PROFILE_TYPES = [("PrusaSlicer config / project", f"{_INI} {_3MF}"), ("All files", "*")]


def _file_signature(path):
    stat = os.stat(path)
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _small_project(path):
    # Tiny inputs finish immediately. Use expanded size too: mesh XML compresses well.
    if os.path.getsize(path) > 64 * 1024:
        return False
    with zipfile.ZipFile(path) as archive:
        return sum(entry.file_size for entry in archive.infolist()) <= 512 * 1024


def _center_on_screen(win, min_w: int = 0, min_h: int = 0, over=None) -> None:
    """Place a window in the middle of the monitor, or of the window ``over``."""
    win.update_idletasks()
    w = max(win.winfo_reqwidth(), min_w)
    h = max(win.winfo_reqheight(), min_h)
    if over is not None:
        x = over.winfo_rootx() + (over.winfo_width() - w) // 2
        y = over.winfo_rooty() + (over.winfo_height() - h) // 2
    else:
        x = (win.winfo_screenwidth() - w) // 2
        y = (win.winfo_screenheight() - h) // 2
    win.geometry(f"{w}x{h}+{max(x, 0)}+{max(y, 0)}")


class App:
    """One window; conversions run on a worker thread.

    Job lifecycle (``_set_busy`` is the only place it changes):

        idle --Convert, one filament--------------------------> running
        idle --Convert, several filaments--> mapping (modal) --Convert/Keep--> running
                                             mapping --Cancel/close--> idle
        running --worker done, failed, or could not start--> idle
        running --window closed--> closing (hidden) --worker done--> destroyed

    While mapping, Convert raises the open dialog (``self.mapping``) instead of a second
    one; while running, Convert is disabled and shows progress, and ``convert``/``_start``
    do nothing, so a second click cannot start a second writer on the same output file.
    Closing the window mid-conversion hides it and lets the write finish.
    """

    def __init__(self, master: Tk, input_path: str | None = None):
        self.master = master
        master.title("Panda2Prusa - Bambu to Prusa 3mf converter")

        self.input_var = StringVar()
        self.output_var = StringVar()
        self.plate_var = StringVar(value="all")
        self.split_var = BooleanVar(value=False)
        self.merge_var = BooleanVar(value=True)
        self.settings_var = StringVar(value="presets")  # presets | bambu | none
        self.printer_var = StringVar()
        self.open_var = BooleanVar(value=False)
        self.running = False
        self.closing = False
        self.mapping: Toplevel | None = None  # the open filament mapping dialog
        self.project = None
        self.signature = None
        self.used = []
        self.inspecting = False
        self.convert_after_load = False
        self.events = queue.SimpleQueue()
        self.poll_id = None
        self.cancel_read = None
        self.started = time.monotonic()
        self.detail = ""
        master.bind("<Destroy>", self._destroyed, add="+")
        self.loaded_input = ""  # the input whose filaments the window shows
        master.protocol("WM_DELETE_WINDOW", self._close)

        self.palette = gui_style.apply(master)
        body = ttk.Frame(master, padding=(24, 16, 24, 24))
        body.grid(row=0, column=0, sticky="nsew")
        master.grid_rowconfigure(0, weight=1)
        master.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=1)
        rows = iter(range(100))

        def section(text):  # a heading starts each group; 8 px rhythm, 24 px between groups
            r = next(rows)
            ttk.Label(body, text=text, style="Heading.TLabel").grid(
                row=r, column=0, columnspan=3, sticky="w", pady=(0 if r == 0 else 24, 8)
            )

        def field(text, sticky="w"):
            r = next(rows)
            ttk.Label(body, text=text).grid(row=r, column=0, sticky=sticky, padx=(0, 16), pady=4)
            return r

        section("Project")
        r = field("Bambu / Orca .3mf")
        self.input_entry = ttk.Entry(body, textvariable=self.input_var)
        self.input_entry.grid(row=r, column=1, sticky="we", pady=4)
        ttk.Button(body, text="Browse…", command=self.pick_input).grid(row=r, column=2, sticky="we", padx=(8, 0))
        r = field("Save as")
        ttk.Entry(body, textvariable=self.output_var).grid(row=r, column=1, sticky="we", pady=4)
        ttk.Button(body, text="Browse…", command=self.pick_output).grid(row=r, column=2, sticky="we", padx=(8, 0))
        r = field("Filaments")
        self.filament_row = ttk.Frame(body)
        self.filament_row.grid(row=r, column=1, columnspan=2, sticky="we", pady=4)
        self._show_filaments(None, [])

        section("Conversion")
        r = field("Printer profile")
        self.printer_box = ttk.Combobox(body, textvariable=self.printer_var, state="readonly")
        self.printer_box.grid(row=r, column=1, columnspan=2, sticky="we", pady=4)
        self.printer_box.bind("<<ComboboxSelected>>", self._printer_selected)
        self._fill_printers()

        r = field("Settings", sticky="nw")
        choices = ttk.Frame(body)
        choices.grid(row=r, column=1, columnspan=2, sticky="we", pady=4)
        for value, text in (
            ("presets", "Keep my PrusaSlicer print and filament presets (recommended)"),
            ("bambu", "Use the Bambu process and filament settings as project presets"),
            ("none", "Geometry only (no slicer settings)"),
        ):
            ttk.Radiobutton(
                choices, text=text, value=value, variable=self.settings_var, command=self._toggle_settings,
                style="Choice.TRadiobutton",
            ).pack(anchor="w", fill="x")
        help_text = ttk.Label(
            choices, style="Muted.TLabel",
            text="Keeping your presets still brings over the Bambu colours, extruders, painting, text, "
                 "per-part settings and colour changes.",
        )
        help_text.pack(anchor="w", fill="x", pady=(4, 0))

        def wrap(event) -> None:  # wrap to the width the window gives the column (a style option in ttk)
            width = max(event.width - 32, 200)
            style = ttk.Style(master)
            for name in ("Choice.TRadiobutton", "Choice.TCheckbutton"):
                style.configure(name, wraplength=width)
            help_text.configure(wraplength=width + 24)

        choices.bind("<Configure>", wrap)

        r = field("Plates")
        plates = ttk.Frame(body)
        plates.grid(row=r, column=1, columnspan=2, sticky="we", pady=4)
        ttk.Entry(plates, textvariable=self.plate_var, width=10).pack(side="left")
        ttk.Label(plates, text="all, or numbers like 1 or 1,2", style="Muted.TLabel").pack(side="left", padx=(8, 0))
        ttk.Checkbutton(
            body, text="Save each plate as a separate file",
            variable=self.split_var, style="Choice.TCheckbutton",
        ).grid(row=next(rows), column=1, columnspan=2, sticky="w", pady=4)
        # Shown only for a project with objects made of differently coloured parts.
        self.merge_check = ttk.Checkbutton(
            body, variable=self.merge_var, style="Choice.TCheckbutton",
            text="Paint the outside of objects made of coloured parts: inner layers use fewer "
                 "colours and print faster. Clear this for translucent filaments.",
        )
        self.merge_check.grid(row=next(rows), column=1, columnspan=2, sticky="w", pady=4)
        self.merge_check.grid_remove()

        actions = ttk.Frame(body)
        actions.grid(row=next(rows), column=0, columnspan=3, sticky="we", pady=(24, 16))
        open_check = ttk.Checkbutton(actions, text="Open in PrusaSlicer when done", variable=self.open_var)
        open_check.pack(side="left")
        if prusaslicer_app.find_command([], prusaslicer_app.config_is_flatpak(self.prusa_config_dir)):
            self.open_var.set(True)
        else:
            open_check.config(state=DISABLED)
        self.convert_button = ttk.Button(actions, text="Convert", command=self.convert, style="Accent.TButton")
        self.convert_button.pack(side="right")
        self.progress = ttk.Progressbar(actions, mode="determinate", maximum=100, length=120)  # shown while busy
        self.status = StringVar()
        ttk.Label(body, textvariable=self.status, style="Muted.TLabel").grid(
            row=next(rows), column=0, columnspan=3, sticky="w", pady=(6, 2))

        r = next(rows)
        log_frame = ttk.Frame(body)
        log_frame.grid(row=r, column=0, columnspan=3, sticky="nsew")
        body.grid_rowconfigure(r, weight=1)
        log_frame.grid_rowconfigure(0, weight=1)
        log_frame.grid_columnconfigure(0, weight=1)
        self.log = Text(log_frame, height=10, wrap="word", state=DISABLED, relief="flat", padx=12, pady=8,
                        font="TkFixedFont", highlightthickness=1, borderwidth=0)
        colours = self.palette or gui_style.LIGHT
        if self.palette:
            self.log.config(background=colours["surface"], foreground=colours["fg"],
                            highlightbackground=colours["border"], highlightcolor=colours["border"])
        for kind in ("ok", "note", "error"):
            self.log.tag_configure(kind, foreground=colours[kind])
        self.log.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.log.config(yscrollcommand=scroll.set)
        master.bind("<Control-o>", lambda _e: self.pick_input())
        master.bind("<Control-Return>", lambda _e: self.convert())
        _center_on_screen(master, 780, 640)
        master.minsize(640, 620)
        self._log(self.prusa_found.describe())
        if self.prusa_found.note():
            self._log(f"note: {self.prusa_found.note()}")
        if input_path:
            self.load_input(input_path)

    # -- helpers --------------------------------------------------------------
    def _log(self, msg: str) -> None:
        self.log.config(state=NORMAL)
        for line in msg.split("\n"):
            self.log.insert(END, line + "\n", line_kind(line) or ())
        self.log.see(END)
        self.log.config(state=DISABLED)

    def _fill_printers(self) -> None:
        # The configuration found at startup is the one the list shows and every
        # conversion reads, even if another installation is used meanwhile.
        self.prusa_found = locate_prusaslicer()
        self.prusa_config_dir = self.prusa_found.config_dir
        values = []
        cur = current_printer(self.prusa_config_dir) if self.prusa_config_dir else None
        self.prusa_installed = bool(cur)
        if cur:
            values.append(f"{_AUTO_LABEL} ({cur})")
        try:
            names = installed_printers(self.prusa_config_dir) if self.prusa_config_dir else []
        except Exception:
            names = []
        values.extend(names)
        values.append(_BAMBU_LABEL)
        values.append(_BROWSE_LABEL)
        self.printer_box["values"] = values
        self.printer_var.set(values[0])
        self._printer_choice = values[0]  # the last accepted choice, restored when one is abandoned

    def _toggle_settings(self) -> None:
        self.printer_box.config(state="readonly" if self.settings_var.get() != "none" else "disabled")

    def _printer_selected(self, _event=None) -> None:
        if self.printer_var.get() == _BAMBU_LABEL and self.prusa_installed:
            keep = messagebox.askyesno(
                "Bambu printer profile",
                "This keeps the Bambu Lab printer profile in the converted file: Bambu bed size, "
                "all filaments through one nozzle with an MMU-style purge tower, generic start/end "
                "G-code.\n\n"
                "It will not print correctly on your Prusa as-is. It is meant for PCs without "
                "PrusaSlicer, where the printer is switched after opening the file.\n\n"
                "PrusaSlicer is installed here, so 'Auto' (your current printer) or a printer from "
                "the list gives a file that is ready to slice.\n\n"
                "Use the Bambu printer profile anyway?",
                icon="warning",
            )
            if keep:
                self._printer_choice = _BAMBU_LABEL
            else:
                self.printer_var.set(self._printer_choice)
            return
        if self.printer_var.get() == _BROWSE_LABEL:
            path = filedialog.askopenfilename(
                title="PrusaSlicer printer profile",
                filetypes=_PROFILE_TYPES,
            )
            if path:
                values = list(self.printer_box["values"])
                label = f"File: {path}"
                if label not in values:
                    values.insert(len(values) - 1, label)
                    self.printer_box["values"] = values
                self.printer_var.set(label)
                self._printer_choice = label
            else:
                self.printer_var.set(self._printer_choice)
            return
        self._printer_choice = self.printer_var.get()

    def _printer_spec(self) -> str:
        choice = self.printer_var.get()
        if choice.startswith(_AUTO_LABEL):
            return PRINTER_AUTO
        if choice == _BAMBU_LABEL:
            return PRINTER_BAMBU
        if choice.startswith("File: "):
            return choice[len("File: "):]
        return choice

    def pick_input(self) -> None:
        if self.running or self.mapping is not None:
            return
        path = filedialog.askopenfilename(filetypes=_3MF_TYPES)
        if path:
            self.load_input(path)

    def load_input(self, path: str, convert_after=False) -> None:
        if self.running or self.closing:
            return
        if self.cancel_read:
            self.cancel_read.set()
        self.cancel_read = threading.Event()
        self.events = queue.SimpleQueue()
        self.output_var.set(output_after_input_change(self.output_var.get(), self.loaded_input, path))
        self.input_var.set(path)
        self.loaded_input = path
        self.project, self.used, self.signature = None, [], None
        self._show_filaments(None, [])
        self.merge_check.grid_remove()
        self.inspecting = True
        self.convert_after_load = convert_after
        self.started = time.monotonic()
        self._progress(Progress("read", 0, "Reading archive…"))
        self.convert_button.config(state=DISABLED)
        args = (path, self.events, self.cancel_read)
        try:
            if _small_project(path):
                self._inspect(*args)
                self._poll()
            else:
                threading.Thread(target=self._inspect, args=args, daemon=True).start()
                self._schedule_poll()
        except Exception as exc:
            self._inspection_failed(str(exc))

    @staticmethod
    def _inspect(path, events, cancel):
        def report(update):
            if cancel.is_set():
                raise InterruptedError()
            events.put(("progress", Progress(update.phase, 0.85 * update.fraction, update.detail)))

        try:
            signature = _file_signature(path)
            project = describe(path, progress=report)
            events.put(("progress", Progress("filaments", 0.85, "Inspecting filament assignments…")))
            if cancel.is_set():
                return
            used = used_filaments(project)
            if signature != _file_signature(path):
                raise ValueError("Input changed during inspection. Reload the file.")
            events.put(("loaded", (project, used, signature)))
        except Exception as exc:
            events.put(("error", str(exc)))

    def _inspection_failed(self, error):
        self.inspecting = False
        self.convert_button.config(state=NORMAL)
        self.detail = f"Could not read the file: {error}"
        self._refresh_status()
        self._log(f"Could not inspect: {error}")

    def _loaded(self, project, used, signature):
        self.inspecting = False
        self.convert_button.config(state=NORMAL)
        if self.input_var.get() != self.loaded_input:
            self._progress(Progress("ready", 0, ""))
            return
        self.project, self.used, self.signature = project, used, signature
        path = project.source_path
        plates = project.plate_ids or ["(single)"]
        self._log(f"Loaded: {os.path.basename(path)}")
        self._log(f"  producer: {project.producer or 'unknown'}")
        self._log(f"  plates:   {', '.join(str(p) for p in plates)}")
        self._show_filaments(project, used)
        if coloured_part_objects(project):
            self.merge_check.grid()
        else:
            self.merge_check.grid_remove()
        if used:
            self._log(f"  filaments: {', '.join(filament_label(project, f) for f in used)}")
        cfg = project.config
        if cfg:
            self._log(
                f"  settings: {cfg.scalar('print_settings_id') or '?'} on "
                f"{cfg.scalar('printer_settings_id') or '?'}"
            )
        else:
            self._log("  settings: none in file")
        self._progress(Progress("ready", 1, ""))
        if self.convert_after_load:
            self.convert()

    def _progress(self, update):
        self.detail = update.detail
        self.progress["value"] = round(100 * update.fraction)
        self._refresh_status()

    def _refresh_status(self):
        if self.inspecting or self.running:
            if not self.progress.winfo_manager():
                self.progress.pack(side="right", padx=(0, 12))
            elapsed = time.monotonic() - self.started
            self.status.set(f"{self.detail}  ·  {self.progress['value']:.0f}%  ·  {elapsed:.1f} s")
        else:
            self.progress.pack_forget()
            self.status.set(self.detail)

    def _schedule_poll(self):
        if self.poll_id is None:
            self.poll_id = self.master.after(80, self._tick)

    def _tick(self):
        self.poll_id = None
        self._poll()

    def _poll(self):
        while True:
            try:
                kind, data = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "progress":
                self._progress(data)
            elif kind == "loaded":
                self._loaded(*data)
            elif kind == "error":
                self._inspection_failed(data)
            elif kind == "done":
                self._done(*data)
                return
        if self.inspecting or self.running:
            self._refresh_status()
            self._schedule_poll()

    def _destroyed(self, event):
        if event.widget is self.master:
            if self.cancel_read:
                self.cancel_read.set()
            if self.poll_id is not None:
                self.master.after_cancel(self.poll_id)
                self.poll_id = None

    def _swatch(self, parent, color):
        border = self.palette["border"] if self.palette else "#888888"
        sw = Frame(parent, width=14, height=14, highlightthickness=1, highlightbackground=border)
        if color:
            try:
                sw.config(bg=color)
            except Exception:
                pass
        return sw

    def _show_filaments(self, project, used) -> None:
        for child in self.filament_row.winfo_children():
            child.destroy()
        if project is None:
            ttk.Label(self.filament_row, text="Choose an input file (Ctrl+O)", style="Muted.TLabel").pack(side="left")
            return
        if not used:
            ttk.Label(self.filament_row, text="none painted or assigned", style="Muted.TLabel").pack(side="left")
        for slot, color, kind in swatches(project.filament_colors, project.filament_types, used):
            self._swatch(self.filament_row, color).pack(side="left", padx=(0, 5))
            ttk.Label(self.filament_row, text=f"{slot} {kind}".strip()).pack(side="left", padx=(0, 14))

    def pick_output(self) -> None:
        path = filedialog.asksaveasfilename(defaultextension=".3mf", filetypes=_3MF_TYPES)
        if path:
            self.output_var.set(path)

    def convert(self) -> None:
        if self.mapping is not None:
            self.mapping.lift()
            self.mapping.focus_set()
            return
        if self.running:
            return
        inp = self.input_var.get()
        if inp and (inp != self.loaded_input or self.project is None):
            if self.inspecting and inp == self.loaded_input:
                self.convert_after_load = True
            else:
                self.load_input(inp, convert_after=True)
            return
        outp = self.output_var.get()
        if not inp or not outp:
            messagebox.showwarning("Missing paths", "Choose both an input and an output file.")
            return
        try:
            current = _file_signature(inp)
        except OSError as exc:
            self._inspection_failed(str(exc))
            return
        if current != self.signature:
            self.load_input(inp, convert_after=True)
            return
        try:
            plates = parse_plates(self.plate_var.get())
        except ValueError:
            messagebox.showwarning("Bad plate", "Plates must be 'all' or numbers like 1 or 1,2.")
            return
        if needs_mapping(self.used):
            self._ask_mapping(self.project, self.used, inp, outp, plates)
        else:
            self._start(inp, outp, plates, None)

    def _ask_mapping(self, project, used, inp, outp, plates) -> None:
        """This file has N colors — ask how to map them to Prusa extruders."""
        dlg = Toplevel(self.master)
        self.mapping = dlg
        dlg.bind("<Destroy>", lambda e: setattr(self, "mapping", None) if e.widget is dlg else None)
        dlg.title("Filament mapping")
        dlg.transient(self.master)
        dlg.grab_set()
        body = ttk.Frame(dlg, padding=(18, 16))
        body.pack(fill="both", expand=True)
        ttk.Label(
            body,
            text=(
                f"This file uses {len(used)} filament(s).\n"
                "Choose the Prusa extruder/tool for each (e.g. a two-tool XL has 1 and 2):"
            ),
            justify="left",
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))

        suggestion = suggest_extruder_map(used)
        entries: dict = {}
        for i, (f, color, _kind) in enumerate(swatches(project.filament_colors, project.filament_types, used), 1):
            self._swatch(body, color).grid(row=i, column=0, padx=(0, 10), pady=3)
            ttk.Label(body, text=f"Bambu filament {filament_label(project, f)}  →  extruder").grid(
                row=i, column=1, sticky="w", pady=3
            )
            e = ttk.Spinbox(body, from_=1, to=MAX_EXTRUDER, width=4)
            e.set(str(suggestion[f]))
            e.grid(row=i, column=2, sticky="e", padx=(10, 0), pady=3)
            entries[f] = e

        def start_with(mapping) -> None:
            dlg.destroy()
            self._start(inp, outp, plates, mapping)

        def ok() -> None:
            try:
                mapping = {f: int(e.get()) for f, e in entries.items()}
                if any(not 1 <= v <= MAX_EXTRUDER for v in mapping.values()):
                    raise ValueError
            except ValueError:
                messagebox.showwarning("Bad mapping", f"Extruder numbers must be whole numbers from 1 to {MAX_EXTRUDER}.",
                                       parent=dlg)
                return
            start_with(mapping)

        btns = ttk.Frame(body)
        btns.grid(row=len(used) + 1, column=0, columnspan=3, pady=(16, 0), sticky="we")
        ttk.Button(btns, text="Cancel", command=dlg.destroy).pack(side="left")
        ttk.Button(btns, text="Convert", command=ok, style="Accent.TButton").pack(side="right")
        ttk.Button(btns, text="Keep original numbers", command=lambda: start_with({})).pack(side="right", padx=8)
        dlg.bind("<Return>", lambda _e: ok())
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        _center_on_screen(dlg, over=self.master)

    def _start(self, inp, outp, plates, extruder_map) -> None:
        if self.running or self.closing:
            return
        # The mapping dialog may have been open while the source was replaced.
        if self.project is not None and inp == self.loaded_input:
            try:
                if self.signature != _file_signature(inp):
                    self.load_input(inp, convert_after=True)
                    return
            except OSError as exc:
                self._inspection_failed(str(exc))
                return
        self.events = queue.SimpleQueue()
        events = self.events
        request = ConvertRequest(
            inp, outp, plates=plates, extruder_map=extruder_map, settings=self.settings_var.get(),
            project=self.project if inp == self.loaded_input else None,
            progress=lambda update: events.put(("progress", update)),
            printer=self._printer_spec(), beds=not self.split_var.get(), prusa_config_dir=self.prusa_config_dir,
            merge_parts=self.merge_var.get(),
        )
        self._set_busy(True)
        self._log(f"Converting → {os.path.basename(outp)} …")
        open_with = prusaslicer_app.config_is_flatpak(self.prusa_config_dir) if self.open_var.get() else None
        try:
            threading.Thread(target=self._run, args=(request, open_with, events), daemon=True).start()
            self._schedule_poll()
        except Exception:
            self._finished("ERROR:\n" + traceback.format_exc())

    def _run(self, request: ConvertRequest, open_with, events) -> None:
        """Worker thread: convert, then (``open_with`` not None: prefer the Flatpak or not)
        open the result in PrusaSlicer, which can be slow; report back on the Tk thread."""
        outcome = run_conversion(request)
        opened = None
        try:
            if open_with is not None and outcome.ok and outcome.outputs:
                command = prusaslicer_app.find_command(outcome.outputs[:1], open_with)
                if not self.closing:
                    opened = prusaslicer_app.launch(command)
        except OSError:
            opened = False
        events.put(("done", (outcome, opened)))

    def _done(self, outcome, opened) -> None:
        if self.closing:
            self.running = False
            self.master.destroy()
            return
        lines = list(outcome.lines)
        if opened is not None:
            name = os.path.basename(outcome.outputs[0])
            lines.append(f"Opened {name} in PrusaSlicer." if opened else "Could not start PrusaSlicer.")
        self._finished("\n".join(lines))

    def _close(self) -> None:
        if self.running:  # finish the write, then go; the window disappears now
            self.closing = True
            self.master.withdraw()
        else:
            self.master.destroy()

    def _finished(self, message: str) -> None:
        start = self.log.index("end-1c")
        self._log(message)
        self.log.yview(start)  # the report's first line (Done./ERROR) at the top, not its last
        self._set_busy(False)
        if message.startswith("Done."):
            self._progress(Progress("done", 1, f"Done in {time.monotonic() - self.started:.1f} s"))
        else:
            self.detail = "Conversion failed. See the log below."
            self._refresh_status()

    def _set_busy(self, busy: bool) -> None:
        self.running = busy
        self.convert_button.config(state=DISABLED if busy else NORMAL, text="Converting…" if busy else "Convert")
        self.input_entry.config(state=DISABLED if busy else NORMAL)
        if busy:
            self.started = time.monotonic()
            self._progress(Progress("start", 0, "Starting conversion…"))


def main(argv=None) -> int:
    """``panda2prusa-gui [INPUT.3mf]``: an input path (e.g. from a file manager) is preloaded."""
    args = list(argv or [])
    root = Tk(className="panda2prusa")
    App(root, args[0] if args else None)
    root.mainloop()
    return 0


if __name__ == "__main__":
    main()
