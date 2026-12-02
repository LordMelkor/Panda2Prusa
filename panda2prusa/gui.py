"""Minimal Tkinter GUI: python -m panda2prusa.gui

It inspects the file first (producer, plates, filaments, settings), lets you pick
which plate(s) to convert and which PrusaSlicer printer profile the converted
settings should target, asks how to map the filaments, and reports what was written.
"""

from __future__ import annotations

import os
import sys
import threading
import traceback
from tkinter import (
    Tk,
    Toplevel,
    StringVar,
    BooleanVar,
    Label,
    Button,
    Checkbutton,
    Entry,
    Frame,
    filedialog,
    messagebox,
    END,
    Text,
    DISABLED,
    NORMAL,
)
from tkinter import Radiobutton, ttk

from .convert import (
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
from . import prusaslicer_app
from .gui_core import ConvertRequest, needs_mapping, output_after_input_change, parse_plates, run_conversion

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


def _center_on_screen(win, min_w: int = 0, min_h: int = 0) -> None:
    """Place a window in the middle of the monitor."""
    win.update_idletasks()
    w = max(win.winfo_reqwidth(), min_w)
    h = max(win.winfo_reqheight(), min_h)
    x = (win.winfo_screenwidth() - w) // 2
    y = (win.winfo_screenheight() - h) // 2
    win.geometry(f"{w}x{h}+{max(x, 0)}+{max(y, 0)}")


class App:
    """One window; conversions run on a worker thread.

    Job lifecycle: idle --Convert--> running --done or error--> idle. While running,
    the Convert button is disabled and ``convert``/``_start`` do nothing, so a second
    click cannot start a second writer on the same output file.
    """

    def __init__(self, master: Tk, input_path: str | None = None):
        self.master = master
        master.title("Panda2Prusa - Bambu to Prusa 3mf converter")
        master.minsize(620, 460)

        self.input_var = StringVar()
        self.output_var = StringVar()
        self.plate_var = StringVar(value="all")
        self.beds_var = BooleanVar(value=False)
        self.settings_var = StringVar(value="presets")  # presets | bambu | none
        self.printer_var = StringVar()
        self.printer_file: str | None = None
        self.open_var = BooleanVar(value=False)
        self.running = False

        row = 0
        Label(master, text="Input Bambu / Orca .3mf:").grid(row=row, column=0, sticky="w", padx=8, pady=(10, 2))
        row += 1
        Entry(master, textvariable=self.input_var, width=60).grid(row=row, column=0, padx=8, sticky="we")
        Button(master, text="Browse…", command=self.pick_input).grid(row=row, column=1, padx=(4, 8))
        row += 1
        Label(master, text="Output Prusa .3mf:").grid(row=row, column=0, sticky="w", padx=8, pady=(8, 2))
        row += 1
        Entry(master, textvariable=self.output_var, width=60).grid(row=row, column=0, padx=8, sticky="we")
        Button(master, text="Browse…", command=self.pick_output).grid(row=row, column=1, padx=(4, 8))
        row += 1
        Label(master, text="Plates (e.g. 'all' or '1' or '1,2'):").grid(row=row, column=0, sticky="w", padx=8, pady=(8, 2))
        row += 1
        plate_row = Frame(master)
        plate_row.grid(row=row, column=0, columnspan=2, padx=8, sticky="w")
        Entry(plate_row, textvariable=self.plate_var, width=20).pack(side="left")
        Checkbutton(
            plate_row,
            text="All plates in one file on separate beds (PrusaSlicer 2.9+); default: one file per plate",
            variable=self.beds_var,
        ).pack(side="left", padx=(12, 0))
        row += 1
        Label(master, text="Settings:").grid(row=row, column=0, sticky="w", padx=8, pady=(8, 2))
        for value, text in (
            ("presets", "Keep my PrusaSlicer print and filament presets; bring over the Bambu colours, "
                        "extruders, painting, text, per-part settings and colour changes (recommended)"),
            ("bambu", "Use the Bambu process and filament settings as project presets"),
            ("none", "Geometry only (no slicer settings)"),
        ):
            row += 1
            Radiobutton(
                master, text=text, value=value, variable=self.settings_var, command=self._toggle_settings,
                wraplength=560, justify="left",
            ).grid(row=row, column=0, columnspan=2, sticky="w", padx=8)
        row += 1
        Label(master, text="Target PrusaSlicer printer profile:").grid(row=row, column=0, sticky="w", padx=8, pady=(4, 2))
        row += 1
        self.printer_box = ttk.Combobox(master, textvariable=self.printer_var, state="readonly", width=58)
        self.printer_box.grid(row=row, column=0, padx=8, sticky="we")
        self.printer_box.bind("<<ComboboxSelected>>", self._printer_selected)
        self._fill_printers()
        row += 1
        self.open_check = Checkbutton(master, text="Open in PrusaSlicer when done", variable=self.open_var)
        self.open_check.grid(row=row, column=0, columnspan=2, sticky="w", padx=8, pady=(6, 0))
        if prusaslicer_app.find_command([], prusaslicer_app.config_is_flatpak(self.prusa_config_dir)):
            self.open_var.set(True)
        else:
            self.open_check.config(state=DISABLED)
        row += 1
        self.convert_button = Button(master, text="Convert", command=self.convert, height=2)
        self.convert_button.grid(
            row=row, column=0, columnspan=2, padx=8, pady=8, sticky="we"
        )
        row += 1
        self.log = Text(master, height=12, wrap="word", state=DISABLED)
        self.log.grid(row=row, column=0, columnspan=2, padx=8, pady=(0, 10), sticky="nsew")
        master.grid_columnconfigure(0, weight=1)
        master.grid_rowconfigure(row, weight=1)
        _center_on_screen(master, 620, 460)
        self._log(self.prusa_found.describe())
        if self.prusa_found.note():
            self._log(f"note: {self.prusa_found.note()}")
        if input_path:
            self.load_input(input_path)

    # -- helpers --------------------------------------------------------------
    def _log(self, msg: str) -> None:
        self.log.config(state=NORMAL)
        self.log.insert(END, msg + "\n")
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
            if not keep:
                self.printer_var.set(self.printer_box["values"][0])
            return
        if self.printer_var.get() == _BROWSE_LABEL:
            path = filedialog.askopenfilename(
                title="PrusaSlicer printer profile",
                filetypes=_PROFILE_TYPES,
            )
            if path:
                self.printer_file = path
                values = list(self.printer_box["values"])
                label = f"File: {path}"
                if label not in values:
                    values.insert(len(values) - 1, label)
                    self.printer_box["values"] = values
                self.printer_var.set(label)
            else:
                self.printer_var.set(self.printer_box["values"][0])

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
        path = filedialog.askopenfilename(filetypes=_3MF_TYPES)
        if path:
            self.load_input(path)

    def load_input(self, path: str) -> None:
        self.output_var.set(output_after_input_change(self.output_var.get(), self.input_var.get(), path))
        self.input_var.set(path)
        try:
            project = describe(path)
            plates = project.plate_ids or ["(single)"]
            self._log(f"Loaded: {os.path.basename(path)}")
            self._log(f"  producer: {project.producer or 'unknown'}")
            self._log(f"  plates:   {', '.join(str(p) for p in plates)}")
            used = used_filaments(project)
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
        except Exception as exc:
            self._log(f"  could not inspect: {exc}")

    def pick_output(self) -> None:
        path = filedialog.asksaveasfilename(defaultextension=".3mf", filetypes=_3MF_TYPES)
        if path:
            self.output_var.set(path)

    def convert(self) -> None:
        if self.running:
            return
        inp, outp = self.input_var.get(), self.output_var.get()
        if not inp or not outp:
            messagebox.showwarning("Missing paths", "Choose both an input and an output file.")
            return
        try:
            plates = parse_plates(self.plate_var.get())
        except ValueError:
            messagebox.showwarning("Bad plate", "Plates must be 'all' or numbers like 1 or 1,2.")
            return
        try:
            project = describe(inp)
        except Exception as exc:
            messagebox.showerror("Cannot read file", str(exc))
            return
        used = used_filaments(project)
        if needs_mapping(used):
            self._ask_mapping(project, used, inp, outp, plates)
        else:
            self._start(inp, outp, plates, None)

    def _ask_mapping(self, project, used, inp, outp, plates) -> None:
        """This file has N colors — ask how to map them to Prusa extruders."""
        dlg = Toplevel(self.master)
        dlg.title("Filament mapping")
        dlg.transient(self.master)
        dlg.grab_set()
        Label(
            dlg,
            text=(
                f"This file uses {len(used)} filament(s).\n"
                "Choose the Prusa extruder/tool for each (e.g. a two-tool XL has 1 and 2):"
            ),
            justify="left",
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=10, pady=(10, 6))

        suggestion = suggest_extruder_map(used)
        entries: dict = {}
        for i, f in enumerate(used, start=1):
            row = Frame(dlg)
            row.grid(row=i, column=0, columnspan=2, sticky="w", padx=10, pady=2)
            color = None
            if 0 < f <= len(project.filament_colors):
                c = project.filament_colors[f - 1]
                color = c[:7] if c.startswith("#") and len(c) >= 7 else None
            sw = Label(row, text="    ", relief="solid", bd=1)
            if color:
                try:
                    sw.config(bg=color)
                except Exception:
                    pass
            sw.pack(side="left", padx=(0, 6))
            Label(row, text=f"Bambu filament {filament_label(project, f)}  →  extruder").pack(side="left")
            e = Entry(row, width=4)
            e.insert(0, str(suggestion[f]))
            e.pack(side="left", padx=(6, 0))
            entries[f] = e

        def start_with(mapping) -> None:
            dlg.destroy()
            self._start(inp, outp, plates, mapping)

        def ok() -> None:
            try:
                mapping = {f: int(e.get()) for f, e in entries.items()}
            except ValueError:
                messagebox.showwarning("Bad mapping", "Extruder numbers must be integers.", parent=dlg)
                return
            start_with(mapping)

        btns = Frame(dlg)
        btns.grid(row=len(used) + 1, column=0, columnspan=2, pady=10, padx=10, sticky="we")
        Button(btns, text="Convert", command=ok, width=12).pack(side="left")
        Button(btns, text="Keep original numbers", command=lambda: start_with({})).pack(side="left", padx=6)
        Button(btns, text="Cancel", command=dlg.destroy).pack(side="right")
        _center_on_screen(dlg)

    def _start(self, inp, outp, plates, extruder_map) -> None:
        if self.running:
            return
        request = ConvertRequest(
            inp, outp, plates=plates, extruder_map=extruder_map, settings=self.settings_var.get(),
            printer=self._printer_spec(), beds=self.beds_var.get(), prusa_config_dir=self.prusa_config_dir,
        )
        self.running = True
        self.convert_button.config(state=DISABLED)
        self._log(f"Converting → {os.path.basename(outp)} …")
        try:
            threading.Thread(target=self._run, args=(request,), daemon=True).start()
        except Exception:
            self._finished("ERROR:\n" + traceback.format_exc())

    def _run(self, request: ConvertRequest) -> None:
        outcome = run_conversion(request)
        self.master.after(0, lambda: self._done(outcome))

    def _done(self, outcome) -> None:
        self._finished("\n".join(outcome.lines))
        if outcome.ok and outcome.outputs and self.open_var.get():
            first = outcome.outputs[0]
            if prusaslicer_app.open_in_prusaslicer([first], prusaslicer_app.config_is_flatpak(self.prusa_config_dir)):
                self._log(f"Opened {os.path.basename(first)} in PrusaSlicer.")
            else:
                self._log("Could not start PrusaSlicer.")

    def _finished(self, message: str) -> None:
        self._log(message)
        self.running = False
        self.convert_button.config(state=NORMAL)


def main(argv=None) -> int:
    """``panda2prusa-gui [INPUT.3mf]``: an input path (e.g. from a file manager) is preloaded."""
    args = list(argv or [])
    root = Tk(className="panda2prusa")
    App(root, args[0] if args else None)
    root.mainloop()
    return 0


if __name__ == "__main__":
    main()
