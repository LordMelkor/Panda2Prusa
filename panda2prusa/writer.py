"""Write a PrusaSlicer-compatible .3mf from a BambuProject.

Strategy: emit one *merged mesh* per build object — exactly the shape PrusaSlicer's
own writer produces. Each Bambu part (component) becomes a contiguous triangle range
in the merged mesh, recorded as a ``<volume firstid=.. lastid=..>`` entry in
``Metadata/Slic3r_PE_model.config`` carrying the part's name, type, extruder and
per-part settings. This is the only representation in which PrusaSlicer honors
per-part extruder assignments; component-based objects collapse to a single volume
on import and lose them.

Component transforms are baked into the vertex coordinates (volumes therefore need
no matrix metadata), build-item transforms are preserved verbatim, and per-triangle
paint data travels with its triangle: Bambu's ``paint_color`` / ``paint_supports`` /
``paint_seam`` attributes are kept byte-for-byte under PrusaSlicer's ``slic3rpe:``
names, since Bambu Studio forked PrusaSlicer's TriangleSelector and the RLE
bitstream format is shared.

Alongside the geometry the writer emits the translated project settings
(``Metadata/Slic3r_PE.config``), per-layer colour changes / pauses, layer height
ranges and variable layer height profiles, and the wipe tower position.
"""

from __future__ import annotations

import math
import io
from contextlib import contextmanager
import os
import tempfile
import zipfile
from dataclasses import dataclass, field
from typing import Dict, List, Optional
from xml.sax.saxutils import quoteattr

import lxml.etree as ET
import numpy as np

from . import ns
from .paint import transform_states, PaintError
from .shell import ShellPart, base_state, paint_shell
from .reader import BambuProject, Part, ROOT_MODEL
from .transform import Transform
from .translate import (
    TargetPresets,
    Translation,
    _bed_bounds,
    place_wipe_tower,
    translate_object_settings,
    translate_project,
)

# Attributes to strip from triangles (production + bambu extensions).
_DROP_ATTRS = {
    ns.q(ns.PRODUCTION, "UUID"),
    ns.q(ns.PRODUCTION, "path"),
    "face_property",
}

# Bambu per-triangle paint attribute -> PrusaSlicer attribute, painting-version metadata.
_PAINT_ATTRS = {
    "paint_color": (ns.q(ns.SLIC3RPE, "mmu_segmentation"), "slic3rpe:MmPaintingVersion"),
    "paint_supports": (ns.q(ns.SLIC3RPE, "custom_supports"), "slic3rpe:FdmSupportsPaintingVersion"),
    "paint_seam": (ns.q(ns.SLIC3RPE, "custom_seam"), "slic3rpe:SeamPaintingVersion"),
    "paint_fuzzy_skin": (ns.q(ns.SLIC3RPE, "fuzzy_skin"), "slic3rpe:FuzzySkinPaintingVersion"),
}

CONTENT_TYPES_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
    ' <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
    ' <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
    ' <Default Extension="png" ContentType="image/png"/>\n'
    "</Types>\n"
)

PRINT_CONFIG_FILE = "Metadata/Slic3r_PE.config"
MODEL_CONFIG_FILE = "Metadata/Slic3r_PE_model.config"
CUSTOM_GCODE_FILE = "Metadata/Prusa_Slicer_custom_gcode_per_print_z.xml"
LAYER_RANGES_FILE = "Metadata/Prusa_Slicer_layer_config_ranges.xml"
LAYER_HEIGHTS_FILE = "Metadata/Slic3r_PE_layer_heights_profile.txt"
WIPE_TOWER_FILE = "Metadata/Prusa_Slicer_wipe_tower_information.xml"


@dataclass
class WriteStats:
    objects_written: int = 0
    volumes_written: int = 0
    build_items_written: int = 0
    painted_triangles: int = 0
    parts_merged: int = 0  # coloured parts written as one painted volume
    plates_included: Optional[list] = None
    extruder_map: Optional[dict] = None  # {bambu filament -> prusa extruder} if remapped
    settings_written: bool = False
    extruders: int = 0
    printer_name: str = ""
    print_name: str = ""
    filament_names: List[str] = field(default_factory=list)
    custom_gcodes_written: int = 0
    layer_ranges_written: int = 0
    text_volumes: int = 0  # text parts written with PrusaSlicer's editable text data
    beds_used: int = 1  # plates placed on separate PrusaSlicer beds in this file
    warnings: List[str] = field(default_factory=list)


@dataclass
class _Volume:
    firstid: int
    lastid: int
    leaf_oid: str
    name: str = ""
    extruder: Optional[str] = None
    volume_type: str = "ModelPart"
    settings: Dict[str, str] = field(default_factory=dict)
    text: Optional[Dict[str, str]] = None  # Bambu text_info attributes for a text part
    transform: Transform = field(default_factory=Transform.identity)  # part -> object


@dataclass
class _MeshLeaf:
    mesh: object
    transform: Transform
    part: Optional[Part]
    object_id: str
    name: str

    def volume(self, first, last, mapping):
        part = self.part
        extruder = part.extruder if part else None
        if extruder and mapping:
            try:
                slot = int(extruder)
                extruder = str(mapping.get(slot, slot))
            except ValueError:
                pass
        return _Volume(
            firstid=first, lastid=last, leaf_oid=self.object_id,
            name=(part.name if part else "") or self.name,
            extruder=extruder, volume_type=part.volume_type if part else "ModelPart",
            settings=part.settings if part else {}, text=part.text if part else None,
            transform=self.transform,
        )


@dataclass
class _MergedObject:
    name: str
    leaves: List[_MeshLeaf] = field(default_factory=list)
    volumes: list = field(default_factory=list)
    painted: int = 0
    parts_merged: int = 0
    paint_kinds: set = field(default_factory=set)
    points: list = field(default_factory=list)  # referenced vertices of printable volumes
    vertices: bytes = b""
    triangles: bytes = b""


def _key(path: str, objectid: str) -> tuple:
    return (path or ROOT_MODEL, objectid)


