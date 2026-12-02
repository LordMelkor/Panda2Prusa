"""panda2prusa-gui explains a missing Tk or display instead of crashing with a traceback."""

import sys

import pytest

from panda2prusa import gui_launch
from panda2prusa.gui_launch import parse_os_release, tk_missing_message

ARCH_DERIVATIVE = parse_os_release('NAME="EndeavourOS"\nID=endeavouros\nID_LIKE=arch\n')
UBUNTU = parse_os_release('ID=ubuntu\nID_LIKE=debian\n')
FEDORA = parse_os_release('ID="fedora"\n')
UNKNOWN = parse_os_release("ID=someos\n")


@pytest.mark.parametrize(
    "os_release, base_prefix, expected, unexpected",
    [
        (ARCH_DERIVATIVE, "/usr", "sudo pacman -S tk", "not the system one"),
        (UBUNTU, "/usr", "sudo apt install python3-tk", "not the system one"),
        (FEDORA, "/usr", "sudo dnf install python3-tkinter", "not the system one"),
        (UNKNOWN, "/usr", "distribution's Tk package", "sudo "),
        # a pyenv/uv/conda Python is not fixed by the distribution's package
        (ARCH_DERIVATIVE, "/opt/py", "not the system one", "pacman"),
    ],
)
def test_tk_missing_message(os_release, base_prefix, expected, unexpected):
    msg = tk_missing_message("No module named '_tkinter'", os_release, base_prefix, "/x/python3")
    assert expected in msg
    assert unexpected not in msg
    assert "uv tool install --managed-python" in msg


def test_gui_without_tk_prints_advice(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "tkinter", None)  # what a Python built without Tk does
    monkeypatch.delitem(sys.modules, "panda2prusa.gui", raising=False)
    monkeypatch.delattr("panda2prusa.gui", raising=False)
    assert gui_launch.main([]) == 1
    assert "needs Tk" in capsys.readouterr().err


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="X11 display only matters on Linux")
def test_gui_without_display_prints_advice(monkeypatch, capsys):
    pytest.importorskip("tkinter", exc_type=ImportError)
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert gui_launch.main([]) == 1
    assert "X11 display" in capsys.readouterr().err


@pytest.mark.parametrize(
    "output, expected",
    [
        ("3.14\n/usr/lib/python3.14/site-packages\n", "/usr/lib/python3.14/site-packages"),
        ("3.12\n/usr/lib/python3/dist-packages\n", None),  # another Python version: its bindings do not load
        ("", None),
    ],
)
def test_parse_gi_probe(output, expected):
    assert gui_launch.parse_gi_probe(output, (3, 14, 0)) == expected


@pytest.mark.parametrize(
    "platform, forced, gtk_error, frontend",
    [
        ("linux", "", None, "gtk"),
        ("linux", "", "PyGObject is not installed", "tk"),
        ("linux", "tk", None, "tk"),
        ("freebsd14", "", None, "gtk"),
        ("win32", "gtk", None, "tk"),
        ("darwin", "", None, "tk"),
    ],
)
def test_choose_frontend(platform, forced, gtk_error, frontend):
    assert gui_launch.choose_frontend(platform, forced, gtk_error) == frontend
