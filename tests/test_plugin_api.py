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


# ── M1: workspace discovery, STL serving, and metadata ─────────────────────


def test_designs_empty_workspace_falls_back_to_bundled(client, workspace_env, monkeypatch):
    monkeypatch.setenv("OPENSCAD_PATH", str(workspace_env.parent / "missing-openscad"))
    resp = client.get("/api/plugins/bambu-lab/designs")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["workspace"] == str(workspace_env)
    assert data["workspace_empty"] is True
    assert data["has_openscad"] is False
    assert [d["name"] for d in data["designs"]] == ["test-cube"]
    assert data["designs"][0]["readonly"] is True
    assert data["designs"][0]["source"] == "bundled"


def test_designs_lists_workspace_and_include_examples(client, examples_workspace):
    resp = client.get("/api/plugins/bambu-lab/designs")
    assert resp.status_code == 200
    data = resp.json()
    assert data["workspace_empty"] is False
    assert [d["name"] for d in data["designs"]] == ["test-cube"]
    assert data["designs"][0]["readonly"] is False

    # Add a second design and request include_examples.
    other = examples_workspace / "funnel"
    (other / "exports").mkdir(parents=True)
    (other / "funnel.scad").write_text("cube(5);\n", encoding="utf-8")
    resp = client.get("/api/plugins/bambu-lab/designs?include_examples=1")
    assert resp.status_code == 200
    data = resp.json()
    assert [d["name"] for d in data["designs"]] == ["funnel", "test-cube"]
    assert data["designs"][1]["readonly"] is False


def test_copy_example_endpoint(client, workspace_env):
    resp = client.post("/api/plugins/bambu-lab/examples/test-cube/copy")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["name"] == "test-cube"
    assert (workspace_env / "test-cube" / "test-cube.scad").is_file()
    assert (workspace_env / "test-cube" / "exports" / "test-cube.stl").is_file()

    resp = client.post("/api/plugins/bambu-lab/examples/test-cube/copy")
    assert resp.status_code == 409
    assert resp.json()["error"] == "design_exists"

    resp = client.post("/api/plugins/bambu-lab/examples/unknown/copy")
    assert resp.status_code == 404
    assert resp.json()["error"] == "unknown_example"

    resp = client.post("/api/plugins/bambu-lab/examples/bad..name/copy")
    assert resp.status_code == 400


def test_model_raw_json_and_meta(client, workspace_env):
    raw = client.get("/api/plugins/bambu-lab/model/test-cube")
    assert raw.status_code == 200
    assert raw.headers["content-type"].startswith(("application/sla", "model/stl"))
    assert raw.headers["cache-control"] == "no-store"
    assert raw.headers.get("etag")
    assert raw.headers.get("last-modified", "").endswith("GMT")
    expected = (ROOT / "examples" / "test-cube.stl").read_bytes()
    assert raw.content == expected

    meta_resp = client.get("/api/plugins/bambu-lab/model/test-cube/meta")
    assert meta_resp.status_code == 200
    meta = meta_resp.json()
    assert meta["ok"] is True
    assert meta["name"] == "test-cube"
    assert meta["readonly"] is True
    assert meta["has_model"] is True
    assert meta["filename"] == "test-cube.stl"
    assert meta["size"] == len(expected)
    assert meta["etag"] == raw.headers["etag"]
    assert meta["scad_mtime_ms"] is not None

    json_resp = client.get("/api/plugins/bambu-lab/model/test-cube?format=json")
    assert json_resp.status_code == 200
    data = json_resp.json()
    assert data["ok"] is True
    assert data["readonly"] is True
    assert data["etag"] == raw.headers["etag"]
    assert base64.b64decode(data["stl_base64"]) == expected
    assert data["bbox"]["size"] == [20.0, 20.0, 15.0]
    assert data["triangles"] == 20
    assert data["watertight"] is True
    assert data["volume"] > 0
    assert data["metrics"]["bbox"]["size"] == [20.0, 20.0, 15.0]


def test_model_traversal_names_are_clean_400_json(client, workspace_env):
    for path in (
        "/api/plugins/bambu-lab/model/bad..name",
        "/api/plugins/bambu-lab/model/bad%5Cname/meta",
        "/api/plugins/bambu-lab/model/bad..name?format=json",
    ):
        resp = client.get(path)
        assert resp.status_code == 400, path
        data = resp.json()
        assert data["ok"] is False
        assert data["error"] == "invalid_name"
        assert "message" in data

    resp = client.get("/api/plugins/bambu-lab/model/nested/extra/path")
    assert resp.status_code == 400
    assert resp.json()["ok"] is False


def test_model_json_size_cap(client, workspace_env, monkeypatch):
    ds = sys.modules["hermes_bambu_lab_design_store"]
    monkeypatch.setattr(ds, "MAX_JSON_MODEL_BYTES", 10)
    resp = client.get("/api/plugins/bambu-lab/model/test-cube?format=json")
    assert resp.status_code == 413
    data = resp.json()
    assert data["ok"] is False
    assert data["error"] == "model_too_large"


def test_design_info_route_read_only_source(client, workspace_env):
    resp = client.get("/api/plugins/bambu-lab/design/test-cube")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["name"] == "test-cube"
    assert data["readonly"] is True
    assert "width = 20;" in data["scad"]
    assert data["has_model"] is True
    assert data["model_meta"]["has_model"] is True

    resp = client.get("/api/plugins/bambu-lab/design/nope")
    assert resp.status_code == 404
    assert resp.json()["error"] == "design_not_found"

    resp = client.get("/api/plugins/bambu-lab/design/bad..name")
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_name"


def test_model_meta_no_model_workspace_design(client, workspace_env):
    design = workspace_env / "bare"
    design.mkdir(parents=True)
    (design / "bare.scad").write_text("cube(3);\n", encoding="utf-8")
    resp = client.get("/api/plugins/bambu-lab/model/bare/meta")
    assert resp.status_code == 200
    data = resp.json()
    assert data["has_model"] is False
    assert data["etag"] is None
    assert data["size"] == 0
    assert data["filename"] is None

    resp = client.get("/api/plugins/bambu-lab/model/bare")
    assert resp.status_code == 404
    assert resp.json()["error"] == "no_model"
