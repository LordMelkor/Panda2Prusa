"""Reading the desktop's colour scheme and UI font for the Tk window."""

import pytest

from panda2prusa import gui_style


@pytest.mark.parametrize(
    "value, dark",
    [("'prefer-dark'\n", True), ("'prefer-light'\n", False), ("'default'\n", False), ("", False)],
)
def test_prefers_dark(value, dark):
    assert gui_style.prefers_dark(value) is dark


@pytest.mark.parametrize(
    "value, parsed",
    [
        ("'Adwaita Sans 11'\n", ("Adwaita Sans", 11)),
        ("'Noto Sans Medium, 12'", ("Noto Sans", 12)),
        ("'Inter'", None),  # no size: Tk's default font is kept
        ("", None),
    ],
)
def test_parse_font_name(value, parsed):
    assert gui_style.parse_font_name(value) == parsed
