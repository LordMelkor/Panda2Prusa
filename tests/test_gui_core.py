"""The GUI logic both windows share, tested without a display."""

import os

import pytest

from panda2prusa.convert import PLATES_BEDS, PLATES_SPLIT
from panda2prusa.gui_core import (
    ConvertRequest,
    filament_summary,
    needs_mapping,
    output_after_input_change,
    parse_plates,
    run_conversion,
)
from test_plates import make_project

A, B = os.path.join("d", "a.3mf"), os.path.join("e", "b.3mf")


@pytest.mark.parametrize(
    "current, old, expected",
    [
        ("", "", os.path.join("e", "b_prusa.3mf")),  # first file
        (os.path.join("d", "a_prusa.3mf"), A, os.path.join("e", "b_prusa.3mf")),  # follows the input
        (os.path.join("x", "mine.3mf"), A, os.path.join("x", "mine.3mf")),  # the user's own choice stays
    ],
)
def test_output_follows_the_input_unless_chosen(current, old, expected):
    assert output_after_input_change(current, old, B) == expected


@pytest.mark.parametrize("text, plates", [("all", None), ("", None), (" ALL ", None), ("2", [2]), ("1, 3", [1, 3]), ("1 3", [1, 3])])
def test_parse_plates(text, plates):
    assert parse_plates(text) == plates


@pytest.mark.parametrize("text", ["one", "0", "1,-2"])
def test_parse_plates_rejects(text):
    with pytest.raises(ValueError):
        parse_plates(text)


@pytest.mark.parametrize("used, ask", [([], False), ([1], False), ([2], True), ([1, 2], True)])
def test_needs_mapping(used, ask):
    assert needs_mapping(used) is ask


@pytest.mark.parametrize(
    "settings, beds, expected",
    [
        ("presets", False, dict(settings=True, bambu_settings=False, plate_layout=PLATES_SPLIT)),
        ("bambu", True, dict(settings=True, bambu_settings=True, plate_layout=PLATES_BEDS)),
        ("none", False, dict(settings=False, bambu_settings=False, plate_layout=PLATES_SPLIT)),
    ],
)
def test_request_to_convert_arguments(settings, beds, expected):
    kwargs = ConvertRequest("in.3mf", "out.3mf", settings=settings, beds=beds).kwargs()
    assert {k: kwargs[k] for k in expected} == expected


def test_run_conversion_reports_success_and_failure(tmp_path):
    inp = make_project(tmp_path / "in.3mf", [(1, 1, 1, 100.0, 100.0)])
    ok = run_conversion(ConvertRequest(inp, str(tmp_path / "out.3mf"), settings="none"))
    assert ok.ok and ok.lines[0].startswith("Done.") and ok.outputs == [str(tmp_path / "out.3mf")]

    def broken(*_args, **_kwargs):
        raise RuntimeError("disk full")

    failed = run_conversion(ConvertRequest(inp, "x.3mf"), convert=broken)
    assert not failed.ok and failed.lines[0] == "ERROR:" and "disk full" in failed.lines[1]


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
    from panda2prusa.prusaslicer_app import open_command

    which = installed.get
    env = {"ProgramFiles": r"C:\P"}
    assert open_command(["m.3mf"], platform, which, flatpak, prefer_flatpak, env) == expected


def test_filament_summary():
    assert filament_summary(["PETG", "PLA", "PETG"]) == "2 × PETG, 1 × PLA"
    assert filament_summary([]) == "none painted or assigned"
