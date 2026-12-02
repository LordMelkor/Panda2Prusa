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
        ("/x/100%f", "/x/100%%f"),  # not a field code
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
    assert "TryExec=/opt/tools/panda2prusa venv/bin/panda2prusa-gui\n" in text  # a path, not an Exec line
    assert icon.read_text(encoding="utf-8").startswith("<svg")
    if shutil.which("desktop-file-validate"):
        subprocess.run(["desktop-file-validate", str(entry)], check=True)
    assert "app launcher" in capsys.readouterr().out
    assert gui_launch.main(["--uninstall-desktop"]) == 0
    assert not entry.exists() and not icon.exists()


def test_desktop_entry_round_trips_through_glib(tmp_path):
    """What launchers read back: GLib unescapes the string, then parses the arguments."""
    gi = pytest.importorskip("gi")
    gi.require_version("GLib", "2.0")
    from gi.repository import GLib

    program = '/opt/my "tools" $1/100% done\\/panda2prusa-gui'
    keyfile = GLib.KeyFile()
    text = desktop_entry.desktop_entry([program])
    keyfile.load_from_data(text, len(text.encode("utf-8")), GLib.KeyFileFlags.NONE)
    assert keyfile.get_string("Desktop Entry", "TryExec") == program
    exec_line = keyfile.get_string("Desktop Entry", "Exec").replace("%%", "<percent>")
    ok, argv = GLib.shell_parse_argv(exec_line)
    assert [a.replace("<percent>", "%") for a in argv] == [program, "%f"]


@pytest.mark.parametrize(
    "marker, tools, expected",
    [
        ("uv-receipt.toml", {"uv": "/bin/uv"},
         (["/bin/uv", "tool", "uninstall", "panda2prusa"], {"UV_TOOL_DIR": os.path.join("t", "uv")})),
        ("pipx_metadata.json", {"pipx": "/bin/pipx"},
         (["/bin/pipx", "uninstall", "panda2prusa"], {"PIPX_HOME": "t"})),
        ("uv-receipt.toml", {}, None),  # uv itself is gone: say what to do instead
        (None, {"uv": "/bin/uv"}, None),  # pip, a distribution package, a checkout
    ],
)
def test_package_uninstall_command(tmp_path, monkeypatch, marker, tools, expected):
    """The command is pinned to the tool directory holding this environment."""
    monkeypatch.chdir(tmp_path)  # relative paths resolve inside, with no links on the way
    prefix = os.path.join("t", "uv" if marker != "pipx_metadata.json" else "venvs", "panda2prusa")
    files = {os.path.join(os.path.realpath(prefix), marker)} if marker else set()
    found = desktop_entry.package_uninstall_command(prefix, files.__contains__, tools.get)
    if expected is not None:
        command, env = expected
        expected = (command, {k: os.path.realpath(v) for k, v in env.items()})
    assert found == expected


def test_uninstall_command_follows_a_link_to_the_environment(tmp_path):
    real = tmp_path / "pipx" / "venvs" / "panda2prusa"
    real.mkdir(parents=True)
    (real / "pipx_metadata.json").write_text("{}", encoding="utf-8")
    link = tmp_path / "current"
    link.symlink_to(real)
    command, env = desktop_entry.package_uninstall_command(str(link), os.path.exists, {"pipx": "/bin/pipx"}.get)
    assert command == ["/bin/pipx", "uninstall", "panda2prusa"]
    assert env == {"PIPX_HOME": os.path.realpath(tmp_path / "pipx")}


def _installed_tool(tmp_path, monkeypatch, status):
    import subprocess as sp
    import sys

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(desktop_entry, "gui_command", lambda: ["/opt/bin/panda2prusa-gui"])
    gui_launch.main(["--install-desktop"])
    prefix = tmp_path / "tools" / "panda2prusa"
    prefix.mkdir(parents=True)
    (prefix / "uv-receipt.toml").write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/uv" if name == "uv" else None)
    ran = []
    monkeypatch.setattr(sp, "call", lambda command, env: ran.append((command, env["UV_TOOL_DIR"])) or status)
    return ran, tmp_path / "applications" / (desktop_entry.APP_ID + ".desktop")


def test_uninstall_removes_the_tool_then_the_entry(tmp_path, monkeypatch, capsys):
    ran, entry = _installed_tool(tmp_path, monkeypatch, status=0)
    assert gui_launch.main(["--uninstall"]) == 0
    assert ran == [(["/usr/bin/uv", "tool", "uninstall", "panda2prusa"], str(tmp_path / "tools"))]
    assert not entry.exists()
    assert "Running: uv tool uninstall panda2prusa" in capsys.readouterr().out


def test_failed_uninstall_keeps_the_entry(tmp_path, monkeypatch, capsys):
    ran, entry = _installed_tool(tmp_path, monkeypatch, status=2)
    assert gui_launch.main(["--uninstall"]) == 2
    assert entry.exists()
    assert "still installed" in capsys.readouterr().err
