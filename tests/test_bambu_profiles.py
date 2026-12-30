"""Tests for Bambu profile discovery, inheritance flattening, and bundle resolution."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROFILES_PATH = ROOT / "dashboard" / "bambu_profiles.py"
SCRIPT_PATH = ROOT / "scripts" / "bambu_settle.py"


def load_profiles_module():
    name = "hermes_3d_studio_bambu_profiles"
    existing = sys.modules.get(name)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(name, PROFILES_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def load_mesh_module():
    name = "hermes_3d_studio_mesh_3mf"
    existing = sys.modules.get(name)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "dashboard" / "mesh_3mf.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def profiles():
    return load_profiles_module()


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture()
def profile_root(tmp_path):
    root = tmp_path / "BBL"
    write_json(
        root / "machine" / "fdm_machine_base.json",
        {
            "name": "fdm_machine_base",
            "instantiation": "false",
            "printable_area": ["0x0", "180x0", "180x180", "0x180"],
            "printable_height": "180",
        },
    )
    write_json(
        root / "machine" / "Bambu Lab A1 mini 0.4 nozzle.json",
        {
            "name": "Bambu Lab A1 mini 0.4 nozzle",
            "inherits": "fdm_machine_base",
            "printer_model": "A1 mini",
            "nozzle_diameter": ["0.4"],
            "wipe_tower_x": "15",
            "wipe_tower_y": "-17",
        },
    )
    write_json(
        root / "machine" / "Bambu Lab A1 0.4 nozzle.json",
        {
            "name": "Bambu Lab A1 0.4 nozzle",
            "printer_model": "A1",
            "nozzle_diameter": ["0.4"],
            "printable_area": ["0x0", "256x0", "256x256", "0x256"],
            "printable_height": "256",
        },
    )
    write_json(
        root / "machine" / "Bambu Lab H2D 0.4 nozzle.json",
        {
            "name": "Bambu Lab H2D 0.4 nozzle",
            "printer_model": "H2D",
            "nozzle_diameter": ["0.4", "0.4"],
            "printable_area": ["0x0", "350x0", "350x320", "0x320"],
            "printable_height": "325",
        },
    )
    write_json(
        root / "process" / "fdm_process_common.json",
        {
            "name": "fdm_process_common",
            "instantiation": "false",
            "layer_height": "0.2",
            "compatible_printers": [],
        },
    )
    write_json(
        root / "process" / "0.20mm Standard @BBL A1 mini.json",
        {
            "name": "0.20mm Standard @BBL A1 mini",
            "inherits": "fdm_process_common",
            "compatible_printers": ["Bambu Lab A1 mini 0.4 nozzle"],
            "wall_loops": "2",
        },
    )
    write_json(
        root / "process" / "0.28mm Draft @BBL A1 mini.json",
        {
            "name": "0.28mm Draft @BBL A1 mini",
            "inherits": "fdm_process_common",
            "compatible_printers": ["Bambu Lab A1 mini 0.4 nozzle"],
            "layer_height": "0.28",
        },
    )
    write_json(
        root / "process" / "0.20mm Standard @BBL A1.json",
        {
            "name": "0.20mm Standard @BBL A1",
            "inherits": "fdm_process_common",
            "compatible_printers": ["Bambu Lab A1 0.4 nozzle"],
        },
    )
    write_json(
        root / "filament" / "fdm_filament_common.json",
        {
            "name": "fdm_filament_common",
            "instantiation": "false",
            "filament_type": "PLA",
            "nozzle_temperature": ["220"],
        },
    )
    write_json(
        root / "filament" / "Bambu PLA Basic @BBL A1 mini.json",
        {
            "name": "Bambu PLA Basic @BBL A1 mini",
            "inherits": "fdm_filament_common",
            "filament_id": "GFA00",
            "compatible_printers": ["Bambu Lab A1 mini 0.4 nozzle"],
        },
    )
    write_json(
        root / "filament" / "Bambu PETG Basic @BBL A1 mini.json",
        {
            "name": "Bambu PETG Basic @BBL A1 mini",
            "inherits": "fdm_filament_common",
            "filament_id": "GFG99",
            "filament_type": "PETG",
            "compatible_printers": ["Bambu Lab A1 mini 0.4 nozzle"],
        },
    )
    return root


def test_discover_profile_roots_env_override_first(profiles, profile_root):
    roots = profiles.discover_profile_roots({"BAMBU_PROFILES_ROOT": str(profile_root)})
    assert roots[0] == profile_root.resolve()
    # Deduplicates identical paths.
    roots2 = profiles.discover_profile_roots({"BAMBU_PROFILES_ROOT": str(profile_root)})
    assert len([p for p in roots2 if p == profile_root.resolve()]) == 1


def test_list_profiles_fields_and_containment(profiles, profile_root, tmp_path):
    outside = tmp_path / "outside.json"
    write_json(outside, {"name": "Escaped Machine", "printer_model": "Evil"})
    (profile_root / "machine" / "evil.json").symlink_to(outside)

    summary = profiles.list_profiles(roots=[profile_root])
    assert summary["available"] is True
    assert summary["roots"] == [str(profile_root.resolve())]
    assert [machine["machine"] for machine in summary["machines"]] == [
        "Bambu Lab A1 0.4 nozzle",
        "Bambu Lab A1 mini 0.4 nozzle",
        "Bambu Lab H2D 0.4 nozzle",
    ]
    machines = {machine["machine"]: machine for machine in summary["machines"]}
    mini = machines["Bambu Lab A1 mini 0.4 nozzle"]
    assert mini["model"] == "A1 mini"
    assert mini["nozzle"] == "0.4"
    assert mini["volume"] == [180, 180, 180]
    assert mini["area"] == [0, 0, 180, 180]
    assert mini["reach"] == [0, 0, 180, 180]
    assert mini["tower"] == [15, -17]
    assert mini["process"] == "0.20mm Standard @BBL A1 mini"
    assert mini["processes"] == [
        "0.20mm Standard @BBL A1 mini",
        "0.28mm Draft @BBL A1 mini",
    ]
    assert mini["filament"] == "Bambu PLA Basic @BBL A1 mini"

    h2d = machines["Bambu Lab H2D 0.4 nozzle"]
    assert h2d["nozzle"] == "0.4"
    assert h2d["volume"] == [350, 320, 325]
    assert h2d["process"] is None
    assert h2d["processes"] == []
    assert summary["processes"] == [
        "0.20mm Standard @BBL A1",
        "0.20mm Standard @BBL A1 mini",
        "0.28mm Draft @BBL A1 mini",
    ]
    assert "Escaped Machine" not in [m["machine"] for m in summary["machines"]]

    empty = profiles.list_profiles(roots=[profile_root / "missing"], env={})
    assert empty["available"] is False
    assert empty["machines"] == []


def test_resolve_profile_dict_inherits_cycles_and_missing(profiles):
    index = {
        "base": {"name": "base", "a": 1, "b": [1, 2], "inherits": None},
        "mid": {"name": "mid", "inherits": "base", "b": [3], "c": True},
        "leaf": {"name": "leaf", "inherits": "mid", "d": "x"},
        "cycle_a": {"name": "cycle_a", "inherits": "cycle_b"},
        "cycle_b": {"name": "cycle_b", "inherits": "cycle_a"},
        "orphan": {"name": "orphan", "inherits": "missing_parent"},
    }
    resolved = profiles.resolve_profile_dict(index, "leaf")
    assert resolved == {"name": "leaf", "a": 1, "b": [3], "c": True, "d": "x"}
    assert "inherits" not in resolved
    # Input index remains untouched.
    assert index["base"]["inherits"] is None
    resolved["b"].append(9)
    assert index["mid"]["b"] == [3]

    with pytest.raises(ValueError) as excinfo:
        profiles.resolve_profile_dict(index, "cycle_a")
    assert str(excinfo.value).startswith("Cyclic profile inheritance: ")
    with pytest.raises((KeyError, ValueError)):
        profiles.resolve_profile_dict(index, "orphan")
    with pytest.raises((KeyError, ValueError)):
        profiles.resolve_profile_dict(index, "does_not_exist")


def test_resolve_profile_bundle_shorthands_defaults_and_trays(profiles, profile_root, tmp_path):
    mini = profiles.resolve_profile_bundle("a1-mini", roots=[profile_root])
    assert mini["machine"]["name"] == "Bambu Lab A1 mini 0.4 nozzle"
    assert mini["machine"]["area"] == [0, 0, 180, 180]
    assert mini["machine"]["settings"]["printable_height"] == "180"
    assert mini["process"]["name"] == "0.20mm Standard @BBL A1 mini"
    assert mini["process"]["settings"]["layer_height"] == "0.2"
    assert mini["process"]["settings"]["wall_loops"] == "2"
    assert [f["name"] for f in mini["filaments"]] == ["Bambu PLA Basic @BBL A1 mini"]
    assert mini["filaments"][0]["settings"]["filament_type"] == "PLA"

    for shorthand, expected in (
        ("a1-p1s-x1c", "Bambu Lab A1 0.4 nozzle"),
        ("A1", "Bambu Lab A1 0.4 nozzle"),
        ("h2d", "Bambu Lab H2D 0.4 nozzle"),
        ("Bambu Lab A1 0.4 nozzle", "Bambu Lab A1 0.4 nozzle"),
    ):
        bundle = profiles.resolve_profile_bundle(shorthand, roots=[profile_root])
        assert bundle["machine"]["name"] == expected

    custom_process = profiles.resolve_profile_bundle(
        "a1-mini",
        process="0.28mm Draft @BBL A1 mini",
        filament="Bambu PETG Basic @BBL A1 mini",
        roots=[profile_root],
    )
    assert custom_process["process"]["name"] == "0.28mm Draft @BBL A1 mini"
    assert custom_process["process"]["settings"]["layer_height"] == "0.28"
    assert custom_process["filaments"][0]["name"] == "Bambu PETG Basic @BBL A1 mini"
    assert custom_process["filaments"][0]["settings"]["filament_type"] == "PETG"

    trays = [
        {"slot": 1, "color": "#FE0000", "profile": "GFA00"},
        {"slot": 2, "color": "#0000F0", "profile": "GFG99"},
    ]
    matched = profiles.resolve_profile_bundle(
        "a1-mini",
        colors=["#FF0000", "#0000FF"],
        trays=trays,
        roots=[profile_root],
    )
    assert [f["name"] for f in matched["filaments"]] == [
        "Bambu PLA Basic @BBL A1 mini",
        "Bambu PETG Basic @BBL A1 mini",
    ]
    assert [f["color"] for f in matched["filaments"]] == ["#FF0000", "#0000FF"]
    assert [f["settings"]["filament_id"] for f in matched["filaments"]] == ["GFA00", "GFG99"]

    # A distant color doesn't match any loaded tray and falls back to default.
    distant = profiles.resolve_profile_bundle(
        "a1-mini",
        colors=["#00FF00"],
        trays=trays,
        roots=[profile_root],
    )
    assert [f["name"] for f in distant["filaments"]] == ["Bambu PLA Basic @BBL A1 mini"]

    single = profiles.resolve_profile_bundle(
        "a1-mini",
        colors=["#FF0000", "#0000FF"],
        trays=trays,
        single_spool=True,
        roots=[profile_root],
    )
    assert len(single["filaments"]) == 1
    assert single["colors"] == ["#FF0000"]

    multi_no_trays = profiles.resolve_profile_bundle(
        "a1-mini",
        colors=["#FF0000", "#0000FF"],
        roots=[profile_root],
    )
    assert len(multi_no_trays["filaments"]) == 1
    assert multi_no_trays["colors"] == ["#FF0000"]

    # Cyclic machine inheritance propagates cleanly instead of masking as unknown.
    cyc_root = tmp_path / "cyclic-profiles"
    (cyc_root / "machine").mkdir(parents=True)
    (cyc_root / "process").mkdir(parents=True)
    (cyc_root / "filament").mkdir(parents=True)
    (cyc_root / "machine" / "cyc_a.json").write_text(
        json.dumps({"name": "Cyclic A", "inherits": "Cyclic B", "instantiation": "true"}),
        encoding="utf-8",
    )
    (cyc_root / "machine" / "cyc_b.json").write_text(
        json.dumps({"name": "Cyclic B", "inherits": "Cyclic A", "instantiation": "true"}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="[Cc]ycl"):
        profiles.resolve_profile_bundle("Cyclic A", roots=[cyc_root])

    # compatible_printers_condition handles || and avoids substring matches ("a1" vs "a1 mini").
    a1_ids = {"model_lower": "bambu lab a1", "name_lower": "bambu lab a1 0.4 nozzle"}
    mini_ids = {"model_lower": "bambu lab a1 mini", "name_lower": "bambu lab a1 mini 0.4 nozzle"}
    cond_or = 'printer_model == "Bambu Lab A1" || printer_model == "Bambu Lab P1S"'
    assert profiles._compatibility_condition_matches(cond_or, a1_ids) is True
    assert profiles._compatibility_condition_matches(cond_or, mini_ids) is False

    # scripts/bambu_settle.py must never invoke subprocess with shell=True.
    assert "shell=True" not in SCRIPT_PATH.read_text(encoding="utf-8")

    with pytest.raises((KeyError, ValueError)):
        profiles.resolve_profile_bundle("unknown-printer", roots=[profile_root])
    with pytest.raises((KeyError, ValueError)):
        profiles.resolve_profile_bundle("a1-mini", process="No Such Process", roots=[profile_root])


def _raw_3mf(mesh):
    cube = {
        "verts": [
            0.0, 0.0, 0.0, 10.0, 0.0, 0.0, 10.0, 10.0, 0.0, 0.0, 10.0, 0.0,
            0.0, 0.0, 10.0, 10.0, 0.0, 10.0, 10.0, 10.0, 10.0, 0.0, 10.0, 10.0,
        ],
        "tris": [
            0, 3, 2, 0, 2, 1, 4, 5, 6, 4, 6, 7, 0, 1, 5, 0, 5, 4,
            3, 7, 6, 3, 6, 2, 0, 4, 7, 0, 7, 3, 1, 2, 6, 1, 6, 5,
        ],
        "colors": ["#FF0000"] * 12,
    }
    return mesh.build_bambu_3mf(
        [{"mesh": cube, "solid_regions": []}],
        palette=[{"name": "Color 1", "color": "#FF0000", "filament": 1}],
        mapping={"#FF0000": "1"},
        monochrome=False,
        name="cube",
    )


def test_cli_profiles_settle_and_slice(profiles, profile_root, tmp_path):
    mesh = load_mesh_module()
    raw_path = tmp_path / "input.3mf"
    raw_path.write_bytes(_raw_3mf(mesh))

    listed = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "profiles", "--profiles-root", str(profile_root)],
        capture_output=True,
        text=True,
        cwd=str(tmp_path),
    )
    assert listed.returncode == 0, listed.stderr
    data = json.loads(listed.stdout)
    assert data["available"] is True
    assert "Bambu Lab A1 mini 0.4 nozzle" in [
        machine["machine"] for machine in data["machines"]
    ]

    settled_path = tmp_path / "settled.3mf"
    settled = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "settle",
            str(raw_path),
            "-o",
            str(settled_path),
            "--printer",
            "a1-mini",
            "--profiles-root",
            str(profile_root),
            "--override",
            "wall_loops=5",
        ],
        capture_output=True,
        text=True,
        cwd=str(tmp_path),
    )
    assert settled.returncode == 0, settled.stderr
    summary = json.loads(settled.stdout)
    assert summary["ok"] is True
    assert summary["settle_tier"] == "profile_json"
    assert summary["printer"] == "Bambu Lab A1 mini 0.4 nozzle"
    assert summary["filaments"] == ["Bambu PLA Basic @BBL A1 mini"]
    assert settled_path.is_file()

    studio = tmp_path / "fake-studio.py"
    studio.write_text(
        f"""#!{sys.executable}
