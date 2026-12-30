"""Tests for the pure-stdlib STL/3MF mesh pipeline and Bambu settler."""

from __future__ import annotations

import base64
import importlib.util
import io
import json
import math
import struct
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MESH_PATH = ROOT / "dashboard" / "mesh_3mf.py"


def load_mesh_module():
    name = "hermes_3d_studio_mesh_3mf"
    existing = sys.modules.get(name)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(name, MESH_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def mesh():
    return load_mesh_module()


def cube_data(offset=(0.0, 0.0, 0.0), size=(10.0, 10.0, 10.0)):
    ox, oy, oz = offset
    dx, dy, dz = size
    points = [
        (ox, oy, oz),
        (ox + dx, oy, oz),
        (ox + dx, oy + dy, oz),
        (ox, oy + dy, oz),
        (ox, oy, oz + dz),
        (ox + dx, oy, oz + dz),
        (ox + dx, oy + dy, oz + dz),
        (ox, oy + dy, oz + dz),
    ]
    faces = [
        (0, 3, 2), (0, 2, 1),
        (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4),
        (3, 7, 6), (3, 6, 2),
        (0, 4, 7), (0, 7, 3),
        (1, 2, 6), (1, 6, 5),
    ]
    verts = [coord for point in points for coord in point]
    tris = [index for face in faces for index in face]
    return verts, tris, faces


def make_3mf(model_xml: str, extra_files: dict[str, bytes] | None = None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("3D/3dmodel.model", model_xml)
        for name, payload in (extra_files or {}).items():
            archive.writestr(name, payload)
    return buffer.getvalue()


def simple_3mf(
    verts: list[float],
    tris: list[int],
    triangle_pids: list[int | None] | None = None,
    colors: list[str] | None = None,
) -> bytes:
    palette = colors or ["#F9D72C"]
    color_elems = "".join(f'<color color="{color}"/>' for color in palette)
    vertices = "".join(
        f'<vertex x="{verts[i]}" y="{verts[i + 1]}" z="{verts[i + 2]}"/>'
        for i in range(0, len(verts), 3)
    )
    tri_xml = []
    for idx in range(0, len(tris), 3):
        p1 = ""
        if triangle_pids is not None and triangle_pids[idx // 3] is not None:
            p1 = f' p1="{triangle_pids[idx // 3]}"'
        tri_xml.append(
            f'<triangle v1="{tris[idx]}" v2="{tris[idx + 1]}" v3="{tris[idx + 2]}"{p1}/>'
        )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
        "<resources>"
        f'<colorgroup id="1">{color_elems}</colorgroup>'
        f'<object id="2" type="model" pid="1" pindex="0"><mesh>'
        f"<vertices>{vertices}</vertices><triangles>{''.join(tri_xml)}</triangles>"
        "</mesh></object></resources>"
        '<build><item objectid="2"/></build></model>'
    )
    return make_3mf(xml)


def test_analyze_mesh_3mf_matches_cube_metrics(mesh):
    verts, tris, faces = cube_data((0, 0, 0), (2, 3, 4))
    data = simple_3mf(verts, tris)
    metrics = mesh.analyze_mesh(data, "3mf")
    assert metrics["bbox"] == {
        "min": [0.0, 0.0, 0.0],
        "max": [2.0, 3.0, 4.0],
        "size": [2.0, 3.0, 4.0],
    }
    assert metrics["triangles"] == 12
    assert metrics["watertight"] is True
    assert metrics["volume"] == pytest.approx(24.0, rel=1e-5)
    assert mesh.analyze_mesh(data, ".3MF")["triangles"] == 12


def test_read_3mf_colors_components_and_transforms(mesh):
    # Child object file with a single colored triangle.
    child_xml = (
        '<?xml version="1.0"?>'
        '<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
        "<resources>"
        '<basematerials id="5"><base name="Red" displaycolor="#FF0000FF"/></basematerials>'
        '<colorgroup id="6"><color color="#00ff00"/><color color="#0000ff"/></colorgroup>'
        '<object id="7" type="model" pid="5" pindex="0"><mesh>'
        '<vertices><vertex x="0" y="0" z="0"/><vertex x="1" y="0" z="0"/>'
        '<vertex x="0" y="1" z="0"/></vertices>'
        '<triangles><triangle v1="0" v2="1" v3="2"/>'
        '<triangle v1="0" v2="1" v3="2" pid="6" p1="1"/></triangles>'
        "</mesh></object></resources><build/></model>"
    )
    root_xml = (
        '<?xml version="1.0"?>'
        '<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
        'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06">'
        "<resources>"
        '<object id="1" type="model"><components>'
        '<component objectid="7" p:path="/3D/Objects/child.model" '
        'transform="1 0 0 0 1 0 0 0 1 10 20 30"/>'
        "</components></object></resources>"
        '<build><item objectid="1" transform="1 0 0 0 1 0 0 0 1 5 0 0"/></build>'
        "</model>"
    )
    data = make_3mf(root_xml, {"3D/Objects/child.model": child_xml.encode("utf-8")})
    parsed = mesh.read_3mf(data)
    assert parsed["colors"] == ["#FF0000", "#0000FF"]
    assert parsed["tris"] == [0, 1, 2, 0, 1, 2]
    assert len(parsed["verts"]) == 9
    # Three shared vertices transformed by component (10,20,30) + item (5,0,0).
    assert parsed["verts"][0:3] == [15.0, 20.0, 30.0]
    assert parsed["verts"][3:6] == [16.0, 20.0, 30.0]
    assert parsed["verts"][6:9] == [15.0, 21.0, 30.0]


def test_read_stl_returns_flat_mesh_and_default_color(mesh):
    verts, tris, _faces = cube_data((0, 0, 0), (1, 1, 1))
    stl = mesh.mesh_to_binary_stl({"verts": verts, "tris": tris})
    parsed = mesh.read_stl(stl)
    assert len(parsed["colors"]) == 12
    assert set(parsed["colors"]) == {"#C0C0C0"}
    assert len(parsed["tris"]) == 36
    assert mesh.analyze_mesh(stl, "stl")["watertight"] is True


def test_mesh_to_binary_stl_format_and_unit_normals(mesh):
    mesh_dict = {
        "verts": [0, 0, 0, 2, 0, 0, 0, 3, 0],
        "tris": [0, 1, 2],
        "colors": ["#FF0000"],
    }
    data = mesh.mesh_to_binary_stl(mesh_dict)
    assert len(data) == 84 + 50
    count = struct.unpack_from("<I", data, 80)[0]
    assert count == 1
    values = struct.unpack_from("<12fH", data, 84)
    nx, ny, nz = values[0:3]
    assert math.isclose(math.sqrt(nx * nx + ny * ny + nz * nz), 1.0, rel_tol=1e-5)
    assert values[3:12] == (0.0, 0.0, 0.0, 2.0, 0.0, 0.0, 0.0, 3.0, 0.0)


def test_unpack_smart_monochrome_and_preview_positions(mesh):
    verts, tris, _faces = cube_data((0, 0, 0), (10, 20, 30))
    data = simple_3mf(verts, tris, colors=["#F9D72C"])
    smart = mesh.unpack_3mf(data)
    assert smart["monochrome"] is True
    assert smart["palette"] == []
    assert smart["triangles"] == 12
    assert smart["watertight"] is True
    assert len(smart["preview_parts"]) == 1
    part = smart["preview_parts"][0]
    assert part["color"] == "#F9D72C"
    assert part["filament"] == 1
    assert part["triangles"] == 12
    positions = struct.unpack(
        f"<{len(base64.b64decode(part['positions_b64'])) // 4}f",
        base64.b64decode(part["positions_b64"]),
    )
    indices = struct.unpack(
        f"<{len(base64.b64decode(part['indices_b64'])) // 4}I",
        base64.b64decode(part["indices_b64"]),
    )
    assert len(indices) == 36
    xs = positions[0::3]
    ys = positions[1::3]
    zs = positions[2::3]
    assert (min(xs), max(xs)) == pytest.approx((0.0, 10.0))
    assert (min(ys), max(ys)) == pytest.approx((0.0, 20.0))
    assert (min(zs), max(zs)) == pytest.approx((0.0, 30.0))

    explicit = mesh.unpack_3mf(data, source_has_color=True)
    assert explicit["monochrome"] is False
    assert explicit["palette"][0]["color"] == "#F9D72C"
    assert explicit["preview_parts"][0]["color"] == "#F9D72C"


def test_unpack_ranks_colors_by_area_and_remaps_beyond_limit(mesh):
    verts = [
        0, 0, 0, 10, 0, 0, 0, 10, 0,  # red triangle area 50
        0, 0, 5, 4, 0, 5, 0, 4, 5,  # blue triangle area 8
        0, 0, 10, 1, 0, 10, 0, 1, 10,  # green triangle area 0.5
    ]
    tris = [0, 1, 2, 3, 4, 5, 6, 7, 8]
    data = simple_3mf(verts, tris, triangle_pids=[0, 1, 2], colors=["#FF0000", "#0000FF", "#00FF00"])
    unpacked = mesh.unpack_3mf(data, max_filaments=2)
    assert [entry["color"] for entry in unpacked["palette"]] == ["#FF0000", "#0000FF"]
    assert unpacked["palette"][0]["triangles"] == 2
    assert unpacked["palette"][0]["area"] == pytest.approx(50.0 + 0.5)
    assert unpacked["palette"][1]["triangles"] == 1
    assert sum(entry["triangles"] for entry in unpacked["palette"]) == 3
    assert len(unpacked["preview_parts"]) == 2
    # Raw mesh still round-trips into binary STL.
    stl = mesh.mesh_to_binary_stl(unpacked["mesh"])
    assert len(stl) == 84 + 50 * 3


def test_parse_slicer_markers_forms_and_errors():
    mesh = load_mesh_module()
    parsed = mesh.parse_slicer_markers(
        [
            'ECHO: ["3d:plates", "Plate", 3, 1]',
            'ECHO: "pi:solid", [0, 0, 10, 20]',
            'ECHO: ["3d:solid", [10, 10, 20, 20]]',
            'ECHO: "hello world"',
        ]
    )
    assert parsed["plates"] == {"param": "Plate", "count": 3, "current": 1}
    assert parsed["solid_regions"] == [
        (0.0, 0.0, 10.0, 20.0),
        (10.0, 10.0, 20.0, 20.0),
    ]
    assert parsed["user_echo"] == [
        '"hello world"',
    ]
    assert parsed["marker_notes"] == [
        "Multi-plate: Plate 1/3",
        "Solid infill: 2 region(s)",
    ]
    fallback = mesh.parse_slicer_markers(['"pi:plates", "Stage", 2, 2'])
    assert fallback["plates"] == {"param": "Stage", "count": 2, "current": 2}
    assert fallback["solid_regions"] == []
    assert fallback["user_echo"] == []
    assert fallback["marker_notes"] == ["Multi-plate: Plate 2/2"]

    for bad in (
        ['["3d:plates", "Plate", 0, 1]'],
        ['["3d:plates", "Plate", 17, 1]'],
        ['["3d:plates", "Plate", 2, 3]'],
        ['["3d:plates", 123, 2, 1]'],
        ['["3d:plates", "Plate", "2", 1]'],
        ['["3d:solid", [0, 0, 10]]'],
        ['["3d:solid", [0, 0, 10, "20"]]'],
        ['["3d:solid", [10, 0, 0, 20]]'],
        ['["3d:plates", "Plate", 2]'],
        ['not json "3d:plates" marker'],
    ):
        with pytest.raises(ValueError):
            mesh.parse_slicer_markers(bad)


def test_paint_code_encoding(mesh):
    assert mesh.paint_code(1) == "4"
    assert mesh.paint_code(2) == "8"
    assert mesh.paint_code(3) == "0C"
    assert mesh.paint_code(4) == "1C"
    assert mesh.paint_code(9) == "6C"
    with pytest.raises(ValueError):
        mesh.paint_code(0)


def test_build_bambu_3mf_paints_centers_and_writes_project_files(mesh):
    verts, tris, _faces = cube_data((0, 0, 0), (10, 10, 10))
    colors = ["#FF0000"] * 6 + ["#0000FF"] * 6
    raw = mesh.build_bambu_3mf(
        [{"mesh": {"verts": verts, "tris": tris, "colors": colors}, "solid_regions": []}],
        palette=[
            {"name": "Color 1", "color": "#FF0000", "filament": 1},
            {"name": "Color 2", "color": "#0000FF", "filament": 2},
        ],
        mapping={"#FF0000": "1", "#0000FF": "2"},
        monochrome=False,
        name="two-color",
    )
    archive = zipfile.ZipFile(io.BytesIO(raw))
    names = set(archive.namelist())
    assert {
        "3D/3dmodel.model",
        "3D/Objects/object_1.model",
        "Metadata/model_settings.config",
        "[Content_Types].xml",
        "_rels/.rels",
        "3D/_rels/3dmodel.model.rels",
    } <= names
    object_xml = archive.read("3D/Objects/object_1.model").decode("utf-8")
    assert object_xml.count('paint_color="8"') == 6
    assert 'paint_color="4"' not in object_xml
    # Vertices are centered in XY and stand on Z=0.
    import xml.etree.ElementTree as ET

    root = ET.fromstring(object_xml)
    xs, ys, zs = [], [], []
    for element in root.iter():
        if element.tag.endswith("vertex"):
            xs.append(float(element.attrib["x"]))
            ys.append(float(element.attrib["y"]))
            zs.append(float(element.attrib["z"]))
    assert (min(xs), max(xs)) == pytest.approx((-5.0, 5.0))
    assert (min(ys), max(ys)) == pytest.approx((-5.0, 5.0))
    assert (min(zs), max(zs)) == pytest.approx((0.0, 10.0))

    root_xml = archive.read("3D/3dmodel.model").decode("utf-8")
    assert "1 0 0 0 1 0 0 0 1 128 128 0" in root_xml
    config = archive.read("Metadata/model_settings.config").decode("utf-8")
    assert 'subtype="normal_part"' in config


def test_build_bambu_3mf_monochrome_omits_paint_and_multiplate_transforms(mesh):
    verts = [0, 0, 0, 10, 0, 0, 0, 10, 0]
    tris = [0, 1, 2]
    plate = {"mesh": {"verts": verts, "tris": tris, "colors": ["#F9D72C"]}, "solid_regions": []}
    raw = mesh.build_bambu_3mf(
        [plate, plate],
        palette=[],
        mapping={},
        monochrome=True,
        name="mono",
    )
    archive = zipfile.ZipFile(io.BytesIO(raw))
    assert "paint_color" not in archive.read("3D/Objects/object_1.model").decode("utf-8")
    root_xml = archive.read("3D/3dmodel.model").decode("utf-8")
    assert "1 0 0 0 1 0 0 0 1 128 128 0" in root_xml
    assert "1 0 0 0 1 0 0 0 1 435.2 128 0" in root_xml
    assert "3D/Objects/object_2.model" in archive.namelist()


def test_build_bambu_3mf_solid_regions_split_and_reject_boundaries(mesh):
    v1, t1, _ = cube_data((0, 0, 0), (2, 2, 2))
    v2, t2, _ = cube_data((10, 10, 0), (2, 2, 2))
    offset = len(v1) // 3
    verts = v1 + v2
    tris = t1 + [index + offset for index in t2]
    colors = ["#FF0000"] * (len(tris) // 3)
    raw = mesh.build_bambu_3mf(
        [
            {
                "mesh": {"verts": verts, "tris": tris, "colors": colors},
                "solid_regions": [(-1, -1, 3, 3)],
            }
        ],
        palette=[{"name": "Color 1", "color": "#FF0000", "filament": 1}],
        mapping={"#FF0000": "1"},
        monochrome=False,
        name="solid",
    )
    archive = zipfile.ZipFile(io.BytesIO(raw))
    object_xml = archive.read("3D/Objects/object_1.model").decode("utf-8")
    assert object_xml.count("<object ") == 2
    config = archive.read("Metadata/model_settings.config").decode("utf-8")
    assert 'key="sparse_infill_density" value="100%"' in config
    assert 'key="sparse_infill_pattern" value="zig-zag"' in config

    with pytest.raises(ValueError):
        mesh.build_bambu_3mf(
            [
                {
                    "mesh": {"verts": verts, "tris": tris, "colors": colors},
                    "solid_regions": [(-1, -1, 1, 3)],
                }
            ],
            palette=[],
            mapping={},
            monochrome=True,
            name="cross",
        )
    with pytest.raises(ValueError):
        mesh.build_bambu_3mf(
            [
                {
                    "mesh": {"verts": verts, "tris": tris, "colors": colors},
                    "solid_regions": [(50, 50, 60, 60)],
                }
            ],
            palette=[],
            mapping={},
            monochrome=True,
            name="empty",
        )


def _raw_two_plate_3mf(mesh):
    verts, tris, _faces = cube_data((0, 0, 0), (10, 10, 10))
    plate = {
        "mesh": {"verts": verts, "tris": tris, "colors": ["#FF0000"] * 12},
        "solid_regions": [],
    }
    return mesh.build_bambu_3mf(
        [plate, plate],
        palette=[{"name": "Color 1", "color": "#FF0000", "filament": 1}],
        mapping={"#FF0000": "1"},
        monochrome=False,
        name="two",
    )


def _bundle():
    return {
        "machine": {
            "name": "Bambu Lab A1 0.4 nozzle",
            "area": [0, 0, 180, 180],
            "reach": [10, 20, 170, 160],
            "tower": [90, 90],
            "settings": {
                "name": "Bambu Lab A1 0.4 nozzle",
                "printer_model": "A1",
                "printable_area": ["0x0", "180x0", "180x180", "0x180"],
            },
        },
        "process": {
            "name": "0.20mm Standard @BBL A1",
            "settings": {
                "name": "0.20mm Standard @BBL A1",
                "wall_loops": "2",
                "wipe_tower_x": ["250"],
                "wipe_tower_y": ["-5"],
                "sparse_infill_density": "15%",
            },
        },
        "filaments": [
            {
                "name": "Bambu PLA Basic @BBL A1",
                "color": "#FF0000",
                "settings": {
                    "name": "Bambu PLA Basic @BBL A1",
                    "filament_id": "GFA00",
                    "filament_type": "PLA",
                    "nozzle_temperature": ["220"],
                },
            }
        ],
        "colors": ["#FF0000"],
    }


def test_settle_fallback_geometry_only_returns_input(mesh):
    raw = _raw_two_plate_3mf(mesh)
    settled, tier = mesh.settle_bambu_3mf(raw)
    assert settled == raw
    assert tier == "geometry_only"
    settled, tier = mesh.settle_bambu_3mf(raw, cli_path="/nonexistent")
    assert settled == raw and tier == "geometry_only"
    settled, tier = mesh.settle_bambu_3mf(
        raw, bundle=_bundle(), allow_profile_json=False
    )
    assert settled == raw and tier == "geometry_only"


def test_settle_profile_json_tier_clamps_tower_expands_plates_and_repositions(mesh):
    raw = _raw_two_plate_3mf(mesh)
    settled, tier = mesh.settle_bambu_3mf(
        raw,
        bundle=_bundle(),
        overrides={"wall_loops": 6, "enable_support": True},
        bed_type="Cool Plate",
    )
    assert tier == "profile_json"
    archive = zipfile.ZipFile(io.BytesIO(settled))
    config = json.loads(archive.read("Metadata/project_settings.config"))
    assert config["printer_settings_id"] == "Bambu Lab A1 0.4 nozzle"
    assert config["print_settings_id"] == "0.20mm Standard @BBL A1 - Copy"
    assert config["curr_bed_type"] == "Cool Plate"
    assert config["filament_settings_id"] == ["Bambu PLA Basic @BBL A1"]
    assert config["filament_colour"] == ["#FF0000"]
    assert config["wall_loops"] == "6"
    assert config["enable_support"] == "1"
    slot_keys = config["different_settings_to_system"][0].split(";")
    assert "wall_loops" in slot_keys and "enable_support" in slot_keys
    assert config["wipe_tower_x"] == ["170", "170"]
    assert config["wipe_tower_y"] == ["20", "20"]
    root_xml = archive.read("3D/3dmodel.model").decode("utf-8")
    # Repositioned onto 180x180 area: plate 1 center (90,90), plate 2 grid right.
    assert "1 0 0 0 1 0 0 0 1 90 90 0" in root_xml
    assert "1 0 0 0 1 0 0 0 1 306 90 0" in root_xml

    again, tier2 = mesh.settle_bambu_3mf(settled, bundle=_bundle())
    assert tier2 == "profile_json"
    config2 = json.loads(zipfile.ZipFile(io.BytesIO(again)).read("Metadata/project_settings.config"))
    assert config2["print_settings_id"].endswith("- Copy")


def test_settle_studio_cli_tier_uses_template_config(mesh, tmp_path):
    cli = tmp_path / "fake-bambu-studio.py"
    cli.write_text(
        f"""#!{sys.executable}
import json
import sys
import zipfile
from pathlib import Path

args = sys.argv[1:]
assert "--allow-mix-temp" in args
assert "--slice" in args
assert "--load-settings" in args
assert "--load-filaments" in args
outdir = Path(args[args.index("--outputdir") + 1])
export = args[args.index("--export-3mf") + 1]
target = outdir / export
model = (
    '<?xml version="1.0"?>'
    '<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
    "<resources/><build/></model>"
)
with zipfile.ZipFile(target, "w") as archive:
    archive.writestr("3D/3dmodel.model", model)
    archive.writestr(
        "Metadata/project_settings.config",
        json.dumps({{
            "print_settings_id": "0.20mm Standard @BBL A1",
            "printer_settings_id": "Bambu Lab A1 0.4 nozzle",
            "from": "studio-template",
            "wipe_tower_x": ["250"],
            "wipe_tower_y": ["-5"],
        }}),
    )
""",
        encoding="utf-8",
    )
    cli.chmod(0o755)
    raw = _raw_two_plate_3mf(mesh)
    settled, tier = mesh.settle_bambu_3mf(
        raw,
        bundle=_bundle(),
        overrides={"wall_loops": "4"},
        cli_path=str(cli),
    )
    assert tier == "studio_cli"
    config = json.loads(zipfile.ZipFile(io.BytesIO(settled)).read("Metadata/project_settings.config"))
    assert config["from"] == "studio-template"
    assert config["print_settings_id"] == "0.20mm Standard @BBL A1 - Copy"
    assert config["curr_bed_type"] == "Textured PEI Plate"
    assert config["wall_loops"] == "4"
    assert "wall_loops" in config["different_settings_to_system"][0]
    assert config["wipe_tower_x"] == ["170", "170"]


def test_read_3mf_rejects_oversized_decompressed_member(mesh, monkeypatch):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("3D/3dmodel.model", "<model>" + ("A" * 2048) + "</model>")
    monkeypatch.setattr(mesh, "MAX_ZIP_ENTRY_BYTES", 256)
    with pytest.raises(ValueError, match="maximum decompressed size"):
        mesh.read_3mf(buf.getvalue())


def test_build_bambu_3mf_native_bambu_schema_ids_and_model_settings(mesh):
    import xml.etree.ElementTree as ET

    v1, t1, _ = cube_data((0, 0, 0), (2, 2, 2))
    v2, t2, _ = cube_data((10, 10, 0), (2, 2, 2))
    offset = len(v1) // 3
    solid_plate = {
        "mesh": {
            "verts": v1 + v2,
            "tris": t1 + [idx + offset for idx in t2],
            "colors": ["#0000FF"] * 12 + ["#FF0000"] * 12,
        },
        "solid_regions": [(-1, -1, 3, 3)],
    }
    plain_plate = {
        "mesh": {"verts": v1, "tris": t1, "colors": ["#0000FF"] * 12},
        "solid_regions": [],
    }
    raw = mesh.build_bambu_3mf(
        [solid_plate, plain_plate],
        palette=[
            {"name": "Red", "color": "#FF0000", "filament": 1},
            {"name": "Blue", "color": "#0000FF", "filament": 2},
        ],
        mapping={"#FF0000": "1", "#0000FF": "2"},
        monochrome=False,
        name="native-schema",
    )
    archive = zipfile.ZipFile(io.BytesIO(raw))
    root_xml = archive.read("3D/3dmodel.model").decode("utf-8")
    assert 'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021"' in root_xml
    assert 'requiredextensions="p"' in root_xml
    assert "BambuStudio-" in root_xml
    assert 'name="BambuStudio:3mfVersion">1<' in root_xml
    root = ET.fromstring(root_xml)
    p_uuid = "{http://schemas.microsoft.com/3dmanufacturing/production/2015/06}UUID"
    build_elem = next(el for el in root if el.tag.endswith("build"))
    assert p_uuid in build_elem.attrib
    wrapper_ids = []
    for el in root.iter():
        if el.tag.endswith("object"):
            assert p_uuid in el.attrib
            wrapper_ids.append(el.attrib["id"])
    assert wrapper_ids == ["2", "5"]

    obj1_xml = archive.read("3D/Objects/object_1.model").decode("utf-8")
    obj2_xml = archive.read("3D/Objects/object_2.model").decode("utf-8")
    assert 'requiredextensions="p"' in obj1_xml
    assert 'name="BambuStudio:3mfVersion">1<' in obj1_xml
    assert 'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021"' in obj1_xml
    obj1_ids = [el.attrib["id"] for el in ET.fromstring(obj1_xml).iter() if el.tag.endswith("object")]
    obj2_ids = [el.attrib["id"] for el in ET.fromstring(obj2_xml).iter() if el.tag.endswith("object")]
    assert obj1_ids == ["1", "3"]
    assert obj2_ids == ["4"]
    assert set(wrapper_ids).isdisjoint(obj1_ids)
    assert set(wrapper_ids).isdisjoint(obj2_ids)
    assert set(obj1_ids).isdisjoint(obj2_ids)

    config_xml = archive.read("Metadata/model_settings.config").decode("utf-8")
    assert "source_file" not in config_xml
    config = ET.fromstring(config_xml)
    tags = [child.tag for child in list(config)]
    assert tags == ["object", "object", "plate", "plate"]
    for part in config.iter("part"):
        meta = {m.attrib["key"]: m.attrib["value"] for m in part.findall("metadata")}
        assert meta["matrix"] == "1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"
    solid_part = next(
        part
        for part in config.iter("part")
        if part.attrib["id"] == "3"
    )
    solid_meta = {m.attrib["key"]: m.attrib["value"] for m in solid_part.findall("metadata")}
    assert solid_meta["extruder"] == "2"
    assert solid_meta["sparse_infill_density"] == "100%"
    assert solid_meta["sparse_infill_pattern"] == "zig-zag"
    plates_elem = config.findall("plate")
    for idx, expected_oid in enumerate(("2", "5"), start=1):
        inst = plates_elem[idx - 1].find("model_instance")
        assert inst is not None
        inst_meta = {m.attrib["key"]: m.attrib["value"] for m in inst.findall("metadata")}
        assert inst_meta["object_id"] == expected_oid
        assert inst_meta["instance_id"] == "0"
        assert inst_meta["identify_id"] == str(idx)

    # Also verify pure multi-plate (1 part per plate) uses 1/2 and 3/4.
    two_plain = mesh.build_bambu_3mf(
        [plain_plate, plain_plate],
        palette=[{"name": "Blue", "color": "#0000FF", "filament": 1}],
        mapping={"#0000FF": "1"},
        monochrome=True,
        name="two-plain",
    )
    two_zip = zipfile.ZipFile(io.BytesIO(two_plain))
    p1_ids = [el.attrib["id"] for el in ET.fromstring(two_zip.read("3D/Objects/object_1.model")).iter() if el.tag.endswith("object")]
    p2_ids = [el.attrib["id"] for el in ET.fromstring(two_zip.read("3D/Objects/object_2.model")).iter() if el.tag.endswith("object")]
    w_ids = [el.attrib["id"] for el in ET.fromstring(two_zip.read("3D/3dmodel.model")).iter() if el.tag.endswith("object")]
    assert (p1_ids, w_ids[0], p2_ids, w_ids[1]) == (["1"], "2", ["3"], "4")


def test_settle_profile_json_preserves_bambu_ns_and_normalizes_filament_arrays(mesh):
    raw = _raw_two_plate_3mf(mesh)
    bundle = _bundle()
    bundle["machine"]["settings"].update(
        {
            "type": "machine",
            "instantiation": "true",
            "compatible_printers": ["Bambu Lab A1"],
        }
    )
    bundle["process"]["settings"].update(
        {
            "type": "process",
            "instantiation": "true",
            "compatible_printers": ["Bambu Lab A1 0.4 nozzle"],
            "compatible_prints": ["0.20mm"],
        }
    )
    bundle["filaments"] = [
        {
            "name": "PLA Red",
            "color": "#FF0000",
            "settings": {
                "name": "PLA Red",
                "filament_id": "GFA00",
                "nozzle_temperature": ["220", "215"],
                "empty_list_key": [],
                "compatible_printers": ["Bambu Lab A1 0.4 nozzle"],
            },
        },
        {
            "name": "PLA Blue",
            "color": "#0000FF",
            "settings": {
                "name": "PLA Blue",
                "filament_id": "GFA01",
                "nozzle_temperature": ["210"],
                "empty_list_key": ["val"],
            },
        },
    ]
    settled, tier = mesh.settle_bambu_3mf(raw, bundle=bundle)
    assert tier == "profile_json"
    archive = zipfile.ZipFile(io.BytesIO(settled))
    root_xml = archive.read("3D/3dmodel.model").decode("utf-8")
    assert 'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021"' in root_xml
    assert "BambuStudio-" in root_xml
    assert 'name="BambuStudio:3mfVersion">1<' in root_xml
    config = json.loads(archive.read("Metadata/project_settings.config"))
    assert config["name"] == "project_settings"
    assert config["from"] == "project"
    assert config["version"] == "02.00.00.00"
    for stripped in ("type", "instantiation", "compatible_printers", "compatible_prints"):
        assert stripped not in config
    assert config["filament_ids"] == ["GFA00", "GFA01"]
    assert config["nozzle_temperature"] == ["220", "210"]
    assert config["empty_list_key"] == ["", "val"]

    # Single-plate project_settings.config must be strictly strings or list[str],
    # including wipe_tower_x/y and numeric/bool inputs.
    verts, tris, _ = cube_data((0, 0, 0), (10, 10, 10))
    single_raw = mesh.build_bambu_3mf(
        [{"mesh": {"verts": verts, "tris": tris, "colors": ["#F9D72C"] * 12}, "solid_regions": []}],
        palette=[],
        mapping={},
        monochrome=True,
        name="single",
    )
    single_bundle = _bundle()
    single_bundle["process"]["settings"].pop("wipe_tower_x", None)
    single_bundle["process"]["settings"].pop("wipe_tower_y", None)
    single_bundle["process"]["settings"]["wall_loops"] = 3
    single_bundle["process"]["settings"]["enable_support"] = False
    single_settled, _tier = mesh.settle_bambu_3mf(single_raw, bundle=single_bundle)
    single_cfg = json.loads(
        zipfile.ZipFile(io.BytesIO(single_settled)).read("Metadata/project_settings.config")
    )
    assert single_cfg["name"] == "project_settings"
    assert single_cfg["from"] == "project"
    assert single_cfg["version"] == "02.00.00.00"
    assert single_cfg["wipe_tower_x"] == ["90"]
    assert single_cfg["wipe_tower_y"] == ["90"]
    for key, val in single_cfg.items():
        if isinstance(val, list):
            assert all(isinstance(item, str) for item in val), (key, val)
        else:
            assert isinstance(val, str), (key, val)


def test_unpack_3mf_collapses_openscad_default_cut_color_when_uncolored(mesh):
    verts, tris, _ = cube_data((0, 0, 0), (10, 10, 10))
    data = simple_3mf(
        verts,
        tris,
        triangle_pids=[0] * 6 + [1] * 6,
        colors=["#F9D72C", "#9DCB51"],
    )

    uncolored = mesh.unpack_3mf(data, source_has_color=False)
    assert uncolored["monochrome"] is True
    assert uncolored["palette"] == []
    assert len(uncolored["preview_parts"]) == 1

    explicit = mesh.unpack_3mf(data, source_has_color=True)
    assert explicit["monochrome"] is False
    assert len(explicit["palette"]) == 2
    assert {entry["color"] for entry in explicit["palette"]} == {"#F9D72C", "#9DCB51"}
