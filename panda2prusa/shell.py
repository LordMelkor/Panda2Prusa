"""Turn an object made of overlapping coloured parts into one painted solid.

Bambu Studio and PrusaSlicer resolve overlapping parts by order: a later part wins.
PrusaSlicer's multi-material painting colours a layer from the painted outer surface
(top and bottom faces to the solid-shell depth, side walls inwards), so only the
object's outside needs colour. ``paint_shell`` cuts each part down to what it shows,
unions the pieces into the outer surface and keeps, for every surface triangle, the
part it came from. Inner layers then print mostly in the edge colour, with far fewer
tool changes than one full-depth part per colour.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Sequence

import numpy as np
import manifold3d


@dataclass
class ShellPart:
    vertices: np.ndarray  # (n, 3) float64, object coordinates
    triangles: np.ndarray  # (m, 3) int, counter-clockwise seen from outside
    state: int  # extruder painted on this part's visible surface


@dataclass
class Shell:
    vertices: np.ndarray  # (n, 3) float64
    triangles: np.ndarray  # (m, 3) int64
    states: np.ndarray  # (m,) extruder of each triangle


def _solid(part: ShellPart) -> Optional[manifold3d.Manifold]:
    if not len(part.triangles):
        return None
    mesh = manifold3d.Mesh64(
        vert_properties=np.ascontiguousarray(part.vertices, dtype=np.float64),
        tri_verts=np.ascontiguousarray(part.triangles, dtype=np.uint32),
    )
    mesh.merge()  # weld vertices that only share a position
    solid = manifold3d.Manifold(mesh)
    if solid.status() != manifold3d.Error.NoError:
        raise ValueError(f"not a closed solid ({solid.status().name})")
    v = part.vertices[part.triangles]
    if np.einsum("ij,ij->i", v[:, 0], np.cross(v[:, 1], v[:, 2])).sum() <= 0:
        raise ValueError("inside out (its faces point inwards)")
    return solid


def paint_shell(parts: Sequence[ShellPart]) -> Shell:
    """The outer surface of ``parts`` (in volume order, later parts winning where they
    overlap) with each triangle's state. Raises ValueError for a part that is not a
    closed, non-self-intersecting solid."""
    solids = [(_solid(part), part.state) for part in parts]
    covered = None
    pieces: List[manifold3d.Manifold] = []
    states = {}
    for solid, state in reversed(solids):
        if solid is None:
            continue
        visible = solid if covered is None else solid - covered
        covered = solid if covered is None else covered + solid
        if visible.is_empty():
            continue
        visible = visible.as_original()  # tag its triangles for the union below
        states[visible.original_id()] = state
        pieces.append(visible)
    if not pieces:
        raise ValueError("no solid parts")
    union = manifold3d.Manifold.batch_boolean(pieces, manifold3d.OpType.Add)
    mesh = union.to_mesh64()
    triangles = np.asarray(mesh.tri_verts, dtype=np.int64).reshape(-1, 3)
    tri_states = np.empty(len(triangles), dtype=np.int64)
    runs = np.asarray(mesh.run_index) // 3
    for index, original in enumerate(np.asarray(mesh.run_original_id)):
        tri_states[runs[index]:runs[index + 1]] = states[int(original)]
    vertices = np.asarray(mesh.vert_properties, dtype=np.float64).reshape(-1, mesh.vert_properties.shape[1])[:, :3]
    return Shell(vertices, triangles, tri_states)


def base_state(shell: Shell) -> int:
    """The state covering the most surface: the volume's own extruder, left unpainted."""
    v = shell.vertices[shell.triangles]
    areas = np.linalg.norm(np.cross(v[:, 1] - v[:, 0], v[:, 2] - v[:, 0]), axis=1)
    totals = {}
    for state in np.unique(shell.states):
        totals[int(state)] = float(areas[shell.states == state].sum())
    return max(sorted(totals), key=totals.get)
