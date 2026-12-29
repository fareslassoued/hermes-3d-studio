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
from typing import Any, Dict, Optional, Tuple

from fastapi import APIRouter, Body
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
_STATIC_EXTRA_FILES = {
    "viewer-tools.js": "application/javascript; charset=utf-8",
}

# Import-map values in viewer.html that get inlined for the data:-URL bundle.
_BUNDLE_JS_FILES = (
    "three.module.min.js",
    "STLLoader.js",
    "OrbitControls.js",
)
_BUNDLE_EXTRA_JS_FILES = ("viewer-tools.js",)

_bundle_lock = threading.Lock()
_bundle_cache: Dict[str, Any] = {"key": None, "html": None, "version": None}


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


design_store = _load_sibling("design_store")
DesignStoreError = design_store.DesignStoreError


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
    files = (
        [_VIEWER_HTML]
        + [_VENDOR_DIR / name for name in _BUNDLE_JS_FILES]
        + [_STATIC_DIR / name for name in _BUNDLE_EXTRA_JS_FILES]
    )
    key = tuple((str(p), p.stat().st_mtime_ns) for p in files)
    with _bundle_lock:
        if _bundle_cache["key"] == key and _bundle_cache["html"] is not None:
            return _bundle_cache["html"], _bundle_cache["version"]
        html = _VIEWER_HTML.read_text(encoding="utf-8")
        for name in _BUNDLE_JS_FILES:
            data_url = _data_url_for(_VENDOR_DIR / name)
            html = html.replace(f'"./static/{name}"', json.dumps(data_url))
        for name in _BUNDLE_EXTRA_JS_FILES:
            data_url = _data_url_for(_STATIC_DIR / name)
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
            or (file not in _STATIC_FILES and file not in _STATIC_EXTRA_FILES)
        ):
            return _json_error(404, "not_found", "Static asset not found.")
        if file in _STATIC_EXTRA_FILES:
            media_type = _STATIC_EXTRA_FILES[file]
            path = _STATIC_DIR / file
        else:
            media_type = _STATIC_FILES[file]
            path = _VENDOR_DIR / file
        data = path.read_bytes()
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


@router.get("/designs")
def get_designs(include_examples: bool = False) -> Response:
    try:
        data = design_store.list_designs(include_examples=include_examples)
        return JSONResponse(content=data, headers={"Cache-Control": "no-store"})
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to list designs")
        return _json_error(500, "internal_error", "Unable to list designs.")


@router.post("/examples/{name}/copy")
def copy_example_route(name: str) -> Response:
    try:
        data = design_store.copy_example(name)
        return JSONResponse(content=data)
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to copy example %r", name)
        return _json_error(500, "internal_error", "Unable to copy the bundled example.")


@router.get("/model/{name}/meta")
def get_model_meta(name: str) -> Response:
    try:
        data = design_store.model_meta(name)
        return JSONResponse(content=data, headers={"Cache-Control": "no-store"})
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to read model metadata for %r", name)
        return _json_error(500, "internal_error", "Unable to read model metadata.")


@router.get("/model/{name}")
def get_model(
    name: str,
    format: Optional[str] = None,
    auto_render: bool = False,
) -> Response:
    try:
        if format == "json":
            data = design_store.model_json(name, auto_render=auto_render)
            return JSONResponse(content=data, headers={"Cache-Control": "no-store"})
        info = design_store.resolve_model(name, with_metrics=False)
        payload = info["path"].read_bytes()
        headers = {
            "ETag": info["etag"],
            "Last-Modified": info["last_modified"],
            "Cache-Control": "no-store",
        }
        return Response(content=payload, media_type="application/sla", headers=headers)
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to serve model %r", name)
        return _json_error(500, "internal_error", "Unable to serve the model.")


@router.get("/renders/{token}")
def get_render(token: str) -> Response:
    try:
        payload = design_store.read_preview(token)
        return Response(
            content=payload,
            media_type="application/sla",
            headers={"Cache-Control": "no-store"},
        )
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to serve preview render")
        return _json_error(500, "internal_error", "Unable to serve the preview render.")


@router.post("/render")
def post_render(payload: Any = Body(default=None)) -> Response:
    try:
        if not isinstance(payload, dict):
            raise DesignStoreError(400, "invalid_payload", "A JSON object body is required.")
        design = payload.get("design")
        if not isinstance(design, str) or not design:
            raise DesignStoreError(400, "invalid_design", "A design name is required.")
        params = payload.get("params", {})
        data = design_store.render_preview(design, params)
        return JSONResponse(content=data, headers={"Cache-Control": "no-store"})
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to render preview")
        return _json_error(500, "internal_error", "Unable to render the preview.")


