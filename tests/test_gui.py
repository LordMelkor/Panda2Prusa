"""The Tkinter GUI must run a conversion in every settings mode without crashing.

Builds the real App and drives the same code path the Convert button takes, with the
Tk main loop running as it does in the app. One Tk root serves the whole module (a
second root in the same process does not always find init.tcl on Windows); each case
gets its own window. Skipped where Tk cannot open a display.
"""

import os
import time

import pytest

tkinter = pytest.importorskip("tkinter", exc_type=ImportError)  # also a missing libtk

from panda2prusa import gui  # noqa: E402
from test_plates import make_project


@pytest.fixture(scope="module")
def tk_root():
    try:
        root = tkinter.Tk()
    except tkinter.TclError as exc:
        pytest.skip(f"Tk has no display: {exc}")
    root.withdraw()
    yield root
    root.destroy()


@pytest.mark.parametrize("mode", ["presets", "bambu", "none"])
def test_gui_converts_in_every_settings_mode(tk_root, tmp_path, mode, opened_in_prusaslicer):
    inp = make_project(tmp_path / "in.3mf", [(1, 1, 1, 100.0, 100.0), (2, 1, 2, 50.0, 60.0)])
    outp = str(tmp_path / "out.3mf")
    ini = tmp_path / "xl.ini"
    ini.write_text(
        "printer_settings_id = Test XL\nbed_shape = 0x0,360x0,360x360,0x360\nmax_print_height = 360\n"
        "nozzle_diameter = 0.4,0.4\nretract_length = 0.8,0.8\ngcode_flavor = marlin2\n",
        encoding="utf-8",
    )
    win = tkinter.Toplevel(tk_root)
    win.withdraw()
    try:
        app = gui.App(win)
        app.settings_var.set(mode)
        app.printer_file = str(ini)
        app.printer_var.set(f"File: {ini}")
        deadline = time.monotonic() + 120

        def poll():
            text = app.log.get("1.0", "end")
            if "Done." in text or "ERROR" in text or time.monotonic() > deadline:
                tk_root.quit()
            else:
                tk_root.after(50, poll)

        app.input_var.set(inp)
        app.output_var.set(outp)
        app._start(inp, outp, [1], {1: 1, 2: 2})
        busy = str(app.convert_button["state"])
        app.convert()  # a second click while the first job runs
        app._start(inp, outp, [1], {1: 1, 2: 2})
        tk_root.after(50, poll)
        tk_root.mainloop()
        log = app.log.get("1.0", "end")
        idle = str(app.convert_button["state"])
    finally:
        win.destroy()
    assert "ERROR" not in log, log
    assert "Done." in log, log
    assert os.path.exists(outp)
    assert log.count("Converting") == 1, log
    assert (busy, idle) == ("disabled", "normal")
    assert opened_in_prusaslicer == [[outp]]  # "Open in PrusaSlicer when done" is on by default


def test_gui_opens_with_an_input_file(tk_root, tmp_path):
    """panda2prusa-gui FILE.3mf (a file manager's Open with) starts with that file loaded."""
    inp = make_project(tmp_path / "Model.3MF", [(1, 1, 1, 100.0, 100.0)])
    win = tkinter.Toplevel(tk_root)
    win.withdraw()
    try:
        app = gui.App(win, inp)
        log = app.log.get("1.0", "end")
    finally:
        win.destroy()
    assert app.input_var.get() == inp
    assert app.output_var.get() == str(tmp_path / "Model_prusa.3mf")
    assert "Loaded: Model.3MF" in log, log


def test_loading_another_file_moves_the_default_output(tk_root, tmp_path):
    first = make_project(tmp_path / "first.3mf", [(1, 1, 1, 100.0, 100.0)])
    second = make_project(tmp_path / "second.3mf", [(1, 1, 1, 100.0, 100.0)])
    win = tkinter.Toplevel(tk_root)
    win.withdraw()
    try:
        app = gui.App(win, first)
        app.load_input(second)
        output = app.output_var.get()
    finally:
        win.destroy()
    assert output == str(tmp_path / "second_prusa.3mf")


def test_gui_recovers_when_the_worker_cannot_start(tk_root, tmp_path, monkeypatch):
    inp = make_project(tmp_path / "in.3mf", [(1, 1, 1, 100.0, 100.0)])
    win = tkinter.Toplevel(tk_root)
    win.withdraw()
    try:
        app = gui.App(win)
        app.settings_var.set("none")

        def refuse(self):
            raise RuntimeError("can't start new thread")

        monkeypatch.setattr(gui.threading.Thread, "start", refuse)
        app._start(inp, str(tmp_path / "out.3mf"), [1], None)
        state = str(app.convert_button["state"])
        log = app.log.get("1.0", "end")
    finally:
        win.destroy()
    assert (app.running, state) == (False, "normal")
    assert "can't start new thread" in log


def test_launcher_passes_the_file_to_the_window(tk_root, tmp_path, monkeypatch):
    """panda2prusa-gui FILE.3mf, as a desktop entry's Exec=panda2prusa-gui %f runs it."""
    from panda2prusa import gui_launch

    inp = make_project(tmp_path / "in.3mf", [(1, 1, 1, 100.0, 100.0)])
    opened = []

    class Recorded(gui.App):
        def __init__(self, master, input_path=None):
            super().__init__(master, input_path)
            opened.append(self)

    monkeypatch.setattr(gui, "App", Recorded)
    monkeypatch.setattr(gui, "Tk", lambda className: tkinter.Toplevel(tk_root, class_=className))
    monkeypatch.setattr(tkinter.Toplevel, "mainloop", lambda self, n=0: None, raising=False)
    try:
        assert gui_launch.main([inp]) == 0
    finally:
        for app in opened:
            app.master.destroy()
    assert [app.input_var.get() for app in opened] == [inp]


def test_abandoning_a_printer_file_keeps_the_previous_choice(tk_root, monkeypatch):
    win = tkinter.Toplevel(tk_root)
    win.withdraw()
    try:
        app = gui.App(win)
        monkeypatch.setattr(gui.filedialog, "askopenfilename", lambda **kw: "")  # dialog cancelled
        app.printer_var.set(gui._BROWSE_LABEL)
        app._printer_selected()
        first = app.printer_var.get()
        monkeypatch.setattr(gui.filedialog, "askopenfilename", lambda **kw: "/x/my.ini")
        app.printer_var.set(gui._BROWSE_LABEL)
        app._printer_selected()
        monkeypatch.setattr(gui.filedialog, "askopenfilename", lambda **kw: "")
        app.printer_var.set(gui._BROWSE_LABEL)
        app._printer_selected()
        second = app.printer_var.get()
        auto = app.printer_box["values"][0]
    finally:
        win.destroy()
    assert first == auto
    assert second == "File: /x/my.ini"  # not reset to the first entry
