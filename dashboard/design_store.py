"""Workspace design discovery, STL analysis, and model resolution.

The module is deliberately dependency-free (standard library only) so it can be
loaded both by ``dashboard/plugin_api.py`` and by unit tests without adding the
plugin directory to ``sys.path``.
"""

from __future__ import annotations

import base64
import hashlib
import math
import os
import re
import shutil
import struct
from datetime import datetime, timezone
from email.utils import formatdate
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

MAX_JSON_MODEL_BYTES = 25 * 1024 * 1024

DESIGN_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
BUNDLED_EXAMPLES = ("test-cube",)

_EXAMPLES_DIR = Path(__file__).resolve().parents[1] / "examples"

_NUM = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_VERTEX_RE = re.compile(
    rf"\bvertex\s+({_NUM})\s+({_NUM})\s+({_NUM})",
    re.IGNORECASE,
)


class DesignStoreError(Exception):
    """Domain error carrying a clean HTTP response contract."""

    def __init__(self, status: int, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra


def workspace_root() -> Path:
    raw = os.environ.get("OPENSCAD_MCP_WORKSPACE", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / "openscad-designs"


def validate_design_name(name: Any) -> str:
    if (
        not isinstance(name, str)
        or not name
        or "\x00" in name
        or "/" in name
        or "\\" in name
        or ".." in name
        or not DESIGN_NAME_RE.fullmatch(name)
    ):
        raise DesignStoreError(400, "invalid_name", "Invalid design name.")
    return name


def _ensure_within(path: Path, root: Path) -> Path:
    try:
        resolved = path.resolve()
        resolved.relative_to(root.resolve())
    except (ValueError, OSError):
        raise DesignStoreError(400, "invalid_name", "Design path escapes the workspace.")
    return resolved


def _design_dir(name: str, root: Optional[Path] = None) -> Path:
    validate_design_name(name)
    root = root or workspace_root()
    candidate = root / name
    _ensure_within(candidate, root)
    return candidate


def resolve_openscad_binary() -> Optional[str]:
    """$OPENSCAD_PATH (strict when set) then PATH then common install locations."""
    env_path = os.environ.get("OPENSCAD_PATH", "").strip()
    if env_path:
        candidate = Path(env_path).expanduser()
        if candidate.is_file() and os.access(str(candidate), os.X_OK):
            return str(candidate)
        return None
    which = shutil.which("openscad")
    if which:
        return which
    candidates = [
        Path.home() / ".local/bin/openscad",
        Path("/usr/bin/openscad"),
        Path("/usr/local/bin/openscad"),
        Path("/snap/bin/openscad"),
        Path("/Applications/OpenSCAD.app/Contents/MacOS/OpenSCAD"),
    ]
    for candidate in candidates:
        try:
            if candidate.is_file() and os.access(str(candidate), os.X_OK):
                return str(candidate)
        except OSError:
            continue
    return None


def has_openscad() -> bool:
    return resolve_openscad_binary() is not None


# ── STL analysis ────────────────────────────────────────────────────────────


def _parse_binary_stl(data: bytes) -> Optional[List[Tuple[Tuple[float, float, float], ...]]]:
    if len(data) < 84:
        return None
    count = struct.unpack_from("<I", data, 80)[0]
    if count == 0:
        return None
    expected = 84 + count * 50
    if expected != len(data):
        return None
    triangles: List[Tuple[Tuple[float, float, float], ...]] = []
    unpack = struct.Struct("<12fH").unpack_from
    offset = 84
    for _ in range(count):
        values = unpack(data, offset)
        v1 = (float(values[3]), float(values[4]), float(values[5]))
        v2 = (float(values[6]), float(values[7]), float(values[8]))
        v3 = (float(values[9]), float(values[10]), float(values[11]))
        triangles.append((v1, v2, v3))
        offset += 50
    return triangles


def _parse_ascii_stl(data: bytes) -> Optional[List[Tuple[Tuple[float, float, float], ...]]]:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("latin-1", errors="ignore")
    matches = _VERTEX_RE.findall(text)
    if not matches or len(matches) % 3 != 0:
        return None
    if "facet" not in text.lower() and "solid" not in text.lower():
        return None
    triangles = []
    for i in range(0, len(matches), 3):
        tri = tuple(
            (float(matches[j][0]), float(matches[j][1]), float(matches[j][2]))
            for j in (i, i + 1, i + 2)
        )
        triangles.append(tri)  # type: ignore[arg-type]
    return triangles


def _quantize(point: Tuple[float, float, float]) -> Tuple[float, float, float]:
    return (
        round(float(point[0]), 4),
        round(float(point[1]), 4),
        round(float(point[2]), 4),
    )


def analyze_stl(data: bytes) -> Dict[str, Any]:
    """Parse binary or ASCII STL bytes and compute bbox, volume, and topology."""
    if not isinstance(data, (bytes, bytearray)):
        raise ValueError("invalid_stl")
    raw = bytes(data)
    if not raw:
        raise ValueError("empty_stl")
    triangles = _parse_binary_stl(raw)
    if triangles is None:
        triangles = _parse_ascii_stl(raw)
    if triangles is None:
        # Tolerate a binary STL with trailing bytes if the triangle table fits.
        if len(raw) >= 84:
            count = struct.unpack_from("<I", raw, 80)[0]
            if count > 0 and 84 + count * 50 <= len(raw):
                tris = []
                offset = 84
                unpack = struct.Struct("<12fH").unpack_from
                try:
                    for _ in range(count):
                        values = unpack(raw, offset)
                        tris.append(
                            (
                                (float(values[3]), float(values[4]), float(values[5])),
                                (float(values[6]), float(values[7]), float(values[8])),
                                (float(values[9]), float(values[10]), float(values[11])),
                            )
                        )
                        offset += 50
                except struct.error:
                    tris = []
                if tris:
                    triangles = tris
        if triangles is None:
            raise ValueError("invalid_stl")
    if not triangles:
        raise ValueError("empty_stl")

    min_v = [math.inf, math.inf, math.inf]
    max_v = [-math.inf, -math.inf, -math.inf]
    volume_sum = 0.0
    directed: Dict[Tuple[Tuple[float, float, float], Tuple[float, float, float]], int] = {}

    for tri in triangles:
        a, b, c = tri
        for p in tri:
            for axis in range(3):
                value = float(p[axis])
                if value < min_v[axis]:
                    min_v[axis] = value
                if value > max_v[axis]:
                    max_v[axis] = value
        volume_sum += (
            a[0] * (b[1] * c[2] - b[2] * c[1])
            - a[1] * (b[0] * c[2] - b[2] * c[0])
            + a[2] * (b[0] * c[1] - b[1] * c[0])
        ) / 6.0
        qa, qb, qc = _quantize(a), _quantize(b), _quantize(c)
        for edge in ((qa, qb), (qb, qc), (qc, qa)):
            directed[edge] = directed.get(edge, 0) + 1

    watertight = bool(directed) and all(
        count == 1 and directed.get((edge[1], edge[0]), 0) == 1
        for edge, count in directed.items()
    )
    size = [max_v[i] - min_v[i] for i in range(3)]
    return {
        "bbox": {
            "min": [round(v, 6) for v in min_v],
            "max": [round(v, 6) for v in max_v],
            "size": [round(v, 6) for v in size],
        },
        "volume": abs(volume_sum),
        "triangles": len(triangles),
        "watertight": watertight,
    }


# ── Design discovery and model resolution ─────────────────────────────────


def _find_scad_path(design_dir: Path, name: str, root: Path) -> Optional[Path]:
    primary = design_dir / f"{name}.scad"
    candidates = [primary]
    if design_dir.is_dir():
        try:
            candidates.extend(
                sorted(
                    p
                    for p in design_dir.iterdir()
                    if p.is_file() and p.suffix.lower() == ".scad" and p != primary
                )
            )
        except OSError:
            pass
    for candidate in candidates:
        if candidate.is_file():
            _ensure_within(candidate, root)
            return candidate
    return None


def _find_model_path(design_dir: Path, name: str, root: Path) -> Optional[Path]:
    exports = design_dir / "exports"
    if exports.exists():
        _ensure_within(exports, root)
        if exports.is_dir():
            stls = []
            for entry in exports.iterdir():
                if not entry.is_file() or entry.suffix.lower() != ".stl":
                    continue
                if entry.name.startswith("."):
                    continue
                _ensure_within(entry, root)
                stls.append(entry)
            if stls:
                return max(stls, key=lambda p: (p.stat().st_mtime_ns, p.name))
    fallback = design_dir / f"{name}.stl"
    if fallback.is_file():
        _ensure_within(fallback, root)
        return fallback
    return None


def _mtime_ms(path: Optional[Path]) -> Optional[int]:
    if path is None:
        return None
    try:
        return int(path.stat().st_mtime * 1000)
    except OSError:
        return None


def _design_entry(name: str, design_dir: Path, root: Path) -> Optional[Dict[str, Any]]:
    scad_path = _find_scad_path(design_dir, name, root)
    model_path = _find_model_path(design_dir, name, root)
    if scad_path is None and model_path is None:
        return None
    scad_ms = _mtime_ms(scad_path)
    model_ms = _mtime_ms(model_path)
    updated_ms = max([v for v in (scad_ms, model_ms) if v is not None] or [0])
    return {
        "name": name,
        "readonly": False,
        "source": "workspace",
        "has_scad": scad_path is not None,
        "has_model": model_path is not None,
        "scad_file": scad_path.name if scad_path is not None else None,
        "model_file": model_path.name if model_path is not None else None,
        "updated_ms": updated_ms,
        "scad_mtime_ms": scad_ms,
        "model_mtime_ms": model_ms,
    }


def _bundled_entry(name: str) -> Optional[Dict[str, Any]]:
    scad_path = _EXAMPLES_DIR / f"{name}.scad"
    model_path = _EXAMPLES_DIR / f"{name}.stl"
    scad_ok = scad_path.is_file()
    model_ok = model_path.is_file()
    if not scad_ok and not model_ok:
        return None
    scad_ms = _mtime_ms(scad_path if scad_ok else None)
    model_ms = _mtime_ms(model_path if model_ok else None)
    return {
        "name": name,
        "readonly": True,
        "source": "bundled",
        "has_scad": scad_ok,
        "has_model": model_ok,
        "scad_file": f"{name}.scad" if scad_ok else None,
        "model_file": f"{name}.stl" if model_ok else None,
        "updated_ms": max([v for v in (scad_ms, model_ms) if v is not None] or [0]),
        "scad_mtime_ms": scad_ms,
        "model_mtime_ms": model_ms,
    }


def list_designs(include_examples: bool = False) -> Dict[str, Any]:
    root = workspace_root()
    designs: List[Dict[str, Any]] = []
    seen = set()
    if root.is_dir():
        try:
            entries = sorted(root.iterdir(), key=lambda p: p.name)
        except OSError:
            entries = []
        for entry in entries:
            if not entry.is_dir():
                continue
            try:
                validate_design_name(entry.name)
                _ensure_within(entry, root)
            except DesignStoreError:
                continue
            item = _design_entry(entry.name, entry, root)
            if item is not None:
                designs.append(item)
                seen.add(entry.name)

    workspace_empty = len(designs) == 0
    if workspace_empty or include_examples:
        for example in BUNDLED_EXAMPLES:
            if example in seen:
                continue
            item = _bundled_entry(example)
            if item is not None:
                designs.append(item)
                seen.add(example)

    return {
        "ok": True,
        "workspace": str(root),
        "workspace_empty": workspace_empty,
        "has_openscad": has_openscad(),
        "designs": designs,
    }


def copy_example(name: str) -> Dict[str, Any]:
    validate_design_name(name)
    if name not in BUNDLED_EXAMPLES:
        raise DesignStoreError(404, "unknown_example", f"Unknown bundled example '{name}'.")
    example_scad = _EXAMPLES_DIR / f"{name}.scad"
    example_stl = _EXAMPLES_DIR / f"{name}.stl"
    if not example_scad.is_file() or not example_stl.is_file():
        raise DesignStoreError(404, "unknown_example", f"Bundled example '{name}' is unavailable.")
    root = workspace_root()
    dest_dir = _design_dir(name, root)
    if dest_dir.exists() or dest_dir.is_symlink():
        raise DesignStoreError(409, "design_exists", f"Design '{name}' already exists in the workspace.")
    root.mkdir(parents=True, exist_ok=True)
    exports_dir = dest_dir / "exports"
    try:
        dest_dir.mkdir()
        exports_dir.mkdir()
        shutil.copyfile(example_scad, dest_dir / f"{name}.scad")
        shutil.copyfile(example_stl, exports_dir / f"{name}.stl")
    except OSError as exc:
        shutil.rmtree(dest_dir, ignore_errors=True)
        raise DesignStoreError(500, "copy_failed", f"Unable to copy example: {exc.strerror or exc}")
    return {
        "ok": True,
        "name": name,
        "readonly": False,
        "source": "workspace",
        "workspace": str(root),
    }


def _design_context(name: str) -> Dict[str, Any]:
    validate_design_name(name)
    root = workspace_root()
    design_dir = _design_dir(name, root)
    if design_dir.exists() and design_dir.is_dir():
        _ensure_within(design_dir, root)
        return {
            "name": name,
            "readonly": False,
            "source": "workspace",
            "root": root,
            "design_dir": design_dir,
            "scad_path": _find_scad_path(design_dir, name, root),
            "model_path": _find_model_path(design_dir, name, root),
        }
    if design_dir.exists():
        raise DesignStoreError(404, "design_not_found", f"Design '{name}' was not found.")
    if name in BUNDLED_EXAMPLES:
        scad_path = _EXAMPLES_DIR / f"{name}.scad"
        model_path = _EXAMPLES_DIR / f"{name}.stl"
        if scad_path.is_file() or model_path.is_file():
            return {
                "name": name,
                "readonly": True,
                "source": "bundled",
                "root": _EXAMPLES_DIR,
                "design_dir": None,
                "scad_path": scad_path if scad_path.is_file() else None,
                "model_path": model_path if model_path.is_file() else None,
            }
    raise DesignStoreError(404, "design_not_found", f"Design '{name}' was not found.")


def _etag_for_file(path: Path) -> str:
    stat = path.stat()
    if stat.st_size <= MAX_JSON_MODEL_BYTES:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()[:32]
        return f'"{digest}"'
    return f'W/"{stat.st_mtime_ns:x}-{stat.st_size:x}"'


def resolve_model(name: str, with_metrics: bool = True) -> Dict[str, Any]:
    ctx = _design_context(name)
    if ctx["readonly"]:
        model_path = ctx["model_path"]
    else:
        model_path = ctx["model_path"]
        if model_path is not None:
            _ensure_within(model_path, ctx["root"])
    if model_path is None or not model_path.is_file():
        raise DesignStoreError(404, "no_model", f"No exported STL found for design '{name}'.")
    stat = model_path.stat()
    etag = _etag_for_file(model_path)
    metrics = None
    if with_metrics:
        try:
            metrics = analyze_stl(model_path.read_bytes())
        except ValueError:
            raise DesignStoreError(422, "invalid_stl", "The design's STL could not be parsed.")
    return {
        "ok": True,
        "name": name,
        "path": model_path,
        "filename": model_path.name,
        "readonly": ctx["readonly"],
        "source": ctx["source"],
        "etag": etag,
        "last_modified": formatdate(stat.st_mtime, usegmt=True),
        "mtime_ms": int(stat.st_mtime * 1000),
        "size": stat.st_size,
        "metrics": metrics,
    }


def model_meta(name: str) -> Dict[str, Any]:
    ctx = _design_context(name)
    scad_ms = _mtime_ms(ctx["scad_path"])
    try:
        info = resolve_model(name, with_metrics=False)
    except DesignStoreError as exc:
        if exc.code == "no_model":
            return {
                "ok": True,
                "name": name,
                "readonly": ctx["readonly"],
                "source": ctx["source"],
                "has_model": False,
                "etag": None,
                "mtime_ms": None,
                "size": 0,
                "filename": None,
                "scad_mtime_ms": scad_ms,
            }
        raise
    return {
        "ok": True,
        "name": name,
        "readonly": ctx["readonly"],
        "source": ctx["source"],
        "has_model": True,
        "etag": info["etag"],
        "mtime_ms": info["mtime_ms"],
        "size": info["size"],
        "filename": info["filename"],
        "scad_mtime_ms": scad_ms,
    }


def model_json(name: str) -> Dict[str, Any]:
    info = resolve_model(name, with_metrics=False)
    if info["size"] > MAX_JSON_MODEL_BYTES:
        raise DesignStoreError(
            413,
            "model_too_large",
            "The STL is too large to transfer as JSON; use the raw /model endpoint instead.",
        )
    data = info["path"].read_bytes()
    if len(data) > MAX_JSON_MODEL_BYTES:
        raise DesignStoreError(
            413,
            "model_too_large",
            "The STL is too large to transfer as JSON; use the raw /model endpoint instead.",
        )
    try:
        metrics = analyze_stl(data)
    except ValueError:
        raise DesignStoreError(422, "invalid_stl", "The design's STL could not be parsed.")
    return {
        "ok": True,
        "name": name,
        "filename": info["filename"],
        "readonly": info["readonly"],
        "source": info["source"],
        "etag": info["etag"],
        "mtime_ms": info["mtime_ms"],
        "size": info["size"],
        "metrics": metrics,
        "bbox": metrics["bbox"],
        "volume": metrics["volume"],
        "triangles": metrics["triangles"],
        "watertight": metrics["watertight"],
        "stl_base64": base64.b64encode(data).decode("ascii"),
    }


def get_design_info(name: str) -> Dict[str, Any]:
    ctx = _design_context(name)
    scad_path = ctx["scad_path"]
    if scad_path is None or not scad_path.is_file():
        raise DesignStoreError(404, "no_source", f"No .scad source found for design '{name}'.")
    scad = scad_path.read_text(encoding="utf-8", errors="replace")
    meta = model_meta(name)
    return {
        "ok": True,
        "name": name,
        "readonly": ctx["readonly"],
        "source": ctx["source"],
        "scad": scad,
        "has_model": meta["has_model"],
        "model_meta": meta,
    }