def _collect_objects(project: BambuProject):
    """Map (model_path, object_id) -> lxml <object> element across all files."""
    objs = {}
    src_path = {}
    trees = {ROOT_MODEL: project.root_tree}
    trees.update(project.object_trees)
    for path, tree in trees.items():
        for obj in tree.getroot().iter(ns.q(ns.CORE, "object")):
            oid = obj.get("id")
            if oid is not None:
                objs[_key(path, oid)] = obj
                src_path[_key(path, oid)] = path
    return objs, src_path


def _component_target(comp, current_path: str) -> tuple:
    p = comp.get(ns.q(ns.PRODUCTION, "path"))
    from .reader import _normalize_path

    path = _normalize_path(p) if p else current_path
    return _key(path, comp.get("objectid"))


def _flatten_leaves(key, objs, src_path, cum=None, _depth=0):
    """DFS a component tree into mesh leaves: [(leaf_key, cumulative Transform)]."""
    if cum is None:
        cum = Transform.identity()
    obj = objs.get(key)
    if obj is None or _depth > 16:
        return []
    leaves = []
    if obj.find(ns.q(ns.CORE, "mesh")) is not None:
        leaves.append((key, cum))
    comps = obj.find(ns.q(ns.CORE, "components"))
    if comps is not None:
        for comp in comps.findall(ns.q(ns.CORE, "component")):
            t = Transform.parse(comp.get("transform"))
            leaves.extend(
                _flatten_leaves(
                    _component_target(comp, src_path[key]),
                    objs,
                    src_path,
                    t.compose(cum),
                    _depth + 1,
                )
            )
    return leaves


def _fmt(v: float) -> str:
    """Shortest round-trip decimal for a coordinate."""
    if v == int(v) and abs(v) < 1e15:
        return str(int(v))
    return repr(v)


def _prepare_object(key, objs, paths, parts):
    leaves = _flatten_leaves(key, objs, paths)
    if not leaves:
        return None
    model = _MergedObject(objs[key].get("name", ""))
    by_id = {part.id: part for part in parts}
    for index, (leaf_key, transform) in enumerate(leaves):
        leaf = objs[leaf_key]
        part = by_id.get(leaf_key[1])
        if part is None and len(parts) == len(leaves):
            part = parts[index]
        mesh = leaf.find(ns.q(ns.CORE, "mesh"))
        model.leaves.append(_MeshLeaf(mesh, transform, part, leaf_key[1], leaf.get("name", "")))
    return model


def _used_slots(project, merged):
    slots, codes = set(), set()
    for key, model in merged.items():
        obj = project.settings_objects.get(key[1])
        assignments = [obj.extruder] if obj else []
        for leaf in model.leaves:
            paint = project.mesh_paint(leaf.mesh)
            codes.update(paint.bambu)
            codes.update(paint.prusa)
            if leaf.part and leaf.mesh.find(".//" + ns.q(ns.CORE, "triangle")) is not None:
                assignments.append(leaf.part.extruder)
        for slot in assignments:
            if slot:
                try:
                    slots.add(int(slot))
                except ValueError:
                    pass
    slots.update(project.paint_slots(codes))
    slots.discard(0)
    return sorted(slots or ({1} if merged else set())), codes


def _remapped_paint(codes, mapping):
    colors = {}
    if mapping:
        for code in codes:
            try:
                colors[code] = transform_states(code, mapping)
            except PaintError:
                pass  # preserve paint we cannot decode
    return colors


def _extended_triangle(source, a, b, c, model, colors):
    # Let the XML serializer handle arbitrary extension namespaces and quoting.
    tri = ET.Element("triangle", v1=str(a), v2=str(b), v3=str(c), nsmap={"slic3rpe": ns.SLIC3RPE})
    for attr, value in source.attrib.items():
        if attr in ("v1", "v2", "v3") or attr in _DROP_ATTRS or attr.startswith("{" + ns.BAMBU + "}"):
            continue
        if attr in _PAINT_ATTRS:
            if not value:
                continue
            model.paint_kinds.add(attr)
            if attr == "paint_color":
                model.painted += 1
            attr = _PAINT_ATTRS[attr][0]
        if attr == _PAINT_ATTRS["paint_color"][0]:
            value = colors.get(value, value)
        tri.set(attr, value)
    return ET.tostring(tri, encoding="utf-8")


def _mesh_elements(mesh, container, tag, update):
    parent = mesh.find(ns.q(ns.CORE, container))
    if parent is None:
        return
    elements = parent.iterchildren(ns.q(ns.CORE, tag))
    if update is None:
        yield from elements
        return
    count = len(parent)
    for index, element in enumerate(elements):
        if index % 8192 == 0:
            update(index / count)
        yield element


def _encode_vertices(vertices, leaf, printable, update):
    xf = leaf.transform
    identity = xf.is_identity(tol=1e-9)
    points = []
    nverts = 0
    for v in _mesh_elements(leaf.mesh, "vertices", "vertex", update):
        x, y, z = v.get("x", "0"), v.get("y", "0"), v.get("z", "0")
        if not identity or printable:
            point = float(x), float(y), float(z)
            if not identity:
                point = xf.apply_point(*point)
                x, y, z = map(_fmt, point)
            if printable:
                points.append(point)
        if identity:
            vertex = f'<vertex x={quoteattr(x)} y={quoteattr(y)} z={quoteattr(z)}/>'
        else:  # _fmt produced plain numbers
            vertex = f'<vertex x="{x}" y="{y}" z="{z}"/>'
        vertices.write(vertex.encode())
        nverts += 1

    return nverts, points


