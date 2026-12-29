"""Workspace design discovery, STL analysis, OpenSCAD rendering, and saving.

The module is deliberately dependency-free (standard library only) so it can be
loaded both by ``dashboard/plugin_api.py`` and by unit tests without adding the
plugin directory to ``sys.path``.
"""

from __future__ import annotations

import atexit
import base64
import hashlib
import importlib
import importlib.util
import json
import math
import os
import re
import secrets
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from email.utils import formatdate
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

MAX_JSON_MODEL_BYTES = 25 * 1024 * 1024
MAX_SOURCE_BYTES = 512 * 1024
MAX_PARAM_OVERRIDES = 128
MAX_PARAM_STRING_CHARS = 4096
MAX_PARAM_TOTAL_BYTES = 64 * 1024
DEFAULT_RENDER_TIMEOUT = 60.0

DESIGN_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
PARAM_KEY_RE = re.compile(r"^\$?[A-Za-z_][A-Za-z0-9_]*$")
NOTE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
VERSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
TOKEN_RE = re.compile(r"^[0-9a-f]{32}$")
BUNDLED_EXAMPLES = ("test-cube",)
MAX_NOTE_TEXT_CHARS = 2000
MAX_NOTE_AUTHOR_CHARS = 64

_EXAMPLES_DIR = Path(__file__).resolve().parents[1] / "examples"
_HERE = Path(__file__).resolve().parent

_NUM = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_VERTEX_RE = re.compile(
    rf"\bvertex\s+({_NUM})\s+({_NUM})\s+({_NUM})",
    re.IGNORECASE,
)


