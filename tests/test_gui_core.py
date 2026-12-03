"""The GUI's logic, tested without a display."""

import os

import pytest

from panda2prusa import gui_core
from panda2prusa.convert import PLATES_BEDS, PLATES_SPLIT
from panda2prusa.gui_core import (
    ConvertRequest,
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


@pytest.mark.parametrize("text", ["one", "0", "1,-2", ","])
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


def test_swatches_take_colour_and_type_per_used_slot():
    colors = ["#2E7D32FF", "red", "#ECEFF1"]
    types = ["PLA", "PLA"]
    assert gui_core.swatches(colors, types, [1, 2, 3, 5]) == [
        (1, "#2E7D32", "PLA"),  # alpha dropped
        (2, None, "PLA"),  # not a hex colour
        (3, "#ECEFF1", ""),  # no type known
        (5, None, ""),  # slot beyond the file's lists
    ]


@pytest.mark.parametrize(
    "line, kind",
    [
        ("Done. 3 objects", "ok"),
        ("  note: wipe tower moved", "note"),
        ("ERROR:", "error"),
        ("Could not start PrusaSlicer.", "error"),
        ("  Written: a.3mf", None),
    ],
)
def test_line_kind(line, kind):
    assert gui_core.line_kind(line) == kind


def test_default_layout_and_progress(tmp_path):
    inp = make_project(tmp_path / "in.3mf", [(1, 1, 1, 30, 30), (2, 2, 1, 30, 30)])
    events = []
    out = str(tmp_path / "out.3mf")
    outcome = run_conversion(ConvertRequest(inp, out, progress=events.append))
    assert outcome.ok and outcome.outputs == [out]
    assert {event.phase for event in events} >= {"read", "settings", "mesh", "write", "done"}
    fractions = [event.fraction for event in events]
    assert fractions == sorted(fractions) and (fractions[0], fractions[-1]) == (0, 1)