def _encode_triangles(triangles, leaf, model, vbase, colors, paint_attrs, printable, update):
    flip = leaf.transform.det3() < 0
    referenced = set()
    count = 0
    for t in _mesh_elements(leaf.mesh, "triangles", "triangle", update):
        a, b, c = int(t.get("v1")), int(t.get("v2")), int(t.get("v3"))
        if printable:
            referenced.update((a, b, c))
        if flip:
            a, b = b, a
        a, b, c = a + vbase, b + vbase, c + vbase
        color = t.get("paint_color")
        if len(t.attrib) == 3:
            suffix = b"/>"
        elif len(t.attrib) == 4 and color:
            if color not in paint_attrs:
                value = quoteattr(colors.get(color, color))
                paint_attrs[color] = f" slic3rpe:mmu_segmentation={value}/>".encode()
            suffix = paint_attrs[color]
            model.painted += 1
            model.paint_kinds.add("paint_color")
        else:
            triangles.write(_extended_triangle(t, a, b, c, model, colors))
            count += 1
            continue
        triangles.write(f'<triangle v1="{a}" v2="{b}" v3="{c}"'.encode() + suffix)
        count += 1
    return count, referenced


def _slot(extruder, mapping):
    try:
        slot = int(extruder)
    except (TypeError, ValueError):
        return None
    return (mapping or {}).get(slot, slot)


def _extra_data(t):
    """True when a triangle carries painting or other data that merging would lose."""
    return len(t.attrib) != 3 and any(
        attr not in ("v1", "v2", "v3") and attr not in _DROP_ATTRS and not attr.startswith("{" + ns.BAMBU + "}")
        for attr in t.attrib
    )


def _plain_triangles(mesh):
    """(m, 3) vertex indices, or None when a triangle carries data of its own."""
    rows = []
    for t in _mesh_elements(mesh, "triangles", "triangle", None):
        if _extra_data(t):
            return None
        rows.append((int(t.get("v1")), int(t.get("v2")), int(t.get("v3"))))
    return np.array(rows, dtype=np.int64).reshape(-1, 3)


def _coloured_leaves(model, mapping, object_extruder):
    """[(leaf, extruder)] for an object made of plain parts in two or more extruders,
    from its settings alone; None otherwise. A modifier or negative volume ahead of a
    part acts on the parts after it by volume order, so such an object keeps its parts."""
    default = _slot(object_extruder, mapping) or 1
    leaves = []
    other = False
    for leaf in model.leaves:
        part = leaf.part
        if part is not None and part.volume_type != "ModelPart":
            other = True
            continue
        if other or (part is not None and (part.settings or part.text)):
            return None
        leaves.append((leaf, _slot(part.extruder if part else None, mapping) or default))
    if len({extruder for _, extruder in leaves}) < 2:
        return None
    return leaves


def paintable_objects(project: BambuProject, plates: Optional[list] = None,
                      extruder_map: Optional[dict] = None) -> List[str]:
    """Names of the objects on ``plates`` that ``merge_parts`` would paint."""
    objs, src_path = _collect_objects(project)
    names, seen = [], set()
    for bi in project.build_items:
        plate = project.plate_of_object.get(bi.objectid)
        key = _key(ROOT_MODEL, bi.objectid)
        if (plates and plate is not None and plate not in plates) or key in seen or key not in objs:
            continue
        seen.add(key)
        so = project.settings_objects.get(bi.objectid)
        model = _prepare_object(key, objs, src_path, so.parts if so else [])
        leaves = model and _coloured_leaves(model, extruder_map, so.extruder if so else None)
        if leaves and not any(_extra_data(t) for leaf, _ in leaves
                              for t in _mesh_elements(leaf.mesh, "triangles", "triangle", None)):
            names.append((so.name if so else "") or model.name or f"object {bi.objectid}")
    return names


def _shell_parts(model, mapping, object_extruder):
    """The object's parts as ``ShellPart``s when it is made of differently coloured,
    plain parts; None when there is nothing to merge or a part must stay separate
    (per-part settings, text, painting of its own, a modifier or negative volume
    ahead of it)."""
    leaves = _coloured_leaves(model, mapping, object_extruder)
    if leaves is None:
        return None
    parts = []
    for leaf, extruder in leaves:
        triangles = _plain_triangles(leaf.mesh)
        if triangles is None:
            return None
        if not len(triangles):
            continue
        vertices = np.array(
            [(float(v.get("x", "0")), float(v.get("y", "0")), float(v.get("z", "0")))
             for v in _mesh_elements(leaf.mesh, "vertices", "vertex", None)],
            dtype=np.float64,
        ).reshape(-1, 3)
        m = np.array(leaf.transform.m, dtype=np.float64)
        vertices = vertices @ m[:9].reshape(3, 3) + m[9:]
        if leaf.transform.det3() < 0:
            triangles = triangles[:, [1, 0, 2]]
        parts.append(ShellPart(vertices, triangles, extruder))
    if len({p.state for p in parts}) < 2:
        return None
    return parts


def _encode_shell(model, parts, vertices, triangles):
    """Write ``parts`` as one volume painted with each part's extruder; returns the
    number of triangles written."""
    shell = paint_shell(parts)
    base = base_state(shell)
    for x, y, z in shell.vertices:
        vertices.write(f'<vertex x="{_fmt(float(x))}" y="{_fmt(float(y))}" z="{_fmt(float(z))}"/>'.encode())
    codes = {}
    for (a, b, c), state in zip(shell.triangles.tolist(), shell.states.tolist()):
        suffix = b"/>"
        if state != base:
            if state not in codes:
                codes[state] = f' slic3rpe:mmu_segmentation="{transform_states("0", {0: state})}"/>'.encode()
            suffix = codes[state]
            model.painted += 1
        triangles.write(f'<triangle v1="{a}" v2="{b}" v3="{c}"'.encode() + suffix)
    if codes:
        model.paint_kinds.add("paint_color")
    model.points.extend(map(tuple, shell.vertices.tolist()))
    model.parts_merged += len(parts)
    leaf = model.leaves[0]
    model.volumes.append(_Volume(0, len(shell.triangles) - 1, leaf.object_id, name=model.name, extruder=str(base)))
    return len(shell.vertices), len(shell.triangles)


