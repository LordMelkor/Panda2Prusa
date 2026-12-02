"""Which command opens a converted file in PrusaSlicer, per platform and installation."""

import pytest

from panda2prusa.prusaslicer_app import open_command

_FP = ["flatpak", "run", "--file-forwarding", "com.prusa3d.PrusaSlicer", "@@", "m.3mf", "@@"]


@pytest.mark.parametrize(
    "platform, installed, flatpak, prefer_flatpak, expected",
    [
        ("linux", {"prusa-slicer": "/usr/bin/prusa-slicer"}, False, False, ["/usr/bin/prusa-slicer", "m.3mf"]),
        ("linux", {}, True, False, _FP),
        ("linux", {"prusa-slicer": "/usr/bin/prusa-slicer"}, True, True, _FP),  # its config was the one read
        ("linux", {"prusa-slicer": "/usr/bin/prusa-slicer"}, True, False, ["/usr/bin/prusa-slicer", "m.3mf"]),
        ("linux", {}, False, False, None),
        ("darwin", {}, False, False, ["open", "-a", "PrusaSlicer", "m.3mf"]),
        ("win32", {r"C:\P\Prusa3D\PrusaSlicer\prusa-slicer.exe": r"C:\P\Prusa3D\PrusaSlicer\prusa-slicer.exe"}, False, False,
         [r"C:\P\Prusa3D\PrusaSlicer\prusa-slicer.exe", "m.3mf"]),
        ("win32", {}, False, False, None),
    ],
)
def test_open_command(platform, installed, flatpak, prefer_flatpak, expected):
    which = installed.get
    env = {"ProgramFiles": r"C:\P"}
    assert open_command(["m.3mf"], platform, which, flatpak, prefer_flatpak, env) == expected
