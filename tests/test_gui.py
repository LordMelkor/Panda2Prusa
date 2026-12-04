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
        app.prusa_installed = True  # the Bambu printer warning is only asked then
        monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **kw: False)
        app.printer_var.set(gui._BAMBU_LABEL)
        app._printer_selected()
        declined = app._printer_spec()
        auto = app.printer_box["values"][0]
    finally:
        win.destroy()
    assert first == auto
    assert second == "File: /x/my.ini"  # not reset to the first entry
    assert declined == "/x/my.ini"


def _run_until_idle(tk_root, app, seconds=120, busy=None):
    # Wait inside mainloop, as the app does: on Python 3.9 a Tcl call from a worker
    # thread (e.g. a garbage-collected tkinter Variable) blocks until mainloop serves it.
    deadline = time.monotonic() + seconds
    busy = busy or (lambda: app.running)

    def poll():
        if not busy() or time.monotonic() > deadline:
            tk_root.quit()
        else:
            tk_root.after(50, poll)

    tk_root.after(50, poll)
    tk_root.mainloop()


def test_convert_button_converts_a_typed_input(tk_root, tmp_path, opened_in_prusaslicer):
    """Convert from idle, on a path typed into the field rather than browsed to: the
    typed file is loaded (its output name too) and converted."""
    browsed = make_project(tmp_path / "browsed.3mf", [(1, 1, 1, 100.0, 100.0)])
    typed = make_project(tmp_path / "typed.3mf", [(1, 1, 1, 100.0, 100.0)])
    win = tkinter.Toplevel(tk_root)
    win.withdraw()
    try:
        app = gui.App(win, browsed)
        app.settings_var.set("none")
        app.input_var.set(typed)
        app.convert()
        _run_until_idle(tk_root, app)
        log = app.log.get("1.0", "end")
    finally:
        win.destroy()
    assert "Loaded: typed.3mf" in log and "Done." in log, log
    assert os.path.exists(tmp_path / "typed_prusa.3mf")
    assert not os.path.exists(tmp_path / "browsed_prusa.3mf")
    assert opened_in_prusaslicer == [[str(tmp_path / "typed_prusa.3mf")]]


def test_convert_while_mapping_raises_the_open_dialog(tk_root, tmp_path):
    inp = make_project(tmp_path / "in.3mf", [(1, 1, 1, 100.0, 100.0), (2, 1, 2, 50.0, 60.0)])
    win = tkinter.Toplevel(tk_root)
    win.withdraw()
    try:
        app = gui.App(win, inp)
        app.convert()
        dialog = app.mapping
        app.convert()  # Ctrl+Enter or a click while the dialog is open
        dialogs = [w for w in win.winfo_children() if isinstance(w, tkinter.Toplevel)]
        dialog.destroy()  # Cancel or the window's close button
        after_cancel = (app.mapping, app.running)
        app.convert()
        reopened = app.mapping is not None
        app.mapping.destroy()
    finally:
        win.destroy()
    assert dialog is not None and dialogs == [dialog]
    assert after_cancel == (None, False)
    assert reopened


@pytest.mark.parametrize("stage", ["converting", "finding PrusaSlicer"])
def test_closing_mid_job_finishes_the_write_without_opening(tk_root, tmp_path, monkeypatch, opened_in_prusaslicer, stage):
    """The window is closed while the worker converts, or while it looks for PrusaSlicer
    (flatpak info can take seconds): the file is still written, the window goes once the
    worker is done, and PrusaSlicer is not opened behind the user's back."""
    import threading

    from panda2prusa import prusaslicer_app

    inp = make_project(tmp_path / "in.3mf", [(1, 1, 1, 100.0, 100.0)])
    outp = tmp_path / "out.3mf"
    release = threading.Event()
    if stage == "converting":
        real = gui.run_conversion
        monkeypatch.setattr(gui, "run_conversion", lambda request: release.wait(30) and real(request))
    else:
        real_find = prusaslicer_app.find_command
        def gated_find(*args):  # the worker's lookup waits; the window's startup check does not
            if threading.current_thread() is not threading.main_thread():
                release.wait(30)
            return real_find(*args)

        monkeypatch.setattr(prusaslicer_app, "find_command", gated_find)
    win = tkinter.Toplevel(tk_root)
    try:
        app = gui.App(win)
        app.settings_var.set("none")
        app._start(inp, str(outp), None, None)
        app._close()
        hidden = win.state() == "withdrawn" and win.winfo_exists()
        release.set()
        _run_until_idle(tk_root, app)
        tk_root.update()
        gone = not win.winfo_exists()
    finally:
        release.set()
        if win.winfo_exists():
            win.destroy()
    assert hidden and gone
    assert outp.exists()
    assert opened_in_prusaslicer == []


def test_replacing_async_inspection_converts_only_latest_file(tk_root, tmp_path, monkeypatch):
    import threading

    first = make_project(tmp_path / "first.3mf", [(1, 1, 1, 30, 30)])
    second = make_project(tmp_path / "second.3mf", [(1, 1, 1, 30, 30), (2, 2, 1, 30, 30)])
    release = threading.Event()
    from panda2prusa import convert
    calls = []
    read = convert.read_bambu_3mf

    def read_once(path, *args):
        calls.append(path)
        if path == first:
            release.wait(5)
        return read(path, *args)

    monkeypatch.setattr(convert, "read_bambu_3mf", read_once)
    monkeypatch.setattr(gui, "_small_project", lambda path: False)
    win = tkinter.Toplevel(tk_root)
    try:
        app = gui.App(win, first)
        assert app.inspecting
        app.input_var.set(second)
        app.convert()
        _run_until_idle(tk_root, app, seconds=10, busy=lambda: app.inspecting or app.running)
        assert calls.count(first) == calls.count(second) == 1
        assert "Loaded: first.3mf" not in app.log.get("1.0", "end")
        assert app.status.get().startswith("Done") and app.progress["value"] == 100
        assert (tmp_path / "second_prusa.3mf").is_file()
    finally:
        release.set()
        win.destroy()


def test_closing_during_inspection(tk_root, tmp_path, monkeypatch):
    import threading

    inp = make_project(tmp_path / "in.3mf", [(1, 1, 1, 30, 30)])
    release, finished = threading.Event(), threading.Event()
    real = gui.describe

    def inspect(*args, **kwargs):
        release.wait(5)
        try:
            return real(*args, **kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(gui, "_small_project", lambda path: False)
    monkeypatch.setattr(gui, "describe", inspect)
    win = tkinter.Toplevel(tk_root)
    app = gui.App(win, inp)
    app._close()
    release.set()
    assert not win.winfo_exists()
    assert finished.wait(5)
    tk_root.update()


def test_paint_option_shows_only_for_objects_made_of_coloured_parts(tk_root, tmp_path):
    from test_shell import _box, _mesh_xml, _project

    plain = make_project(tmp_path / "plain.3mf", [(1, 1, 1, 100.0, 100.0)])
    parts = _project(tmp_path / "parts.3mf", [(1, _mesh_xml(*_box(0, 10))), (2, _mesh_xml(*_box(5, 15)))])
    win = tkinter.Toplevel(tk_root)
    win.withdraw()
    try:
        app = gui.App(win, parts)
        shown = app.merge_check.winfo_manager()
        app.load_input(plain)
        _run_until_idle(tk_root, app, busy=lambda: app.inspecting)
        hidden = app.merge_check.winfo_manager()
    finally:
        win.destroy()
    assert (shown, hidden) == ("grid", "")