def _encode_mesh(model, mapping, colors, measure, update=None, merge_parts=False, object_extruder=None):
    """Encode an object's leaves. ``merge_parts`` writes differently coloured plain
    parts as one painted volume (see ``shell``); other volumes follow it unchanged.
    Returns a note when an object could not be merged."""
    vertices, triangles = io.BytesIO(), io.BytesIO()
    vbase = first = 0
    paint_attrs = {}
    note = None
    leaves = model.leaves
    parts = _shell_parts(model, mapping, object_extruder) if merge_parts else None
    if parts:
        if update:
            update(0.1)
        try:
            vbase, first = _encode_shell(model, parts, vertices, triangles)
        except ValueError as exc:
            note = f"{model.name or 'an object'}: kept as separate parts, a part is {exc}"
            vertices, triangles = io.BytesIO(), io.BytesIO()
        else:
            leaves = [leaf for leaf in leaves if leaf.part is not None and leaf.part.volume_type != "ModelPart"]
    for index, leaf in enumerate(leaves):
        vertex_update = triangle_update = None
        if update:
            def vertex_update(fraction):
                update((index + 0.4 * fraction) / len(leaves))

            def triangle_update(fraction):
                update((index + 0.4 + 0.6 * fraction) / len(leaves))

        printable = measure and (not leaf.part or leaf.part.volume_type == "ModelPart")
        nverts, points = _encode_vertices(vertices, leaf, printable, vertex_update)
        count, referenced = _encode_triangles(
            triangles, leaf, model, vbase, colors, paint_attrs, printable, triangle_update
        )
        vbase += nverts
        if count:
            model.points.extend(points[i] for i in referenced)
            model.volumes.append(leaf.volume(first, first + count - 1, mapping))
            first += count
    model.vertices, model.triangles = vertices.getvalue(), triangles.getvalue()
    return note


