"""Repeatable four-bed benchmark. Run python -m tools.benchmark [--profile] [--side 192]."""

import argparse
import cProfile
import gc
import json
import math
import pstats
from pathlib import Path
import statistics
import tempfile
import time
import zipfile

from panda2prusa import ns
from panda2prusa.convert import convert_file
from panda2prusa.reader import plate_origin


def torus(side):
    vertices = []
    triangles = []
    for i in range(side):
        a = i * math.tau / side
        for j in range(side):
            b = j * math.tau / side
            r = 20 + 5 * math.cos(b)
            x, y, z = r * math.cos(a), r * math.sin(a), 5 + 5 * math.sin(b)
            vertices.append(f'<vertex x="{x:.7f}" y="{y:.7f}" z="{z:.7f}"/>')
            p = i * side + j
            q = ((i + 1) % side) * side + j
            s = i * side + (j + 1) % side
            t = ((i + 1) % side) * side + (j + 1) % side
            paint = "4" if (i + j) % 9 else "0C"
            for v1, v2, v3 in ((p, q, t), (p, t, s)):
                triangles.append(f'<triangle v1="{v1}" v2="{v2}" v3="{v3}" paint_color="{paint}"/>')
    return f"<mesh><vertices>{''.join(vertices)}</vertices><triangles>{''.join(triangles)}</triangles></mesh>"


def fixture(path, side):
    mesh = torus(side)
    objects, items, plates = [], [], []
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        for i in range(1, 5):
            part = f"3D/Objects/part{i}.model"
            archive.writestr(part, f'<model xmlns="{ns.CORE}"><resources><object id="1" type="model">'
                                   f'{mesh}</object></resources></model>')
            objects.append(f'<object id="{i}" type="model"><components><component p:path="/{part}" '
                           f'objectid="1" transform="1 0 0 0 1 0 0 0 1 {i} 0 0"/></components></object>')
            x, y = plate_origin(i - 1, 4, 256, 256)
            items.append(f'<item objectid="{i}" transform="1 0 0 0 1 0 0 0 1 {x+80} {y+80} 0"/>')
            plates.append(f'<plate><metadata key="plater_id" value="{i}"/><model_instance>'
                          f'<metadata key="object_id" value="{i}"/></model_instance></plate>')
        archive.writestr("3D/3dmodel.model", f'<model xmlns="{ns.CORE}" xmlns:p="{ns.PRODUCTION}">'
                         f'<resources>{"".join(objects)}</resources><build>{"".join(items)}</build></model>')
        archive.writestr("Metadata/model_settings.config", f'<config>{"".join(plates)}</config>')
        archive.writestr("Metadata/project_settings.config", json.dumps({
            "printable_area": ["0x0", "256x0", "256x256", "0x256"],
            "filament_colour": ["#ff0000", "#ffffff", "#0000ff"], "nozzle_diameter": ["0.4"],
        }))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="time an existing archive instead of the generated mesh")
    parser.add_argument("--side", type=int, default=192)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--profile", action="store_true", help="also print a separate profiled run")
    args = parser.parse_args()
    if args.runs < 1 or args.side < 3:
        parser.error("runs must be positive and side must be at least 3")
    with tempfile.TemporaryDirectory() as folder:
        source, output = (Path(folder) / name for name in ("source.3mf", "out.3mf"))
        if args.input:
            source = args.input
        else:
            fixture(source, args.side)

        def run():
            result = convert_file(str(source), str(output), plate_layout="beds", printer="bambu",
                                  prusa_config_dir=folder)
            if not args.input:
                assert result.stats.painted_triangles == 8 * args.side ** 2 and result.stats.beds_used == 4
            return result.stats

        times = []
        for _ in range(args.runs):
            gc.collect()
            start = time.perf_counter()
            stats = run()
            times.append(time.perf_counter() - start)
        print(f"{stats.beds_used} beds, {stats.painted_triangles:,} painted triangles, {output.stat().st_size:,} output bytes")
        print(f"seconds: {times}, median: {statistics.median(times):.3f}", flush=True)
        if args.profile:
            profile = cProfile.Profile()
            profile.runcall(run)
            pstats.Stats(profile).strip_dirs().sort_stats("cumulative").print_stats(30)


if __name__ == "__main__":
    main()
