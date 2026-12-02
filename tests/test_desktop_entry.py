"""The desktop entry that puts Panda2Prusa in app launchers and "Open with" menus."""

import os
import shutil
import subprocess

import pytest

from panda2prusa import desktop_entry, gui_launch

_HERE = os.path.dirname(os.path.abspath(__file__))
_SHIPPED = os.path.join(_HERE, "..", "packaging", "linux", desktop_entry.APP_ID + ".desktop")


@pytest.mark.parametrize(
    "arg, quoted",
    [
        ("/usr/bin/panda2prusa-gui", "/usr/bin/panda2prusa-gui"),
        ("/home/a b/bin/gui", '"/home/a b/bin/gui"'),
        ('/x/"q"', '"/x/\\"q\\""'),
        ("/x/$HOME", '"/x/\\$HOME"'),
    ],
)
def test_exec_quote(arg, quoted):
    assert desktop_entry.exec_quote(arg) == quoted


def test_shipped_entry_is_the_generated_one():
    with open(_SHIPPED, encoding="utf-8") as f:
        assert f.read() == desktop_entry.desktop_entry(["panda2prusa-gui"])


def test_install_and_uninstall(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    command = ["/opt/tools/panda2prusa venv/bin/panda2prusa-gui"]
    monkeypatch.setattr(desktop_entry, "gui_command", lambda: command)
    assert gui_launch.main(["--install-desktop"]) == 0
    entry = tmp_path / "applications" / (desktop_entry.APP_ID + ".desktop")
    icon = tmp_path / "icons" / "hicolor" / "scalable" / "apps" / (desktop_entry.APP_ID + ".svg")
    text = entry.read_text(encoding="utf-8")
    assert 'Exec="/opt/tools/panda2prusa venv/bin/panda2prusa-gui" %f' in text
    assert 'TryExec="/opt/tools/panda2prusa venv/bin/panda2prusa-gui"' in text
    assert icon.read_text(encoding="utf-8").startswith("<svg")
    if shutil.which("desktop-file-validate"):
        subprocess.run(["desktop-file-validate", str(entry)], check=True)
    assert "app launcher" in capsys.readouterr().out
    assert gui_launch.main(["--uninstall-desktop"]) == 0
    assert not entry.exists() and not icon.exists()


@pytest.mark.parametrize(
    "marker, tools, expected",
    [
        ("uv-receipt.toml", {"uv": "/bin/uv"}, ["/bin/uv", "tool", "uninstall", "panda2prusa"]),
        ("pipx_metadata.json", {"pipx": "/bin/pipx"}, ["/bin/pipx", "uninstall", "panda2prusa"]),
        ("uv-receipt.toml", {}, None),  # uv itself is gone: say what to do instead
        (None, {"uv": "/bin/uv"}, None),  # pip, a distribution package, a checkout
    ],
)
def test_package_uninstall_command(marker, tools, expected):
    prefix = os.path.join("venvs", "panda2prusa")
    files = {os.path.join(prefix, marker)} if marker else set()
    assert desktop_entry.package_uninstall_command(prefix, files.__contains__, tools.get) == expected


def test_uninstall_removes_the_entry_then_the_tool(tmp_path, monkeypatch, capsys):
    import subprocess as sp
    import sys

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(desktop_entry, "gui_command", lambda: ["/opt/bin/panda2prusa-gui"])
    gui_launch.main(["--install-desktop"])
    prefix = tmp_path / "tool"
    prefix.mkdir()
    (prefix / "uv-receipt.toml").write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/uv" if name == "uv" else None)
    ran = []
    monkeypatch.setattr(sp, "call", lambda command: ran.append(command) or 0)
    assert gui_launch.main(["--uninstall"]) == 0
    assert not (tmp_path / "applications" / (desktop_entry.APP_ID + ".desktop")).exists()
    assert ran == [["/usr/bin/uv", "tool", "uninstall", "panda2prusa"]]
    assert "Running: uv tool uninstall panda2prusa" in capsys.readouterr().out