def write_prusa_3mf(
    project: BambuProject,
    out_path: str,
    plates: Optional[list] = None,
    extruder_map: Optional[dict] = None,
    compact_extruders: bool = True,
    target: Optional[TargetPresets] = None,
    translate_settings: bool = True,
    report=None,
    merge_parts: bool = False,
) -> WriteStats:
    """Write ``project`` as a PrusaSlicer 3mf.

    ``target`` says which PrusaSlicer printer/print/filament presets the translated
    settings are layered on (see ``translate.TargetPresets``); None means "translate
    the Bambu printer settings too". ``translate_settings=False`` writes geometry,
    extruders and painting only (the 1.0 behaviour). ``merge_parts`` writes each
    object made of differently coloured parts as one painted volume.
    """
    objs, src_path = _collect_objects(project)
    warnings: List[str] = []

    # Which build items (and thus root objects) to include, filtered by plate.
    selected_items = []
    for bi in project.build_items:
        plate = project.plate_of_object.get(bi.objectid)
        if plates is None or plate is None or plate in plates:
            selected_items.append(bi)

    # Merge each distinct build object once, preserving first-seen order.
    merged: dict = {}
    id_map: dict = {}
    for bi in selected_items:
        key = _key(ROOT_MODEL, bi.objectid)
        if key in merged or key not in objs:
            continue
        so = project.settings_objects.get(bi.objectid)
        mo = _prepare_object(key, objs, src_path, so.parts if so else [])
        if mo is not None:
            merged[key] = mo
            id_map[key] = str(len(id_map) + 1)

    # Renumber filament slots: an explicit map wins; otherwise compact sparse
    # slots so a K-color model lands on extruders 1..K.
    used_slots, codes = _used_slots(project, merged)
    if extruder_map is not None:
        extruder_map = {
            int(k): int(v) for k, v in extruder_map.items() if int(k) != int(v)
        } or None
    elif compact_extruders:
        if any(slot != i for i, slot in enumerate(used_slots, 1)):
            extruder_map = {slot: i for i, slot in enumerate(used_slots, 1)}
    colors = _remapped_paint(codes, extruder_map)
    full_map = {s: (extruder_map or {}).get(s, s) for s in used_slots}

    # Translate the project settings.
    if report:
        report("settings", 0.05, "Translating settings…")
    translation: Optional[Translation] = None
    if translate_settings and project.has_settings:
        plate_index = 0
        if plates:
            first = sorted(plates)[0]
            if first in project.plate_ids:
                plate_index = project.plate_ids.index(first)
        translation = translate_project(
            project.config, full_map, target or TargetPresets(), used_slots, plate_index
        )
        warnings.extend(translation.warnings)
    elif translate_settings:
        warnings.append("No Metadata/project_settings.config in the source; settings were not converted.")

    selected_plates = sorted(
        {project.plate_of_object[bi.objectid] for bi in selected_items if bi.objectid in project.plate_of_object}
    )
    bed_index = {p: i for i, p in enumerate(selected_plates)}
    if len(selected_plates) > 9:
        raise ValueError("PrusaSlicer supports nine beds per project. Select up to nine plates, "
                         "or save each plate as a separate file (--split-plates).")
    bed = _bed_bounds(translation.config) if translation else None
    nsmap = {None: ns.CORE, "slic3rpe": ns.SLIC3RPE}
    model = ET.Element(ns.q(ns.CORE, "model"), nsmap=nsmap, unit="millimeter")
    model.set("{http://www.w3.org/XML/1998/namespace}lang", "en-US")

    paint_kinds = set()
    for index, (key, mo) in enumerate(merged.items()):
        update = None
        if report:
            plate = project.plate_of_object.get(key[1])
            detail = f"Processing object {index + 1}/{len(merged)}"
            if plate is not None:
                detail += f" (plate {plate})"
            def update(fraction):
                report("mesh", 0.1 + 0.7 * (index + fraction) / len(merged), detail + "…")

            update(0)
        so = project.settings_objects.get(key[1])
        note = _encode_mesh(mo, extruder_map, colors, bed is not None, update,
                            merge_parts, so.extruder if so else None)
        if note:
            warnings.append(note)
        paint_kinds.update(mo.paint_kinds)
    _add_metadata(model, project, paint_kinds)
    ET.SubElement(model, ns.q(ns.CORE, "resources"))
    # A plate laid out on a Bambu bed may hang off a smaller Prusa bed: move each plate
    # (all its objects together) just far enough to fit, or centre it if it cannot fit.
    width, depth = (bed[2] - bed[0], bed[3] - bed[1]) if bed else project.bed_size
    placed = []  # (build item, key, plate, shift back to the plate's own origin)
    plate_boxes: dict = {}
    for bi in selected_items:
        key = _key(ROOT_MODEL, bi.objectid)
        if key not in id_map:
            continue
        plate = project.plate_of_object.get(bi.objectid)
        origin = project.plate_origins.get(plate, (0.0, 0.0))
        placed.append((bi, key, plate, (-origin[0], -origin[1])))
        if bed and bi.printable:
            box = _xy_bounds(merged[key], _shifted_transform(bi.transform, (-origin[0], -origin[1])))
            if box:
                plate_boxes[plate] = _union(plate_boxes.get(plate), box)
    plate_fit = {}
    for plate, box in plate_boxes.items():
        dx, dy, fits = fit_on_bed(box, bed)
        plate_fit[plate] = (dx, dy)
        label = f"plate {plate}" if plate is not None else "the model"
        size = f"{box[2] - box[0]:.0f} x {box[3] - box[1]:.0f} mm"
        bed_size = f"{bed[2] - bed[0]:g} x {bed[3] - bed[1]:g} mm"
        if not fits:
            warnings.append(
                f"{label} ({size}) is larger than the printer's {bed_size} bed: centred on it; "
                "rotate, scale or split it in PrusaSlicer"
            )
        elif dx or dy:
            warnings.append(f"{label} moved by {dx:+.1f}, {dy:+.1f} mm to lie on the printer's {bed_size} bed")

    if plate_boxes and not _bed_is_rectangle(translation.config):
        warnings.append(
            "the printer's bed is not rectangular: plates were fitted to the rectangle around it; "
            "check that the objects lie on the bed in PrusaSlicer"
        )

    # Each bed's wipe tower (PrusaSlicer 2.9+ keeps one per bed) stays where Bambu had
    # it relative to that plate's objects, as far as the bed allows. The positions are
    # written even when the tower is off, ready for switching it on in PrusaSlicer.
    towers = []  # (x, y) for beds 0, 1, ...
    tower_on = translation is not None and translation.config.get("wipe_tower") == "1"
    if translation and translation.wipe_tower_sources:
        sources = translation.wipe_tower_sources
        for plate in selected_plates or [None]:
            index = project.plate_ids.index(plate) if plate in project.plate_ids else 0
            fx, fy = plate_fit.get(plate, (0.0, 0.0))
            x, y, clamped = place_wipe_tower(sources[min(index, len(sources) - 1)], translation.wipe_tower_size,
                                             bed, (fx, fy))
            towers.append((x, y))
            box = plate_boxes.get(plate)
            w, d = translation.wipe_tower_size
            # A tower Bambu printed was clear of the objects; it can only reach them by
            # being kept on the bed. One Bambu never printed sits at a default spot.
            unchecked = clamped or not translation.wipe_tower_used_by_bambu
            if tower_on and unchecked and box and _overlaps((x, y, x + w, y + d), (box[0] + fx, box[1] + fy, box[2] + fx, box[3] + fy)):
                label = f"plate {plate}" if plate is not None else "the model"
                why = (
                    "was moved to stay on the printer's bed"
                    if translation.wipe_tower_used_by_bambu
                    else "uses Bambu's default position (the Bambu project had no prime tower)"
                )
                warnings.append(f"the wipe tower {why} and may overlap {label}: check its position in PrusaSlicer")
        x, y = towers[0]
        translation.wipe_tower_pos = (x, y, translation.wipe_tower_pos[2])
        translation.config.set("wipe_tower_x", f"{x:g}")
        translation.config.set("wipe_tower_y", f"{y:g}")

    build = ET.SubElement(model, ns.q(ns.CORE, "build"))
    items_written = 0
    for bi, key, plate, (ox, oy) in placed:
        item = ET.SubElement(build, ns.q(ns.CORE, "item"))
        item.set("objectid", id_map[key])
        fx, fy = plate_fit.get(plate, (0.0, 0.0))
        bx, by = _prusa_bed_origin(bed_index.get(plate, 0), width, depth)
        shift = (ox + fx + bx, oy + fy + by)
        transform = _shifted_transform(bi.transform, shift)
        if transform.strip():
            item.set("transform", transform)
        item.set("printable", "1" if bi.printable else "0")
        items_written += 1

    # Insert the mesh buffers at the empty resources element in this small envelope.
    before, after = ET.tostring(model, xml_declaration=True, encoding="UTF-8").split(b"<resources/>", 1)

    model_config = _build_model_config(project, merged, id_map, full_map, warnings, translate_settings)

    # Per-plate colour changes / pauses, layer ranges, variable layer heights.
    custom_gcode_xml = None
    layer_ranges_xml = None
    layer_heights_txt = None
    if translate_settings:
        pcfg = translation.config if translation else None
        custom_gcode_xml, n_codes = _build_custom_gcodes(project, selected_plates or [1], full_map, pcfg)
        layer_ranges_xml, n_ranges = _build_layer_ranges(project, selected_items, id_map, full_map, warnings)
        layer_heights_txt = _build_layer_heights(project, selected_items, id_map)
    else:
        n_codes = n_ranges = 0

    if report:
        report("write", 0.82, "Writing output…")
    with _output_archive(out_path) as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES_XML)
        thumb = _pick_thumbnail(project, selected_plates[0] if selected_plates else 1)
        z.writestr("_rels/.rels", _rels_xml(with_thumbnail=thumb is not None))
        with z.open(ROOT_MODEL, "w", force_zip64=True) as stream:
            stream.write(before + b"<resources>")
            for key, mo in merged.items():
                name = f" name={quoteattr(mo.name)}" if mo.name else ""
                stream.write(f'<object type="model" id="{id_map[key]}"{name}><mesh><vertices>'.encode())
                stream.write(mo.vertices)
                stream.write(b"</vertices><triangles>")
                stream.write(mo.triangles)
                stream.write(b"</triangles></mesh></object>")
            stream.write(b"</resources>" + after)
        if model_config:
            z.writestr(MODEL_CONFIG_FILE, model_config)
        if translation is not None:
            z.writestr(PRINT_CONFIG_FILE, translation.config.to_slic3r_pe_text())
            if towers:
                rot = translation.wipe_tower_pos[2]
                z.writestr(
                    WIPE_TOWER_FILE,
                    '<?xml version="1.0" encoding="utf-8"?>\n'
                    + "".join(
                        f'<wipe_tower_information bed_idx="{i}" position_x="{x:g}" position_y="{y:g}" '
                        f'rotation_deg="{rot:g}"/>\n'
                        for i, (x, y) in enumerate(towers)
                    ),
                )
        if custom_gcode_xml:
            z.writestr(CUSTOM_GCODE_FILE, custom_gcode_xml)
        if layer_ranges_xml:
            z.writestr(LAYER_RANGES_FILE, layer_ranges_xml)
        if layer_heights_txt:
            z.writestr(LAYER_HEIGHTS_FILE, layer_heights_txt)
        if thumb:
            z.writestr("Metadata/thumbnail.png", thumb)

    stats = WriteStats(
        objects_written=len(merged),
        volumes_written=sum(len(mo.volumes) for mo in merged.values()),
        build_items_written=items_written,
        painted_triangles=sum(mo.painted for mo in merged.values()),
        parts_merged=sum(mo.parts_merged for mo in merged.values()),
        plates_included=plates,
        extruder_map=extruder_map,
        settings_written=translation is not None,
        custom_gcodes_written=n_codes,
        layer_ranges_written=n_ranges,
        text_volumes=sum(bool(v.text) for mo in merged.values() for v in mo.volumes),
        beds_used=max(1, len(selected_plates)),
        warnings=warnings,
    )
    if translation is not None:
        stats.extruders = translation.extruders
        stats.printer_name = translation.config.get("printer_settings_id", "")
        stats.print_name = translation.config.get("print_settings_id", "")
        stats.filament_names = translation.config.vector("filament_settings_id") or []
    return stats