def _load_sibling(name: str):
    if __package__:
        return importlib.import_module(f"{__package__}.{name}")
    module_name = f"hermes_bambu_lab_{name}"
    existing = sys.modules.get(module_name)
    if existing is not None:
        return existing
    path = _HERE / f"{name}.py"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load sibling module {name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(module_name, None)
        raise
    return module


scad_parser = _load_sibling("scad_parser")


class DesignStoreError(Exception):
    """Domain error carrying a clean HTTP response contract."""

    def __init__(self, status: int, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra


class OpenScadNotFoundError(DesignStoreError):
    def __init__(self, message: str = "OpenSCAD not found — set OPENSCAD_PATH.") -> None:
        super().__init__(503, "openscad_not_found", message)


class RenderTimeoutError(DesignStoreError):
    def __init__(self, timeout: float) -> None:
        super().__init__(
            504,
            "render_timeout",
            f"OpenSCAD render timed out after {timeout:g}s.",
        )


class RenderFailedError(DesignStoreError):
    def __init__(self, message: str, **extra: Any) -> None:
        super().__init__(422, "render_failed", message, **extra)


class InvalidParamsError(DesignStoreError):
    def __init__(self, message: str) -> None:
        super().__init__(400, "invalid_params", message)


def workspace_root() -> Path:
    raw = os.environ.get("OPENSCAD_MCP_WORKSPACE", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / "openscad-designs"


def default_printer() -> str:
    raw = os.environ.get("BAMBU_MODEL", "").strip().lower()
    compact = re.sub(r"[\s_-]+", "", raw)
    if compact in ("a1mini", "mini"):
        return "a1-mini"
    if compact == "h2d":
        return "h2d"
    return "a1-p1s-x1c"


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


def _parse_binary_stl(
    data: bytes,
    strict_size: bool = True,
) -> Optional[List[Tuple[Tuple[float, float, float], ...]]]:
    if len(data) < 84:
        return None
    count = struct.unpack_from("<I", data, 80)[0]
    if count == 0:
        return None
    expected = 84 + count * 50
    if strict_size and expected != len(data):
        return None
    if not strict_size and expected > len(data):
        return None
    triangles: List[Tuple[Tuple[float, float, float], ...]] = []
    unpack = struct.Struct("<12fH").unpack_from
    offset = 84
    try:
        for _ in range(count):
            values = unpack(data, offset)
            v1 = (float(values[3]), float(values[4]), float(values[5]))
            v2 = (float(values[6]), float(values[7]), float(values[8]))
            v3 = (float(values[9]), float(values[10]), float(values[11]))
            triangles.append((v1, v2, v3))
            offset += 50
    except struct.error:
        return None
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
        triangles = _parse_binary_stl(raw, strict_size=False)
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


def _read_text_exact(path: Path) -> str:
    with open(path, "r", encoding="utf-8", errors="replace", newline="") as handle:
        return handle.read()


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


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
                item = _design_entry(entry.name, entry, root)
            except DesignStoreError:
                continue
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
        "default_printer": default_printer(),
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


def _require_writable_design(name: str) -> Dict[str, Any]:
    ctx = _design_context(name)
    if ctx["readonly"]:
        raise DesignStoreError(
            400,
            "readonly_design",
            "Bundled examples are read-only — copy the design into your workspace first.",
        )
    if ctx["scad_path"] is None or not ctx["scad_path"].is_file():
        raise DesignStoreError(404, "no_source", f"No .scad source found for design '{name}'.")
    return ctx


def _etag_for_file(path: Path) -> str:
    stat = path.stat()
    if stat.st_size <= MAX_JSON_MODEL_BYTES:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()[:32]
        return f'"{digest}"'
    return f'W/"{stat.st_mtime_ns:x}-{stat.st_size:x}"'


def resolve_model(name: str, with_metrics: bool = True) -> Dict[str, Any]:
    ctx = _design_context(name)
    model_path = ctx["model_path"]
    if model_path is not None and not ctx["readonly"]:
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


def _metrics_payload(metrics: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "metrics": metrics,
        "bbox": metrics["bbox"],
        "volume": metrics["volume"],
        "triangles": metrics["triangles"],
        "watertight": metrics["watertight"],
    }


def _encode_stl_base64(data: bytes, **extra: Any) -> str:
    if len(data) > MAX_JSON_MODEL_BYTES:
        raise DesignStoreError(
            413,
            "model_too_large",
            "The STL is too large to transfer as JSON; use the raw /model endpoint instead.",
            **extra,
        )
    return base64.b64encode(data).decode("ascii")


def model_json(name: str, auto_render: bool = False) -> Dict[str, Any]:
    try:
        info = resolve_model(name, with_metrics=False)
    except DesignStoreError as exc:
        if exc.code != "no_model" or not auto_render:
            raise
        ctx = _design_context(name)
        if ctx["scad_path"] is None or not ctx["scad_path"].is_file():
            raise DesignStoreError(404, "no_model", f"No model or .scad source found for design '{name}'.")
        preview = render_preview(name, {})
        stl_bytes = base64.b64decode(preview["stl_base64"])
        metrics = {
            "bbox": preview["bbox"],
            "volume": preview["volume"],
            "triangles": preview["triangles"],
            "watertight": preview["watertight"],
        }
        digest = hashlib.sha256(stl_bytes).hexdigest()[:32]
        payload = {
            "ok": True,
            "name": name,
            "filename": f"{name}.stl",
            "readonly": ctx["readonly"],
            "source": ctx["source"],
            "etag": f'"{digest}"',
            "mtime_ms": int(time.time() * 1000),
            "size": len(stl_bytes),
            "rendered": True,
            "stl_url": preview["stl_url"],
            "stl_base64": preview["stl_base64"],
            "elapsed_ms": preview["elapsed_ms"],
            "backend": preview["backend"],
        }
        payload.update(_metrics_payload(metrics))
        return payload

    if info["size"] > MAX_JSON_MODEL_BYTES:
        raise DesignStoreError(
            413,
            "model_too_large",
            "The STL is too large to transfer as JSON; use the raw /model endpoint instead.",
        )
    data = info["path"].read_bytes()
    stl_b64 = _encode_stl_base64(data)
    try:
        metrics = analyze_stl(data)
    except ValueError:
        raise DesignStoreError(422, "invalid_stl", "The design's STL could not be parsed.")
    payload = {
        "ok": True,
        "name": name,
        "filename": info["filename"],
        "readonly": info["readonly"],
        "source": info["source"],
        "etag": info["etag"],
        "mtime_ms": info["mtime_ms"],
        "size": info["size"],
        "stl_base64": stl_b64,
    }
    payload.update(_metrics_payload(metrics))
    return payload


def get_design_info(name: str) -> Dict[str, Any]:
    ctx = _design_context(name)
    scad_path = ctx["scad_path"]
    if scad_path is None or not scad_path.is_file():
        raise DesignStoreError(404, "no_source", f"No .scad source found for design '{name}'.")
    scad = _read_text_exact(scad_path)
    parsed = scad_parser.parse_parameters(scad)
    meta = model_meta(name)
    return {
        "ok": True,
        "name": name,
        "readonly": ctx["readonly"],
        "source": ctx["source"],
        "scad": scad,
        "params": scad_parser.public_parameters(parsed),
        "has_model": meta["has_model"],
        "model_meta": meta,
    }


# ── OpenSCAD runner ─────────────────────────────────────────────────────────


def _render_timeout() -> float:
    raw = os.environ.get("OPENSCAD_RENDER_TIMEOUT", "").strip()
    if raw:
        try:
            value = float(raw)
            if value > 0 and math.isfinite(value):
                return value
        except ValueError:
            pass
    return float(DEFAULT_RENDER_TIMEOUT)


def _validate_param_overrides(params: Any) -> Dict[str, Any]:
    if params is None:
        return {}
    if not isinstance(params, Mapping):
        raise InvalidParamsError("params must be a JSON object.")
    if len(params) > MAX_PARAM_OVERRIDES:
        raise DesignStoreError(
            413,
            "params_too_large",
            f"Too many parameter overrides (max {MAX_PARAM_OVERRIDES}).",
        )
    cleaned: Dict[str, Any] = {}
    total_bytes = 0
    for key, value in params.items():
        if not isinstance(key, str) or not PARAM_KEY_RE.fullmatch(key):
            raise InvalidParamsError(f"Invalid parameter name: {key!r}")
        if isinstance(value, bool):
            cleaned[key] = value
        elif isinstance(value, int):
            cleaned[key] = value
        elif isinstance(value, float):
            if not math.isfinite(value):
                raise InvalidParamsError(f"Parameter '{key}' must be finite.")
            cleaned[key] = value
        elif isinstance(value, str):
            if len(value) > MAX_PARAM_STRING_CHARS:
                raise DesignStoreError(
                    413,
                    "params_too_large",
                    f"Parameter '{key}' exceeds the {MAX_PARAM_STRING_CHARS}-character limit.",
                )
            cleaned[key] = value
        else:
            raise InvalidParamsError(f"Unsupported value for parameter '{key}'.")
        try:
            serialized = scad_parser.serialize_value(cleaned[key])
        except ValueError as exc:
            raise InvalidParamsError(str(exc))
        total_bytes += len(f"{key}={serialized}".encode("utf-8"))
        if total_bytes > MAX_PARAM_TOTAL_BYTES:
            raise DesignStoreError(
                413,
                "params_too_large",
                "Parameter overrides exceed the 64 KB limit.",
            )
    return cleaned


_MANIFOLD_LOCK = threading.Lock()
_MANIFOLD_CACHE: Dict[str, bool] = {}


class OpenScadRunner:
    """Safe OpenSCAD CLI adapter (shell=False, validated -D expressions)."""

    def __init__(self, binary: Optional[str] = None, timeout: Optional[float] = None) -> None:
        self._binary_arg = binary
        self.timeout = float(timeout) if timeout is not None else _render_timeout()

    def binary(self) -> Optional[str]:
        if self._binary_arg is not None:
            candidate = Path(self._binary_arg).expanduser()
            if candidate.is_file() and os.access(str(candidate), os.X_OK):
                return str(candidate)
            return None
        return resolve_openscad_binary()

    def require_binary(self) -> str:
        binary = self.binary()
        if not binary:
            raise OpenScadNotFoundError()
        return binary

    def supports_manifold(self, binary: Optional[str] = None) -> bool:
        binary = binary or self.require_binary()
        with _MANIFOLD_LOCK:
            if binary in _MANIFOLD_CACHE:
                return _MANIFOLD_CACHE[binary]
        supported = False
        try:
            probe_timeout = max(0.2, min(5.0, self.timeout))
            proc = subprocess.run(
                [binary, "--help"],
                capture_output=True,
                text=True,
                timeout=probe_timeout,
                shell=False,
            )
            output = (proc.stdout or "") + "\n" + (proc.stderr or "")
            supported = "manifold" in output.lower()
        except Exception:
            supported = False
        with _MANIFOLD_LOCK:
            _MANIFOLD_CACHE[binary] = supported
        return supported

    def render_file(
        self,
        scad_path: Path,
        out_stl: Path,
        params: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        binary = self.require_binary()
        validated = _validate_param_overrides(params)
        scad_path = Path(scad_path)
        out_stl = Path(out_stl)
        if not scad_path.is_file():
            raise DesignStoreError(404, "no_source", "The .scad source file was not found.")
        out_stl.parent.mkdir(parents=True, exist_ok=True)
        backend_manifold = self.supports_manifold(binary)
        command: List[str] = [binary]
        if backend_manifold:
            command.append("--backend=Manifold")
        command.extend(["-o", str(out_stl)])
        for key, value in validated.items():
            try:
                serialized = scad_parser.serialize_value(value)
            except ValueError as exc:
                raise InvalidParamsError(str(exc))
            command.extend(["-D", f"{key}={serialized}"])
        command.append(str(scad_path))

        started = time.perf_counter()
        popen_kwargs: Dict[str, Any] = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "shell": False,
            "cwd": str(scad_path.parent),
        }
        if os.name == "posix":
            popen_kwargs["start_new_session"] = True
        else:
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            proc = subprocess.Popen(command, **popen_kwargs)
        except (FileNotFoundError, PermissionError) as exc:
            try:
                out_stl.unlink(missing_ok=True)
            except OSError:
                pass
            raise OpenScadNotFoundError(
                f"Unable to start OpenSCAD: {exc.strerror or exc}"
            )
        except OSError as exc:
            try:
                out_stl.unlink(missing_ok=True)
            except OSError:
                pass
            raise RenderFailedError(
                f"Unable to run OpenSCAD: {exc.strerror or exc}"
            )
        try:
            stdout_raw, stderr_raw = proc.communicate(timeout=self.timeout)
        except subprocess.TimeoutExpired:
            try:
                if os.name == "posix":
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                else:
                    proc.kill()
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            try:
                proc.communicate(timeout=2)
            except Exception:
                pass
            try:
                out_stl.unlink(missing_ok=True)
            except OSError:
                pass
            raise RenderTimeoutError(self.timeout)
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        stderr = (stderr_raw or "").strip()
        stdout = (stdout_raw or "").strip()
        ok_file = out_stl.is_file() and out_stl.stat().st_size > 0
        if proc.returncode != 0 or not ok_file:
            try:
                out_stl.unlink(missing_ok=True)
            except OSError:
                pass
            message = stderr or stdout or f"OpenSCAD exited with status {proc.returncode}."
            if len(message) > 4000:
                message = message[:4000].rstrip() + "…"
            raise RenderFailedError(message)
        return {
            "elapsed_ms": elapsed_ms,
            "backend": "manifold" if backend_manifold else "default",
        }


def get_runner() -> OpenScadRunner:
    return OpenScadRunner()


# ── Per-design locks and preview render storage ────────────────────────────

_LOCKS_GUARD = threading.Lock()
_DESIGN_LOCKS: Dict[Tuple[str, str], threading.Lock] = {}
_MAX_PREVIEW_FILES = 32
_MAX_PREVIEW_BYTES = 128 * 1024 * 1024
_PREVIEW_LOCK = threading.Lock()
_RENDER_DIR: Optional[Path] = None


def _design_lock(name: str, root: Path) -> threading.Lock:
    key = (str(root), name)
    with _LOCKS_GUARD:
        lock = _DESIGN_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _DESIGN_LOCKS[key] = lock
        return lock


def _cleanup_render_dir() -> None:
    global _RENDER_DIR
    with _PREVIEW_LOCK:
        target = _RENDER_DIR
        _RENDER_DIR = None
    if target is not None:
        shutil.rmtree(target, ignore_errors=True)


atexit.register(_cleanup_render_dir)


def _render_dir() -> Path:
    global _RENDER_DIR
    with _PREVIEW_LOCK:
        if _RENDER_DIR is None or not _RENDER_DIR.is_dir() or _RENDER_DIR.is_symlink():
            directory = Path(tempfile.mkdtemp(prefix="hermes-bambu-lab-renders-"))
            os.chmod(directory, 0o700)
            _RENDER_DIR = directory
        return _RENDER_DIR


def _allocate_preview_path() -> Tuple[str, Path]:
    directory = _render_dir()
    while True:
        token = secrets.token_hex(16)
        path = directory / f"{token}.stl"
        if not path.exists():
            return token, path


def _prune_previews(keep_token: Optional[str] = None) -> None:
    directory = _render_dir()
    with _PREVIEW_LOCK:
        files = []
        for entry in directory.iterdir():
            if not entry.is_file() or entry.suffix.lower() != ".stl":
                continue
            try:
                files.append((entry.stat().st_mtime_ns, entry))
            except OSError:
                continue
        files.sort(key=lambda item: item[0])
        sizes: Dict[str, int] = {}
        total = 0
        for _mtime, entry in files:
            try:
                size = entry.stat().st_size
            except OSError:
                size = 0
            sizes[entry.name] = size
            total += size
        keep_name = f"{keep_token}.stl" if keep_token else None
        removable = [(mtime, entry) for mtime, entry in files if entry.name != keep_name]
        count = len(files)
        while (count > _MAX_PREVIEW_FILES or total > _MAX_PREVIEW_BYTES) and removable:
            _mtime, oldest = removable.pop(0)
            size = sizes.get(oldest.name, 0)
            try:
                oldest.unlink()
            except OSError:
                pass
            count -= 1
            total -= size


def read_preview(token: str) -> bytes:
    if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
        raise DesignStoreError(400, "invalid_token", "Invalid preview render token.")
    path = _render_dir() / f"{token}.stl"
    if not path.is_file():
        raise DesignStoreError(404, "render_not_found", "Preview render not found or expired.")
    try:
        os.utime(path, None)
    except OSError:
        pass
    return path.read_bytes()


def _preview_payload(
    token: str,
    data: bytes,
    metrics: Dict[str, Any],
    render_info: Dict[str, Any],
) -> Dict[str, Any]:
    stl_b64 = _encode_stl_base64(data)
    payload = {
        "ok": True,
        "stl_url": f"/api/plugins/bambu-lab/renders/{token}",
        "stl_base64": stl_b64,
        "elapsed_ms": render_info["elapsed_ms"],
        "backend": render_info["backend"],
        "token": token,
    }
    payload.update(_metrics_payload(metrics))
    return payload


# ── Preview render, save, and source save ──────────────────────────────────


def render_preview(name: str, params: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    validate_design_name(name)
    cleaned = _validate_param_overrides(params)
    ctx = _design_context(name)
    scad_path = ctx["scad_path"]
    if scad_path is None or not scad_path.is_file():
        raise DesignStoreError(404, "no_source", f"No .scad source found for design '{name}'.")
    lock = _design_lock(name, ctx["root"])
    with lock:
        token, out_path = _allocate_preview_path()
        try:
            runner = get_runner()
            render_info = runner.render_file(scad_path, out_path, cleaned)
            try:
                data = out_path.read_bytes()
                metrics = analyze_stl(data)
            except ValueError:
                raise RenderFailedError("OpenSCAD produced an unreadable STL.")
            _prune_previews(keep_token=token)
            return _preview_payload(token, data, metrics, render_info)
        except BaseException:
            try:
                out_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise


def _save_response(
    name: str,
    source: str,
    data: bytes,
    metrics: Dict[str, Any],
    render_info: Dict[str, Any],
    meta: Dict[str, Any],
) -> Dict[str, Any]:
    params_public = scad_parser.public_parameters(scad_parser.parse_parameters(source))
    stl_b64 = _encode_stl_base64(data, scad_saved=True, params=params_public)
    payload = {
        "ok": True,
        "design": name,
        "scad": source,
        "params": params_public,
        "stl_url": f"/api/plugins/bambu-lab/model/{name}",
        "stl_base64": stl_b64,
        "elapsed_ms": render_info["elapsed_ms"],
        "backend": render_info["backend"],
        "model_meta": meta,
    }
    payload.update(_metrics_payload(metrics))
    return payload


def _render_and_promote(
    name: str,
    ctx: Dict[str, Any],
    runner: OpenScadRunner,
) -> Tuple[bytes, Dict[str, Any], Dict[str, Any]]:
    exports_dir = ctx["design_dir"] / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    tmp_stl = exports_dir / f".render-{secrets.token_hex(8)}.stl"
    try:
        render_info = runner.render_file(ctx["scad_path"], tmp_stl, {})
        try:
            data = tmp_stl.read_bytes()
            metrics = analyze_stl(data)
        except ValueError:
            raise RenderFailedError("OpenSCAD produced an unreadable STL.")
        os.replace(tmp_stl, exports_dir / f"{name}.stl")
        return data, metrics, render_info
    except BaseException:
        try:
            tmp_stl.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def save_design(name: str, params: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    validate_design_name(name)
    ctx = _require_writable_design(name)
    cleaned = _validate_param_overrides(params)
    scad_path = ctx["scad_path"]
    root = ctx["root"]
    lock = _design_lock(name, root)
    with lock:
        source = _read_text_exact(scad_path)
        try:
            updated_source, _changed = scad_parser.rewrite_parameters(source, cleaned)
        except (ValueError, TypeError) as exc:
            raise InvalidParamsError(str(exc))
        versions_dir = ctx["design_dir"] / "versions"
        if versions_dir.exists() or versions_dir.is_symlink():
            safe_versions = _ensure_within(versions_dir, root)
            if safe_versions.is_dir():
                _snapshot_current_version_if_needed(
                    ctx,
                    source,
                    source_tag="viewer-save",
                    note="Auto-snapshot before viewer save",
                )
        _atomic_write_text(scad_path, updated_source)
        public_params = scad_parser.public_parameters(scad_parser.parse_parameters(updated_source))
        try:
            data, metrics, render_info = _render_and_promote(name, ctx, get_runner())
        except DesignStoreError as exc:
            exc.extra.setdefault("scad_saved", True)
            exc.extra.setdefault("params", public_params)
            raise
        meta = model_meta(name)
        version_data = _list_versions_unlocked(ctx)
        payload = _save_response(name, updated_source, data, metrics, render_info, meta)
        payload["versions"] = version_data["versions"]
        payload["current_version"] = version_data["current_version"]
        return payload


def save_source(name: str, scad: Any) -> Dict[str, Any]:
    validate_design_name(name)
    ctx = _require_writable_design(name)
    if not isinstance(scad, str):
        raise DesignStoreError(400, "invalid_source", "Source must be a UTF-8 string.")
    if "\x00" in scad:
        raise DesignStoreError(400, "invalid_source", "Source must not contain NUL bytes.")
    try:
        encoded = scad.encode("utf-8")
    except UnicodeEncodeError:
        raise DesignStoreError(400, "invalid_source", "Source must be valid UTF-8 text.")
    if len(encoded) > MAX_SOURCE_BYTES:
        raise DesignStoreError(413, "source_too_large", "Source exceeds the 512 KB limit.")
    scad_path = ctx["scad_path"]
    root = ctx["root"]
    lock = _design_lock(name, root)
    with lock:
        previous_source = _read_text_exact(scad_path)
        versions_dir = ctx["design_dir"] / "versions"
        if versions_dir.exists() or versions_dir.is_symlink():
            safe_versions = _ensure_within(versions_dir, root)
            if safe_versions.is_dir():
                _snapshot_current_version_if_needed(
                    ctx,
                    previous_source,
                    source_tag="viewer-save",
                    note="Auto-snapshot before viewer save",
                )
        _atomic_write_text(scad_path, scad)
        public_params = scad_parser.public_parameters(scad_parser.parse_parameters(scad))
        try:
            data, metrics, render_info = _render_and_promote(name, ctx, get_runner())
        except DesignStoreError as exc:
            exc.extra.setdefault("scad_saved", True)
            exc.extra.setdefault("params", public_params)
            raise
        meta = model_meta(name)
        version_data = _list_versions_unlocked(ctx)
        payload = _save_response(name, scad, data, metrics, render_info, meta)
        payload["versions"] = version_data["versions"]
        payload["current_version"] = version_data["current_version"]
        return payload


# ── Design version history ──────────────────────────────────────────────────


def validate_version_id(version_id: Any) -> str:
    if (
        not isinstance(version_id, str)
        or not version_id
        or "\x00" in version_id
        or "/" in version_id
        or "\\" in version_id
        or ".." in version_id
        or not VERSION_ID_RE.fullmatch(version_id)
    ):
        raise DesignStoreError(400, "invalid_version", "Invalid version id.")
    return version_id


def _safe_read_json_object(path: Path, root: Path) -> Optional[Dict[str, Any]]:
    try:
        safe_path = _ensure_within(path, root)
        if not safe_path.is_file():
            return None
        data = json.loads(safe_path.read_text(encoding="utf-8"))
    except (DesignStoreError, OSError, UnicodeDecodeError, ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _version_sort_key(item: Dict[str, Any]) -> Tuple[int, int, int]:
    version_id = item.get("id", "")
    mtime_ms = item.get("mtime_ms") or 0
    if isinstance(version_id, str) and version_id.isdigit():
        return (1, int(version_id), int(mtime_ms))
    return (0, 0, int(mtime_ms))


def _list_versions_unlocked(ctx: Dict[str, Any]) -> Dict[str, Any]:
    design_dir = ctx.get("design_dir")
    root = ctx["root"]
    if ctx.get("readonly") or design_dir is None:
        return {"current_version": None, "versions": []}
    versions_dir = design_dir / "versions"
    versions: List[Dict[str, Any]] = []
    safe_versions_dir: Optional[Path] = None
    if versions_dir.exists() or versions_dir.is_symlink():
        try:
            candidate = _ensure_within(versions_dir, root)
            if candidate.is_dir():
                safe_versions_dir = candidate
        except DesignStoreError:
            safe_versions_dir = None
    if safe_versions_dir is not None:
        try:
            entries = sorted(safe_versions_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            entries = []
        for entry in entries:
            if not entry.is_file() or entry.suffix.lower() != ".scad":
                continue
            if entry.name.startswith("."):
                continue
            try:
                stem = validate_version_id(entry.stem)
                safe_entry = _ensure_within(entry, root)
                stat = safe_entry.stat()
            except (DesignStoreError, OSError):
                continue
            meta = _safe_read_json_object(safe_versions_dir / f"{stem}.json", root) or {}
            timestamp = meta.get("timestamp")
            if not isinstance(timestamp, str):
                timestamp = meta.get("created") if isinstance(meta.get("created"), str) else None
            source = meta.get("source") if isinstance(meta.get("source"), str) else None
            note = meta.get("note")
            if not isinstance(note, str):
                note = meta.get("notes")
            if not isinstance(note, str):
                note = meta.get("message")
            if not isinstance(note, str):
                note = None
            versions.append(
                {
                    "id": stem,
                    "label": f"v{stem}",
                    "filename": safe_entry.name,
                    "mtime_ms": int(stat.st_mtime * 1000),
                    "size": stat.st_size,
                    "timestamp": timestamp,
                    "source": source,
                    "note": note,
                }
            )
    versions.sort(key=_version_sort_key, reverse=True)
    design_meta = _safe_read_json_object(design_dir / "design.json", root) or {}
    current_version = None
    for key in ("version", "currentVersion", "current_version"):
        if key in design_meta and design_meta[key] is not None:
            current_version = design_meta[key]
            break
    return {"current_version": current_version, "versions": versions}


def list_versions(name: str) -> Dict[str, Any]:
    validate_design_name(name)
    ctx = _design_context(name)
    if ctx["readonly"]:
        return {
            "ok": True,
            "design": name,
            "readonly": True,
            "current_version": None,
            "versions": [],
        }
    lock = _design_lock(name, ctx["root"])
    with lock:
        data = _list_versions_unlocked(ctx)
    return {
        "ok": True,
        "design": name,
        "readonly": False,
        "current_version": data["current_version"],
        "versions": data["versions"],
    }


def _snapshot_current_version_if_needed(
    ctx: Dict[str, Any],
    current_source: str,
    source_tag: str,
    note: str,
) -> Optional[Dict[str, Any]]:
    design_dir = ctx["design_dir"]
    root = ctx["root"]
    if design_dir is None:
        return None
    versions_dir = _ensure_within(design_dir / "versions", root)
    versions_dir.mkdir(parents=True, exist_ok=True)
    existing = _list_versions_unlocked(ctx)["versions"]
    if existing:
        newest_path = _ensure_within(versions_dir / existing[0]["filename"], root)
        try:
            newest_text = _read_text_exact(newest_path)
        except OSError:
            newest_text = None
        if newest_text == current_source:
            return None
    max_num = 0
    for entry in existing:
        version_id = entry.get("id", "")
        if isinstance(version_id, str) and version_id.isdigit():
            max_num = max(max_num, int(version_id))
    next_num = max_num + 1
    version_id = f"{next_num:04d}"
    scad_path = _ensure_within(versions_dir / f"{version_id}.scad", root)
    json_path = _ensure_within(versions_dir / f"{version_id}.json", root)
    _atomic_write_text(scad_path, current_source)
    snapshot_meta = {
        "version": next_num,
        "timestamp": _utc_now_iso(),
        "source": source_tag,
        "note": note,
    }
    _atomic_write_text(json_path, json.dumps(snapshot_meta, ensure_ascii=False, indent=2) + "\n")
    design_json_path = design_dir / "design.json"
    if design_json_path.exists() or design_json_path.is_symlink():
        safe_design_json = _ensure_within(design_json_path, root)
        design_meta = _safe_read_json_object(safe_design_json, root)
        if isinstance(design_meta, dict):
            updated = dict(design_meta)
            matched_key = None
            for key in ("version", "currentVersion", "current_version"):
                if key in updated:
                    matched_key = key
                    break
            target_key = matched_key or "version"
            existing_val = updated.get(target_key)
            if isinstance(existing_val, int) and not isinstance(existing_val, bool):
                updated[target_key] = max(next_num, existing_val + 1)
            else:
                updated[target_key] = next_num
            _atomic_write_text(
                safe_design_json,
                json.dumps(updated, ensure_ascii=False, indent=2) + "\n",
            )
    return {"id": version_id, "version": next_num, **snapshot_meta}


def preview_version(name: str, version_id: Any) -> Dict[str, Any]:
    validate_design_name(name)
    cleaned_version = validate_version_id(version_id)
    ctx = _design_context(name)
    design_dir = ctx["design_dir"]
    root = ctx["root"]
    if ctx["readonly"] or design_dir is None:
        raise DesignStoreError(
            404, "version_not_found", f"Version '{cleaned_version}' was not found."
        )
    snapshot_path = _ensure_within(design_dir / "versions" / f"{cleaned_version}.scad", root)
    if not snapshot_path.is_file():
        raise DesignStoreError(
            404, "version_not_found", f"Version '{cleaned_version}' was not found."
        )
    lock = _design_lock(name, root)
    with lock:
        scad = _read_text_exact(snapshot_path)
        token, out_path = _allocate_preview_path()
        try:
            runner = get_runner()
            render_info = runner.render_file(snapshot_path, out_path, {})
            try:
                data = out_path.read_bytes()
                metrics = analyze_stl(data)
            except ValueError:
                raise RenderFailedError("OpenSCAD produced an unreadable STL.")
            _prune_previews(keep_token=token)
            payload = _preview_payload(token, data, metrics, render_info)
            payload.update(
                {
                    "design": name,
                    "version": cleaned_version,
                    "scad": scad,
                    "params": scad_parser.public_parameters(scad_parser.parse_parameters(scad)),
                }
            )
            return payload
        except BaseException:
            try:
                out_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise


def restore_version(name: str, version_id: Any) -> Dict[str, Any]:
    validate_design_name(name)
    cleaned_version = validate_version_id(version_id)
    ctx = _require_writable_design(name)
    design_dir = ctx["design_dir"]
    root = ctx["root"]
    snapshot_path = _ensure_within(design_dir / "versions" / f"{cleaned_version}.scad", root)
    if not snapshot_path.is_file():
        raise DesignStoreError(
            404, "version_not_found", f"Version '{cleaned_version}' was not found."
        )
    lock = _design_lock(name, root)
    with lock:
        current_source = _read_text_exact(ctx["scad_path"])
        _snapshot_current_version_if_needed(
            ctx,
            current_source,
            source_tag="viewer-backup",
            note=f"Auto-backup before restoring {cleaned_version}",
        )
        target_source = _read_text_exact(snapshot_path)
        _atomic_write_text(ctx["scad_path"], target_source)
        public_params = scad_parser.public_parameters(scad_parser.parse_parameters(target_source))
        try:
            data, metrics, render_info = _render_and_promote(name, ctx, get_runner())
        except DesignStoreError as exc:
            exc.extra.setdefault("scad_saved", True)
            exc.extra.setdefault("params", public_params)
            raise
        meta = model_meta(name)
        version_data = _list_versions_unlocked(ctx)
        payload = _save_response(name, target_source, data, metrics, render_info, meta)
        payload["restored_version"] = cleaned_version
        payload["versions"] = version_data["versions"]
        payload["current_version"] = version_data["current_version"]
        return payload


# ── Pin notes ───────────────────────────────────────────────────────────────


def _utc_now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _notes_path(ctx: Dict[str, Any]) -> Path:
    design_dir = ctx["design_dir"]
    if design_dir is None:
        raise DesignStoreError(404, "design_not_found", "Design notes path is unavailable.")
    root = ctx["root"]
    return _ensure_within(design_dir / "notes.json", root)


def _read_notes_file(path: Path) -> List[Any]:
    if not path.exists():
        return []
    if not path.is_file():
        raise DesignStoreError(422, "invalid_notes", "The design's notes.json is not a file.")
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DesignStoreError(
            500, "notes_unreadable", f"Unable to read notes.json: {exc.strerror or exc}"
        )
    except UnicodeDecodeError:
        raise DesignStoreError(
            422, "invalid_notes", "The design's notes.json could not be decoded."
        )
    if not raw.strip():
        return []
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        raise DesignStoreError(
            422, "invalid_notes", "The design's notes.json could not be parsed."
        )
    if not isinstance(data, list):
        raise DesignStoreError(
            422, "invalid_notes", "The design's notes.json must contain a JSON array."
        )
    return data


def _write_notes_file(path: Path, notes: List[Any]) -> None:
    try:
        serialized = json.dumps(notes, ensure_ascii=False, indent=2) + "\n"
        _atomic_write_text(path, serialized)
    except OSError as exc:
        raise DesignStoreError(
            500,
            "notes_write_failed",
            f"Unable to write notes.json: {exc.strerror or exc}",
        )


def _validate_note_point(point: Any) -> List[float]:
    if not isinstance(point, (list, tuple)) or len(point) != 3:
        raise DesignStoreError(
            400, "invalid_note", "Note point must be a list of three finite numbers."
        )
    cleaned: List[float] = []
    for value in point:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise DesignStoreError(
                400, "invalid_note", "Note point values must be finite numbers."
            )
        number = float(value)
        if not math.isfinite(number):
            raise DesignStoreError(
                400, "invalid_note", "Note point values must be finite numbers."
            )
        cleaned.append(round(number, 3))
    return cleaned


def _validate_note_text(text: Any) -> str:
    if not isinstance(text, str):
        raise DesignStoreError(400, "invalid_note", "Note text must be a string.")
    cleaned = text.strip()
    if not cleaned:
        raise DesignStoreError(400, "invalid_note", "Note text must not be empty.")
    if len(cleaned) > MAX_NOTE_TEXT_CHARS:
        raise DesignStoreError(
            400,
            "invalid_note",
            f"Note text must be at most {MAX_NOTE_TEXT_CHARS} characters.",
        )
    return cleaned


def _validate_note_author(author: Any) -> str:
    if author is None:
        return "user"
    if not isinstance(author, str):
        raise DesignStoreError(400, "invalid_note", "Note author must be a string.")
    cleaned = author.strip()
    if not cleaned:
        return "user"
    if len(cleaned) > MAX_NOTE_AUTHOR_CHARS:
        raise DesignStoreError(
            400,
            "invalid_note",
            f"Note author must be at most {MAX_NOTE_AUTHOR_CHARS} characters.",
        )
    return cleaned


def _validate_note_id(note_id: Any) -> str:
    if not isinstance(note_id, str) or not NOTE_ID_RE.fullmatch(note_id):
        raise DesignStoreError(400, "invalid_note_id", "Invalid note id.")
    return note_id


def get_notes(name: str) -> Dict[str, Any]:
    validate_design_name(name)
    ctx = _design_context(name)
    if ctx["readonly"]:
        return {"ok": True, "design": name, "readonly": True, "notes": []}
    path = _notes_path(ctx)
    lock = _design_lock(name, ctx["root"])
    with lock:
        notes = _read_notes_file(path)
    return {"ok": True, "design": name, "readonly": False, "notes": notes}


def add_note(name: str, payload: Any) -> Dict[str, Any]:
    validate_design_name(name)
    ctx = _design_context(name)
    if ctx["readonly"]:
        raise DesignStoreError(
            400,
            "readonly_design",
            "Bundled examples are read-only — copy the design into your workspace first.",
        )
    if not isinstance(payload, dict):
        raise DesignStoreError(400, "invalid_note", "A JSON object body is required for a note.")
    point = _validate_note_point(payload.get("point"))
    text = _validate_note_text(payload.get("text"))
    author = _validate_note_author(payload.get("author"))
    path = _notes_path(ctx)
    lock = _design_lock(name, ctx["root"])
    with lock:
        notes = _read_notes_file(path)
        note = {
            "id": secrets.token_hex(6),
            "point": point,
            "text": text,
            "author": author,
            "created": _utc_now_iso(),
        }
        notes.append(note)
        _write_notes_file(path, notes)
    return {"ok": True, "design": name, "note": note, "notes": notes}


def delete_note(name: str, note_id: Any) -> Dict[str, Any]:
    validate_design_name(name)
    ctx = _design_context(name)
    cleaned_id = _validate_note_id(note_id)
    if ctx["readonly"]:
        raise DesignStoreError(
            400,
            "readonly_design",
            "Bundled examples are read-only — copy the design into your workspace first.",
        )
    path = _notes_path(ctx)
    lock = _design_lock(name, ctx["root"])
    with lock:
        notes = _read_notes_file(path)
        remaining = [
            item
            for item in notes
            if not (isinstance(item, dict) and item.get("id") == cleaned_id)
        ]
        if len(remaining) == len(notes):
            raise DesignStoreError(
                404, "note_not_found", f"Note '{cleaned_id}' was not found."
            )
        _write_notes_file(path, remaining)
    return {"ok": True, "design": name, "deleted": cleaned_id, "notes": remaining}
