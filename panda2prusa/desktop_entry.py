"""Add Panda2Prusa to a Linux desktop's app launcher and "Open with" menus.

``panda2prusa-gui --install-desktop`` writes a desktop entry and icon under
``$XDG_DATA_HOME`` (``~/.local/share``); ``--uninstall-desktop`` removes them, and
``--uninstall`` removes Panda2Prusa itself when uv or pipx installed it, then them.
Nothing outside the user's data directory and that tool environment is touched. The
entry's TryExec hides it from launchers if the program is removed some other way.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from typing import Dict, List, Mapping, Optional, Tuple

APP_ID = "io.github.CupsOhJoe.Panda2Prusa"
_ICON = os.path.join(os.path.dirname(__file__), "data", APP_ID + ".svg")


def exec_quote(arg: str) -> str:
    """Quote an Exec argument as the Desktop Entry specification requires (before the
    string escaping every value gets): a literal % is %%, reserved characters quote."""
    arg = arg.replace("%", "%%")
    if arg and not any(c in arg for c in ' \t\n"\'\\><~|&;$*?#()`'):
        return arg
    escaped = arg.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$")
    return f'"{escaped}"'


def _string(value: str) -> str:
    """Escape a value of type string (Exec, TryExec) for a desktop entry."""
    value = value.replace("\\", "\\\\").replace("\n", "\\n").replace("\t", "\\t").replace("\r", "\\r")
    return "\\s" + value[1:] if value.startswith(" ") else value


def desktop_entry(command: List[str]) -> str:
    """The desktop entry text; ``command`` starts the GUI (a file argument is added)."""
    exec_line = _string(" ".join(exec_quote(a) for a in command) + " %f")
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"TryExec={_string(command[0])}\n"
        "Name=Panda2Prusa\n"
        "GenericName=3MF Converter\n"
        "Comment=Convert Bambu Studio and OrcaSlicer projects to PrusaSlicer\n"
        f"Exec={exec_line}\n"
        f"Icon={APP_ID}\n"
        "Terminal=false\n"
        "Categories=Graphics;3DGraphics;\n"
        "MimeType=model/3mf;application/vnd.ms-package.3dmanufacturing-3dmodel+xml;\n"
        "Keywords=3mf;bambu;orca;prusa;slicer;convert;\n"
        "StartupNotify=true\n"
        "StartupWMClass=Panda2prusa\n"
    )


def data_home(env: Mapping[str, str], home: str) -> str:
    value = env.get("XDG_DATA_HOME", "")
    return value if os.path.isabs(value) else os.path.join(home, ".local", "share")


def gui_command() -> List[str]:
    """How this installation starts the GUI: the panda2prusa-gui script beside this
    Python (a uv or pipx tool, a virtual environment), else the one on PATH, else the
    module. An absolute path keeps the entry working whatever PATH the launcher has."""
    local = os.path.join(os.path.dirname(sys.executable), "panda2prusa-gui")
    if os.path.isfile(local) and os.access(local, os.X_OK):
        return [local]
    found = shutil.which("panda2prusa-gui")
    if found:
        return [os.path.abspath(found)]
    return [sys.executable, "-m", "panda2prusa.gui_launch"]


def install() -> List[str]:
    """Write the desktop entry and icon; returns the files written."""
    base = data_home(os.environ, os.path.expanduser("~"))
    apps = os.path.join(base, "applications")
    icons = os.path.join(base, "icons", "hicolor", "scalable", "apps")
    os.makedirs(apps, exist_ok=True)
    os.makedirs(icons, exist_ok=True)
    entry = os.path.join(apps, APP_ID + ".desktop")
    with open(entry, "w", encoding="utf-8") as f:
        f.write(desktop_entry(gui_command()))
    icon = os.path.join(icons, APP_ID + ".svg")
    shutil.copyfile(_ICON, icon)
    _refresh(apps, os.path.join(base, "icons", "hicolor"))
    return [entry, icon]


def uninstall() -> List[str]:
    base = data_home(os.environ, os.path.expanduser("~"))
    removed = []
    for path in (
        os.path.join(base, "applications", APP_ID + ".desktop"),
        os.path.join(base, "icons", "hicolor", "scalable", "apps", APP_ID + ".svg"),
    ):
        if os.path.exists(path):
            os.remove(path)
            removed.append(path)
    _refresh(os.path.join(base, "applications"), os.path.join(base, "icons", "hicolor"))
    return removed


def _refresh(apps: str, icon_theme: str) -> None:
    """Let launchers and file managers see the change (both tools are optional)."""
    for command in (["update-desktop-database", "-q", apps], ["gtk-update-icon-cache", "-q", "-t", icon_theme]):
        if shutil.which(command[0]) and os.path.isdir(command[-1]):
            try:
                subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
            except (OSError, subprocess.SubprocessError):
                pass


def package_uninstall_command(prefix: str, exists, which) -> Optional[Tuple[List[str], Dict[str, str]]]:
    """The command, and the environment it needs, removing the tool environment at
    ``prefix`` (``sys.prefix``) if uv or pipx made it; None for any other installation.
    The environment names this tool directory, so the command cannot remove another
    installation that a different UV_TOOL_DIR or PIPX_HOME would point at."""
    prefix = os.path.realpath(prefix)  # the environment itself, not a link to it
    name = os.path.basename(prefix)
    if exists(os.path.join(prefix, "uv-receipt.toml")):
        uv = which("uv")
        return ([uv, "tool", "uninstall", name], {"UV_TOOL_DIR": os.path.dirname(prefix)}) if uv else None
    if exists(os.path.join(prefix, "pipx_metadata.json")):
        pipx = which("pipx")
        home = os.path.dirname(os.path.dirname(prefix))  # $PIPX_HOME/venvs/<name>
        return ([pipx, "uninstall", name], {"PIPX_HOME": home}) if pipx else None
    return None
