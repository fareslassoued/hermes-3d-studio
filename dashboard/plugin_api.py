"""Hermes gateway backend for the Bambu Lab 3D Viewer plugin.

This module is loaded standalone by Hermes through
``import_user_code(api_path, "hermes_dashboard_plugin_bambu-lab")`` (no
``dashboard/`` entry on ``sys.path`` and no package context), so sibling
modules are imported by file path when ``__package__`` is empty.
"""

from __future__ import annotations

import base64
import importlib
import importlib.util
import json
import logging
import sys
import threading
from pathlib import Path
from typing import Any, Dict, Tuple

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

logger = logging.getLogger(__name__)

router = APIRouter()

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
_STATIC_DIR = _HERE / "static"
_VENDOR_DIR = _STATIC_DIR / "vendor"
_VIEWER_HTML = _STATIC_DIR / "viewer.html"

_STATIC_FILES = {
    "three.module.min.js": "application/javascript; charset=utf-8",
    "STLLoader.js": "application/javascript; charset=utf-8",
    "OrbitControls.js": "application/javascript; charset=utf-8",
    "LICENSE": "text/plain; charset=utf-8",
    "VERSION.txt": "text/plain; charset=utf-8",
}

# Import-map values in viewer.html that get inlined for the data:-URL bundle.
_BUNDLE_JS_FILES = (
    "three.module.min.js",
    "STLLoader.js",
    "OrbitControls.js",
)

_bundle_lock = threading.Lock()
_bundle_cache: Dict[str, Any] = {"key": None, "html": None, "version": None}


class DesignStoreError(Exception):
    """Domain error carrying a clean HTTP response contract."""

    def __init__(self, status: int, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra


def _load_sibling(name: str):
    """Load a sibling module safely in package and standalone modes."""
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


def _json_error(status: int, code: str, message: str, **extra: Any) -> JSONResponse:
    payload: Dict[str, Any] = {"ok": False, "error": code, "message": message}
    for key, value in extra.items():
        if value is not None:
            payload[key] = value
    return JSONResponse(status_code=status, content=payload)


def _error_from_exception(exc: DesignStoreError) -> JSONResponse:
    return _json_error(exc.status, exc.code, exc.message, **exc.extra)


def _plugin_version() -> str:
    try:
        data = json.loads((_ROOT / "plugin.json").read_text(encoding="utf-8"))
        version = data.get("version")
        if isinstance(version, str) and version.strip():
            return version.strip()
    except Exception:
        pass
    return "0.1.0"


def _data_url_for(path: Path) -> str:
    data = path.read_bytes()
    encoded = base64.b64encode(data).decode("ascii")
    return f"data:text/javascript;base64,{encoded}"


def _build_viewer_bundle() -> Tuple[str, str]:
    """Return (html, version), cached by the mtimes of its inputs."""
    files = [_VIEWER_HTML] + [_VENDOR_DIR / name for name in _BUNDLE_JS_FILES]
    key = tuple((str(p), p.stat().st_mtime_ns) for p in files)
    with _bundle_lock:
        if _bundle_cache["key"] == key and _bundle_cache["html"] is not None:
            return _bundle_cache["html"], _bundle_cache["version"]
        html = _VIEWER_HTML.read_text(encoding="utf-8")
        for name in _BUNDLE_JS_FILES:
            data_url = _data_url_for(_VENDOR_DIR / name)
            html = html.replace(f'"./static/{name}"', json.dumps(data_url))
        version = _plugin_version()
        _bundle_cache.update({"key": key, "html": html, "version": version})
        return html, version


@router.get("/viewer")
def get_viewer() -> Response:
    try:
        html = _VIEWER_HTML.read_text(encoding="utf-8")
        return Response(
            content=html,
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )
    except Exception:
        logger.exception("Failed to read viewer.html")
        return _json_error(500, "internal_error", "Unable to load the 3D viewer page.")


@router.get("/static/{file:path}")
def get_static_file(file: str) -> Response:
    try:
        if (
            not file
            or "/" in file
            or "\\" in file
            or ".." in file
            or "\x00" in file
            or file not in _STATIC_FILES
        ):
            return _json_error(404, "not_found", "Static asset not found.")
        media_type = _STATIC_FILES[file]
        data = (_VENDOR_DIR / file).read_bytes()
        return Response(
            content=data,
            media_type=media_type,
            headers={"Cache-Control": "no-store"},
        )
    except FileNotFoundError:
        return _json_error(404, "not_found", "Static asset not found.")
    except Exception:
        logger.exception("Failed to serve static asset %r", file)
        return _json_error(500, "internal_error", "Unable to serve static asset.")


@router.get("/viewer-bundle")
def get_viewer_bundle() -> Response:
    try:
        html, version = _build_viewer_bundle()
        return JSONResponse(
            content={"ok": True, "html": html, "version": version},
            headers={"Cache-Control": "no-store"},
        )
    except Exception:
        logger.exception("Failed to build viewer bundle")
        return _json_error(500, "viewer_bundle_failed", "Unable to build the 3D viewer bundle.")