def _shifted_transform(text: str, shift: tuple) -> str:
    """Add ``shift`` (dx, dy) to a 3MF transform's translation; untouched if zero."""
    if abs(shift[0]) < 1e-9 and abs(shift[1]) < 1e-9:
        return text
    t = Transform.parse(text)
    m = list(t.m)
    m[9] += shift[0]
    m[10] += shift[1]
    return Transform(tuple(m)).to_string()


def fit_on_bed(box: tuple, bed: tuple) -> tuple:
    """(dx, dy, fits): the smallest move putting the XY box ``(x0, y0, x1, y1)`` on the
    bed ``(x0, y0, x1, y1)``. On an axis where the box is wider than the bed it is
    centred instead and ``fits`` is False. Pure."""
    eps = 1e-6
    out = []
    fits = True
    for lo, hi, blo, bhi in ((box[0], box[2], bed[0], bed[2]), (box[1], box[3], bed[1], bed[3])):
        if hi - lo > bhi - blo + eps:
            fits = False
            out.append((blo + bhi) / 2 - (lo + hi) / 2)
        elif lo < blo - eps:
            out.append(blo - lo)
        elif hi > bhi + eps:
            out.append(bhi - hi)
        else:
            out.append(0.0)
    return out[0], out[1], fits


def _overlaps(a: tuple, b: tuple) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _union(a: Optional[tuple], b: tuple) -> tuple:
    if a is None:
        return b
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _xy_bounds(mo: _MergedObject, transform: str) -> Optional[tuple]:
    """XY bounding box of an output object's printed parts (not its modifiers,
    negative volumes or support blockers/enforcers) under a build item transform."""
    m = Transform.parse(transform).m
    xs, ys = [], []
    for x, y, z in mo.points:
        xs.append(m[0] * x + m[3] * y + m[6] * z + m[9])
        ys.append(m[1] * x + m[4] * y + m[7] * z + m[10])
    return (min(xs), min(ys), max(xs), max(ys)) if xs else None


def _bed_is_rectangle(cfg) -> bool:
    bounds = _bed_bounds(cfg)
    if not bounds:
        return False
    corners = {(bounds[0], bounds[1]), (bounds[2], bounds[1]), (bounds[2], bounds[3]), (bounds[0], bounds[3])}
    points = {tuple(float(c) for c in p.split("x")) for p in cfg.vector("bed_shape") or []}
    return points == corners


def _prusa_bed_origin(index: int, width: float, depth: float) -> tuple:
    # PrusaSlicer 2.9 fills successive square shells: right edge, then top edge.
    ring = math.isqrt(index)
    offset = index - ring * ring
    col, row = (ring, offset) if offset < ring else (offset - ring, ring)
    gap = min(100.0, 0.3 * math.hypot(width, depth))
    return col * (width + gap), row * (depth + gap)


def _add_metadata(model, project: BambuProject, paint_kinds: set) -> None:
    def meta(name, text):
        m = ET.SubElement(model, ns.q(ns.CORE, "metadata"))
        m.set("name", name)
        m.text = text

    meta("slic3rpe:Version3mf", "1")
    for attr, (_qname, version_key) in _PAINT_ATTRS.items():
        if attr in paint_kinds or attr == "paint_color":
            meta(version_key, "1")
    # Carry over a title if present.
    title = ""
    for md in project.root_tree.getroot().findall(ns.q(ns.CORE, "metadata")):
        if md.get("name") == "Title" and md.text:
            title = md.text
    if title:
        meta("Title", title)
    # Version3mf without Application selects the 2.x project reader in 3.0 alpha.


def _cfg_meta(parent, mtype: str, mkey: str, value: str) -> None:
    m = ET.SubElement(parent, "metadata")
    m.set("type", mtype)
    m.set("key", mkey)
    m.set("value", value)


