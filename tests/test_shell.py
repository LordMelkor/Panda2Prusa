"""Objects made of coloured parts become one solid painted on its outside."""

import json
import re
import zipfile

import numpy as np
import pytest

from panda2prusa.convert import coloured_part_objects, convert_file, describe
from panda2prusa.shell import ShellPart, base_state, paint_shell

_CUBE_TRIS = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
              (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]


def _box(x0, x1, y0=0.0, y1=10.0, z0=0.0, z1=10.0):
    vertices = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
                (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    return np.array(vertices, dtype=float), np.array(_CUBE_TRIS)


def _part(state, *bounds):
    vertices, triangles = _box(*bounds)
    return ShellPart(vertices, triangles, state)


def _state_at(shell, point, normal):
    """State of the surface triangles whose centre is ``point`` along ``normal``."""
    v = shell.vertices[shell.triangles]
    centres = v.mean(axis=1)
    normals = np.cross(v[:, 1] - v[:, 0], v[:, 2] - v[:, 0])
    normals /= np.linalg.norm(normals, axis=1)[:, None]
    axis = int(np.argmax(np.abs(normal)))
    hits = (np.abs(centres[:, axis] - point[axis]) < 1e-6) & (normals @ np.array(normal) > 0.99)
    others = [i for i in range(3) if i != axis]
    for i in others:
        if point[i] is not None:
            hits &= np.abs(centres[:, i] - point[i]) < 2.5
    return set(shell.states[hits].tolist())


def _volume(shell):
    v = shell.vertices[shell.triangles]
    return float(np.einsum("ij,ij->i", v[:, 0], np.cross(v[:, 1], v[:, 2])).sum() / 6)


def test_later_part_wins_and_only_the_outside_remains():
    shell = paint_shell([_part(1, 0, 10), _part(2, 5, 15)])
    assert _volume(shell) == pytest.approx(10 * 10 * 15)  # no walls left inside
    assert _state_at(shell, (0, None, None), (-1, 0, 0)) == {1}
    assert _state_at(shell, (15, None, None), (1, 0, 0)) == {2}
    assert _state_at(shell, (2.5, 5, 10), (0, 0, 1)) == {1}
    assert _state_at(shell, (7.5, 5, 10), (0, 0, 1)) == {2}  # the overlap shows the later part


def test_a_hidden_part_paints_nothing():
    shell = paint_shell([_part(1, 0, 10), _part(3, 2, 8, 2, 8, 2, 8), _part(2, 0, 10)])
    assert set(shell.states.tolist()) == {2}


def test_base_is_the_largest_surface():
    shell = paint_shell([_part(1, 0, 10), _part(2, 9, 10)])
    assert base_state(shell) == 1


def test_inside_out_part_is_refused():
    vertices, triangles = _box(0, 10)
    with pytest.raises(ValueError, match="inside out"):
        paint_shell([ShellPart(vertices, triangles[:, ::-1], 1), _part(2, 5, 15)])


def test_open_part_is_refused():
    vertices, triangles = _box(0, 10)
    with pytest.raises(ValueError, match="closed solid"):
        paint_shell([ShellPart(vertices, triangles[:-1], 1), _part(2, 5, 15)])


def _mesh_xml(vertices, triangles):
    vs = "".join(f'<vertex x="{x:g}" y="{y:g}" z="{z:g}"/>' for x, y, z in vertices)
    ts = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in triangles)
    return f"<mesh><vertices>{vs}</vertices><triangles>{ts}</triangles></mesh>"


