"""Start the GUI, or explain why it cannot start.

Linux distributions ship Tk separately from Python, and Tk needs an X11 display
(XWayland on Wayland desktops): instead of a traceback, say what is missing and how
to get it. This module must not import tkinter at module level.
"""

from __future__ import annotations

import os
import sys
from typing import Mapping, Optional

# (os-release IDs, command installing Tk for the distribution's own Python)
_TK_PACKAGES = (
    (("arch",), "sudo pacman -S tk"),
    (("debian", "ubuntu"), "sudo apt install python3-tk"),
    (("fedora", "rhel", "centos"), "sudo dnf install python3-tkinter"),
    (("alpine",), "sudo apk add py3-tkinter"),
)

_UV_HINT = (
    "Or install Panda2Prusa with a uv-managed Python, which includes Tk but draws plain bitmap fonts:\n"
    "    uv tool install --managed-python <this repository or folder>"
)


def parse_os_release(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        k, sep, v = line.partition("=")
        if sep and k.strip() and not k.lstrip().startswith("#"):
            out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def tk_install_command(os_release: Mapping[str, str]) -> Optional[str]:
    """The package command for the distribution's Python, matched on ID then ID_LIKE."""
    ids = [os_release.get("ID", "")] + os_release.get("ID_LIKE", "").split()
    for distro in ids:
        for known, command in _TK_PACKAGES:
            if distro in known:
                return command
    return None


def tk_missing_message(error: str, os_release: Mapping[str, str], base_prefix: str, executable: str) -> str:
    lines = [f"The Panda2Prusa GUI needs Tk (tkinter), which this Python cannot load: {error}"]
    command = tk_install_command(os_release) if base_prefix == "/usr" else None
    if command:
        lines.append(f"Install it with:\n    {command}")
    elif base_prefix == "/usr":
        lines.append("Install your distribution's Tk package for Python (often python3-tk or python3-tkinter).")
    else:
        lines.append(f"This Python ({executable}) is not the system one; install Tk for it.")
    lines.append(_UV_HINT)
    lines.append("The command line converter (panda2prusa) does not need Tk.")
    return "\n".join(lines)


def no_display_message(error: str) -> str:
    return (
        f"The Panda2Prusa GUI cannot open a window: {error}\n"
        "Tk needs an X11 display. Run it inside a desktop session (on Wayland, through "
        "XWayland), or use the command line converter: panda2prusa INPUT.3mf OUTPUT.3mf"
    )


def _os_release() -> dict:
    for path in ("/etc/os-release", "/usr/lib/os-release"):
        try:
            with open(path, encoding="utf-8") as f:
                return parse_os_release(f.read())
        except OSError:
            continue
    return {}


def _desktop(action: str) -> int:
    from . import desktop_entry

    if action == "--install-desktop":
        for path in desktop_entry.install():
            print(f"Wrote {path}")
        print("Panda2Prusa is now in your app launcher and in \"Open with\" for .3mf files.")
        print("To remove it again: panda2prusa-gui --uninstall")
        return 0
    def remove_entry() -> None:
        for path in desktop_entry.uninstall():
            print(f"Removed {path}", flush=True)

    if action == "--uninstall-desktop":
        remove_entry()
        return 0
    import shutil
    import subprocess

    found = desktop_entry.package_uninstall_command(sys.prefix, os.path.exists, shutil.which)
    if found is None:
        remove_entry()
        print("Remove the panda2prusa package with the tool you installed it with (for example: "
              "uv tool uninstall panda2prusa, pipx uninstall panda2prusa or pip uninstall panda2prusa).")
        return 0
    command, pinned = found
    shown = " ".join([os.path.splitext(os.path.basename(command[0]))[0], *command[1:]])
    if sys.platform.startswith("win"):  # a running program cannot delete itself there
        print(f"Now run: {shown}")
        return 0
    print(f"Running: {shown}", flush=True)
    status = subprocess.call(command, env={**os.environ, **pinned})
    if status == 0:
        remove_entry()  # only now: a failed removal keeps the launcher working
    else:
        print("Panda2Prusa is still installed; its launcher entry was kept.", file=sys.stderr)
    return status


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else list(argv)
    if args[:1] in (["--install-desktop"], ["--uninstall-desktop"], ["--uninstall"]):
        return _desktop(args[0])
    try:
        from . import gui
    except ImportError as exc:
        if "tk" not in str(exc).lower():
            raise
        print(tk_missing_message(str(exc), _os_release(), sys.base_prefix, sys.executable), file=sys.stderr)
        return 1
    import tkinter

    try:
        return gui.main(args) or 0
    except tkinter.TclError as exc:
        if "display" not in str(exc).lower():
            raise
        print(no_display_message(str(exc)), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
