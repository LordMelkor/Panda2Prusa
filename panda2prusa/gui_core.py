"""The GUI's logic, with no toolkit and no display: turning the form into a
conversion, running it, and describing the result. ``gui`` is a thin Tk shell over
this, so the logic is tested without a display.
"""

from __future__ import annotations

import os
import traceback
from dataclasses import dataclass, field
from typing import Callable, List, Optional

from .progress import ProgressCallback
from .reader import BambuProject
from .convert import PLATES_BEDS, PLATES_SPLIT, ConversionResult, convert_file

SETTINGS_PRESETS = "presets"  # keep the PrusaSlicer print and filament presets
SETTINGS_BAMBU = "bambu"  # Bambu process and filament settings as project presets
SETTINGS_NONE = "none"  # geometry only


def default_output(input_path: str) -> str:
    """``model.3mf`` -> ``model_prusa.3mf``, next to the input."""
    base, _ = os.path.splitext(input_path)
    return base + "_prusa.3mf"


def output_after_input_change(current_output: str, old_input: str, new_input: str) -> str:
    """The output path once another input is loaded: follows the new input unless the
    user chose an output of their own."""
    if not current_output or (old_input and current_output == default_output(old_input)):
        return default_output(new_input)
    return current_output


def parse_plates(text: str) -> Optional[List[int]]:
    """``"all"`` or empty -> None (every plate); ``"1, 3"`` -> [1, 3]. ValueError otherwise."""
    value = text.strip().lower()
    if not value or value == "all":
        return None
    plates = [int(p) for p in value.replace(",", " ").split()]
    if not plates or any(p < 1 for p in plates):
        raise ValueError("plate numbers start at 1")
    return plates


def swatches(colors: List[str], types: List[str], used: List[int]) -> List[tuple]:
    """(slot, "#rrggbb" or None, filament type) for each used filament slot."""
    out = []
    for slot in used:
        c = colors[slot - 1] if 0 < slot <= len(colors) else ""
        color = c[:7] if c.startswith("#") and len(c) >= 7 else None
        out.append((slot, color, types[slot - 1] if 0 < slot <= len(types) else ""))
    return out


def line_kind(line: str) -> Optional[str]:
    """How the log shows a line: "ok", "note", "error" or plain (None)."""
    text = line.strip()
    if text.startswith("Done."):
        return "ok"
    if text.startswith("ERROR") or text.startswith("Could not"):
        return "error"
    if text.startswith("note:"):
        return "note"
    return None


def needs_mapping(used: List[int]) -> bool:
    """Whether to ask how filaments map to extruders: anything but one filament in slot 1."""
    return used not in ([], [1])


@dataclass
class ConvertRequest:
    input_path: str
    output_path: str
    plates: Optional[List[int]] = None
    extruder_map: Optional[dict] = None  # None: compact automatically; {}: keep Bambu's numbers
    settings: str = SETTINGS_PRESETS
    printer: str = "auto"
    beds: bool = True  # all plates in one file on separate beds
    merge_parts: bool = True  # plain coloured parts -> one painted volume
    prusa_config_dir: Optional[str] = None
    project: Optional[BambuProject] = None
    progress: Optional[ProgressCallback] = None

    def kwargs(self) -> dict:
        return dict(
            project=self.project,
            progress=self.progress,
            plates=self.plates,
            extruder_map=self.extruder_map,
            settings=self.settings != SETTINGS_NONE,
            bambu_settings=self.settings == SETTINGS_BAMBU,
            printer=self.printer,
            plate_layout=PLATES_BEDS if self.beds else PLATES_SPLIT,
            prusa_config_dir=self.prusa_config_dir,
            merge_parts=self.merge_parts,
        )


@dataclass
class Outcome:
    ok: bool
    lines: List[str]
    outputs: List[str] = field(default_factory=list)


def summary_lines(result: ConversionResult, config_shown: bool = False) -> List[str]:
    """The log text for a finished conversion. ``config_shown``: the window already
    showed which PrusaSlicer configuration it uses, so it is not repeated."""
    s = result.stats
    lines = [
        f"Done. {s.objects_written} objects, {s.volumes_written} volumes, "
        f"{s.build_items_written} build items, {s.painted_triangles} painted triangles."
    ]
    if len(result.outputs) > 1:
        lines.append("  Written: " + ", ".join(os.path.basename(p) for p in result.outputs))
    elif s.beds_used > 1:
        lines.append(f"  {s.beds_used} plates placed on PrusaSlicer beds 1-{s.beds_used}")
    if s.parts_merged:
        lines.append(f"  {s.parts_merged} coloured parts merged into multi-material painting")
    if s.extruder_map:
        lines.append("  Extruders remapped: " + ", ".join(f"{k}→{v}" for k, v in sorted(s.extruder_map.items())))
    if s.settings_written:
        lines.append(f"  Settings: {result.target_description}")
        if result.prusa_config and not config_shown:
            lines.append(f"  {result.prusa_config}")
        lines.append(f"  Printer profile: {s.printer_name} ({s.extruders} extruders)")
        lines.append(f"  Print profile:   {s.print_name}")
        for i, name in enumerate(s.filament_names, start=1):
            lines.append(f"  Extruder {i}: {name}")
        if s.custom_gcodes_written:
            lines.append(f"  Colour changes/pauses carried over: {s.custom_gcodes_written}")
        if s.layer_ranges_written:
            lines.append(f"  Layer height ranges carried over: {s.layer_ranges_written}")
        if s.text_volumes:
            lines.append(f"  Editable text parts: {s.text_volumes}")
    else:
        lines.append(f"  Settings not converted ({result.target_description})")
    lines.extend(f"  note: {w}" for w in s.warnings)
    return lines


def run_conversion(request: ConvertRequest, convert: Callable = convert_file) -> Outcome:
    """Run one conversion; never raises (a worker thread reports the outcome)."""
    try:
        result = convert(request.input_path, request.output_path, **request.kwargs())
    except Exception:
        return Outcome(False, ["ERROR:", traceback.format_exc()])
    config_shown = request.prusa_config_dir is not None  # the window pinned it at startup and said so
    return Outcome(True, summary_lines(result, config_shown), list(result.outputs))