# PrusaSlicer's SHAPE_SCALE: glyph outlines are kept in 1/1000 mm. The slicer recomputes
# it from the font when the text is edited; it only has to be a sane non-zero value.
_TEXT_SHAPE_SCALE = "0.001"


def _f(v: Optional[str], default: float) -> float:
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return default


def _g(v: float) -> str:
    return f"{v:g}"


def _windows_font_descriptor(face: str, bold: bool, italic: bool) -> str:
    """A wxWidgets native font description for Windows (what PrusaSlicer stores for a
    text style): version;pointSize;lfHeight;width;escapement;orientation;weight;italic;
    underline;strikeOut;charSet;outPrecision;clipPrecision;quality;pitchAndFamily;face."""
    return f"1;10;-13;0;0;0;{700 if bold else 400};{1 if italic else 0};0;0;1;0;0;2;0;{face}"


def _text_config_attrs(info: Dict[str, str]) -> tuple:
    """Bambu Studio ``text_info`` -> PrusaSlicer ``slic3rpe:text`` and ``slic3rpe:shape``
    attributes, so the part stays editable in PrusaSlicer's text tool.

    Bambu Studio 2.x embosses with the same engine as PrusaSlicer: the mesh is the text
    outline extruded by thickness + embedded depth, in the part's own frame. Sizes are
    in mm, text_gap is in font points, boldness/skew share PrusaSlicer's meaning."""
    face = (info.get("font_name") or "").strip()
    bold = info.get("bold") == "1"
    italic = info.get("italic") == "1"
    depth = _f(info.get("thickness"), 2.0) + _f(info.get("embeded_depth"), 0.0)
    if "surface_type" in info:
        # 0 flat, 1 on the surface, 2 on the surface keeping horizontal, 3 per character
        surface_type = int(_f(info.get("surface_type"), 0))
        use_surface = surface_type in (1, 2, 3)
        per_glyph = surface_type == 3
    else:  # Bambu Studio 1.x
        use_surface = info.get("surface_text") == "1"
        per_glyph = False
    text = {
        "text": info.get("text", ""),
        "style_name": face or "Bambu Studio text",
        "font_descriptor": _windows_font_descriptor(face, bold, italic) if face else "",
        "font_descriptor_type": "wxFontDescriptor_Windows" if face else "undefined",
    }
    char_gap = round(_f(info.get("text_gap"), 0.0))
    if char_gap:
        text["char_gap"] = str(char_gap)
    line_gap = round(_f(info.get("line_gap"), 0.0))
    if line_gap:
        text["line_gap"] = str(line_gap)
    text["line_height"] = _g(max(_f(info.get("font_size"), 10.0), 0.1))
    boldness = _f(info.get("boldness"), 0.0)
    if boldness:
        text["boldness"] = _g(boldness)
    skew = _f(info.get("skew"), 0.0)
    if skew:
        text["skew"] = _g(skew)
    if per_glyph:
        text["per_glyph"] = "1"
    text["horizontal"] = info.get("horizontal") if info.get("horizontal") in ("left", "center", "right") else "center"
    text["vertical"] = info.get("vertical") if info.get("vertical") in ("top", "middle", "bottom") else "middle"
    if face:
        text["face_name"] = face
    text["style"] = "italic" if italic else "normal"
    text["weight"] = "bold" if bold else "normal"
    shape = {"scale": _TEXT_SHAPE_SCALE, "depth": _g(max(depth, 0.01))}
    if use_surface:
        shape["use_surface"] = "1"
    return text, shape


def _build_model_config(
    project: BambuProject,
    merged: dict,
    id_map: dict,
    full_map: dict,
    warnings: list,
    translate_settings: bool,
) -> Optional[bytes]:
    """Emit PrusaSlicer object/volume config: names, types, extruders, per-part settings.

    Volumes are identified by firstid/lastid triangle ranges over the merged mesh,
    matching PrusaSlicer's native writer, so extruder assignments survive import.
    """
    root = ET.Element("config", nsmap={"slic3rpe": ns.SLIC3RPE})
    # Bambu's "flush into infill/objects" are print-wide; PrusaSlicer has them per object.
    global_object_settings: Dict[str, str] = {}
    if translate_settings and project.has_settings:
        for bkey in ("flush_into_infill", "flush_into_objects"):
            v = project.config.scalar(bkey)
            if v is not None:
                global_object_settings[bkey] = v
    for key, mo in merged.items():
        old_id = key[1]
        so = project.settings_objects.get(old_id)
        obj_el = ET.SubElement(root, "object")
        obj_el.set("id", id_map[key])
        name = (so.name if so else "") or mo.name
        if name:
            _cfg_meta(obj_el, "object", "name", name)
        if so and so.extruder:
            ext = so.extruder
            try:
                ext = str(full_map.get(int(ext), int(ext)))
            except ValueError:
                pass
            _cfg_meta(obj_el, "object", "extruder", ext)
        if translate_settings:
            meta = dict(global_object_settings)
            if so:
                meta.update(so.settings)
            for k, v in sorted(translate_object_settings(meta, full_map, warnings, f"object {name or old_id}").items()):
                if k != "extruder":
                    _cfg_meta(obj_el, "object", k, v)
        for vol in mo.volumes:
            vol_el = ET.SubElement(obj_el, "volume")
            vol_el.set("firstid", str(vol.firstid))
            vol_el.set("lastid", str(vol.lastid))
            _cfg_meta(vol_el, "volume", "name", vol.name or name or f"part {vol.leaf_oid}")
            _cfg_meta(vol_el, "volume", "volume_type", vol.volume_type)
            if vol.volume_type == "ParameterModifier":
                _cfg_meta(vol_el, "volume", "modifier", "1")
            # The merged mesh has the part transform baked into its vertices, like a
            # PrusaSlicer save; the matrix lets PrusaSlicer restore the part's own frame
            # (needed for text parts to stay editable in their plane).
            _cfg_meta(vol_el, "volume", "matrix", vol.transform.to_matrix16())
            if vol.extruder:
                _cfg_meta(vol_el, "volume", "extruder", vol.extruder)
            if translate_settings and vol.settings:
                label = f"part {vol.name or vol.leaf_oid}"
                for k, v in sorted(translate_object_settings(vol.settings, full_map, warnings, label).items()):
                    if k != "extruder":
                        _cfg_meta(vol_el, "volume", k, v)
            if vol.text:
                text_attrs, shape_attrs = _text_config_attrs(vol.text)
                shape_el = ET.SubElement(vol_el, ns.q(ns.SLIC3RPE, "shape"))
                for k, v in shape_attrs.items():
                    shape_el.set(k, v)
                text_el = ET.SubElement(vol_el, ns.q(ns.SLIC3RPE, "text"))
                for k, v in text_attrs.items():
                    text_el.set(k, v)
    if len(root) == 0:
        return None
    return ET.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)


