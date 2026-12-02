"""The GTK 4 / libadwaita window: loading files and running conversions.

Windows are built but never shown. Skipped where GTK 4 and libadwaita cannot load or
there is no display; with P2P_REQUIRE_GTK=1 (the CI job that installs them) a skip
is a failure instead.
"""

import os
import time

import pytest

from panda2prusa import gui_launch
from test_plates import make_project


def _gtk_or_skip():
    error = gui_launch.load_gtk()
    if error is None:
        from gi.repository import Gdk, Gtk  # noqa: F401  (importing Gtk opens the display)

        if Gdk.Display.get_default() is not None:
            return
        error = "no display"
    if os.environ.get("P2P_REQUIRE_GTK") == "1":
        pytest.fail(f"GTK window not testable: {error}")
    pytest.skip(f"GTK window not testable: {error}")


@pytest.fixture
def gtk():
    _gtk_or_skip()
    from gi.repository import Adw, GLib

    from panda2prusa import gui_gtk

    Adw.init()
    windows = []

    def window():
        win = gui_gtk.Window()
        win.stack.set_transition_type(0)  # NONE
        windows.append(win)
        return win

    def wait(condition, seconds=120):
        ctx = GLib.MainContext.default()
        deadline = time.monotonic() + seconds
        while not condition() and time.monotonic() < deadline:
            ctx.iteration(True)

    yield window, wait, gui_gtk
    for win in windows:
        win.destroy()


def test_gtk_window_loads_a_file_and_asks_for_extruders(gtk, tmp_path):
    window, _wait, _ = gtk
    inp = make_project(tmp_path / "Model.3MF", [(1, 1, 1, 100.0, 100.0), (2, 1, 3, 50.0, 60.0)])
    win = window()
    win.load_input(inp)
    assert win.stack.get_visible_child_name() == "form"
    assert win.output_path == str(tmp_path / "Model_prusa.3mf")
    assert {f: int(s.get_value()) for f, s in win.spins.items()} == {1: 1, 3: 2}  # compacted
    assert "Loaded: Model.3MF" in win.log_text()


def test_gtk_window_moves_the_default_output_with_the_input(gtk, tmp_path):
    window, _wait, _ = gtk
    first = make_project(tmp_path / "first.3mf", [(1, 1, 1, 100.0, 100.0)])
    second = make_project(tmp_path / "second.3mf", [(1, 1, 1, 100.0, 100.0)])
    win = window()
    win.load_input(first)
    win.load_input(second)
    assert win.output_path == str(tmp_path / "second_prusa.3mf")
    assert not win.spins  # one filament in slot 1: nothing to ask


@pytest.mark.parametrize("mode", ["presets", "bambu", "none"])
def test_gtk_window_converts_once_and_opens_prusaslicer(gtk, tmp_path, mode, opened_in_prusaslicer):
    window, wait, _ = gtk
    inp = make_project(tmp_path / "in.3mf", [(1, 1, 1, 100.0, 100.0), (2, 1, 2, 50.0, 60.0)])
    ini = tmp_path / "xl.ini"
    ini.write_text(
        "printer_settings_id = Test XL\nbed_shape = 0x0,360x0,360x360,0x360\nmax_print_height = 360\n"
        "nozzle_diameter = 0.4,0.4\nretract_length = 0.8,0.8\ngcode_flavor = marlin2\n",
        encoding="utf-8",
    )
    win = window()
    win.load_input(inp)
    win.set_settings_mode(mode)
    win._printer_file_chosen(str(ini))
    assert win.printer_spec() == str(ini)
    win.convert()
    busy = win.convert_button.get_sensitive()
    win.convert()  # a second click while the first job runs
    wait(lambda: not win.running)
    log = win.log_text()
    assert "Done." in log and "ERROR" not in log, log
    assert log.count("Converting") == 1, log
    assert (busy, win.convert_button.get_sensitive()) == (False, True)
    assert os.path.exists(tmp_path / "in_prusa.3mf")
    assert opened_in_prusaslicer == [[str(tmp_path / "in_prusa.3mf")]]


def test_gtk_window_reports_a_failed_conversion(gtk, tmp_path, monkeypatch, opened_in_prusaslicer):
    window, wait, gui_gtk = gtk
    inp = make_project(tmp_path / "in.3mf", [(1, 1, 1, 100.0, 100.0)])
    win = window()
    win.load_input(inp)
    win.output_path = str(tmp_path / "missing-dir" / "out.3mf")
    win.convert()
    wait(lambda: not win.running)
    assert "ERROR" in win.log_text()
    assert win.details.get_expanded() and win.convert_button.get_sensitive()
    assert opened_in_prusaslicer == []


def test_gtk_window_rejects_bad_plates(gtk, tmp_path):
    window, _wait, _ = gtk
    inp = make_project(tmp_path / "two.3mf", [(1, 1, 1, 100.0, 100.0), (2, 2, 1, 50.0, 60.0)])
    win = window()
    win.load_input(inp)
    win.plates_row.set_text("first")
    win.convert()
    assert not win.running and win.plates_row.has_css_class("error")
