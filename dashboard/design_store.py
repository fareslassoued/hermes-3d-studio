"""Workspace design discovery, rendering, saving, Bambu export, and sidecars.

Dependency-free (standard library only) so Hermes can load it by file path
without ``dashboard/`` on ``sys.path``.  Sibling modules are loaded through
``dashboard/_loader.py``.
"""

from __future__ import annotations

import atexit
import base64
import binascii
import copy
import hashlib
import importlib
import importlib.util
import inspect
import json
import math
import os
import re
import secrets
import shutil
import struct
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from contextlib import nullcontext
from datetime import datetime, timezone
from email.utils import formatdate
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

MAX_JSON_MODEL_BYTES = 25 * 1024 * 1024
MAX_SOURCE_BYTES = 512 * 1024
DEFAULT_RENDER_TIMEOUT = 60.0
DESIGN_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
NOTE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
VERSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
TOKEN_RE = re.compile(r"^[0-9a-f]{32}$")
BUNDLED_EXAMPLES = ("test-cube",)
MAX_NOTE_TEXT_CHARS = 2000
MAX_NOTE_AUTHOR_CHARS = 64
MAX_BAMBU_PLATES = 16
MAX_BAMBU_FILAMENTS = 9

_HERE = Path(__file__).resolve().parent
_EXAMPLES_DIR = _HERE.parent / "examples"


def _bootstrap_loader():
    if __package__:
        module = importlib.import_module(f"{__package__}._loader")
    else:
        module_name = "hermes_3d_studio__loader"
        module = sys.modules.get(module_name)
        if module is None:
            spec = importlib.util.spec_from_file_location(module_name, _HERE / "_loader.py")
            if spec is None or spec.loader is None:
                raise ImportError("Cannot load sibling module _loader")
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            try:
                spec.loader.exec_module(module)
            except Exception:
                sys.modules.pop(module_name, None)
                raise
    return module


_loader = _bootstrap_loader()


def _load_sibling(name: str):
    """Load a sibling module safely in package and standalone modes."""
    return _loader.load_sibling(name, _HERE)


scad_parser = _load_sibling("scad_parser")
mesh_3mf = _load_sibling("mesh_3mf")
bambu_profiles = _load_sibling("bambu_profiles")
openscad_engine = _load_sibling("openscad_engine")

# Re-export the domain error contract and engine helpers for existing callers.
DesignStoreError = openscad_engine.DesignStoreError
OpenScadNotFoundError = openscad_engine.OpenScadNotFoundError
RenderTimeoutError = openscad_engine.RenderTimeoutError
RenderFailedError = openscad_engine.RenderFailedError
RenderSupersededError = openscad_engine.RenderSupersededError
InvalidParamsError = openscad_engine.InvalidParamsError
resolve_openscad_binary = openscad_engine.resolve_openscad_binary
has_openscad = openscad_engine.has_openscad
_render_timeout = openscad_engine._render_timeout
_validate_param_overrides = openscad_engine._validate_param_overrides
OpenScadRunner = openscad_engine.OpenScadRunner
OpenScadEngine = openscad_engine.OpenScadEngine
MAX_PARAM_OVERRIDES = openscad_engine.MAX_PARAM_OVERRIDES
MAX_PARAM_STRING_CHARS = openscad_engine.MAX_PARAM_STRING_CHARS
MAX_PARAM_TOTAL_BYTES = openscad_engine.MAX_PARAM_TOTAL_BYTES
PARAM_KEY_RE = openscad_engine.PARAM_KEY_RE
DEFAULT_RENDER_TIMEOUT = openscad_engine.DEFAULT_RENDER_TIMEOUT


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


# ── STL analysis (delegates to mesh_3mf) ────────────────────────────────────


def analyze_stl(data: bytes) -> Dict[str, Any]:
    """Parse binary or ASCII STL bytes and compute bbox, volume, and topology."""
    return mesh_3mf.analyze_mesh(bytes(data), "stl")


# ── File helpers ────────────────────────────────────────────────────────────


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


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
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
    if exports.is_symlink() or exports.exists():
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


# ── Cached render metadata ──────────────────────────────────────────────────


def _default_render_metadata() -> Dict[str, Any]:
    return {
        "preview_parts": [],
        "palette": [],
        "monochrome": True,
        "plates": None,
        "warnings": [],
        "echo": [],
        "solid_regions": [],
    }


