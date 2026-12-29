"""Tests for the Bambu Lab gateway plugin API and standalone loading."""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
API_PATH = ROOT / "dashboard" / "plugin_api.py"


def load_plugin_api_standalone(module_name: str = "hermes_dashboard_plugin_bambu_lab_test"):
    """Load plugin_api.py the same way Hermes does: by path, package-less."""
    dashboard_dir = str((ROOT / "dashboard").resolve())
    saved_path = list(sys.path)
    sys.path[:] = [p for p in sys.path if str(Path(p).resolve()) != dashboard_dir]
    sys.modules.pop(module_name, None)
    try:
        spec = importlib.util.spec_from_file_location(module_name, API_PATH)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path[:] = saved_path


@pytest.fixture(scope="session")
def api_module():
    return load_plugin_api_standalone()


@pytest.fixture()
def client(api_module):
    app = FastAPI()
    app.include_router(api_module.router, prefix="/api/plugins/bambu-lab")
    return TestClient(app)


def test_manifest_contract():
    manifest = json.loads((ROOT / "dashboard" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest == {"name": "bambu-lab", "api": "plugin_api.py"}


def test_standalone_load_exports_router_without_dashboard_on_sys_path():
    dashboard_dir = (ROOT / "dashboard").resolve()
    assert str(dashboard_dir) not in [str(Path(p).resolve()) for p in sys.path if p]
    module = load_plugin_api_standalone("hermes_dashboard_plugin_bambu_lab_standalone_check")
    assert hasattr(module, "router")
    paths = {route.path for route in module.router.routes}
    assert "/viewer" in paths
    assert "/viewer-bundle" in paths
    assert any(p.startswith("/static/") for p in paths)


def test_viewer_route_headers_and_html(client):
    resp = client.get("/api/plugins/bambu-lab/viewer")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert "charset=utf-8" in resp.headers["content-type"].lower()
    assert resp.headers.get("cache-control") == "no-store"
    body = resp.text
    assert '<script type="importmap">' in body
    assert "./static/three.module.min.js" in body
    assert "./static/STLLoader.js" in body
    assert "./static/OrbitControls.js" in body


def test_static_vendor_allowlist_and_content_types(client):
    for name in ("three.module.min.js", "STLLoader.js", "OrbitControls.js"):
        resp = client.get(f"/api/plugins/bambu-lab/static/{name}")
        assert resp.status_code == 200
        ct = resp.headers["content-type"]
        assert ct.startswith("application/javascript")
        assert "charset=utf-8" in ct.lower()
        assert len(resp.content) > 100
    for name in ("LICENSE", "VERSION.txt"):
        resp = client.get(f"/api/plugins/bambu-lab/static/{name}")
        assert resp.status_code == 200
        assert resp.text


def test_static_unknown_and_traversal_are_json_404(client):
    resp = client.get("/api/plugins/bambu-lab/static/unknown.js")
    assert resp.status_code == 404
    data = resp.json()
    assert data["ok"] is False
    assert data["error"] == "not_found"
    assert "message" in data

    resp = client.get("/api/plugins/bambu-lab/static/..%2Fplugin_api.py")
    assert resp.status_code == 404
    data = resp.json()
    assert data["ok"] is False
    assert data["error"] == "not_found"


def test_viewer_bundle_inlines_vendored_modules_without_external_urls(client):
    resp = client.get("/api/plugins/bambu-lab/viewer-bundle")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert isinstance(data["version"], str) and data["version"]
    html = data["html"]
    assert "./static/three.module.min.js" not in html
    assert "./static/STLLoader.js" not in html
    assert "./static/OrbitControls.js" not in html
    assert html.count("data:text/javascript;base64,") >= 3
    assert "http://" not in html
    assert "https://" not in html

    # Decode one data URL and confirm it is the vendored three module.
    marker = '"three": "data:text/javascript;base64,'
    start = html.index(marker) + len(marker)
    end = html.index('"', start)
    decoded = base64.b64decode(html[start:end])
    assert len(decoded) == (ROOT / "dashboard/static/vendor/three.module.min.js").stat().st_size


def test_viewer_bundle_stable_and_cached(client):
    first = client.get("/api/plugins/bambu-lab/viewer-bundle").json()
    second = client.get("/api/plugins/bambu-lab/viewer-bundle").json()
    assert first["html"] == second["html"]
    assert first["version"] == second["version"]
