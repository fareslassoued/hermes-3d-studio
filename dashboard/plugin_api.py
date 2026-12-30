"""Hermes gateway backend for the 3D Studio plugin.

This module is loaded standalone by Hermes through
``import_user_code(api_path, "hermes_dashboard_plugin_3d-studio")`` (no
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

_STATIC_ASSETS: Dict[str, Tuple[Path, str]] = {
    "three.module.min.js": (_VENDOR_DIR / "three.module.min.js", "application/javascript; charset=utf-8"),
    "STLLoader.js": (_VENDOR_DIR / "STLLoader.js", "application/javascript; charset=utf-8"),
    "OrbitControls.js": (_VENDOR_DIR / "OrbitControls.js", "application/javascript; charset=utf-8"),
    "LICENSE": (_VENDOR_DIR / "LICENSE", "text/plain; charset=utf-8"),
    "VERSION.txt": (_VENDOR_DIR / "VERSION.txt", "text/plain; charset=utf-8"),
    "viewer-tools.js": (_STATIC_DIR / "viewer-tools.js", "application/javascript; charset=utf-8"),
    "viewer-scene.js": (_STATIC_DIR / "viewer-scene.js", "application/javascript; charset=utf-8"),
}

# Import-map values in viewer.html that get inlined for the data:-URL bundle.
_BUNDLE_JS_ASSETS = (
    "three.module.min.js",
    "STLLoader.js",
    "OrbitControls.js",
    "viewer-tools.js",
    "viewer-scene.js",
)

_bundle_lock = threading.Lock()
_bundle_cache: Dict[str, Any] = {"key": None, "html": None, "version": None}


def _bootstrap_loader():
    if __package__:
        return importlib.import_module(f"{__package__}._loader")
    module_name = "hermes_3d_studio__loader"
    path = _HERE / "_loader.py"
    try:
        resolved = path.resolve()
        st = resolved.stat()
        sig = (str(resolved), st.st_mtime_ns, st.st_size)
    except OSError:
        sig = None
    module = sys.modules.get(module_name)
    if (
        module is not None
        and hasattr(module, "invalidate_if_stale")
        and getattr(module, "_hermes_loader_sig", None) == sig
    ):
        return module
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError("Cannot load sibling module _loader")
    module = importlib.util.module_from_spec(spec)
    module._hermes_loader_sig = sig
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(module_name, None)
        raise
    return module


_loader = _bootstrap_loader()
if hasattr(_loader, "invalidate_if_stale"):
    _loader.invalidate_if_stale(_HERE)


def _load_sibling(name: str):
    """Load a sibling module safely in package and standalone modes."""
    return _loader.load_sibling(name, _HERE)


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
    return "0.2.0"


def _data_url_for(path: Path) -> str:
    data = path.read_bytes()
    encoded = base64.b64encode(data).decode("ascii")
    return f"data:text/javascript;base64,{encoded}"


def _build_viewer_bundle() -> Tuple[str, str]:
    """Return (html, version), cached by the mtimes of its inputs."""
    files = [_VIEWER_HTML] + [_STATIC_ASSETS[name][0] for name in _BUNDLE_JS_ASSETS]
    key = tuple((str(p), p.stat().st_mtime_ns) for p in files)
    with _bundle_lock:
        if _bundle_cache["key"] == key and _bundle_cache["html"] is not None:
            return _bundle_cache["html"], _bundle_cache["version"]
        html = _VIEWER_HTML.read_text(encoding="utf-8")
        for name in _BUNDLE_JS_ASSETS:
            data_url = _data_url_for(_STATIC_ASSETS[name][0])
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
        asset = _STATIC_ASSETS.get(file) if (
            file and "/" not in file and "\\" not in file and ".." not in file and "\x00" not in file
        ) else None
        if asset is None:
            return _json_error(404, "not_found", "Static asset not found.")
        path, media_type = asset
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


@router.post("/designs/import")
def post_designs_import(payload: Any = Body(default=None)) -> Response:
    try:
        if not isinstance(payload, dict):
            raise DesignStoreError(400, "invalid_payload", "A JSON object body is required.")
        data = design_store.import_design(
            payload.get("name"),
            payload.get("filename"),
            payload.get("data_base64"),
        )
        return JSONResponse(
            content=data,
            status_code=201,
            headers={"Cache-Control": "no-store"},
        )
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to import design")
        return _json_error(500, "internal_error", "Unable to import the design.")


@router.get("/profiles")
def get_profiles_route() -> Response:
    try:
        data = design_store.list_bambu_profiles()
        return JSONResponse(
            content={"ok": True, **data},
            headers={"Cache-Control": "no-store"},
        )
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to list Bambu profiles")
        return _json_error(500, "internal_error", "Unable to list Bambu profiles.")


def _handle_export_3mf(
    name: str,
    *,
    printer: Optional[str] = None,
    process: Optional[str] = None,
    filament: Optional[str] = None,
    single_spool: bool = False,
    allow_profile_json: bool = False,
    params: Optional[Dict[str, Any]] = None,
    fmt: Optional[str] = None,
) -> Response:
    if fmt == "json":
        data = design_store.export_bambu_3mf(
            name,
            printer=printer,
            process=process,
            filament=filament,
            single_spool=single_spool,
            allow_profile_json=allow_profile_json,
            params=params,
            as_json=True,
        )
        return JSONResponse(content=data, headers={"Cache-Control": "no-store"})
    raw_bytes = design_store.export_bambu_3mf(
        name,
        printer=printer,
        process=process,
        filament=filament,
        single_spool=single_spool,
        allow_profile_json=allow_profile_json,
        params=params,
        as_json=False,
    )
    headers = {
        "Content-Disposition": f'attachment; filename="{name}.3mf"',
        "Cache-Control": "no-store",
    }
    return Response(content=raw_bytes, media_type="model/3mf", headers=headers)


@router.get("/export/{name}/3mf")
def get_export_3mf_route(
    name: str,
    printer: Optional[str] = None,
    process: Optional[str] = None,
    filament: Optional[str] = None,
    single_spool: bool = False,
    settle: Optional[str] = None,
    params: Optional[str] = None,
    format: Optional[str] = None,
) -> Response:
    try:
        parsed_params: Optional[Dict[str, Any]] = None
        if isinstance(params, str) and params.strip():
            try:
                decoded = json.loads(params)
            except ValueError:
                raise DesignStoreError(400, "invalid_params", "params must be a JSON object.")
            if not isinstance(decoded, dict):
                raise DesignStoreError(400, "invalid_params", "params must be a JSON object.")
            parsed_params = decoded
        return _handle_export_3mf(
            name,
            printer=printer,
            process=process,
            filament=filament,
            single_spool=single_spool,
            allow_profile_json=(
                isinstance(settle, str) and settle.strip().lower() == "profile_json"
            ),
            params=parsed_params,
            fmt=format,
        )
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to export 3MF for %r", name)
        return _json_error(500, "internal_error", "Unable to export the Bambu 3MF.")


@router.post("/export/{name}/3mf")
def post_export_3mf_route(name: str, payload: Any = Body(default=None)) -> Response:
    try:
        if payload is None:
            body: Dict[str, Any] = {}
        elif isinstance(payload, dict):
            body = payload
        else:
            raise DesignStoreError(400, "invalid_payload", "A JSON object body is required.")
        raw_params = body.get("params")
        if raw_params is not None and not isinstance(raw_params, dict):
            raise DesignStoreError(400, "invalid_params", "params must be a JSON object.")
        printer = body.get("printer") if isinstance(body.get("printer"), str) else None
        process = body.get("process") if isinstance(body.get("process"), str) else None
        filament = body.get("filament") if isinstance(body.get("filament"), str) else None
        fmt = body.get("format") if isinstance(body.get("format"), str) else None
        settle = body.get("settle") if isinstance(body.get("settle"), str) else None
        single_spool = bool(body.get("single_spool", False))
        return _handle_export_3mf(
            name,
            printer=printer,
            process=process,
            filament=filament,
            single_spool=single_spool,
            allow_profile_json=(
                isinstance(settle, str) and settle.strip().lower() == "profile_json"
            ),
            params=raw_params,
            fmt=fmt,
        )
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to export 3MF for %r", name)
        return _json_error(500, "internal_error", "Unable to export the Bambu 3MF.")


@router.get("/presets/{name}")
def get_presets_route(name: str) -> Response:
    try:
        data = design_store.list_presets(name)
        return JSONResponse(content=data, headers={"Cache-Control": "no-store"})
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to read presets for %r", name)
        return _json_error(500, "internal_error", "Unable to read parameter presets.")


@router.post("/presets/{name}")
def post_presets_route(name: str, payload: Any = Body(default=None)) -> Response:
    try:
        if not isinstance(payload, dict):
            raise DesignStoreError(400, "invalid_payload", "A JSON object body is required.")
        data = design_store.save_preset(name, payload.get("name"), payload.get("params"))
        return JSONResponse(content=data, headers={"Cache-Control": "no-store"})
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to save preset for %r", name)
        return _json_error(500, "internal_error", "Unable to save parameter preset.")


@router.delete("/presets/{name}/{preset_name}")
def delete_preset_route(name: str, preset_name: str) -> Response:
    try:
        data = design_store.delete_preset(name, preset_name)
        return JSONResponse(content=data, headers={"Cache-Control": "no-store"})
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to delete preset %r for %r", preset_name, name)
        return _json_error(500, "internal_error", "Unable to delete parameter preset.")


@router.patch("/notes/{name}/{note_id}")
def patch_notes_route(name: str, note_id: str, payload: Any = Body(default=None)) -> Response:
    try:
        data = design_store.patch_note(name, note_id, payload)
        return JSONResponse(content=data, headers={"Cache-Control": "no-store"})
    except DesignStoreError as exc:
        return _error_from_exception(exc)
    except Exception:
        logger.exception("Failed to update note %r for %r", note_id, name)
        return _json_error(500, "internal_error", "Unable to update the design note.")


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


@router.patch("/notes/{rest:path}")
def patch_notes_catchall(rest: str) -> Response:
    return _json_error(400, "invalid_name", "Invalid design name.")


@router.delete("/notes/{rest:path}")
def delete_notes_catchall(rest: str) -> Response:
    return _json_error(400, "invalid_name", "Invalid design name.")


@router.get("/export/{rest:path}")
def get_export_catchall(rest: str) -> Response:
    return _json_error(400, "invalid_name", "Invalid design name.")


@router.post("/export/{rest:path}")
def post_export_catchall(rest: str) -> Response:
    return _json_error(400, "invalid_name", "Invalid design name.")


@router.get("/presets/{rest:path}")
def get_presets_catchall(rest: str) -> Response:
    return _json_error(400, "invalid_name", "Invalid design name.")


@router.post("/presets/{rest:path}")
def post_presets_catchall(rest: str) -> Response:
    return _json_error(400, "invalid_name", "Invalid design name.")


@router.delete("/presets/{rest:path}")
def delete_presets_catchall(rest: str) -> Response:
    return _json_error(400, "invalid_name", "Invalid design name.")


@router.get("/versions/{rest:path}")
def get_versions_catchall(rest: str) -> Response:
    return _json_error(400, "invalid_name", "Invalid design name.")


@router.post("/versions/{rest:path}")
def post_versions_catchall(rest: str) -> Response:
    return _json_error(400, "invalid_name", "Invalid design name.")
