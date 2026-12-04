# Panda2Prusa 🐼

**Bambu Studio → PrusaSlicer, nothing lost in translation.**

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Downloads](https://img.shields.io/github/downloads/CupsOhJoe/Panda2Prusa/total?label=downloads)](https://github.com/CupsOhJoe/Panda2Prusa/releases)
[![Stars](https://img.shields.io/github/stars/CupsOhJoe/Panda2Prusa?style=flat&label=stars)](https://github.com/CupsOhJoe/Panda2Prusa/stargazers)
[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-support-ffdd00?logo=buymeacoffee&logoColor=black)](https://www.buymeacoffee.com/cupsohjoe)
[![Linux](https://github.com/LordMelkor/Panda2Prusa/actions/workflows/linux.yml/badge.svg?branch=linux-port)](https://github.com/LordMelkor/Panda2Prusa/actions/workflows/linux.yml)

> [!NOTE]
> **This is a Linux port of [CupsOhJoe/Panda2Prusa](https://github.com/CupsOhJoe/Panda2Prusa).**
> The converter itself is unchanged; the port makes it find your PrusaSlicer and start its
> GUI on Linux without extra steps. See [The Linux port](#the-linux-port) for what changed
> and why. The `main` branch mirrors upstream; the port lives on `linux-port`.

Convert **Bambu Studio / OrcaSlicer** `.3mf` project files into **PrusaSlicer 2.9+**
`.3mf` project files. The converted file opens in PrusaSlicer on your own printer with
your own print and filament presets, the model's parts on the right tools in the right
colours, painting and editable text intact. If you want the Bambu process and filament
settings as well, one option brings them along as project presets.

## What carries over

**Geometry**

- **Real per-object transforms** (position, rotation, scale) — composed correctly from the
  build items and component references, not a hardcoded matrix.
- **Component / assembly structure** — Bambu splits geometry across `3D/Objects/object_N.model`
  and references them via the 3MF *production extension*; these are resolved and flattened into
  a single PrusaSlicer-style `3D/3dmodel.model`.
- **Part types and per-part extruders** — Bambu parts become PrusaSlicer volumes with
  `firstid`/`lastid` ranges (the only form PrusaSlicer keeps per-part extruders in);
  modifiers, negative volumes, support enforcers and blockers keep their type.
- **Text stays editable** — a Bambu Studio text part becomes a PrusaSlicer text volume
  (the *Emboss* tool): text, font, size, bold/italic, depth and surface mode carry over, so
  you can change the wording in PrusaSlicer. Each part also keeps its own transform
  (PrusaSlicer's volume matrix), so the text is re-created in its own plane. The font has
  to be installed on the PrusaSlicer PC; otherwise PrusaSlicer offers a substitute when the
  text is edited. Text wrapped around a curved surface comes back as PrusaSlicer's
  projected surface text once edited.
- **Painting** — colour (`paint_color` → `mmu_segmentation`), support and seam painting,
  fuzzy skin painting. The TriangleSelector bitstream is shared between the two slicers
  and is transcoded when extruders are renumbered.
- **Objects made of coloured parts** — Bambu Studio often colours a model as a stack of
  overlapping parts, one per colour, each running through the full height. By default
  such an object becomes one PrusaSlicer object painted on its outside, the way
  PrusaSlicer's multi-material painting works: the faces show the same colours, and the
  inner layers print mostly in the edge colour, with fewer tool changes. Keep the parts
  (`--keep-parts`, or clear the option in the GUI) when a filament is translucent: the
  inside of a painted object would show through.
- **Filament → extruder mapping** — Bambu AMS slots are sparse (a two-color print may use
  slots 1 and 3); the converter asks how to map them (or auto-compacts to extruders 1..K)
  so the model prints on a 2-tool/5-tool Prusa. Paint data, per-part extruders, purge
  volumes and colour changes are all re-encoded to match.
- **Multiple plates** — one PrusaSlicer 2.9+ project holds up to nine occupied beds.
  Each bed keeps its objects, wipe tower position, colour changes and pauses.
  `--split-plates` writes a separate project for each plate.

**Settings** — by default, yours

- **Your PrusaSlicer presets stay as they are.** The output selects the printer, print
  preset and filament presets currently selected in your PrusaSlicer, written exactly as
  installed, so nothing shows up as modified or as a project copy. What to print with is
  your call.
- **Colours** — the Bambu filament colours are applied as tool colours on the mapped
  extruders, so the 3D view shows the model as designed (`--keep-tool-colours` to opt out;
  the printer preset then shows as modified only because of the colours).
- **Per-object and per-part settings** (e.g. a part with more walls or a different infill)
  become PrusaSlicer object/volume settings, since they are part of the model.
- **Layer height ranges**, **variable layer height profiles**, **per-layer colour changes
  and pauses**, and the **wipe tower position** (moved forward if PrusaSlicer's tower would
  not fit on the bed there).

**Settings** — with `--bambu-settings` (GUI: *Use the Bambu process and filament settings*)

- **Print settings** from `Metadata/project_settings.config`: layer heights, walls, shells,
  infill density/pattern, supports (normal or tree, auto or painted, angles, interfaces,
  distances), brim/skirt, seam and scarf seams, ironing, fuzzy skin, speeds and
  accelerations including overhang slowdown, extrusion widths, compensation, arc fitting,
  Arachne options, prime tower width. Written as a project print preset named after the file.
- **Filament settings** per extruder: type, colour, temperatures (bed temperature follows
  the plate type chosen in Bambu Studio), flow ratio, max volumetric speed, cooling rules,
  shrinkage compensation, abrasive flag, retraction overrides. Written as project
  filament presets; your selected presets fill in what Bambu Studio has no setting for,
  and supply the filament start/end G-code (Bambu's is written for Bambu printers).
- **Kept from your PrusaSlicer presets** on a Prusa printer even in this mode: ooze
  prevention and standby temperature (the XL parks its tools cold), and each filament's
  max volumetric speed is capped at your filament preset's value, which is the speed the
  wipe tower purges at. The cap is noted in the log when it applies.

Every value is checked against PrusaSlicer's option schema before it is written, so the
project loads without "unknown value" substitutions.

## Which printer does the output use?

A PrusaSlicer project always carries a printer profile. Panda2Prusa does not translate the
Bambu machine settings onto your Prusa by default — that would give you a 256 mm bed and
Bambu start G-code. Instead:

| `--printer` | What you get |
|---|---|
| `auto` (default) | The printer currently selected in your installed PrusaSlicer, copied exactly, so it opens cleanly selected. Your currently selected print and filament presets are kept as well (or, with `--bambu-settings`, serve as the base for anything Bambu Studio has no setting for). |
| `"Original Prusa XL - 5T Input Shaper 0.4 nozzle"` | Any installed preset by name — see `--list-printers`. |
| `path\to\profile.ini` or `project.3mf` | A config exported from PrusaSlicer (*File → Export → Export Config*) or a PrusaSlicer project to take the printer from. |
| `bambu` | Keep the Bambu Lab printer as-is: its bed, height, limits and retraction, all filaments through one nozzle (PrusaSlicer models the AMS as an MMU with a purge tower), generic start/end G-code. Only for PCs **without** PrusaSlicer, to preview and then switch to the real printer after opening. On a PC with PrusaSlicer this is the wrong choice: the file will not print correctly on a Prusa as-is, and the GUI asks before using it. |

With `--bambu-settings` the Bambu process and filaments show up as project presets named
after the file, e.g. `sign.3mf (0.20mm Standard @BBL P2S)` and `sign.3mf (Bambu PLA Basic)`,
so your installed presets are never modified. In both modes mapped tools get the Bambu
filament colour as their tool colour so the 3D view matches (`--keep-tool-colours` to opt out).

## Install

### Linux

You need [uv](https://docs.astral.sh/uv/) and your distribution's Tk package.

1. Install Tk for the system Python:
   - Arch and its derivatives: `sudo pacman -S tk`
   - Debian and Ubuntu: `sudo apt install python3-tk`
   - Fedora: `sudo dnf install python3-tkinter`
2. Install Panda2Prusa with the system Python:
   ```
   uv tool install --python /usr/bin/python3 git+https://github.com/LordMelkor/Panda2Prusa
   ```
3. Add Panda2Prusa to the application launcher:
   ```
   panda2prusa-gui --install-desktop
   ```
4. Start Panda2Prusa from the application launcher.

Note: You can also open a `.3mf` file with Panda2Prusa from your file manager.

Note: Use the system Python. Its Tk draws smooth, anti-aliased text in your desktop
font, and the window follows your light or dark theme. The Tk inside uv's own Python
builds can show only one bitmap font.

Note: If your distribution has no Tk package, install with uv's own Python:
`uv tool install --managed-python git+https://github.com/LordMelkor/Panda2Prusa`.
The window then works, but with plain bitmap fonts.

The command line, `panda2prusa`, works with any Python from 3.9 up and does not need Tk.
`pipx install git+https://github.com/LordMelkor/Panda2Prusa` also works.

To remove Panda2Prusa:

1. Run `panda2prusa-gui --uninstall`.

Note: This command runs `uv tool uninstall panda2prusa` (or `pipx uninstall panda2prusa`).
When that succeeds, it removes the launcher entry and the icon; if it fails, they stay so
you can try again. Panda2Prusa keeps no
settings of its own and does not change your PrusaSlicer configuration, so nothing
stays behind. To remove only the launcher entry, run `panda2prusa-gui --uninstall-desktop`.
The Tk package stays installed; other programs can use it.

### Windows

Download `Panda2Prusa.exe` from the
[releases page](https://github.com/CupsOhJoe/Panda2Prusa/releases) and double-click it.
No Python needed.

### From source

Python 3.9 or newer. On Windows and macOS, `tkinter` comes with the standard Python
installer; on Linux, install Tk as shown above.

```
pip install -r requirements.txt
python -m panda2prusa.gui_launch   # the GUI
python -m panda2prusa --help       # the command line
```

Run the converter on the PC where PrusaSlicer is installed: it reads your installed
PrusaSlicer presets to pick the printer and fill in settings Bambu Studio does not have.

## Using the GUI

![The Panda2Prusa window](docs/gui.png)

On Linux the window follows the desktop's light or dark scheme and UI font; on Windows
and macOS it uses the native look.

1. **Bambu / Orca .3mf** — *Browse…* (Ctrl+O) to the file, or open it with Panda2Prusa
   from your file manager. *Filaments* then shows the colours and types the file uses,
   and the log shows which slicer wrote it, its plates and the Bambu printer and
   process names.
2. **Save as** — filled in as `<name>_prusa.3mf`, and kept in step when you load another
   input, unless you chose an output yourself.
3. **Printer profile** — *Auto* (the printer currently selected in PrusaSlicer,
   recommended), any installed printer preset, *Bambu Lab printer as-is* (only for a PC
   without PrusaSlicer), or *Browse…* for an exported `.ini` or a PrusaSlicer `.3mf` to
   take the printer from.
4. **Settings** — *Keep my PrusaSlicer print and filament presets* (default: only the
   colours, extruders, painting, text, per-part settings and colour changes come over),
   *Use the Bambu process and filament settings* (they become project presets), or
   *Geometry only*.
5. **Plates** — `all`, or plate numbers such as `1` or `1,2`. Each selected plate gets
   its own bed. Select *Save each plate as a separate file* for individual projects.
   For a file with objects made of coloured parts, *Paint the outside of objects made of
   coloured parts* appears, selected (see **Objects made of coloured parts** above).
6. **Open in PrusaSlicer when done** — starts PrusaSlicer on the result (the native one
   or the Flatpak, whichever the converter read its presets from).
7. **Convert** (Ctrl+Enter). If the file uses more than one filament, a **Filament
   mapping** dialog lists each Bambu filament with its colour and the Prusa extruder it
   should print on. The extruders are prefilled so the used filaments become extruders
   1, 2, 3, …; change them to match the filaments loaded in your printer. *Keep original
   numbers* keeps the Bambu slot numbers as they are.
8. While it works, a progress bar shows the current step, the percentage and the elapsed
   time. The log then reports the output files, the extruder mapping, the printer, print
   and filament presets used, how many colour changes, layer ranges and editable text
   parts were carried over, and notes (highlighted) about anything that had no
   PrusaSlicer equivalent.

Nothing you choose in the window is saved, and none of it locks anything in: the
converted file is an ordinary PrusaSlicer project, so change printer, presets and any
setting in PrusaSlicer as you would for any other project.

## Command line

```
python -m panda2prusa [options] input.3mf output.3mf
```

| Option | What it does |
|---|---|
| `--plate N[,M]` | Convert only these plates (default: all). |
| `--split-plates` | Write one file per plate (`output_plateN.3mf`). The default is a single multi-bed project. |
| `--map 3=2,1=1` | Bambu filament slot → Prusa extruder. Unmapped used slots keep their number. Without `--map`, an interactive prompt asks (or compacts to 1..K when not interactive). |
| `--keep-extruders` | Keep the Bambu slot numbers. No renumbering, no prompt. |
| `--merge-parts` | Write each object made of coloured parts as one object painted on its outside, without asking. This is the default when not interactive. |
| `--keep-parts` | Keep coloured parts as separate full-depth parts, without asking. Use it for translucent filaments. |
| `--printer WHICH` | Printer profile for the output: `auto` (default), an installed preset name, a `.ini`/`.3mf` file, or `bambu`. See the table above. |
| `--bambu-settings` | Translate the Bambu process and filament settings into project presets instead of keeping the presets selected in PrusaSlicer. |
| `--no-settings` | Geometry, extruders and painting only; no slicer settings. |
| `--no-base-presets` | With `--bambu-settings` (implied): layer the Bambu settings on PrusaSlicer defaults instead of on your currently selected print and filament presets. |
| `--keep-tool-colours` | Keep the printer profile's extruder colours instead of the Bambu filament colours. |
| `--prusa-config-dir DIR` | PrusaSlicer configuration folder, if it is not in the usual place (`%APPDATA%\PrusaSlicer` on Windows, `~/Library/Application Support/PrusaSlicer` on macOS, `$XDG_CONFIG_HOME/PrusaSlicer` or `~/.config/PrusaSlicer` on Linux, `~/.var/app/com.prusa3d.PrusaSlicer/config/PrusaSlicer` for the Flatpak). The `PRUSA_SLICER_CONFIG_DIR` environment variable does the same. A folder named either way must contain `PrusaSlicer.ini`, or a conversion that reads PrusaSlicer presets stops with an error (`--printer bambu` and `--no-settings` read none). When several installations are found, the one used most recently is read. |
| `--info FILE` | Show a file's plates, filaments and preset names, then exit. |
| `--list-printers` | List the PrusaSlicer printer presets you can pass to `--printer`, then exit. |

Examples:

```
python -m panda2prusa sign.3mf sign_prusa.3mf                       # all plates, your current printer
python -m panda2prusa sign.3mf sign_prusa.3mf --plate 2             # plate 2 only
python -m panda2prusa sign.3mf sign_prusa.3mf --split-plates        # one file per plate
python -m panda2prusa sign.3mf sign_prusa.3mf --map 1=1,3=2         # Bambu slot 3 prints on extruder 2
python -m panda2prusa sign.3mf sign_prusa.3mf --keep-extruders      # no renumbering, no prompt
python -m panda2prusa --list-printers
python -m panda2prusa sign.3mf sign_prusa.3mf --printer "Original Prusa XL - 2T Input Shaper 0.4 nozzle"
python -m panda2prusa sign.3mf sign_prusa.3mf --printer my_xl.ini   # printer from an exported config
python -m panda2prusa sign.3mf sign_prusa.3mf --printer bambu       # PC without PrusaSlicer
python -m panda2prusa sign.3mf sign_prusa.3mf --bambu-settings      # Bambu process + filaments as project presets
python -m panda2prusa sign.3mf sign_prusa.3mf --no-settings         # geometry only
python -m panda2prusa --info sign.3mf
```

When more than one filament is used and no `--map`/`--keep-extruders` is given, the CLI
lists the filaments and asks:

```
Map to Prusa extruders [1->1, 3->2] (Enter=accept, 'keep' for no change, or e.g. 3=2,1=1):
```

When objects are made of coloured parts and neither `--merge-parts` nor `--keep-parts`
is given, it also asks:

```
Paint the outside of each object instead of keeping its parts? [Y/n]:
```

Notes about lossy conversions are printed to stderr, so scripts can keep stdout clean.
The exit code is non-zero when the conversion fails.

## Opening the result in PrusaSlicer

- PrusaSlicer asks how to load a project file you open in it. Choose *Open as project*.
  Tick *Don't show again* to make that the default.
- Your printer, print preset and filament presets are selected as you left them. The
  printer shows as *(modified)* only because the tool colours now carry the Bambu colours.
- With `--bambu-settings`, the Bambu process and filaments appear instead as project
  presets named after the file, e.g. `sign_prusa.3mf (0.20mm Standard @BBL P2S)`; pick your
  own presets from the dropdowns whenever you prefer them.
- To change a text part, select it and open the **Text** tool (the *T* icon in the left
  toolbar, or right-click the part → *Edit text*).
- A multi-bed project shows a bed selector at the bottom left of the 3D view; each
  bed slices and exports separately.
- Read the notes the converter printed: they list the settings that had no PrusaSlicer
  equivalent.

## Building the exe yourself

```
pip install pyinstaller
pyinstaller --onefile --windowed --name Panda2Prusa gui_launcher.py
```

The result lands in `dist\Panda2Prusa.exe`.

## What does not carry over

- Sliced toolpaths / G-code. PrusaSlicer re-slices from the converted settings; slice
  your first converted file with preview on and check it before a long print.
- Features PrusaSlicer does not have: auto brim and brim ears (written as an explicit
  outer brim of the configured width), XY hole compensation, timelapse, AMS mapping,
  pressure advance, most prime tower refinements, Bambu-specific machine G-code.
- Bambu's flush volumes. They are what the printer dumps into its purge chute on a
  filament change; PrusaSlicer purges on the wipe tower instead, so copying them would
  build a tower hundreds of millimetres deep. Purge amounts come from your PrusaSlicer
  printer and filament profiles (multi-tool printers like the XL purge very little; MMU
  printers use their own purging volumes). With `--printer bambu` the tower purges
  Bambu's prime volume per change, so its waste and time estimates read lower than
  Bambu Studio's.
- For batch slicing with the PrusaSlicer 2.9 command line, use `--split-plates` to
  give each invocation a single bed. The archive holds one project thumbnail.

## Things PrusaSlicer does that are not conversion problems

- **Whether there is a wipe tower comes from your print preset.** With your presets kept
  (the default), the converter does not switch the tower on or off: multi-tool printers
  such as the XL and the CORE One INDX can print several colours without one, and their
  Prusa print profiles have it off. Many people get cleaner colour changes with the tower
  on; to use it, switch on *Print Settings > Multiple Extruders > Wipe tower > Enable* in
  PrusaSlicer and save that print preset, then convert. The tower goes where Bambu Studio
  had it; if the Bambu project had no prime tower, that is only Bambu's default spot, and
  you get a note when it overlaps the objects.

- **The wipe tower is stepped and stops below the top of the model.** PrusaSlicer sizes each
  tower layer by the colour changes at that height and above, and prints no tower at all
  above the last colour change. A print whose top is a single colour has a short tower.
- **At the end of the print the nozzle extrudes in mid-air above the tower.** That is
  PrusaSlicer's end-of-print ramming of the last tool, which it performs at the final layer
  height over the tower footprint. When the tower stopped lower, the rammed filament
  (about 10 mm³ on an XL) curls down onto the tower as a strand. Prusa's own profiles do the
  same. To avoid it, untick *Enable ramming for multitool setups* under Filament Settings →
  Advanced → Multitool ramming for the filament on the last tool, or move the tower where
  the strand does no harm.

## The Linux port

Upstream Panda2Prusa is developed and released for Windows. Its conversion code is plain
Python and `lxml` and runs anywhere, but on a Linux desktop it fell short in a few places.
The changes are a handful of small commits on `linux-port`, grouped by concern so they can
go upstream.

| Problem on Linux | What the port does |
|---|---|
| PrusaSlicer from **Flathub** keeps its configuration in `~/.var/app/com.prusa3d.PrusaSlicer/config/PrusaSlicer`, and a native PrusaSlicer honours `$XDG_CONFIG_HOME`. Neither was searched, so `--printer auto` silently fell back to translating the Bambu printer and `--list-printers` found nothing. | Both locations are searched, next to `~/.config`, `%APPDATA%` and `~/Library/Application Support`. |
| Searching more places makes it likelier to find more than one installation, such as a stale native install next to the Flatpak. Upstream takes the first one in a fixed order. | The installation whose `PrusaSlicer.ini` was written most recently wins (PrusaSlicer rewrites it whenever you pick presets), and the others are named in a note. |
| `--prusa-config-dir` or `PRUSA_SLICER_CONFIG_DIR` pointing at the wrong folder quietly converted against another installation's printer, or Bambu's (all platforms). | A folder you name is final: if it has no `PrusaSlicer.ini`, a conversion that needs PrusaSlicer presets stops and says so. |
| You could not tell which configuration was read. | The CLI, `--list-printers` and the GUI log print it, or everywhere that was searched. The GUI keeps using the one it found at startup. |
| The Tk window ignored the desktop: classic Tk widgets in a fixed grey, no dark mode, and a layout that did not grow with the window. uv's own Python builds carry a Tk without anti-aliased fonts, so text was drawn in a bitmap font. | On X11 the window uses ttk's *clam* theme with a light or dark palette (WCAG AA contrast) and the desktop's UI font, both read from gsettings, and grows and wraps with the window; Windows and macOS keep their native themes. The README installs with the system Python and the distribution's Tk, which draws anti-aliased text. |
| Distribution Pythons ship without Tk, and the GUI died with `ImportError: libtk8.6.so`. Without a display it died with a `TclError`. | `panda2prusa-gui` names the package to install for your distribution, or explains that Tk needs an X11/XWayland session. The CLI never needed Tk. |
| Tk's Linux file dialog matches patterns case-sensitively, so `MODEL.3MF` was hidden. | The filters list both cases. |
| Double-clicking *Convert* started two conversions writing the same file. | *Convert* is disabled while a conversion runs (all platforms). |
| No launcher integration, no way back to PrusaSlicer, and no clean way to remove it. | `panda2prusa-gui --install-desktop` adds a desktop entry and icon (with `TryExec`, so the entry hides itself if the program goes away) and `panda2prusa-gui FILE.3mf` opens with that file loaded. *Open in PrusaSlicer when done* starts PrusaSlicer on the result: native, Flatpak, Windows or macOS. `panda2prusa-gui --uninstall` removes the entry, the icon and the tool itself. |
| Tests read the developer's own PrusaSlicer presets, and the end-to-end test only knew Windows and macOS install paths. Python 3.14 was untested. | The suite runs against an empty home directory; the slicing test also drives the Flatpak's `prusa-slicer`. CI runs on Ubuntu with Python 3.9 to 3.14, the GUI under Xvfb, and the suite also runs on Windows and macOS. |

How the configuration folder is chosen, first match wins:

| Situation | Result |
|---|---|
| `--prusa-config-dir DIR` given | `DIR` if it holds `PrusaSlicer.ini`, else an error (only checked here; no other folder is read) |
| `PRUSA_SLICER_CONFIG_DIR` set | that folder if it holds `PrusaSlicer.ini`, else an error |
| one or more installations auto-detected | the most recently used one, with a note naming the others |
| nothing found | Bambu printer settings are translated, and the message lists every folder searched |

Slicing real Bambu projects end to end with the Flathub PrusaSlicer 2.9.7 also turned up
three conversion bugs that are not Linux-specific; all three reproduce on unmodified
upstream and are fixed here:

| Bug | Fix |
|---|---|
| With `--bambu-settings`, Bambu filament start/end G-code (Bambu's exhaust fan `M106 P3`, Bambu-only placeholders such as `bed_temperature_initial_layer`) was copied, and PrusaSlicer refused to export G-code. | It is not carried over; the PrusaSlicer filament presets' own G-code applies, and a note says so. |
| Objects kept their position on Bambu's 256 mm bed, so a plate could hang off a smaller Prusa bed (CORE One, MK4, MINI) and PrusaSlicer reported all objects outside the print volume. | Each plate moves as a whole, just far enough for its printed parts to lie on the bed (modifiers and negative volumes do not count). A plate larger than the bed is centred, with a note. Each bed's wipe tower moves with its plate. If the bed edge then pushes a tower onto the objects, you get a note to check it. A bed that is not rectangular is treated as the rectangle around it, with a note. |
| Multi-line text settings (such as the `printer_notes` of a Prusa profile used inside Bambu Studio) were written raw into `Slic3r_PE.config`, corrupting it; PrusaSlicer crashed loading the project. | Line breaks are escaped on writing, as PrusaSlicer does. |

## Running the tests

The suite runs against any Bambu/Orca `.3mf` files you drop into `samples/` (kept out of
git), or a directory pointed at by the `B2P_SAMPLES` environment variable. Painted,
multi-plate, and multi-material files give the best coverage; everything skips cleanly
if no samples are present. When a PrusaSlicer console executable is installed (or
`PRUSA_SLICER_EXE` points at one, or the Flathub `com.prusa3d.PrusaSlicer` is installed)
the converted samples are also sliced end to end, against the printer currently selected
in that PrusaSlicer. Every other test ignores your PrusaSlicer installation.

```
pip install pytest
pytest
```

Run `python -m tools.benchmark --profile` from the checkout to time a four-bed
conversion with 294,912 painted triangles and print a separate stage profile.

The option schema in `panda2prusa/prusa_schema.py` / `bambu_schema.py` is generated from
the slicer sources; regenerate for a new slicer version with
`python tools/gen_schema.py --prusa-ref version_2.9.7 --prusa-defaults defaults.ini`
(`defaults.ini` from `prusa-slicer-console --save defaults.ini`).

## Status

Working end to end — see [CHANGELOG.md](CHANGELOG.md) for what's in the current release
and its known limitations. Issues and PRs welcome, ideally with a sample `.3mf` that
shows the problem.

## Support

If this saved your print (or your sanity), you can
[buy me a coffee](https://www.buymeacoffee.com/cupsohjoe). ☕
