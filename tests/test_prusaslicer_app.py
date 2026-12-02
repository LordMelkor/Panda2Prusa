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
        ("darwin", {}, False, False, ["open", "-a", "PrusaSlicer", "m.3mf"]),  # Launch Services finds it
        ("win32", {r"C:\P\Prusa3D\PrusaSlicer\prusa-slicer.exe": r"C:\P\Prusa3D\PrusaSlicer\prusa-slicer.exe"}, False, False,
         [r"C:\P\Prusa3D\PrusaSlicer\prusa-slicer.exe", "m.3mf"]),
        ("win32", {}, False, False, None),
    ],
)
def test_open_command(platform, installed, flatpak, prefer_flatpak, expected):
    which = installed.get
    env = {"ProgramFiles": r"C:\P"}
    assert open_command(["m.3mf"], platform, which, lambda: flatpak, prefer_flatpak, env) == expected


def test_flatpak_is_not_asked_about_when_the_native_one_is_used():
    def slow_probe():
        raise AssertionError("flatpak info runs only when the Flatpak is the choice")

    assert open_command(["m.3mf"], "linux", {"prusa-slicer": "/usr/bin/prusa-slicer"}.get, slow_probe) == [
        "/usr/bin/prusa-slicer", "m.3mf"
    ]


@pytest.mark.real_launcher
@pytest.mark.parametrize("fails", [False, True])
def test_launch_starts_prusaslicer_detached(monkeypatch, fails):
    from panda2prusa import prusaslicer_app

    started = []

    def popen(command, **kwargs):
        if fails:
            raise OSError("no such file")
        started.append((command, kwargs))

    monkeypatch.setattr(prusaslicer_app.sys, "platform", "linux")
    monkeypatch.setattr(prusaslicer_app, "_which", {"prusa-slicer": "/usr/bin/prusa-slicer"}.get)
    monkeypatch.setattr(prusaslicer_app.subprocess, "Popen", popen)
    path = "/home/u/My Models/desk organizer_prusa.3mf"
    assert prusaslicer_app.launch(prusaslicer_app.find_command([path])) is not fails
    if not fails:
        [(command, kwargs)] = started
        assert command == ["/usr/bin/prusa-slicer", path]  # one argument, spaces and all
        assert kwargs["start_new_session"] and kwargs["stdin"] is prusaslicer_app.subprocess.DEVNULL


@pytest.mark.real_launcher
@pytest.mark.parametrize("status, opened", [(0, True), (1, False)])
def test_macos_reports_whether_open_found_the_app(monkeypatch, status, opened):
    from panda2prusa import prusaslicer_app

    monkeypatch.setattr(prusaslicer_app.sys, "platform", "darwin")
    monkeypatch.setattr(prusaslicer_app.subprocess, "run", lambda *a, **kw: prusaslicer_app.subprocess.CompletedProcess(a, status))
    assert prusaslicer_app.launch(["open", "-a", "PrusaSlicer", "m.3mf"]) is opened


@pytest.mark.real_launcher
def test_nothing_to_launch():
    from panda2prusa import prusaslicer_app

    assert prusaslicer_app.launch(None) is False
