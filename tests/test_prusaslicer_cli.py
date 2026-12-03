"""End-to-end: PrusaSlicer itself must load and slice what we write.

Runs only when a PrusaSlicer console executable is available (PRUSA_SLICER_EXE, one
of the usual install locations, or the Flathub package) and sample files are present.
"""

import glob
import os
import re
import shutil
import subprocess

import pytest

from panda2prusa.convert import convert_file
from panda2prusa.prusa_config import PrusaInstall
from panda2prusa.reader import read_bambu_3mf

_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SAMPLES_DIR = os.environ.get("B2P_SAMPLES", os.path.join(_HERE, "samples"))
SAMPLES = [
    p
    for p in sorted(glob.glob(os.path.join(_SAMPLES_DIR, "*.3mf")))
    if not os.path.basename(p).startswith("out_") and not p.endswith("_prusa.3mf")
]

_CANDIDATES = [
    os.environ.get("PRUSA_SLICER_EXE", ""),
    r"C:\Program Files\Prusa3D\PrusaSlicer\prusa-slicer-console.exe",
    r"D:\Program Files\Prusa3D\PrusaSlicer\prusa-slicer-console.exe",
    "/Applications/Original Prusa Drivers/PrusaSlicer.app/Contents/MacOS/PrusaSlicer",
    shutil.which("prusa-slicer") or "",
    shutil.which("prusa-slicer-console") or "",
]
EXE = next((c for c in _CANDIDATES if c and os.path.isfile(c)), None)
FLATPAK_APP = "com.prusa3d.PrusaSlicer"


def _flatpak_installed() -> bool:
    if EXE or not shutil.which("flatpak"):
        return False
    return subprocess.run(["flatpak", "info", FLATPAK_APP], capture_output=True).returncode == 0


FLATPAK = _flatpak_installed()

pytestmark = [
    pytest.mark.skipif(EXE is None and not FLATPAK, reason="PrusaSlicer executable not found"),
    pytest.mark.real_prusaslicer,
]


@pytest.fixture(params=SAMPLES, ids=[os.path.basename(p) for p in SAMPLES])
def sample(request):
    if not SAMPLES:
        pytest.skip("no sample .3mf files available")
    project = read_bambu_3mf(request.param)
    if not project.has_settings:
        pytest.skip("sample has no project_settings.config")
    return request.param


def _command(tmp_path):
    # The Flatpak has a separate /tmp unless granted access to this test directory.
    return [EXE] if EXE else ["flatpak", "run", f"--filesystem={tmp_path}", "--command=prusa-slicer", FLATPAK_APP]


def _slice(three_mf: str, tmp_path) -> str:
    ini = tmp_path / "ascii.ini"
    ini.write_text("binary_gcode = 0\n", encoding="utf-8")
    gcode = tmp_path / (os.path.basename(three_mf) + ".gcode")
    proc = subprocess.run(
        [*_command(tmp_path), "--export-gcode", "--load", str(ini), "--output", str(gcode), three_mf],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
    assert gcode.exists()
    return gcode.read_text(encoding="utf-8", errors="replace")


def _footer(gcode: str, key: str):
    m = re.search(rf"^; {re.escape(key)} = (.*)$", gcode, re.M)
    return m.group(1) if m else None


@pytest.mark.parametrize("printer, bambu_settings", [("auto", False), ("auto", True), ("bambu", True)])
def test_prusaslicer_slices_converted_project(sample, tmp_path, printer, bambu_settings):
    if printer == "auto" and PrusaInstall.find() is None:
        pytest.skip("no PrusaSlicer configuration to take the printer from")
    out = tmp_path / "converted.3mf"
    result = convert_file(sample, str(out), printer=printer, bambu_settings=bambu_settings, plate_layout="split")
    assert result.stats.settings_written
    project = read_bambu_3mf(sample)
    assert len(result.outputs) == max(1, len(project.plate_ids))
    # A plate larger than the printer's bed cannot be sliced; slice every other output.
    too_big = [w for w in result.stats.warnings if "larger than the printer's" in w]
    big_plates = {m.group(1) for w in too_big for m in [re.match(r"plate (\d+) ", w)] if m}
    sliceable = [
        path
        for path in result.outputs
        if not (len(result.outputs) == 1 and too_big)
        and not any(path.endswith(f"_plate{n}.3mf") for n in big_plates)
    ]
    if not sliceable:
        pytest.skip("cannot slice on this printer: " + too_big[0])
    gcode = ""
    for path in sliceable:
        gcode = _slice(path, tmp_path)
    if bambu_settings:
        assert _footer(gcode, "layer_height") == project.config.scalar("layer_height")
    else:
        # the user's own print preset is kept, Bambu's layer height is not applied
        base = PrusaInstall.find().preset("print", result.stats.print_name)
        assert base is not None
        assert _footer(gcode, "layer_height") == base.get("layer_height")
    assert _footer(gcode, "print_settings_id") == result.stats.print_name
    assert _footer(gcode, "printer_settings_id") == result.stats.printer_name
    colours = (_footer(gcode, "filament_colour") or "").split(";")
    assert len(colours) == result.stats.extruders
    if printer == "auto":
        # the printer profile is the user's own, not a translation of Bambu's
        inst = PrusaInstall.find()
        own = inst.preset("printer", inst.selected("printer"))
        assert _footer(gcode, "bed_shape") == own.get("bed_shape")
        assert _footer(gcode, "start_gcode") == own.get("start_gcode")
    else:
        bed = project.config.raw_value("printable_area")
        if isinstance(bed, list) and bed:
            assert _footer(gcode, "bed_shape") == ",".join(bed)


def test_prusaslicer_roundtrips_custom_gcode_on_four_beds(tmp_path):
    import zipfile
    from lxml import etree as ET
    from panda2prusa.writer import CUSTOM_GCODE_FILE
    from test_plates import make_project

    src = make_project(tmp_path / "four.3mf", [(i, i, 1, 50, 50) for i in range(1, 5)])
    with zipfile.ZipFile(src, "a") as archive:
        events = "".join(f'<plate><plate_info id="{i}"/><layer top_z="{i}" type="4" '
                         f'extra="M117 Bed {i}"/></plate>' for i in range(1, 5))
        archive.writestr("Metadata/custom_gcode_per_layer.xml", f"<custom_gcodes>{events}</custom_gcodes>")
    converted = tmp_path / "converted.3mf"
    result = convert_file(src, str(converted), printer="bambu")
    assert result.outputs == [str(converted)]
    saved = tmp_path / "saved.3mf"
    subprocess.run([*_command(tmp_path), "--dont-arrange", "--export-3mf", "--output", str(saved), str(converted)],
                   check=True, capture_output=True, timeout=60)
    with zipfile.ZipFile(saved) as archive:
        blocks = archive.read(CUSTOM_GCODE_FILE).split(b"?>", 1)[1]
    beds = ET.fromstring(b"<beds>" + blocks + b"</beds>")
    assert [(int(b.get("bed_idx")), b.find("code").get("extra")) for b in beds] == [
        (i, f"M117 Bed {i + 1}") for i in range(4)
    ]