def _build_custom_gcodes(project: BambuProject, plates, full_map: dict, pcfg):
    """Bambu per-layer colour changes / pauses -> PrusaSlicer custom_gcode_per_print_z."""
    if not project.custom_gcodes:
        return None, 0
    def gcode_for(item) -> str:
        if pcfg is None:
            return {0: "M600", 1: "M601", 2: "tool_change"}.get(item.type, item.extra)
        return {
            0: pcfg.get("color_change_gcode", "M600"),
            1: pcfg.get("pause_print_gcode", "M601"),
            2: "tool_change",
            3: pcfg.get("template_custom_gcode", ""),
        }.get(item.type, item.extra)

    lines = ['<?xml version="1.0" encoding="utf-8"?>']
    count = 0
    for bed, plate in enumerate(plates):
        pg = project.custom_gcodes.get(plate)
        if not pg or not pg.items:
            continue
        lines.append(f'<custom_gcodes_per_print_z bed_idx="{bed}">')
        for item in pg.items:
            ext = full_map.get(item.extruder, item.extruder)
            lines.append(
                f'<code print_z="{item.print_z:g}" type="{item.type}" extruder="{ext}" '
                f"color={quoteattr(item.color)} extra={quoteattr(item.extra)} gcode={quoteattr(gcode_for(item))}/>"
            )
        lines.append(f"<mode value={quoteattr(pg.mode)}/>")
        lines.append("</custom_gcodes_per_print_z>")
        count += len(pg.items)
    return ("\n".join(lines) + "\n" if count else None), count


def _object_index_map(project: BambuProject, selected_items, id_map: dict) -> Dict[str, str]:
    """Bambu stores per-object layer data by the 1-based index of the model object;
    map that index to the output object id."""
    order: list = []
    for bi in project.build_items:
        if bi.objectid not in order:
            order.append(bi.objectid)
    out: Dict[str, str] = {}
    for i, oid in enumerate(order, start=1):
        key = _key(ROOT_MODEL, oid)
        if key in id_map:
            out[str(i)] = id_map[key]
    return out


def _build_layer_ranges(project: BambuProject, selected_items, id_map: dict, full_map: dict, warnings: list):
    if not project.layer_ranges:
        return None, 0
    index_map = _object_index_map(project, selected_items, id_map)
    lines = ['<?xml version="1.0" encoding="utf-8"?>', "<objects>"]
    count = 0
    for src_idx, ranges in project.layer_ranges.items():
        out_id = index_map.get(src_idx)
        if out_id is None:
            continue
        lines.append(f' <object id="{out_id}">')
        for rng in ranges:
            settings = translate_object_settings(rng.settings, full_map, warnings, f"layer range {rng.min_z:g}-{rng.max_z:g}")
            lines.append(f'  <range min_z="{rng.min_z:g}" max_z="{rng.max_z:g}">')
            for k, v in sorted(settings.items()):
                lines.append(f'   <option opt_key="{k}">{_xml_text(v)}</option>')
            lines.append("  </range>")
            count += 1
        lines.append(" </object>")
    lines.append("</objects>")
    if count == 0:
        return None, 0
    return "\n".join(lines) + "\n", count


def _build_layer_heights(project: BambuProject, selected_items, id_map: dict):
    if not project.layer_heights:
        return None
    index_map = _object_index_map(project, selected_items, id_map)
    lines = []
    for src_idx, profile in project.layer_heights.items():
        out_id = index_map.get(src_idx)
        if out_id is None:
            continue
        values = [v for v in profile.split(";") if v.strip()]
        if len(values) <= 4 or len(values) % 2:
            continue
        lines.append(f"object_id={out_id}|" + ";".join(values))
    return ("\n".join(lines) + "\n") if lines else None


def _xml_text(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _rels_xml(with_thumbnail: bool) -> str:
    thumb = (
        f' <Relationship Target="/Metadata/thumbnail.png" Id="rel-2" Type="{ns.REL_TYPE_THUMBNAIL}"/>\n'
        if with_thumbnail
        else ""
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<Relationships xmlns="{ns.RELS}">\n'
        f' <Relationship Target="/{ROOT_MODEL}" Id="rel-1" Type="{ns.REL_TYPE_STARTPART}"/>\n'
        f"{thumb}"
        "</Relationships>\n"
    )


def _pick_thumbnail(project: BambuProject, plate: int) -> Optional[bytes]:
    # Prefer a plate thumbnail, then any thumbnail.
    for name, data in project.raw_entries.items():
        low = name.lower()
        if low.rsplit("/", 1)[-1] == f"plate_{plate}.png":
            return data
    for name, data in project.raw_entries.items():
        if "thumbnail" in name.lower():
            return data
    return None


@contextmanager
def _output_archive(path: str):
    """Write ``path`` so that it is never left half written: a conversion that fails or
    is cut off keeps the previous file. The temporary file is this call's own, so two
    conversions to the same output cannot write into each other's."""
    fd, part = tempfile.mkstemp(prefix=os.path.basename(path) + ".", suffix=".part",
                                dir=os.path.dirname(os.path.abspath(path)))
    try:
        with os.fdopen(fd, "wb") as f:
            with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED, compresslevel=4) as archive:
                yield archive
        os.replace(part, path)
    finally:
        if os.path.exists(part):
            os.remove(part)