def _project(path, parts, part_settings=None):
    """One object whose parts are ``parts``: [(extruder, mesh xml[, subtype])], in volume order."""
    objects = "".join(f'<object id="{i}" type="model">{part[1]}</object>' for i, part in enumerate(parts, 1))
    components = "".join(f'<component objectid="{i}"/>' for i in range(1, len(parts) + 1))
    root = len(parts) + 1
    model = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
        '<metadata name="Application">BambuStudio-02.08.00.50</metadata>'
        f'<resources>{objects}<object id="{root}" type="model"><components>{components}</components></object></resources>'
        f'<build><item objectid="{root}" transform="1 0 0 0 1 0 0 0 1 100 100 0" printable="1"/></build></model>'
    )
    settings = f'<?xml version="1.0" encoding="UTF-8"?><config><object id="{root}"><metadata key="name" value="sign"/><metadata key="extruder" value="1"/>'
    for i, (extruder, _mesh, *subtype) in enumerate(parts, 1):
        extra = "".join(f'<metadata key="{k}" value="{v}"/>' for k, v in (part_settings or {}).get(i, {}).items())
        settings += (f'<part id="{i}" subtype="{subtype[0] if subtype else "normal_part"}"><metadata key="name" value="part {i}"/>'
                     f'<metadata key="extruder" value="{extruder}"/>{extra}</part>')
    settings += f'</object><plate><metadata key="plater_id" value="1"/><model_instance><metadata key="object_id" value="{root}"/><metadata key="instance_id" value="0"/></model_instance></plate></config>'
    project = {"filament_colour": ["#FF0000", "#00FF00"], "filament_type": ["PLA", "PLA"], "layer_height": "0.2"}
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr("_rels/.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"/>')
        z.writestr("3D/3dmodel.model", model)
        z.writestr("Metadata/model_settings.config", settings)
        z.writestr("Metadata/project_settings.config", json.dumps(project))
    return str(path)


def _volumes(path):
    with zipfile.ZipFile(path) as z:
        config = z.read("Metadata/Slic3r_PE_model.config").decode()
        model = z.read("3D/3dmodel.model").decode()
    extruders = re.findall(r'<volume [^>]*>.*?key="extruder" value="(\d+)"', config, re.S)
    return extruders, model.count("slic3rpe:mmu_segmentation=")


@pytest.fixture
def two_colour(tmp_path):
    return _project(tmp_path / "sign.3mf", [(1, _mesh_xml(*_box(0, 10))), (2, _mesh_xml(*_box(5, 15)))])


def test_coloured_parts_become_one_painted_volume(two_colour, tmp_path):
    assert coloured_part_objects(describe(two_colour)) == ["sign"]
    result = convert_file(two_colour, str(tmp_path / "out.3mf"), settings=False)
    extruders, painted = _volumes(tmp_path / "out.3mf")
    assert len(extruders) == 1 and painted > 0
    assert result.stats.parts_merged == 2


def test_keep_parts_writes_one_volume_per_part(two_colour, tmp_path):
    result = convert_file(two_colour, str(tmp_path / "out.3mf"), settings=False, merge_parts=False)
    assert _volumes(tmp_path / "out.3mf") == (["1", "2"], 0)
    assert result.stats.parts_merged == 0


def test_part_with_its_own_settings_keeps_the_parts(tmp_path):
    src = _project(tmp_path / "sign.3mf", [(1, _mesh_xml(*_box(0, 10))), (2, _mesh_xml(*_box(5, 15)))],
                   part_settings={2: {"wall_loops": "4"}})
    assert coloured_part_objects(describe(src)) == []
    convert_file(src, str(tmp_path / "out.3mf"), settings=False)
    assert _volumes(tmp_path / "out.3mf") == (["1", "2"], 0)


def test_open_part_keeps_the_parts_with_a_warning(tmp_path):
    vertices, triangles = _box(0, 10)
    src = _project(tmp_path / "sign.3mf", [(1, _mesh_xml(vertices, triangles[:-1])), (2, _mesh_xml(*_box(5, 15)))])
    result = convert_file(src, str(tmp_path / "out.3mf"), settings=False)
    assert _volumes(tmp_path / "out.3mf") == (["1", "2"], 0)
    assert any("kept as separate parts" in w for w in result.stats.warnings)


@pytest.mark.parametrize("flag, volumes", [("--merge-parts", 1), ("--keep-parts", 2), (None, 1)])
def test_cli_flags_choose_without_asking(two_colour, tmp_path, monkeypatch, flag, volumes):
    from panda2prusa import cli

    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("asked"))
    out = str(tmp_path / "out.3mf")
    assert cli.main([two_colour, out, "--no-settings"] + ([flag] if flag else [])) == 0
    assert len(_volumes(out)[0]) == volumes


def test_inside_out_part_keeps_the_parts_with_a_warning(tmp_path):
    vertices, triangles = _box(0, 10)
    src = _project(tmp_path / "sign.3mf", [(1, _mesh_xml(vertices, triangles[:, ::-1])), (2, _mesh_xml(*_box(5, 15)))])
    result = convert_file(src, str(tmp_path / "out.3mf"), settings=False)
    assert _volumes(tmp_path / "out.3mf") == (["1", "2"], 0)
    assert any("inside out" in w for w in result.stats.warnings)


def test_negative_volume_ahead_of_a_part_keeps_the_parts(tmp_path):
    """A slot cut into the block, then an insert filling it: the cut must not reach the insert."""
    src = _project(tmp_path / "sign.3mf", [
        (1, _mesh_xml(*_box(0, 20))),
        (1, _mesh_xml(*_box(5, 15, 2, 8, 5, 11)), "negative_part"),
        (2, _mesh_xml(*_box(5, 15, 2, 8, 5, 10))),
    ])
    assert coloured_part_objects(describe(src)) == []
    result = convert_file(src, str(tmp_path / "out.3mf"), settings=False)
    assert result.stats.parts_merged == 0


def test_negative_volume_after_the_parts_follows_the_painted_volume(tmp_path):
    src = _project(tmp_path / "sign.3mf", [
        (1, _mesh_xml(*_box(0, 10))),
        (2, _mesh_xml(*_box(5, 15))),
        (1, _mesh_xml(*_box(2, 4, 2, 4, 5, 11)), "negative_part"),
    ])
    result = convert_file(src, str(tmp_path / "out.3mf"), settings=False)
    with zipfile.ZipFile(tmp_path / "out.3mf") as z:
        config = z.read("Metadata/Slic3r_PE_model.config").decode()
    assert result.stats.parts_merged == 2
    assert re.findall(r'key="volume_type" value="(\w+)"', config) == ["ModelPart", "NegativeVolume"]


def test_painted_part_is_not_offered_or_merged(tmp_path):
    vertices, triangles = _box(0, 10)
    mesh = _mesh_xml(vertices, triangles).replace('<triangle v1="0" v2="2" v3="1"/>',
                                                  '<triangle v1="0" v2="2" v3="1" paint_color="8"/>')
    src = _project(tmp_path / "sign.3mf", [(1, mesh), (2, _mesh_xml(*_box(5, 15)))])
    assert coloured_part_objects(describe(src)) == []
    assert convert_file(src, str(tmp_path / "out.3mf"), settings=False).stats.parts_merged == 0


def test_parts_mapped_to_one_extruder_are_not_offered(two_colour):
    assert coloured_part_objects(describe(two_colour), extruder_map={2: 1}) == []