import json
import sys
import zipfile
from pathlib import Path

args = sys.argv[1:]
outdir = Path(args[args.index("--outputdir") + 1])
export = args[args.index("--export-3mf") + 1]
outdir.mkdir(parents=True, exist_ok=True)
if export == "template.3mf":
    with zipfile.ZipFile(outdir / export, "w") as zf:
        zf.writestr("3D/3dmodel.model", '<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"><resources/><build/></model>')
        zf.writestr("Metadata/project_settings.config", json.dumps({{"print_settings_id": "0.20mm Standard @BBL A1 mini", "printer_settings_id": "Bambu Lab A1 mini 0.4 nozzle"}}))
else:
    (outdir / export).write_bytes(b"gcode3mf")
    (outdir / "plate_1.gcode").write_text("; total layer number: 77\\n", encoding="utf-8")
    (outdir / "result.json").write_text(
        json.dumps({{
            "error_string": "Success.",
            "warning_message": "tiny warning",
            "sliced_plates": [{{"total_predication": 900}}],
            "filaments": [{{"total_used_g": 4.25}}],
        }}),
        encoding="utf-8",
    )
""",
        encoding="utf-8",
    )
    studio.chmod(0o755)
    output_dir = tmp_path / "slice-out"
    sliced = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "slice",
            str(raw_path),
            "--outputdir",
            str(output_dir),
            "--export-3mf",
            "sliced.gcode.3mf",
            "--printer",
            "a1-mini",
            "--profiles-root",
            str(profile_root),
            "--studio-path",
            str(studio),
        ],
        capture_output=True,
        text=True,
        cwd=str(tmp_path),
    )
    assert sliced.returncode == 0, sliced.stderr
    result = json.loads(sliced.stdout)
    assert result == {
        "ok": True,
        "gcode3mf": str(output_dir / "sliced.gcode.3mf"),
        "time": 900,
        "layers": 77,
        "grams": 4.25,
        "filaments": 1,
        "error_string": "Success.",
        "warning_message": "tiny warning",
    }


def test_filters_machine_model_and_non_presets_prefers_04_and_isolates_env_override(
    profiles, tmp_path, monkeypatch
):
    root = tmp_path / "BBL"
    write_json(
        root / "machine" / "fdm_machine_base.json",
        {
            "name": "fdm_machine_base",
            "type": "machine",
            "instantiation": "false",
            "printable_area": ["0x0", "256x0", "256x256", "0x256"],
            "printable_height": "256",
        },
    )
    # Non-selectable machine_model entry (no nozzle / unpaired).
    write_json(
        root / "machine" / "Bambu Lab A1.json",
        {
            "name": "Bambu Lab A1",
            "type": "machine_model",
            "inherits": "fdm_machine_base",
        },
    )
    write_json(
        root / "machine" / "Bambu Lab A1 0.2 nozzle.json",
        {
            "name": "Bambu Lab A1 0.2 nozzle",
            "type": "machine",
            "inherits": "fdm_machine_base",
            "printer_model": "Bambu Lab A1",
            "nozzle_diameter": ["0.2"],
        },
    )
    write_json(
        root / "machine" / "Bambu Lab A1 0.4 nozzle.json",
        {
            "name": "Bambu Lab A1 0.4 nozzle",
            "type": "machine",
            "inherits": "fdm_machine_base",
            "printer_model": "Bambu Lab A1",
            "nozzle_diameter": ["0.4"],
        },
    )
    write_json(
        root / "process" / "0.20mm Standard @BBL A1.json",
        {
            "name": "0.20mm Standard @BBL A1",
            "type": "process",
            "compatible_printers": [
                "Bambu Lab A1 0.4 nozzle",
                "Bambu Lab A1 0.2 nozzle",
            ],
            "layer_height": "0.2",
        },
    )
    write_json(
        root / "filament" / "filament_id_map.json",
        {"GFA00": "Bambu PLA Basic"},
    )
    write_json(
        root / "filament" / "Bambu PLA Basic @BBL A1.json",
        {
            "name": "Bambu PLA Basic @BBL A1",
            "type": "filament",
            "filament_id": "GFA00",
            "compatible_printers": [
                "Bambu Lab A1 0.4 nozzle",
                "Bambu Lab A1 0.2 nozzle",
            ],
        },
    )

    summary = profiles.list_profiles(roots=[root])
    machine_names = [m["machine"] for m in summary["machines"]]
    assert "Bambu Lab A1" not in machine_names
    assert machine_names == [
        "Bambu Lab A1 0.2 nozzle",
        "Bambu Lab A1 0.4 nozzle",
    ]
    assert summary["filaments"] == ["Bambu PLA Basic @BBL A1"]

    for shorthand in ("a1", "a1-p1s-x1c"):
        bundle = profiles.resolve_profile_bundle(shorthand, roots=[root])
        assert bundle["machine"]["name"] == "Bambu Lab A1 0.4 nozzle"
    explicit = profiles.resolve_profile_bundle("Bambu Lab A1 0.2 nozzle", roots=[root])
    assert explicit["machine"]["name"] == "Bambu Lab A1 0.2 nozzle"

    # Explicit BAMBU_PROFILES_ROOT must not fall back to $HOME Flatpak paths.
    fake_home = tmp_path / "fake-home"
    flatpak_root = fake_home / ".var/app/com.bambulab.BambuStudio/config/BambuStudio/profiles/BBL"
    flatpak_root.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    assert profiles.discover_profile_roots({"BAMBU_PROFILES_ROOT": str(tmp_path / "missing")}) == []
