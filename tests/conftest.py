"""Keep the suite independent of the PrusaSlicer installed on the machine running it.

Conversion code auto-detects a PrusaSlicer configuration directory from the
environment and the home directory. Without isolation, tests that call
``convert_file``/``resolve_target`` without an explicit config dir would read the
developer's own presets and pass or fail depending on whose machine they run on.

Tests marked ``real_prusaslicer`` (the end-to-end slicing test) opt out on purpose.

The GUIs can open PrusaSlicer after a conversion; no test may start the real one, so
the launcher is replaced by a recorder (the ``opened_in_prusaslicer`` fixture).
"""

import pytest

_DISCOVERY_ENV = ("PRUSA_SLICER_CONFIG_DIR", "APPDATA", "XDG_CONFIG_HOME")


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "real_prusaslicer: uses the PrusaSlicer installation of the machine running the tests"
    )


@pytest.fixture(autouse=True)
def _no_installed_prusaslicer(request, tmp_path_factory, monkeypatch):
    if request.node.get_closest_marker("real_prusaslicer"):
        return
    home = str(tmp_path_factory.mktemp("home"))
    monkeypatch.setenv("HOME", home)
    monkeypatch.setenv("USERPROFILE", home)  # what expanduser("~") reads on Windows
    for name in _DISCOVERY_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _tk_window_from_the_launcher(monkeypatch):
    """gui_launch.main() opens the Tk window in tests; the GTK window has its own tests."""
    monkeypatch.setenv("PANDA2PRUSA_GUI", "tk")


@pytest.fixture(autouse=True)
def opened_in_prusaslicer(monkeypatch):
    """Files the code under test asked PrusaSlicer to open, instead of opening them."""
    from panda2prusa import prusaslicer_app

    opened = []
    monkeypatch.setattr(prusaslicer_app, "find_command", lambda paths, prefer_flatpak=False: ["prusa-slicer", *paths])

    def record(paths, prefer_flatpak=False):
        opened.append(list(paths))
        return True

    monkeypatch.setattr(prusaslicer_app, "open_in_prusaslicer", record)
    return opened