def _public_render_metadata(metadata: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    source = metadata if isinstance(metadata, Mapping) else {}
    defaults = _default_render_metadata()
    return {
        "preview_parts": copy.deepcopy(source.get("preview_parts", defaults["preview_parts"])),
        "palette": copy.deepcopy(source.get("palette", defaults["palette"])),
        "monochrome": bool(source.get("monochrome", defaults["monochrome"])),
        "plates": copy.deepcopy(source.get("plates", defaults["plates"])),
        "warnings": copy.deepcopy(source.get("warnings", defaults["warnings"])),
        "echo": copy.deepcopy(source.get("echo", defaults["echo"])),
    }


MAX_RENDER_METADATA_ENTRIES = 64
_METADATA_LOCK = threading.Lock()
_RENDER_METADATA: "OrderedDict[Tuple[str, str], Dict[str, Any]]" = OrderedDict()


def _store_render_metadata(path: Path, etag: str, metadata: Mapping[str, Any]) -> None:
    key = (str(Path(path).resolve()), str(etag))
    with _METADATA_LOCK:
        _RENDER_METADATA[key] = copy.deepcopy(dict(metadata))
        _RENDER_METADATA.move_to_end(key)
        while len(_RENDER_METADATA) > MAX_RENDER_METADATA_ENTRIES:
            _RENDER_METADATA.popitem(last=False)


def _load_render_metadata(info: Mapping[str, Any]) -> Dict[str, Any]:
    path = info.get("path")
    etag = info.get("etag")
    if path is None or not etag:
        return _default_render_metadata()
    key = (str(Path(path).resolve()), str(etag))
    with _METADATA_LOCK:
        stored = _RENDER_METADATA.get(key)
        if stored is not None:
            _RENDER_METADATA.move_to_end(key)
            return copy.deepcopy(stored)
    return _default_render_metadata()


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
        payload.update(_public_render_metadata(preview))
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
    payload.update(_public_render_metadata(_load_render_metadata(info)))
    return payload


def _native_design_params(runner: Any, scad_path: Path, scad: str) -> Optional[Dict[str, Any]]:
    try:
        exporter = getattr(runner, "export_params", None)
        if callable(exporter):
            result = exporter(scad_path, scad)
            if isinstance(result, dict):
                return result
            return None
        return openscad_engine.export_params(scad_path, scad)
    except Exception:
        return None


def get_design_info(name: str) -> Dict[str, Any]:
    ctx = _design_context(name)
    scad_path = ctx["scad_path"]
    if scad_path is None or not scad_path.is_file():
        raise DesignStoreError(404, "no_source", f"No .scad source found for design '{name}'.")
    scad = _read_text_exact(scad_path)
    native_param_json = None
    if has_openscad():
        try:
            runner = get_runner()
            native_param_json = _native_design_params(runner, scad_path, scad)
        except Exception:
            native_param_json = None
    if native_param_json is not None:
        parsed = scad_parser.merge_customizer_params(native_param_json, scad)
    else:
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


# ── OpenSCAD runner access ──────────────────────────────────────────────────


def get_runner() -> OpenScadRunner:
    return OpenScadRunner(binary=resolve_openscad_binary())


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
            directory = Path(tempfile.mkdtemp(prefix="hermes-3d-studio-renders-"))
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


# ── Rendering helpers ───────────────────────────────────────────────────────


def _accepts_kwarg(callable_obj: Any, name: str) -> bool:
    try:
        signature = inspect.signature(callable_obj)
    except (TypeError, ValueError):
        return False
    for parameter in signature.parameters.values():
        if parameter.kind == inspect.Parameter.VAR_KEYWORD:
            return True
        if parameter.name == name:
            return True
    return False


def _runner_capabilities(runner: Any) -> Dict[str, bool]:
    caps_method = getattr(runner, "capabilities", None)
    if callable(caps_method):
        try:
            caps = caps_method()
            if isinstance(caps, Mapping):
                return {str(key): bool(value) for key, value in caps.items()}
        except Exception:
            pass
    attr = getattr(runner, "export_3mf", None)
    if isinstance(attr, bool):
        return {"export_3mf": attr}
    return {}


def _runner_prefers_3mf(runner: Any) -> bool:
    caps = _runner_capabilities(runner)
    if "export_3mf" in caps:
        return bool(caps["export_3mf"])
    render = getattr(runner, "render_file", None)
    if render is None:
        return False
    return _accepts_kwarg(render, "fmt")


def _invoke_runner_render(
    runner: Any,
    scad_path: Path,
    out_path: Path,
    params: Mapping[str, Any],
    *,
    fmt: Optional[str] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    render = runner.render_file
    kwargs: Dict[str, Any] = {}
    if fmt is not None and _accepts_kwarg(render, "fmt"):
        kwargs["fmt"] = fmt
    if cancel_event is not None and _accepts_kwarg(render, "cancel_event"):
        kwargs["cancel_event"] = cancel_event
    result = render(scad_path, out_path, params, **kwargs)
    normalized = dict(result) if isinstance(result, Mapping) else {}
    normalized.setdefault("elapsed_ms", 0)
    normalized.setdefault("backend", "default")
    normalized.setdefault("warnings", [])
    normalized.setdefault("echo", [])
    return normalized


def _parse_render_markers(render_info: Mapping[str, Any]) -> Dict[str, Any]:
    echoes = list(render_info.get("echo") or [])
    warnings = list(render_info.get("warnings") or [])
    try:
        return mesh_3mf.parse_slicer_markers(echoes)
    except ValueError as exc:
        raise RenderFailedError(
            f"Invalid slicer marker: {exc}",
            warnings=warnings,
            echo=echoes,
        )


def _render_any(
    runner: Any,
    scad_path: Path,
    target_stl_path: Path,
    params: Mapping[str, Any],
    *,
    source_text: Optional[str],
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    target_stl_path = Path(target_stl_path)
    target_stl_path.parent.mkdir(parents=True, exist_ok=True)
    source = source_text if isinstance(source_text, str) else ""
    source_has_color = scad_parser.source_has_explicit_color(source)

    if _runner_prefers_3mf(runner):
        if cancel_event is not None and cancel_event.is_set():
            raise RenderSupersededError()
        tmp_3mf = target_stl_path.parent / f".render-{secrets.token_hex(8)}.3mf"
        try:
            try:
                render_info = _invoke_runner_render(
                    runner,
                    scad_path,
                    tmp_3mf,
                    params,
                    fmt="3mf",
                    cancel_event=cancel_event,
                )
                data_3mf = tmp_3mf.read_bytes() if tmp_3mf.is_file() else b""
            except RenderFailedError:
                render_info = None
                data_3mf = b""
            if render_info is not None and data_3mf[:2] == b"PK":
                try:
                    unpacked = mesh_3mf.unpack_3mf(
                        data_3mf, source_has_color=source_has_color
                    )
                except ValueError:
                    unpacked = None
                if unpacked is not None:
                    stl_bytes = mesh_3mf.mesh_to_binary_stl(unpacked["mesh"])
                    metrics = {
                        "bbox": unpacked["bbox"],
                        "volume": unpacked["volume"],
                        "triangles": unpacked["triangles"],
                        "watertight": unpacked["watertight"],
                    }
                    markers = _parse_render_markers(render_info)
                    metadata = {
                        "preview_parts": unpacked["preview_parts"],
                        "palette": unpacked["palette"],
                        "monochrome": unpacked["monochrome"],
                        "plates": markers["plates"],
                        "warnings": list(render_info.get("warnings") or []),
                        "echo": markers["user_echo"],
                        "solid_regions": markers["solid_regions"],
                    }
                    render_info.setdefault("fmt", "3mf")
                    _atomic_write_bytes(target_stl_path, stl_bytes)
                    return {
                        "stl": stl_bytes,
                        "metrics": metrics,
                        "render_info": render_info,
                        "metadata": metadata,
                        "mesh": unpacked["mesh"],
                    }
        finally:
            try:
                tmp_3mf.unlink(missing_ok=True)
            except OSError:
                pass
        if cancel_event is not None and cancel_event.is_set():
            raise RenderSupersededError()

    render_info = _invoke_runner_render(
        runner,
        scad_path,
        target_stl_path,
        params,
        fmt=None,
        cancel_event=cancel_event,
    )
    try:
        data = target_stl_path.read_bytes()
    except OSError:
        data = b""
    try:
        metrics = mesh_3mf.analyze_mesh(data, "stl")
    except ValueError:
        raise RenderFailedError(
            "OpenSCAD produced an unreadable STL.",
            warnings=list(render_info.get("warnings") or []),
            echo=list(render_info.get("echo") or []),
        )
    markers = _parse_render_markers(render_info)
    render_info.setdefault("fmt", "stl")
    try:
        mesh = mesh_3mf.read_stl(data)
    except ValueError:
        mesh = {"verts": [], "tris": [], "colors": []}
    metadata = {
        "preview_parts": [],
        "palette": [],
        "monochrome": True,
        "plates": markers["plates"],
        "warnings": list(render_info.get("warnings") or []),
        "echo": markers["user_echo"],
        "solid_regions": markers["solid_regions"],
    }
    return {
        "stl": data,
        "metrics": metrics,
        "render_info": render_info,
        "metadata": metadata,
        "mesh": mesh,
    }


def _preview_payload(
    token: str,
    data: bytes,
    metrics: Dict[str, Any],
    render_info: Dict[str, Any],
    metadata: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    stl_b64 = _encode_stl_base64(data)
    payload = {
        "ok": True,
        "stl_url": f"/api/plugins/3d-studio/renders/{token}",
        "stl_base64": stl_b64,
        "elapsed_ms": render_info["elapsed_ms"],
        "backend": render_info["backend"],
        "token": token,
    }
    payload.update(_metrics_payload(metrics))
    payload.update(_public_render_metadata(metadata))
    return payload


# ── Preview render, commit, save, source ───────────────────────────────────


def render_preview(name: str, params: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    validate_design_name(name)
    cleaned = _validate_param_overrides(params)
    ctx = _design_context(name)
    scad_path = ctx["scad_path"]
    if scad_path is None or not scad_path.is_file():
        raise DesignStoreError(404, "no_source", f"No .scad source found for design '{name}'.")
    source_text = _read_text_exact(scad_path)
    preview_token = openscad_engine.begin_preview(name)
    lock = _design_lock(name, ctx["root"])
    try:
        if not openscad_engine.is_preview_current(name, preview_token):
            raise RenderSupersededError()
        with lock:
            if not openscad_engine.is_preview_current(name, preview_token):
                raise RenderSupersededError()
            cancel_event = openscad_engine.preview_cancel_event(name, preview_token)
            token, out_path = _allocate_preview_path()
            try:
                runner = get_runner()
                result = _render_any(
                    runner,
                    scad_path,
                    out_path,
                    cleaned,
                    source_text=source_text,
                    cancel_event=cancel_event,
                )
                _prune_previews(keep_token=token)
                return _preview_payload(
                    token,
                    result["stl"],
                    result["metrics"],
                    result["render_info"],
                    result["metadata"],
                )
            except BaseException:
                try:
                    out_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
    finally:
        openscad_engine.finish_preview(name, preview_token)


def _parse_design_params(runner: Any, scad_path: Optional[Path], scad: str) -> List[Dict[str, Any]]:
    native_param_json = None
    if scad_path is not None and has_openscad():
        try:
            active_runner = runner if runner is not None else get_runner()
            native_param_json = _native_design_params(active_runner, scad_path, scad)
        except Exception:
            native_param_json = None
    if native_param_json is not None:
        return scad_parser.merge_customizer_params(native_param_json, scad)
    return scad_parser.parse_parameters(scad)


def _save_response(
    name: str,
    source: str,
    data: bytes,
    metrics: Dict[str, Any],
    render_info: Dict[str, Any],
    meta: Dict[str, Any],
    metadata: Optional[Mapping[str, Any]] = None,
    *,
    params_public: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    if params_public is None:
        params_public = scad_parser.public_parameters(scad_parser.parse_parameters(source))
    meta_view = metadata if isinstance(metadata, Mapping) else _default_render_metadata()
    try:
        stl_b64 = _encode_stl_base64(data, scad_saved=True, params=params_public)
    except DesignStoreError as exc:
        exc.extra.setdefault("warnings", copy.deepcopy(meta_view.get("warnings", [])))
        exc.extra.setdefault("echo", copy.deepcopy(meta_view.get("echo", [])))
        raise
    payload = {
        "ok": True,
        "design": name,
        "scad": source,
        "params": params_public,
        "stl_url": f"/api/plugins/3d-studio/model/{name}",
        "stl_base64": stl_b64,
        "elapsed_ms": render_info["elapsed_ms"],
        "backend": render_info["backend"],
        "model_meta": meta,
    }
    payload.update(_metrics_payload(metrics))
    payload.update(_public_render_metadata(meta_view))
    return payload


def _render_and_promote_full(
    name: str,
    ctx: Dict[str, Any],
    runner: Any,
    *,
    source_text: Optional[str] = None,
    params: Optional[Mapping[str, Any]] = None,
) -> Tuple[bytes, Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    root = ctx["root"]
    exports_dir = ctx["design_dir"] / "exports"
    if exports_dir.is_symlink():
        raise DesignStoreError(400, "invalid_name", "Design exports path must not be a symlink.")
    _ensure_within(exports_dir, root)
    exports_dir.mkdir(parents=True, exist_ok=True)
    export_path = _ensure_within(exports_dir / f"{name}.stl", root)
    tmp_stl = _ensure_within(exports_dir / f".render-{secrets.token_hex(8)}.stl", root)
    scad_path = ctx["scad_path"]
    if source_text is None:
        source_text = _read_text_exact(scad_path) if scad_path and scad_path.is_file() else ""
    try:
        result = _render_any(
            runner,
            scad_path,
            tmp_stl,
            params or {},
            source_text=source_text,
        )
        os.replace(tmp_stl, export_path)
        data = result["stl"]
        metrics = result["metrics"]
        render_info = result["render_info"]
        metadata = result["metadata"]
        try:
            etag = _etag_for_file(export_path)
            _store_render_metadata(export_path, etag, metadata)
        except OSError:
            pass
        return data, metrics, render_info, metadata
    except BaseException:
        try:
            tmp_stl.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _commit_design_source_locked(
    ctx: Dict[str, Any],
    scad: str,
    *,
    reason: str,
    auto_snapshot: bool = True,
    snapshot_tag: str = "viewer-save",
    snapshot_note: Optional[str] = None,
    force_snapshot: bool = False,
) -> Dict[str, Any]:
    name = ctx["name"]
    root = ctx["root"]
    design_dir = ctx["design_dir"]
    scad_path = ctx["scad_path"]
    if design_dir is None or scad_path is None:
        raise DesignStoreError(400, "readonly_design", "Design source is not writable.")
    previous_source = _read_text_exact(scad_path) if scad_path.is_file() else None
    if auto_snapshot and previous_source is not None:
        versions_dir = design_dir / "versions"
        note = snapshot_note or f"Auto-snapshot before {reason}"
        if force_snapshot:
            _snapshot_current_version_if_needed(
                ctx, previous_source, source_tag=snapshot_tag, note=note
            )
        elif versions_dir.exists() or versions_dir.is_symlink():
            safe_versions = _ensure_within(versions_dir, root)
            if safe_versions.is_dir():
                _snapshot_current_version_if_needed(
                    ctx, previous_source, source_tag=snapshot_tag, note=note
                )
    _atomic_write_text(scad_path, scad)
    runner = get_runner()
    public_params = scad_parser.public_parameters(_parse_design_params(runner, scad_path, scad))
    try:
        data, metrics, render_info, metadata = _render_and_promote_full(
            name,
            ctx,
            runner,
            source_text=scad,
        )
    except DesignStoreError as exc:
        exc.extra.setdefault("scad_saved", True)
        exc.extra.setdefault("params", public_params)
        exc.extra.setdefault("warnings", list(exc.extra.get("warnings", [])))
        exc.extra.setdefault("echo", list(exc.extra.get("echo", [])))
        raise
    meta = model_meta(name)
    version_data = _list_versions_unlocked(ctx)
    payload = _save_response(
        name,
        scad,
        data,
        metrics,
        render_info,
        meta,
        metadata,
        params_public=public_params,
    )
    payload["versions"] = version_data["versions"]
    payload["current_version"] = version_data["current_version"]
    return payload


def commit_design_source(
    ctx: Dict[str, Any],
    scad: Any,
    *,
    reason: str,
    auto_snapshot: bool = True,
    snapshot_tag: str = "viewer-save",
    snapshot_note: Optional[str] = None,
    force_snapshot: bool = False,
) -> Dict[str, Any]:
    """Atomically snapshot, write source, render once, and promote the export."""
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
    name = ctx["name"]
    root = ctx["root"]
    lock = _design_lock(name, root)
    with lock:
        return _commit_design_source_locked(
            ctx,
            scad,
            reason=reason,
            auto_snapshot=auto_snapshot,
            snapshot_tag=snapshot_tag,
            snapshot_note=snapshot_note,
            force_snapshot=force_snapshot,
        )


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
        return _commit_design_source_locked(
            ctx,
            updated_source,
            reason="viewer save",
            auto_snapshot=True,
            snapshot_tag="viewer-save",
        )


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
        return _commit_design_source_locked(
            ctx,
            scad,
            reason="viewer save",
            auto_snapshot=True,
            snapshot_tag="viewer-save",
        )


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


def _utc_now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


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
    preview_token = openscad_engine.begin_preview(name)
    try:
        with lock:
            if not openscad_engine.is_preview_current(name, preview_token):
                raise RenderSupersededError()
            scad = _read_text_exact(snapshot_path)
            cancel_event = openscad_engine.preview_cancel_event(name, preview_token)
            token, out_path = _allocate_preview_path()
            try:
                runner = get_runner()
                result = _render_any(
                    runner,
                    snapshot_path,
                    out_path,
                    {},
                    source_text=scad,
                    cancel_event=cancel_event,
                )
                _prune_previews(keep_token=token)
                payload = _preview_payload(
                    token,
                    result["stl"],
                    result["metrics"],
                    result["render_info"],
                    result["metadata"],
                )
                payload.update(
                    {
                        "design": name,
                        "version": cleaned_version,
                        "scad": scad,
                        "params": scad_parser.public_parameters(
                            scad_parser.parse_parameters(scad)
                        ),
                    }
                )
                return payload
            except BaseException:
                try:
                    out_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
    finally:
        openscad_engine.finish_preview(name, preview_token)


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
        target_source = _read_text_exact(snapshot_path)
        payload = _commit_design_source_locked(
            ctx,
            target_source,
            reason="restore",
            auto_snapshot=True,
            snapshot_tag="viewer-backup",
            snapshot_note=f"Auto-backup before restoring {cleaned_version}",
            force_snapshot=True,
        )
        payload["restored_version"] = cleaned_version
        return payload


# ── Pin notes ───────────────────────────────────────────────────────────────


def _notes_path(ctx: Dict[str, Any]) -> Path:
    design_dir = ctx["design_dir"]
    if design_dir is None:
        raise DesignStoreError(404, "design_not_found", "Design notes path is unavailable.")
    root = ctx["root"]
    return _ensure_within(design_dir / "notes.json", root)


def _normalize_notes(notes: List[Any]) -> List[Any]:
    normalized: List[Any] = []
    for item in notes:
        if isinstance(item, dict):
            entry = dict(item)
            done = entry.get("done", False)
            entry["done"] = done if isinstance(done, bool) else False
            normalized.append(entry)
        else:
            normalized.append(item)
    return normalized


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
    return _normalize_notes(data)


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
            "done": False,
            "created": _utc_now_iso(),
        }
        notes.append(note)
        _write_notes_file(path, notes)
    return {"ok": True, "design": name, "note": note, "notes": notes}


def patch_note(name: str, note_id: Any, payload: Any) -> Dict[str, Any]:
    validate_design_name(name)
    ctx = _design_context(name)
    cleaned_id = _validate_note_id(note_id)
    if ctx["readonly"]:
        raise DesignStoreError(
            400,
            "readonly_design",
            "Bundled examples are read-only — copy the design into your workspace first.",
        )
    if not isinstance(payload, dict):
        raise DesignStoreError(400, "invalid_note", "A JSON object body is required for a note.")
    if "done" not in payload:
        raise DesignStoreError(400, "invalid_note", "Note update must include a boolean 'done' field.")
    done = payload.get("done")
    if not isinstance(done, bool):
        raise DesignStoreError(400, "invalid_note", "Note 'done' must be a boolean.")
    path = _notes_path(ctx)
    lock = _design_lock(name, ctx["root"])
    with lock:
        notes = _read_notes_file(path)
        match_index = None
        for index, item in enumerate(notes):
            if isinstance(item, dict) and item.get("id") == cleaned_id:
                match_index = index
                break
        if match_index is None:
            raise DesignStoreError(404, "note_not_found", f"Note '{cleaned_id}' was not found.")
        updated = dict(notes[match_index])
        updated["done"] = done
        notes[match_index] = updated
        _write_notes_file(path, notes)
    return {"ok": True, "design": name, "note": updated, "notes": notes}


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


# ── Parameter presets ───────────────────────────────────────────────────────


def _preset_context(name: str) -> Dict[str, Any]:
    validate_design_name(name)
    ctx = _design_context(name)
    if ctx["readonly"]:
        raise DesignStoreError(
            400,
            "readonly_design",
            "Bundled examples are read-only — copy the design into your workspace first.",
        )
    if ctx["design_dir"] is None:
        raise DesignStoreError(404, "design_not_found", f"Design '{name}' was not found.")
    return ctx


def _preset_path(ctx: Dict[str, Any]) -> Path:
    name = ctx["name"]
    return _ensure_within(ctx["design_dir"] / f"{name}.json", ctx["root"])


def list_presets(name: str) -> Dict[str, Any]:
    validate_design_name(name)
    ctx = _design_context(name)
    if ctx["readonly"]:
        return {"ok": True, "design": name, "readonly": True, "presets": {}}
    if ctx["design_dir"] is None:
        raise DesignStoreError(404, "design_not_found", f"Design '{name}' was not found.")
    path = _preset_path(ctx)
    lock = _design_lock(name, ctx["root"])
    with lock:
        try:
            presets = scad_parser.read_parameter_sets(path)
        except ValueError as exc:
            raise DesignStoreError(422, "invalid_presets", str(exc))
    return {"ok": True, "design": name, "readonly": False, "presets": presets}


def save_preset(name: str, preset_name: Any, params: Any) -> Dict[str, Any]:
    ctx = _preset_context(name)
    try:
        cleaned_name = scad_parser.validate_preset_name(preset_name)
    except ValueError as exc:
        raise DesignStoreError(400, "invalid_preset", str(exc))
    path = _preset_path(ctx)
    lock = _design_lock(name, ctx["root"])
    with lock:
        try:
            presets = scad_parser.save_parameter_set(path, cleaned_name, params)
        except ValueError as exc:
            raise DesignStoreError(400, "invalid_preset", str(exc))
        except OSError as exc:
            raise DesignStoreError(
                500,
                "preset_write_failed",
                f"Unable to write parameter presets: {exc.strerror or exc}",
            )
    return {
        "ok": True,
        "design": name,
        "preset": cleaned_name,
        "params": copy.deepcopy(presets.get(cleaned_name, {})),
        "presets": presets,
    }


def delete_preset(name: str, preset_name: Any) -> Dict[str, Any]:
    ctx = _preset_context(name)
    try:
        cleaned_name = scad_parser.validate_preset_name(preset_name)
    except ValueError as exc:
        raise DesignStoreError(400, "invalid_preset", str(exc))
    path = _preset_path(ctx)
    lock = _design_lock(name, ctx["root"])
    with lock:
        try:
            presets = scad_parser.delete_parameter_set(path, cleaned_name)
        except KeyError:
            raise DesignStoreError(
                404, "preset_not_found", f"Preset '{cleaned_name}' was not found."
            )
        except ValueError as exc:
            raise DesignStoreError(422, "invalid_presets", str(exc))
        except OSError as exc:
            raise DesignStoreError(
                500,
                "preset_write_failed",
                f"Unable to write parameter presets: {exc.strerror or exc}",
            )
    return {
        "ok": True,
        "design": name,
        "deleted": cleaned_name,
        "presets": presets,
    }


# ── Imported mesh designs ───────────────────────────────────────────────────


def _import_filename(filename: Any) -> Tuple[str, str]:
    if (
        not isinstance(filename, str)
        or not filename.strip()
        or "\x00" in filename
        or "/" in filename
        or "\\" in filename
        or ".." in filename
    ):
        raise DesignStoreError(400, "invalid_filename", "Invalid mesh filename.")
    cleaned = filename.strip()
    suffix = Path(cleaned).suffix.lower()
    if suffix not in (".stl", ".3mf"):
        raise DesignStoreError(400, "invalid_filename", "Only .stl and .3mf meshes can be imported.")
    return cleaned, suffix[1:]


def _decode_import_data(data_base64: Any) -> bytes:
    if not isinstance(data_base64, str):
        raise DesignStoreError(400, "invalid_base64", "data_base64 must be a base64 string.")
    compact = "".join(data_base64.split())
    if not compact:
        raise DesignStoreError(400, "invalid_base64", "data_base64 must not be empty.")
    try:
        data = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError):
        raise DesignStoreError(400, "invalid_base64", "data_base64 is not valid base64.")
    if len(data) > MAX_JSON_MODEL_BYTES:
        raise DesignStoreError(
            413,
            "model_too_large",
            "The imported mesh exceeds the 25 MB transfer limit.",
        )
    return data


def _import_metadata_from_data(data: bytes, ext: str) -> Tuple[bytes, Dict[str, Any]]:
    if ext == "3mf":
        unpacked = mesh_3mf.unpack_3mf(data, source_has_color=True)
        stl_bytes = mesh_3mf.mesh_to_binary_stl(unpacked["mesh"])
        metadata = {
            "preview_parts": unpacked["preview_parts"],
            "palette": unpacked["palette"],
            "monochrome": unpacked["monochrome"],
            "plates": None,
            "warnings": [],
            "echo": [],
            "solid_regions": [],
        }
        return stl_bytes, metadata
    return data, _default_render_metadata()


def import_design(name: str, filename: Any, data_base64: Any) -> Dict[str, Any]:
    validate_design_name(name)
    _cleaned_filename, ext = _import_filename(filename)
    data = _decode_import_data(data_base64)
    root = workspace_root()
    design_dir = _design_dir(name, root)
    if design_dir.exists() or design_dir.is_symlink():
        raise DesignStoreError(
            409, "design_exists", f"Design '{name}' already exists in the workspace."
        )
    try:
        import_metrics = mesh_3mf.analyze_mesh(data, ext)
    except ValueError:
        raise DesignStoreError(422, "invalid_mesh", "The imported mesh could not be parsed.")
    translate_clause = ""
    bbox = import_metrics.get("bbox") if isinstance(import_metrics, Mapping) else None
    bmin = bbox.get("min") if isinstance(bbox, Mapping) else None
    bmax = bbox.get("max") if isinstance(bbox, Mapping) else None
    if (
        isinstance(bmin, (list, tuple))
        and isinstance(bmax, (list, tuple))
        and len(bmin) >= 3
        and len(bmax) >= 3
    ):
        cx = (float(bmin[0]) + float(bmax[0])) / 2.0
        cy = (float(bmin[1]) + float(bmax[1])) / 2.0
        z0 = float(bmin[2])
        if (
            all(math.isfinite(v) for v in (cx, cy, z0))
            and (abs(cx) > 1e-4 or abs(cy) > 1e-4 or abs(z0) > 1e-4)
        ):
            def _fmt_offset(value: float) -> str:
                rounded = round(value, 4)
                if abs(rounded) < 1e-9:
                    return "0"
                return f"{rounded:.4f}".rstrip("0").rstrip(".")

            translate_clause = (
                f"translate([{_fmt_offset(-cx)}, {_fmt_offset(-cy)}, {_fmt_offset(-z0)}]) "
            )
    lock = _design_lock(name, root)
    with lock:
        if design_dir.exists() or design_dir.is_symlink():
            raise DesignStoreError(
                409, "design_exists", f"Design '{name}' already exists in the workspace."
            )
        root.mkdir(parents=True, exist_ok=True)
        design_dir.mkdir()
        imported_path = _ensure_within(design_dir / f"imported.{ext}", root)
        scad = (
            "scale_percent = 100; // [10:1:400]\n"
            "turn = 0; // [0:15:345]\n"
            "on_side = false;\n"
            'model_color = "#C0C0C0"; // color\n\n'
            f'color(model_color) rotate([on_side ? 90 : 0, 0, turn]) '
            f'scale(scale_percent / 100) {translate_clause}import("imported.{ext}");\n'
        )
        try:
            _atomic_write_bytes(imported_path, data)
            _atomic_write_text(design_dir / f"{name}.scad", scad)
        except OSError as exc:
            shutil.rmtree(design_dir, ignore_errors=True)
            raise DesignStoreError(
                500, "import_failed", f"Unable to create design: {exc.strerror or exc}"
            )
        ctx = _design_context(name)
        try:
            payload = _commit_design_source_locked(
                ctx,
                scad,
                reason="import",
                auto_snapshot=False,
            )
        except (OpenScadNotFoundError, RenderFailedError) as exc:
            if isinstance(exc, RenderFailedError) and ext != "3mf":
                raise
            exports_dir = design_dir / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)
            export_path = _ensure_within(exports_dir / f"{name}.stl", root)
            try:
                stl_bytes, metadata = _import_metadata_from_data(data, ext)
            except ValueError:
                raise DesignStoreError(422, "invalid_mesh", "The imported mesh could not be parsed.")
            _atomic_write_bytes(export_path, stl_bytes)
            try:
                metrics = mesh_3mf.analyze_mesh(stl_bytes, "stl")
            except ValueError:
                raise RenderFailedError("The imported mesh could not be converted to STL.")
            try:
                etag = _etag_for_file(export_path)
                _store_render_metadata(export_path, etag, metadata)
            except OSError:
                pass
            meta = model_meta(name)
            render_info = {"elapsed_ms": 0, "backend": "import", "fmt": "import"}
            payload = _save_response(
                name, scad, stl_bytes, metrics, render_info, meta, metadata
            )
            payload["versions"] = []
            payload["current_version"] = None
        summary = _design_entry(name, design_dir, root)
        payload["design"] = summary
        payload["name"] = name
        payload["readonly"] = False
        payload["source"] = "workspace"
        return payload


# ── Bambu profile listing and 3MF export ────────────────────────────────────


def list_bambu_profiles() -> Dict[str, Any]:
    return bambu_profiles.list_profiles()


def _bambu_studio_cli() -> Optional[str]:
    env_path = os.environ.get("BAMBU_STUDIO_PATH", "").strip()
    candidates: List[Path] = []
    if env_path:
        env_candidate = Path(env_path).expanduser()
        try:
            if env_candidate.is_file():
                return str(env_candidate)
        except OSError:
            pass
    for name in ("bambu-studio", "BambuStudio", "bambu-studio.exe", "BambuStudio.exe"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    candidates.extend(
        [
            Path("/Applications/BambuStudio.app/Contents/MacOS/BambuStudio"),
            Path(r"C:\Program Files\Bambu Studio\bambu-studio.exe"),
        ]
    )
    for candidate in candidates:
        try:
            if candidate.is_file() and os.access(str(candidate), os.X_OK):
                return str(candidate)
        except OSError:
            continue
    return None


def _mesh_color_stats(
    plates: Sequence[Mapping[str, Any]],
) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    ordered_colors: List[str] = []
    seen = set()
    stats: Dict[str, Dict[str, Any]] = {}
    for plate in plates:
        mesh = plate.get("mesh") or {}
        verts = mesh.get("verts") or []
        tris = mesh.get("tris") or []
        colors = mesh.get("colors") or []
        tri_count = min(len(tris) // 3, len(colors))
        for tri_index in range(tri_count):
            color = str(colors[tri_index]).upper()
            if color not in seen:
                seen.add(color)
                ordered_colors.append(color)
            try:
                pts = []
                for offset in range(3):
                    vi = int(tris[tri_index * 3 + offset])
                    pts.append(
                        (
                            float(verts[vi * 3]),
                            float(verts[vi * 3 + 1]),
                            float(verts[vi * 3 + 2]),
                        )
                    )
                area = mesh_3mf._triangle_area(tuple(pts))
            except (IndexError, TypeError, ValueError):
                area = 0.0
            entry = stats.setdefault(color, {"area": 0.0, "triangles": 0})
            entry["area"] += area
            entry["triangles"] += 1
    return stats, ordered_colors


def _build_global_palette(
    stats: Mapping[str, Mapping[str, Any]],
    ordered_colors: Sequence[str],
    *,
    source_has_color: bool = False,
) -> Tuple[List[Dict[str, Any]], Dict[str, str], bool]:
    if not stats:
        return [], {}, True
    if not source_has_color and all(
        color in mesh_3mf.DEFAULT_3MF_COLORS for color in stats
    ):
        return [], {}, True
    ranked = sorted(
        stats.keys(),
        key=lambda color: float(stats[color]["area"]),
        reverse=True,
    )
    kept = ranked[:MAX_BAMBU_FILAMENTS]
    mapping_color: Dict[str, str] = {color: color for color in kept}
    for color in ranked[MAX_BAMBU_FILAMENTS:]:
        mapping_color[color] = min(
            kept,
            key=lambda candidate: mesh_3mf._rgb_distance(color, candidate),
        )
    final_stats: Dict[str, Dict[str, Any]] = {
        color: {"area": 0.0, "triangles": 0} for color in kept
    }
    mapping_index: Dict[str, str] = {}
    for color in ordered_colors:
        target = mapping_color.get(color, color)
        if target not in final_stats:
            target = kept[0]
        entry = stats.get(color, {"area": 0.0, "triangles": 0})
        final_stats[target]["area"] += float(entry["area"])
        final_stats[target]["triangles"] += int(entry["triangles"])
    # Map every original color to the 1-based filament index of its kept color.
    for color in ordered_colors:
        target = mapping_color.get(color, color)
        if target not in kept:
            target = kept[0]
        mapping_index[color] = str(kept.index(target) + 1)
    palette = [
        {
            "name": f"Color {index + 1}",
            "color": color,
            "filament": index + 1,
            "triangles": int(final_stats[color]["triangles"]),
            "area": round(float(final_stats[color]["area"]), 6),
        }
        for index, color in enumerate(kept)
    ]
    return palette, mapping_index, False


def _export_render_plate(
    runner: Any,
    scad_path: Path,
    target_path: Path,
    params: Mapping[str, Any],
    source_text: str,
) -> Dict[str, Any]:
    return _render_any(
        runner,
        scad_path,
        target_path,
        params,
        source_text=source_text,
    )


def export_bambu_3mf(
    name: str,
    *,
    printer: Optional[str] = None,
    process: Optional[str] = None,
    filament: Optional[str] = None,
    single_spool: bool = False,
    allow_profile_json: bool = False,
    params: Optional[Mapping[str, Any]] = None,
    as_json: bool = False,
) -> Any:
    validate_design_name(name)
    ctx = _design_context(name)
    scad_path = ctx["scad_path"]
    if scad_path is None or not scad_path.is_file():
        raise DesignStoreError(404, "no_source", f"No .scad source found for design '{name}'.")
    cleaned_params = _validate_param_overrides(params)
    runner = get_runner()
    lock_ctx = (
        _design_lock(name, ctx["root"])
        if not ctx["readonly"] and ctx["root"] is not None
        else nullcontext()
    )

    plate_results: List[Dict[str, Any]] = []
    with lock_ctx, tempfile.TemporaryDirectory(prefix="hermes-3mf-export-") as tmp:
        source_text = _read_text_exact(scad_path)
        tmp_dir = Path(tmp)
        first = _export_render_plate(
            runner,
            scad_path,
            tmp_dir / "plate_1.stl",
            cleaned_params,
            source_text,
        )
        markers_plates = first["metadata"].get("plates")
        plate_count = 1
        current_plate = 1
        plate_param = ""
        if isinstance(markers_plates, Mapping):
            try:
                plate_count = int(markers_plates.get("count", 1))
            except (TypeError, ValueError):
                plate_count = 1
            try:
                current_plate = int(markers_plates.get("current", 1))
            except (TypeError, ValueError):
                current_plate = 1
            plate_param = markers_plates.get("param")
            if not isinstance(plate_param, str) or not plate_param:
                raise DesignStoreError(422, "export_failed", "Invalid multi-plate marker.")
            if current_plate < 1 or current_plate > max(plate_count, 1):
                raise DesignStoreError(422, "export_failed", "Invalid multi-plate current index.")
        if plate_count > MAX_BAMBU_PLATES:
            raise DesignStoreError(
                400,
                "too_many_plates",
                f"At most {MAX_BAMBU_PLATES} plates are supported.",
            )
        if plate_count <= 1:
            plate_results.append(first)
        else:
            for plate_index in range(1, plate_count + 1):
                if plate_index == current_plate:
                    plate_results.append(first)
                    continue
                plate_params = dict(cleaned_params)
                plate_params[plate_param] = plate_index
                result = _export_render_plate(
                    runner,
                    scad_path,
                    tmp_dir / f"plate_{plate_index}.stl",
                    plate_params,
                    source_text,
                )
                plate_results.append(result)

        plates_payload: List[Dict[str, Any]] = []
        for result in plate_results:
            plates_payload.append(
                {
                    "mesh": result["mesh"],
                    "solid_regions": list(result["metadata"].get("solid_regions") or []),
                }
            )
        stats, ordered_colors = _mesh_color_stats(plates_payload)
        if len(ordered_colors) > MAX_BAMBU_FILAMENTS:
            raise DesignStoreError(
                400,
                "too_many_filaments",
                f"At most {MAX_BAMBU_FILAMENTS} combined filaments are supported.",
            )
        palette, mapping, monochrome = _build_global_palette(
            stats,
            ordered_colors,
            source_has_color=scad_parser.source_has_explicit_color(source_text),
        )

        bundle = None
        raw_printer = printer.strip().lower() if isinstance(printer, str) else ""
        if raw_printer in ("", "off", "none"):
            machine_request = default_printer()
        else:
            machine_request = printer
        colors_for_bundle = [entry["color"] for entry in palette] if palette else []
        try:
            candidate = bambu_profiles.resolve_profile_bundle(
                machine_request,
                process,
                filament,
                colors=colors_for_bundle,
                single_spool=single_spool,
            )
            if isinstance(candidate, Mapping):
                bundle = candidate
        except Exception:
            bundle = None

        bed_size: Tuple[float, float] = (256.0, 256.0)
        if bundle is not None:
            machine = bundle.get("machine") if isinstance(bundle.get("machine"), Mapping) else {}
            area = machine.get("area") if isinstance(machine, Mapping) else None
            if isinstance(area, (list, tuple)) and len(area) == 4:
                try:
                    width = float(area[2]) - float(area[0])
                    height = float(area[3]) - float(area[1])
                    if width > 0 and height > 0:
                        bed_size = (width, height)
                except (TypeError, ValueError):
                    pass
        cli_path = _bambu_studio_cli() if bundle is not None else None
        will_settle = bool(bundle is not None and (cli_path or allow_profile_json))
        effective_monochrome = (
            monochrome
            or single_spool
            or (will_settle and bundle is not None and len(bundle.get("filaments") or []) <= 1)
        )
        try:
            raw_3mf = mesh_3mf.build_bambu_3mf(
                plates_payload,
                palette=palette,
                mapping=mapping,
                monochrome=effective_monochrome,
                name=name,
                bed_size=bed_size,
            )
        except ValueError as exc:
            raise DesignStoreError(422, "export_failed", str(exc))
        final_bytes, settle_tier = mesh_3mf.settle_bambu_3mf(
            raw_3mf,
            bundle=bundle,
            overrides=None,
            cli_path=cli_path,
            allow_profile_json=allow_profile_json,
            bed_type="Textured PEI Plate",
        )
        if not as_json:
            return final_bytes
        if len(final_bytes) > MAX_JSON_MODEL_BYTES:
            raise DesignStoreError(
                413,
                "model_too_large",
                "The 3MF is too large to transfer as JSON; use the raw export endpoint instead.",
            )
        return {
            "ok": True,
            "design": name,
            "filename": f"{name}.3mf",
            "data_base64": base64.b64encode(final_bytes).decode("ascii"),
            "size": len(final_bytes),
            "settle_tier": settle_tier,
            "plates": len(plates_payload),
            "palette": palette,
        }