@router.post("/save")
def post_save(payload: Any = Body(default=None)) -> Response:
    try:
        if not isinstance(payload, dict):
            raise DesignStoreError(400, "invalid_payload", "A JSON object body is required.")
        design = payload.get("design")
        if not isinstance(design, str) or not design:
            raise DesignStoreError(400, "invalid_design", "A design name is required.")
        params = payload.get("params", {})
        data = design_store.save_design(design, params)
        return JSONResponse(content=data, headers={"Cache-Control": "no-store"})
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to save design")
        return _json_error(500, "internal_error", "Unable to save the design.")


@router.get("/design/{name}")
def get_design(name: str) -> Response:
    try:
        data = design_store.get_design_info(name)
        return JSONResponse(content=data, headers={"Cache-Control": "no-store"})
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to read design %r", name)
        return _json_error(500, "internal_error", "Unable to read the design.")


@router.post("/design/{name}/source")
def post_design_source(name: str, payload: Any = Body(default=None)) -> Response:
    try:
        if not isinstance(payload, dict):
            raise DesignStoreError(400, "invalid_payload", "A JSON object body is required.")
        scad = payload.get("scad")
        data = design_store.save_source(name, scad)
        return JSONResponse(content=data, headers={"Cache-Control": "no-store"})
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to save design source %r", name)
        return _json_error(500, "internal_error", "Unable to save the design source.")


@router.get("/versions/{name}")
def get_versions_route(name: str) -> Response:
    try:
        data = design_store.list_versions(name)
        return JSONResponse(content=data, headers={"Cache-Control": "no-store"})
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to list versions for %r", name)
        return _json_error(500, "internal_error", "Unable to list design versions.")


@router.post("/versions/{name}/{version_id}/preview")
def post_version_preview_route(name: str, version_id: str) -> Response:
    try:
        data = design_store.preview_version(name, version_id)
        return JSONResponse(content=data, headers={"Cache-Control": "no-store"})
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to preview version %r for %r", version_id, name)
        return _json_error(500, "internal_error", "Unable to preview the design version.")


@router.post("/versions/{name}/{version_id}/restore")
def post_version_restore_route(name: str, version_id: str) -> Response:
    try:
        data = design_store.restore_version(name, version_id)
        return JSONResponse(content=data, headers={"Cache-Control": "no-store"})
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to restore version %r for %r", version_id, name)
        return _json_error(500, "internal_error", "Unable to restore the design version.")


@router.get("/notes/{name}")
def get_notes_route(name: str) -> Response:
    try:
        data = design_store.get_notes(name)
        return JSONResponse(content=data, headers={"Cache-Control": "no-store"})
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to read notes for %r", name)
        return _json_error(500, "internal_error", "Unable to read the design notes.")


@router.post("/notes/{name}")
def post_notes_route(name: str, payload: Any = Body(default=None)) -> Response:
    try:
        data = design_store.add_note(name, payload)
        return JSONResponse(
            content=data,
            status_code=201,
            headers={"Cache-Control": "no-store"},
        )
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to add note for %r", name)
        return _json_error(500, "internal_error", "Unable to add the design note.")


@router.delete("/notes/{name}/{note_id}")
def delete_notes_route(name: str, note_id: str) -> Response:
    try:
        data = design_store.delete_note(name, note_id)
        return JSONResponse(content=data, headers={"Cache-Control": "no-store"})
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to delete note %r for %r", note_id, name)
        return _json_error(500, "internal_error", "Unable to delete the design note.")


@router.get("/model/{rest:path}")
def get_model_catchall(rest: str) -> Response:
    return _json_error(400, "invalid_name", "Invalid design name.")


@router.get("/design/{rest:path}")
def get_design_catchall(rest: str) -> Response:
    return _json_error(400, "invalid_name", "Invalid design name.")


@router.post("/design/{rest:path}")
def post_design_catchall(rest: str) -> Response:
    return _json_error(400, "invalid_name", "Invalid design name.")


@router.post("/examples/{rest:path}")
def post_examples_catchall(rest: str) -> Response:
    return _json_error(400, "invalid_name", "Invalid design name.")


@router.get("/notes/{rest:path}")
def get_notes_catchall(rest: str) -> Response:
    return _json_error(400, "invalid_name", "Invalid design name.")


@router.post("/notes/{rest:path}")
def post_notes_catchall(rest: str) -> Response:
    return _json_error(400, "invalid_name", "Invalid design name.")


@router.delete("/notes/{rest:path}")
def delete_notes_catchall(rest: str) -> Response:
    return _json_error(400, "invalid_name", "Invalid design name.")


@router.get("/versions/{rest:path}")
def get_versions_catchall(rest: str) -> Response:
    return _json_error(400, "invalid_name", "Invalid design name.")


@router.post("/versions/{rest:path}")
def post_versions_catchall(rest: str) -> Response:
    return _json_error(400, "invalid_name", "Invalid design name.")
