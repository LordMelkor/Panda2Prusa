"""Open converted files in PrusaSlicer.

``open_command`` decides the command from what is installed (pure);
``open_in_prusaslicer`` looks that up and starts PrusaSlicer detached (shell).
"""

from __future__ import annotations

import ntpath
import os
import shutil
import subprocess
import sys
from typing import Callable, List, Mapping, Optional, Sequence

from .prusa_config import FLATPAK_APP_ID

_NATIVE_NAMES = ("prusa-slicer", "PrusaSlicer")


def open_command(
    paths: Sequence[str],
    platform: str,
    which: Callable[[str], Optional[str]],
    flatpak_installed: Callable[[], bool],
    prefer_flatpak: bool = False,
    env: Optional[Mapping[str, str]] = None,
) -> Optional[List[str]]:
    """The command that opens ``paths`` in PrusaSlicer, or None if none is installed.

    On Linux both a native PrusaSlicer and the Flatpak may be installed; the one whose
    configuration the converter read (``prefer_flatpak``) is used. ``flatpak_installed``
    is asked only when the Flatpak is the choice (the check can take a while)."""
    paths, env = list(paths), env or {}
    if platform == "darwin":
        apps = ["/Applications/PrusaSlicer.app"]
        if env.get("HOME"):
            apps.append(env["HOME"] + "/Applications/PrusaSlicer.app")
        app = next((a for a in apps if which(a)), None)
        return ["open", "-a", app, *paths] if app else None
    if platform.startswith("win"):
        exe = which("prusa-slicer") or which("prusa-slicer.exe")
        if not exe:
            for base in (env.get("ProgramFiles"), env.get("ProgramW6432")):
                candidate = ntpath.join(base, "Prusa3D", "PrusaSlicer", "prusa-slicer.exe") if base else None
                if candidate and which(candidate):
                    exe = candidate
                    break
        return [exe, *paths] if exe else None
    native = next((p for p in map(which, _NATIVE_NAMES) if p), None)
    flatpak = ["flatpak", "run", "--file-forwarding", FLATPAK_APP_ID, "@@", *paths, "@@"]
    if (prefer_flatpak or not native) and flatpak_installed():
        return flatpak
    return [native, *paths] if native else None


def config_is_flatpak(config_dir: Optional[str]) -> bool:
    """Whether a PrusaSlicer configuration directory belongs to the Flatpak."""
    return bool(config_dir) and FLATPAK_APP_ID in config_dir


def _flatpak_installed() -> bool:
    if not shutil.which("flatpak"):
        return False
    try:
        return subprocess.run(
            ["flatpak", "info", FLATPAK_APP_ID], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10
        ).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _which(name: str) -> Optional[str]:
    if os.path.isabs(name):
        return name if os.path.exists(name) else None
    return shutil.which(name)


def find_command(paths: Sequence[str], prefer_flatpak: bool = False) -> Optional[List[str]]:
    return open_command(paths, sys.platform, _which, _flatpak_installed, prefer_flatpak, os.environ)


def open_in_prusaslicer(paths: Sequence[str], prefer_flatpak: bool = False) -> bool:
    """Start PrusaSlicer on ``paths``, detached so it outlives the converter. Slow
    (it may ask Flatpak, and waits for macOS's ``open``): call it off the GUI thread."""
    command = find_command(paths, prefer_flatpak)
    if not command:
        return False
    if sys.platform == "darwin":  # ``open`` returns at once and reports whether it launched
        try:
            return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=60).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False
    kwargs: dict = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if sys.platform.startswith("win"):
        kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0)
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(command, **kwargs)
    except OSError:
        return False
    return True
