#!/usr/bin/env python3
"""Standalone Bambu Lab profile lister, 3MF settler, and slicer CLI bridge.

Standard-library only.  Works from any current working directory by loading the
dashboard modules through ``dashboard/_loader.py`` by file path.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
DASHBOARD = ROOT / "dashboard"


def _load_dashboard_module(name: str):
    loader_name = "hermes_3d_studio__loader"
    loader = sys.modules.get(loader_name)
    if loader is None:
        loader_path = DASHBOARD / "_loader.py"
        spec = importlib.util.spec_from_file_location(loader_name, loader_path)
        if spec is None or spec.loader is None:
            raise ImportError("Cannot load dashboard loader")
        loader = importlib.util.module_from_spec(spec)
        sys.modules[loader_name] = loader
        try:
            spec.loader.exec_module(loader)
        except Exception:
            sys.modules.pop(loader_name, None)
            raise
    return loader.load_sibling(name, DASHBOARD)


mesh_3mf = _load_dashboard_module("mesh_3mf")
bambu_profiles = _load_dashboard_module("bambu_profiles")


def build_windows_command(args: Sequence[Any]) -> str:
    """Build one pre-quoted Windows argument string for Start-Process/CLI use."""
    return subprocess.list2cmdline([str(arg) for arg in args])


def _parse_overrides(values: Optional[Sequence[str]]) -> Dict[str, Any]:
    overrides: Dict[str, Any] = {}
    for item in values or []:
        if "=" not in item:
            raise ValueError(f"Override must be KEY=VALUE: {item!r}")
        key, value = item.split("=", 1)
        key = key.strip()
        if not key:
            raise ValueError(f"Override key must not be empty: {item!r}")
        overrides[key] = value
    return overrides


def _extract_trays_from_json(data: Any) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                if any(k in item for k in ("trays", "ams", "tray")):
                    result.extend(_extract_trays_from_json(item))
                else:
                    result.append(item)
            elif isinstance(item, list):
                result.extend(_extract_trays_from_json(item))
        return result
    if isinstance(data, dict):
        for key in ("trays", "ams", "tray", "units"):
            if key in data:
                result.extend(_extract_trays_from_json(data[key]))
        if result:
            return result
        if any(k in data for k in ("color", "colour", "filament_colour", "hex")):
            return [data]
        # Look through nested containers defensively.
        for value in data.values():
            if isinstance(value, (dict, list)):
                result.extend(_extract_trays_from_json(value))
        return result
    return result


def load_ams_trays(path: Optional[str]) -> Optional[List[Dict[str, Any]]]:
    if not path:
        return None
    raw = Path(path).read_text(encoding="utf-8")
    data = json.loads(raw)
    return _extract_trays_from_json(data)


def _colors_from_3mf(data: bytes) -> List[str]:
    try:
        unpacked = mesh_3mf.unpack_3mf(data)
        palette = unpacked.get("palette") or []
        colors = [entry["color"] for entry in palette if isinstance(entry, dict) and entry.get("color")]
        if colors:
            return colors
    except Exception:
        pass
    try:
        mesh = mesh_3mf.read_3mf(data)
        seen: List[str] = []
        for color in mesh.get("colors") or []:
            if isinstance(color, str) and color not in seen:
                seen.append(color)
        # A lone default #F9D72C is OpenSCAD's uncolored smart-monochrome color.
        if len(seen) == 1 and seen[0] == mesh_3mf.DEFAULT_3MF_COLOR:
            return []
        return seen
    except Exception:
        return []


def _resolve_studio_cli(path_arg: Optional[str]) -> Optional[str]:
    if path_arg:
        candidate = Path(path_arg).expanduser()
        if candidate.is_file():
            return str(candidate)
        return path_arg
    env_path = os.environ.get("BAMBU_STUDIO_PATH", "").strip()
    if env_path:
        candidate = Path(env_path).expanduser()
        if candidate.is_file():
            return str(candidate)
    for name in ("bambu-studio", "BambuStudio", "bambu-studio.exe", "BambuStudio.exe"):
        found = shutil.which(name)
        if found:
            return found
    candidates = [
        Path("/Applications/BambuStudio.app/Contents/MacOS/BambuStudio"),
        Path(r"C:\Program Files\Bambu Studio\bambu-studio.exe"),
    ]
    for candidate in candidates:
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            continue
    return None


def _resolve_bundle(
    args: argparse.Namespace,
    colors: List[str],
) -> Dict[str, Any]:
    roots = [Path(args.profiles_root)] if getattr(args, "profiles_root", None) else None
    printer = args.printer or os.environ.get("BAMBU_MODEL", "").strip() or "a1-p1s-x1c"
    trays = load_ams_trays(getattr(args, "ams_json", None))
    return bambu_profiles.resolve_profile_bundle(
        printer,
        getattr(args, "process", None),
        getattr(args, "filament", None),
        colors=colors,
        trays=trays,
        single_spool=bool(getattr(args, "single_spool", False)),
        roots=roots,
        env=os.environ,
    )


def _add_common_slicer_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--printer", default=None, help="Bambu printer machine key or profile name")
    parser.add_argument("--process", default=None, help="Process profile name")
    parser.add_argument("--filament", default=None, help="Filament profile name")
    parser.add_argument("--single-spool", action="store_true", help="Use one external-spool filament")
    parser.add_argument("--ams-json", default=None, help="JSON file describing AMS trays")
    parser.add_argument(
        "--override",
        action="extend",
        nargs="+",
        default=[],
        metavar="KEY=VAL",
        help="Override a project_settings.config key (repeatable)",
    )
    parser.add_argument("--profiles-root", default=None, help="Override Bambu BBL profiles root")
    parser.add_argument("--studio-path", default=None, help="Path to Bambu Studio CLI")
    parser.add_argument("--bed-type", default="Textured PEI Plate")


def _cmd_profiles(args: argparse.Namespace) -> int:
    roots = [Path(args.profiles_root)] if args.profiles_root else None
    summary = bambu_profiles.list_profiles(roots=roots, env=os.environ)
    print(json.dumps(summary, ensure_ascii=False))
    return 0


def _cmd_settle(args: argparse.Namespace) -> int:
    input_path = Path(args.input)
    data = input_path.read_bytes()
    colors = _colors_from_3mf(data)
    bundle = _resolve_bundle(args, colors)
    overrides = _parse_overrides(args.override)
    cli_path = _resolve_studio_cli(args.studio_path)
    settled, tier = mesh_3mf.settle_bambu_3mf(
        data,
        bundle=bundle,
        overrides=overrides,
        cli_path=cli_path,
        bed_type=args.bed_type,
    )
    output_path = Path(args.output)
    if output_path.parent and str(output_path.parent) not in ("", "."):
        output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{output_path.name}.",
        suffix=".tmp",
        dir=str(output_path.parent if str(output_path.parent) else Path(".")),
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(settled)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, output_path)
    except BaseException:
        try:
            Path(tmp_name).unlink(missing_ok=True)
        except OSError:
            pass
        raise
    summary = {
        "ok": True,
        "output": str(args.output),
        "settle_tier": tier,
        "printer": bundle["machine"]["name"],
        "process": bundle["process"]["name"],
        "filaments": [entry["name"] for entry in bundle["filaments"]],
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0


_LAYER_PATTERNS = (
    re.compile(r"total\s*layer\s*number\s*[:=]\s*(\d+)", re.IGNORECASE),
    re.compile(r"total[_\s]?layer[_\s]?count\s*[:=]\s*(\d+)", re.IGNORECASE),
    re.compile(r"layer[_\s]?count\s*[:=]\s*(\d+)", re.IGNORECASE),
    re.compile(r"layer[_\s]?num\s*[:=]\s*(\d+)", re.IGNORECASE),
    re.compile(r"layer\s+num/total_layer_count\s*:\s*\d+/(\d+)", re.IGNORECASE),
)


def _plate_layers(output_dir: Path) -> int:
    total = 0
    for path in sorted(output_dir.glob("plate_*.gcode")):
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as handle:
                text = handle.read(65536)
        except OSError:
            continue
        found = None
        for pattern in _LAYER_PATTERNS:
            matches = pattern.findall(text)
            if matches:
                try:
                    found = int(matches[-1])
                except (TypeError, ValueError):
                    found = None
                break
        if found is None:
            continue
        # Multiple plates: the first header count per plate is summed.
        total += found
    return total


def _to_float(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _cmd_slice(args: argparse.Namespace) -> int:
    input_path = Path(args.input)
    data = input_path.read_bytes()
    colors = _colors_from_3mf(data)
    bundle = _resolve_bundle(args, colors)
    overrides = _parse_overrides(args.override)
    cli_path = _resolve_studio_cli(args.studio_path)
    if not cli_path:
        raise RuntimeError("Bambu Studio CLI not found; pass --studio-path or set BAMBU_STUDIO_PATH.")
    output_dir = Path(args.outputdir)
    output_dir.mkdir(parents=True, exist_ok=True)
    export_arg = args.export_3mf or "sliced.gcode.3mf"
    gcode_path = (
        Path(export_arg)
        if Path(export_arg).is_absolute()
        else output_dir / export_arg
    )

    with tempfile.TemporaryDirectory(prefix="hermes-bambu-slice-") as tmp:
        tmp_dir = Path(tmp)
        settled_path = tmp_dir / "project.3mf"
        settled, _tier = mesh_3mf.settle_bambu_3mf(
            data,
            bundle=bundle,
            overrides=overrides,
            cli_path=cli_path,
            bed_type=args.bed_type,
        )
        settled_path.write_bytes(settled)
        command = [
            cli_path,
            "--slice",
            "0",
            "--outputdir",
            str(output_dir),
            "--export-3mf",
            export_arg,
            "--allow-newer-file",
            str(settled_path),
        ]
        run_kwargs: Dict[str, Any] = {
            "cwd": str(tmp_dir),
            "capture_output": True,
            "text": True,
            "timeout": 600,
        }
        completed = subprocess.run(command, shell=False, **run_kwargs)
        returncode = completed.returncode

    result: Dict[str, Any] = {}
    result_path = output_dir / "result.json"
    if result_path.is_file():
        try:
            parsed = json.loads(result_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                result = parsed
        except (OSError, ValueError, TypeError):
            result = {}

    error_string = result.get("error_string")
    if not isinstance(error_string, str):
        error_string = ""
    warning_message = result.get("warning_message")
    if not isinstance(warning_message, str):
        warning_message = ""

    plates = result.get("sliced_plates")
    total_time = 0.0
    if isinstance(plates, list):
        for plate in plates:
            if not isinstance(plate, dict):
                continue
            value = plate.get("total_predication")
            if value is None:
                value = plate.get("total_prediction")
            if value is None:
                value = plate.get("total_time")
            if value is None:
                value = plate.get("time")
            number = _to_float(value)
            if number is not None:
                total_time += number
    if not total_time:
        fallback_time = _to_float(result.get("total_time"))
        if fallback_time is not None:
            total_time = fallback_time

    filament_entries = result.get("filaments")
    total_grams = 0.0
    filament_count = 0
    if isinstance(filament_entries, list):
        filament_count = len(filament_entries)
        for entry in filament_entries:
            if not isinstance(entry, dict):
                continue
            value = entry.get("total_used_g")
            if value is None:
                value = entry.get("used_g")
            number = _to_float(value)
            if number is not None:
                total_grams += number
    if not total_grams:
        fallback_grams = _to_float(result.get("total_used_g"))
        if fallback_grams is not None:
            total_grams = fallback_grams

    layers = _plate_layers(output_dir)

    error_lower = error_string.strip().lower()
    succeeded = returncode == 0 and (error_lower == "" or "success" in error_lower)
    if returncode != 0 and not error_string:
        error_string = (
            (completed.stderr or completed.stdout or f"Bambu Studio exited with {returncode}")
            .strip()[:2000]
        )

    payload = {
        "ok": bool(succeeded),
        "gcode3mf": str(gcode_path),
        "time": int(total_time) if float(total_time).is_integer() else total_time,
        "layers": int(layers),
        "grams": total_grams,
        "filaments": filament_count,
        "error_string": error_string,
        "warning_message": warning_message,
    }
    print(json.dumps(payload, ensure_ascii=False))
    return 0 if succeeded else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Bambu Lab profile resolver, 3MF settler, and slicer CLI bridge"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    profiles_parser = subparsers.add_parser("profiles", help="List discovered Bambu profiles")
    profiles_parser.add_argument("--profiles-root", default=None)
    profiles_parser.set_defaults(func=_cmd_profiles)

    settle_parser = subparsers.add_parser("settle", help="Settle a painted 3MF project")
    settle_parser.add_argument("input", metavar="INPUT.3mf")
    settle_parser.add_argument("-o", "--output", required=True, metavar="OUTPUT.3mf")
    _add_common_slicer_args(settle_parser)
    settle_parser.set_defaults(func=_cmd_settle)

    slice_parser = subparsers.add_parser("slice", help="Settle and slice a 3MF project")
    slice_parser.add_argument("input", metavar="INPUT.3mf")
    slice_parser.add_argument("--outputdir", required=True)
    slice_parser.add_argument("--export-3mf", default="sliced.gcode.3mf")
    _add_common_slicer_args(slice_parser)
    slice_parser.set_defaults(func=_cmd_slice)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
