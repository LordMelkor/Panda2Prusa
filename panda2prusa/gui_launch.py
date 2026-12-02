"""Start the GUI, or explain why it cannot start.

On Linux the GTK 4 / libadwaita window (``gui_gtk``) is used when the system has
it; elsewhere, or without it, the Tk window (``gui``). Linux distributions ship Tk
separately from Python, and Tk needs an X11 display (XWayland on Wayland desktops):
instead of a traceback, say what is missing and how to get it. This module must not
import tkinter or gi at module level.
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
    "Or install Panda2Prusa with a uv-managed Python, which includes Tk:\n"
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


GUI_ENV = "PANDA2PRUSA_GUI"  # "gtk" or "tk" forces a front end
_MIN_ADW = (1, 2)  # Debian 12
_MIN_GTK = (4, 6)
_GI_PROBE = "import gi, os, sys; print('%d.%d' % sys.version_info[:2]); print(os.path.dirname(os.path.dirname(gi.__file__)))"


def parse_gi_probe(output: str, version: tuple) -> Optional[str]:
    """The directory holding the system Python's ``gi`` package, if that Python has the
    same major.minor version as this one (compiled bindings need a matching ABI)."""
    lines = output.strip().splitlines()
    if len(lines) != 2 or lines[0] != "%d.%d" % tuple(version[:2]) or not lines[1].strip():
        return None
    return lines[1].strip()


def choose_frontend(platform: str, forced: str, gtk_error: Optional[str]) -> str:
    """"gtk" or "tk". GTK is for Linux and other free desktops when its bindings load."""
    if forced == "tk" or platform.startswith(("win", "darwin")):
        return "tk"
    return "gtk" if gtk_error is None else "tk"


def _system_gi_dir() -> Optional[str]:
    import subprocess

    for python in ("/usr/bin/python3", "/usr/local/bin/python3"):
        if not os.path.exists(python):  # may be this venv's own base: it still sees its site-packages
            continue
        try:
            out = subprocess.run([python, "-c", _GI_PROBE], capture_output=True, text=True, timeout=15).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        found = parse_gi_probe(out, sys.version_info)
        if found:
            return found
    return None


def load_gtk() -> Optional[str]:
    """Make GTK 4 and libadwaita importable. None on success, else why not. A tool
    environment (uv, pipx) does not see the system's PyGObject, so the system Python's
    copy is used when its version matches."""
    added = None
    try:
        try:
            import gi  # noqa: F401
        except ImportError:
            added = _system_gi_dir()
            if not added:
                return (
                    "this Python (%d.%d) cannot use GTK: install PyGObject (python-gobject or python3-gi), "
                    "or install Panda2Prusa with the system's Python" % sys.version_info[:2]
                )
            sys.path.append(added)
            import gi  # noqa: F401
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gtk

        if (Gtk.get_major_version(), Gtk.get_minor_version()) < _MIN_GTK:
            raise ImportError(f"GTK {Gtk.get_major_version()}.{Gtk.get_minor_version()} is older than 4.6")
        if (Adw.get_major_version(), Adw.get_minor_version()) < _MIN_ADW:
            raise ImportError(f"libadwaita {Adw.get_major_version()}.{Adw.get_minor_version()} is older than 1.2")
        return None
    except (ImportError, ValueError) as exc:
        if added and added in sys.path:
            sys.path.remove(added)
        return str(exc) or exc.__class__.__name__


def _desktop(action: str) -> int:
    from . import desktop_entry

    if action == "--install-desktop":
        for path in desktop_entry.install():
            print(f"Wrote {path}")
        print("Panda2Prusa is now in your app launcher and in \"Open with\" for .3mf files.")
        print("To remove it again: panda2prusa-gui --uninstall")
        return 0
    for path in desktop_entry.uninstall():
        print(f"Removed {path}", flush=True)
    if action == "--uninstall-desktop":
        return 0
    import shutil
    import subprocess

    command = desktop_entry.package_uninstall_command(sys.prefix, os.path.exists, shutil.which)
    if command is None:
        print("Remove the panda2prusa package with the tool you installed it with (for example: "
              "uv tool uninstall panda2prusa, pipx uninstall panda2prusa or pip uninstall panda2prusa).")
        return 0
    shown = " ".join([os.path.splitext(os.path.basename(command[0]))[0], *command[1:]])
    if sys.platform.startswith("win"):  # a running program cannot delete itself there
        print(f"Now run: {shown}")
        return 0
    print(f"Running: {shown}", flush=True)
    return subprocess.call(command)


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else list(argv)
    if args[:1] in (["--install-desktop"], ["--uninstall-desktop"], ["--uninstall"]):
        return _desktop(args[0])
    forced = os.environ.get(GUI_ENV, "").strip().lower()
    if not sys.platform.startswith(("win", "darwin")) and forced != "tk":
        gtk_error = load_gtk()
        if choose_frontend(sys.platform, forced, gtk_error) == "gtk":
            from . import gui_gtk

            return gui_gtk.main(args)
        if forced == "gtk":
            print(f"The GTK window cannot start: {gtk_error}", file=sys.stderr)
            return 1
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
