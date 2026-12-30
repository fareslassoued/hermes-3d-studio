"""Tests for the 3D Studio gateway plugin API and standalone loading."""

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


def load_plugin_api_standalone(module_name: str = "hermes_dashboard_plugin_3d_studio_test"):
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
    app.include_router(api_module.router, prefix="/api/plugins/3d-studio")
    return TestClient(app)


def test_manifest_contract():
    manifest = json.loads((ROOT / "dashboard" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest == {"name": "3d-studio", "api": "plugin_api.py"}


def test_standalone_load_exports_router_without_dashboard_on_sys_path():
    dashboard_dir = (ROOT / "dashboard").resolve()
    assert str(dashboard_dir) not in [str(Path(p).resolve()) for p in sys.path if p]
    module = load_plugin_api_standalone("hermes_dashboard_plugin_3d_studio_standalone_check")
    assert hasattr(module, "router")
    paths = {route.path for route in module.router.routes}
    assert "/viewer" in paths
    assert "/viewer-bundle" in paths
    assert any(p.startswith("/static/") for p in paths)


def test_viewer_route_headers_and_html(client):
    resp = client.get("/api/plugins/3d-studio/viewer")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert "charset=utf-8" in resp.headers["content-type"].lower()
    assert resp.headers.get("cache-control") == "no-store"
    body = resp.text
    assert '<script type="importmap">' in body
    assert "./static/three.module.min.js" in body
    assert "./static/STLLoader.js" in body
    assert "./static/OrbitControls.js" in body
    assert "./static/viewer-tools.js" in body
    assert '"viewer-tools": "./static/viewer-tools.js"' in body
    assert "./static/viewer-scene.js" in body
    assert '"viewer-scene": "./static/viewer-scene.js"' in body


def test_static_vendor_allowlist_and_content_types(client):
    for name in ("three.module.min.js", "STLLoader.js", "OrbitControls.js"):
        resp = client.get(f"/api/plugins/3d-studio/static/{name}")
        assert resp.status_code == 200
        ct = resp.headers["content-type"]
        assert ct.startswith("application/javascript")
        assert "charset=utf-8" in ct.lower()
        assert len(resp.content) > 100
    for name in ("LICENSE", "VERSION.txt"):
        resp = client.get(f"/api/plugins/3d-studio/static/{name}")
        assert resp.status_code == 200
        assert resp.text

    resp = client.get("/api/plugins/3d-studio/static/viewer-tools.js")
    assert resp.status_code == 200
    ct = resp.headers["content-type"]
    assert ct.startswith("application/javascript")
    assert "charset=utf-8" in ct.lower()
    assert resp.content == (ROOT / "dashboard/static/viewer-tools.js").read_bytes()

    resp = client.get("/api/plugins/3d-studio/static/viewer-scene.js")
    assert resp.status_code == 200
    ct = resp.headers["content-type"]
    assert ct.startswith("application/javascript")
    assert "charset=utf-8" in ct.lower()
    assert resp.content == (ROOT / "dashboard/static/viewer-scene.js").read_bytes()


def test_static_unknown_and_traversal_are_json_404(client):
    resp = client.get("/api/plugins/3d-studio/static/unknown.js")
    assert resp.status_code == 404
    data = resp.json()
    assert data["ok"] is False
    assert data["error"] == "not_found"
    assert "message" in data

    resp = client.get("/api/plugins/3d-studio/static/..%2Fplugin_api.py")
    assert resp.status_code == 404
    data = resp.json()
    assert data["ok"] is False
    assert data["error"] == "not_found"


def test_viewer_bundle_inlines_vendored_modules_without_external_urls(client):
    resp = client.get("/api/plugins/3d-studio/viewer-bundle")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert isinstance(data["version"], str) and data["version"]
    html = data["html"]
    assert "./static/three.module.min.js" not in html
    assert "./static/STLLoader.js" not in html
    assert "./static/OrbitControls.js" not in html
    assert "./static/viewer-tools.js" not in html
    assert "./static/viewer-scene.js" not in html
    assert html.count("data:text/javascript;base64,") >= 5
    assert "http://" not in html
    assert "https://" not in html

    # Decode one data URL and confirm it is the vendored three module.
    marker = '"three": "data:text/javascript;base64,'
    start = html.index(marker) + len(marker)
    end = html.index('"', start)
    decoded = base64.b64decode(html[start:end])
    assert len(decoded) == (ROOT / "dashboard/static/vendor/three.module.min.js").stat().st_size

    # The local viewer-tools and viewer-scene helpers are inlined too.
    tools_marker = '"viewer-tools": "data:text/javascript;base64,'
    tools_start = html.index(tools_marker) + len(tools_marker)
    tools_end = html.index('"', tools_start)
    decoded_tools = base64.b64decode(html[tools_start:tools_end])
    assert decoded_tools == (ROOT / "dashboard/static/viewer-tools.js").read_bytes()

    scene_marker = '"viewer-scene": "data:text/javascript;base64,'
    scene_start = html.index(scene_marker) + len(scene_marker)
    scene_end = html.index('"', scene_start)
    decoded_scene = base64.b64decode(html[scene_start:scene_end])
    assert decoded_scene == (ROOT / "dashboard/static/viewer-scene.js").read_bytes()


def test_viewer_bundle_stable_and_cached(client):
    first = client.get("/api/plugins/3d-studio/viewer-bundle").json()
    second = client.get("/api/plugins/3d-studio/viewer-bundle").json()
    assert first["html"] == second["html"]
    assert first["version"] == second["version"]


# ── M1: workspace discovery, STL serving, and metadata ─────────────────────


def test_designs_empty_workspace_falls_back_to_bundled(client, workspace_env, monkeypatch):
    monkeypatch.setenv("OPENSCAD_PATH", str(workspace_env.parent / "missing-openscad"))
    resp = client.get("/api/plugins/3d-studio/designs")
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
    resp = client.get("/api/plugins/3d-studio/designs")
    assert resp.status_code == 200
    data = resp.json()
    assert data["workspace_empty"] is False
    assert [d["name"] for d in data["designs"]] == ["test-cube"]
    assert data["designs"][0]["readonly"] is False

    # Add a second design and request include_examples.
    other = examples_workspace / "funnel"
    (other / "exports").mkdir(parents=True)
    (other / "funnel.scad").write_text("cube(5);\n", encoding="utf-8")
    resp = client.get("/api/plugins/3d-studio/designs?include_examples=1")
    assert resp.status_code == 200
    data = resp.json()
    assert [d["name"] for d in data["designs"]] == ["funnel", "test-cube"]
    assert data["designs"][1]["readonly"] is False


def test_copy_example_endpoint(client, workspace_env):
    resp = client.post("/api/plugins/3d-studio/examples/test-cube/copy")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["name"] == "test-cube"
    assert (workspace_env / "test-cube" / "test-cube.scad").is_file()
    assert (workspace_env / "test-cube" / "exports" / "test-cube.stl").is_file()

    resp = client.post("/api/plugins/3d-studio/examples/test-cube/copy")
    assert resp.status_code == 409
    assert resp.json()["error"] == "design_exists"

    resp = client.post("/api/plugins/3d-studio/examples/unknown/copy")
    assert resp.status_code == 404
    assert resp.json()["error"] == "unknown_example"

    resp = client.post("/api/plugins/3d-studio/examples/bad..name/copy")
    assert resp.status_code == 400


def test_model_raw_json_and_meta(client, workspace_env):
    raw = client.get("/api/plugins/3d-studio/model/test-cube")
    assert raw.status_code == 200
    assert raw.headers["content-type"].startswith(("application/sla", "model/stl"))
    assert raw.headers["cache-control"] == "no-store"
    assert raw.headers.get("etag")
    assert raw.headers.get("last-modified", "").endswith("GMT")
    expected = (ROOT / "examples" / "test-cube.stl").read_bytes()
    assert raw.content == expected

    meta_resp = client.get("/api/plugins/3d-studio/model/test-cube/meta")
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

    json_resp = client.get("/api/plugins/3d-studio/model/test-cube?format=json")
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
        "/api/plugins/3d-studio/model/bad..name",
        "/api/plugins/3d-studio/model/bad%5Cname/meta",
        "/api/plugins/3d-studio/model/bad..name?format=json",
    ):
        resp = client.get(path)
        assert resp.status_code == 400, path
        data = resp.json()
        assert data["ok"] is False
        assert data["error"] == "invalid_name"
        assert "message" in data

    resp = client.get("/api/plugins/3d-studio/model/nested/extra/path")
    assert resp.status_code == 400
    assert resp.json()["ok"] is False


def test_model_json_size_cap(client, workspace_env, monkeypatch):
    ds = sys.modules["hermes_3d_studio_design_store"]
    monkeypatch.setattr(ds, "MAX_JSON_MODEL_BYTES", 10)
    resp = client.get("/api/plugins/3d-studio/model/test-cube?format=json")
    assert resp.status_code == 413
    data = resp.json()
    assert data["ok"] is False
    assert data["error"] == "model_too_large"


def test_design_info_route_read_only_source(client, workspace_env):
    resp = client.get("/api/plugins/3d-studio/design/test-cube")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["name"] == "test-cube"
    assert data["readonly"] is True
    assert "width = 20;" in data["scad"]
    assert data["has_model"] is True
    assert data["model_meta"]["has_model"] is True

    resp = client.get("/api/plugins/3d-studio/design/nope")
    assert resp.status_code == 404
    assert resp.json()["error"] == "design_not_found"

    resp = client.get("/api/plugins/3d-studio/design/bad..name")
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_name"


def test_model_meta_no_model_workspace_design(client, workspace_env):
    design = workspace_env / "bare"
    design.mkdir(parents=True)
    (design / "bare.scad").write_text("cube(3);\n", encoding="utf-8")
    resp = client.get("/api/plugins/3d-studio/model/bare/meta")
    assert resp.status_code == 200
    data = resp.json()
    assert data["has_model"] is False
    assert data["etag"] is None
    assert data["size"] == 0
    assert data["filename"] is None

    resp = client.get("/api/plugins/3d-studio/model/bare")
    assert resp.status_code == 404
    assert resp.json()["error"] == "no_model"


# ── M2: SCAD parameters, OpenSCAD render/save/source ───────────────────────

def require_live_openscad(monkeypatch):
    ds = sys.modules.get("hermes_3d_studio_design_store")
    if ds is None:
        module = load_plugin_api_standalone("hermes_dashboard_plugin_3d_studio_openscad_lookup")
        ds = getattr(module, "design_store", None) or sys.modules.get(
            "hermes_3d_studio_design_store"
        )
    binary = ds.resolve_openscad_binary() if ds is not None else None
    if not binary:
        pytest.skip("local OpenSCAD CLI not available")
    monkeypatch.setenv("OPENSCAD_PATH", binary)


def write_fake_openscad(tmp_path: Path, mode: str) -> Path:
    script = tmp_path / f"api-fake-openscad-{mode}.py"
    source = f"""#!{sys.executable}
import shutil
import sys
import time

args = sys.argv[1:]
if "--help" in args:
    print("OpenSCAD fake --backend=Manifold supported")
    sys.exit(0)
out = None
if "-o" in args:
    index = args.index("-o")
    if index + 1 < len(args):
        out = args[index + 1]
mode = {mode!r}
if mode == "sleep":
    time.sleep(5)
    sys.exit(0)
if mode == "fail":
    sys.stderr.write("ERROR: syntax error near line 4\\n")
    sys.exit(1)
if mode == "ok":
    shutil.copyfile({str(ROOT / 'examples' / 'test-cube.stl')!r}, out)
    sys.exit(0)
sys.exit(2)
"""
    script.write_text(source, encoding="utf-8")
    script.chmod(0o755)
    return script


def test_design_endpoint_includes_parsed_params(client, workspace_env):
    resp = client.get("/api/plugins/3d-studio/design/test-cube")
    assert resp.status_code == 200
    data = resp.json()
    params = {p["name"]: p for p in data["params"]}
    assert list(params) == ["width", "depth", "height", "chamfer", "label_style", "$fn"]
    assert params["width"]["value"] == 20
    assert params["width"]["min"] == 5 and params["width"]["max"] == 100
    assert params["width"]["unit"] == "mm"
    assert params["chamfer"]["value"] is True
    assert params["label_style"]["options"] == ["clean", "recessed", "raised"]
    assert "value_start" not in params["width"]


def test_render_missing_openscad_and_timeout_are_clean_json(client, workspace_env, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENSCAD_PATH", str(tmp_path / "missing-openscad"))
    resp = client.post("/api/plugins/3d-studio/render", json={"design": "test-cube", "params": {}})
    assert resp.status_code == 503
    data = resp.json()
    assert data["ok"] is False
    assert data["error"] == "openscad_not_found"
    assert "OPENSCAD_PATH" in data["message"]

    slow = write_fake_openscad(tmp_path, "sleep")
    monkeypatch.setenv("OPENSCAD_PATH", str(slow))
    monkeypatch.setenv("OPENSCAD_RENDER_TIMEOUT", "0.25")
    resp = client.post("/api/plugins/3d-studio/render", json={"design": "test-cube", "params": {}})
    assert resp.status_code == 504
    data = resp.json()
    assert data["ok"] is False
    assert data["error"] == "render_timeout"

    ok = write_fake_openscad(tmp_path, "ok")
    monkeypatch.setenv("OPENSCAD_PATH", str(ok))
    resp = client.post("/api/plugins/3d-studio/render", json={"design": "test-cube", "params": {"width": 33}})
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["stl_url"].startswith("/api/plugins/3d-studio/renders/")
    token = data["stl_url"].rsplit("/", 1)[-1]
    assert len(token) == 32
    render_resp = client.get(f"/api/plugins/3d-studio/renders/{token}")
    assert render_resp.status_code == 200
    assert render_resp.headers["content-type"].startswith(("application/sla", "model/stl"))
    assert render_resp.content == base64.b64decode(data["stl_base64"])

    assert client.get("/api/plugins/3d-studio/renders/not-a-token").status_code == 400
    assert client.get("/api/plugins/3d-studio/renders/" + "0" * 32).status_code == 404


def test_live_render_save_and_edit_source(client, workspace_env, monkeypatch):
    require_live_openscad(monkeypatch)
    resp = client.post("/api/plugins/3d-studio/examples/test-cube/copy")
    assert resp.status_code == 200
    design_dir = workspace_env / "test-cube"
    scad_path = design_dir / "test-cube.scad"
    export_path = design_dir / "exports" / "test-cube.stl"
    original_scad = scad_path.read_text(encoding="utf-8")
    original_stl = export_path.read_bytes()

    # Preview render changes params without touching .scad or exports/.
    resp = client.post(
        "/api/plugins/3d-studio/render",
        json={"design": "test-cube", "params": {"width": 35, "height": 25}},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert data["bbox"]["size"] == pytest.approx([35.0, 20.0, 25.0], abs=1e-4)
    assert data["triangles"] > 0
    assert data["watertight"] is True
    assert data["elapsed_ms"] >= 0
    assert data["backend"] in ("manifold", "default")
    assert scad_path.read_text(encoding="utf-8") == original_scad
    assert export_path.read_bytes() == original_stl

    meta_before = client.get("/api/plugins/3d-studio/model/test-cube/meta").json()

    # Save rewrites only parameter literals and promotes a fresh export.
    resp = client.post(
        "/api/plugins/3d-studio/save",
        json={"design": "test-cube", "params": {"width": 30, "height": 22}},
    )
    assert resp.status_code == 200, resp.text
    saved = resp.json()
    assert saved["ok"] is True
    assert saved["design"] == "test-cube"
    assert saved["bbox"]["size"] == pytest.approx([30.0, 20.0, 22.0], abs=1e-4)
    assert "width = 30;" in saved["scad"]
    assert "height = 22;" in saved["scad"]
    assert "// @param min=5 max=100 step=1 unit=mm" in saved["scad"]
    assert "/* [Dimensions] */" in saved["scad"]
    assert "half_w = width / 2;" in scad_path.read_text(encoding="utf-8")
    saved_params = {p["name"]: p for p in saved["params"]}
    assert saved_params["width"]["value"] == 30
    assert saved_params["height"]["value"] == 22
    assert saved["stl_url"].endswith("/model/test-cube")
    assert base64.b64decode(saved["stl_base64"]) == export_path.read_bytes()
    assert saved["model_meta"]["has_model"] is True
    meta_after = client.get("/api/plugins/3d-studio/model/test-cube/meta").json()
    assert meta_after["etag"] != meta_before["etag"]
    assert meta_after["size"] == export_path.stat().st_size

    model_json = client.get("/api/plugins/3d-studio/model/test-cube?format=json").json()
    assert model_json["bbox"]["size"] == pytest.approx([30.0, 20.0, 22.0], abs=1e-4)

    # Editable Source tab save.
    edited = saved["scad"].replace("width = 30;", "width = 42;")
    resp = client.post("/api/plugins/3d-studio/design/test-cube/source", json={"scad": edited})
    assert resp.status_code == 200, resp.text
    source_saved = resp.json()
    assert source_saved["ok"] is True
    assert source_saved["bbox"]["size"] == pytest.approx([42.0, 20.0, 22.0], abs=1e-4)
    assert {p["name"]: p for p in source_saved["params"]}["width"]["value"] == 42


def test_source_syntax_error_is_422_and_preserves_last_valid_export(client, workspace_env, monkeypatch):
    require_live_openscad(monkeypatch)
    assert client.post("/api/plugins/3d-studio/examples/test-cube/copy").status_code == 200
    design_dir = workspace_env / "test-cube"
    export_path = design_dir / "exports" / "test-cube.stl"
    good_stl = export_path.read_bytes()
    original_scad = (design_dir / "test-cube.scad").read_text(encoding="utf-8")
    bad_source = original_scad.replace("width = 20;", "width = 24;") + "\ncube([; // broken\n"

    resp = client.post("/api/plugins/3d-studio/design/test-cube/source", json={"scad": bad_source})
    assert resp.status_code == 422
    data = resp.json()
    assert data["ok"] is False
    assert data["error"] == "render_failed"
    assert data["scad_saved"] is True
    assert isinstance(data.get("params"), list)
    assert isinstance(data["message"], str) and data["message"]
    assert export_path.read_bytes() == good_stl
    assert (design_dir / "test-cube.scad").read_text(encoding="utf-8") == bad_source
    # The raw model route keeps serving the last valid mesh.
    raw = client.get("/api/plugins/3d-studio/model/test-cube")
    assert raw.status_code == 200
    assert raw.content == good_stl


def test_readonly_save_source_and_validation_errors(client, workspace_env):
    resp = client.post("/api/plugins/3d-studio/save", json={"design": "test-cube", "params": {"width": 30}})
    assert resp.status_code == 400
    assert resp.json()["error"] == "readonly_design"

    resp = client.post(
        "/api/plugins/3d-studio/design/test-cube/source",
        json={"scad": "width = 30;\n"},
    )
    assert resp.status_code == 400
    assert resp.json()["error"] == "readonly_design"

    assert client.post("/api/plugins/3d-studio/examples/test-cube/copy").status_code == 200
    resp = client.post(
        "/api/plugins/3d-studio/design/test-cube/source",
        json={"scad": "cube(1);\x00"},
    )
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_source"
    resp = client.post(
        "/api/plugins/3d-studio/design/test-cube/source",
        json={"scad": "x" * (512 * 1024 + 1)},
    )
    assert resp.status_code == 413
    assert resp.json()["error"] == "source_too_large"

    resp = client.post("/api/plugins/3d-studio/render", json={"design": "test-cube", "params": {"bad key": 1}})
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_params"

    resp = client.post("/api/plugins/3d-studio/render", json={"params": {}})
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_design"

    resp = client.post("/api/plugins/3d-studio/render")
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_payload"


def test_live_bundled_readonly_preview_works_without_touching_example(client, workspace_env, monkeypatch):
    require_live_openscad(monkeypatch)
    example_scad = (ROOT / "examples" / "test-cube.scad").read_bytes()
    example_stl = (ROOT / "examples" / "test-cube.stl").read_bytes()
    resp = client.post(
        "/api/plugins/3d-studio/render",
        json={"design": "test-cube", "params": {"width": 31, "height": 17}},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["bbox"]["size"] == pytest.approx([31.0, 20.0, 17.0], abs=1e-4)
    assert (ROOT / "examples" / "test-cube.scad").read_bytes() == example_scad
    assert (ROOT / "examples" / "test-cube.stl").read_bytes() == example_stl


def test_auto_render_creates_preview_for_scad_only_design(client, workspace_env, monkeypatch):
    design = workspace_env / "auto"
    design.mkdir(parents=True)
    (design / "auto.scad").write_text("cube([12, 8, 6]);\n", encoding="utf-8")

    resp = client.get("/api/plugins/3d-studio/model/auto?format=json")
    assert resp.status_code == 404
    assert resp.json()["error"] == "no_model"

    require_live_openscad(monkeypatch)
    resp = client.get("/api/plugins/3d-studio/model/auto?format=json&auto_render=1")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert data.get("rendered") is True
    assert data["bbox"]["size"] == pytest.approx([12.0, 8.0, 6.0], abs=1e-4)
    assert base64.b64decode(data["stl_base64"]).startswith(b"solid")
    # Auto render is a preview: nothing promoted into exports/.
    assert not (design / "exports" / "auto.stl").exists()

    monkeypatch.setenv("OPENSCAD_PATH", str(workspace_env.parent / "missing-openscad"))
    resp = client.get("/api/plugins/3d-studio/model/auto?format=json&auto_render=1")
    assert resp.status_code == 503
    assert resp.json()["error"] == "openscad_not_found"


# ── M3: pin notes endpoints ─────────────────────────────────────────────────


def test_notes_routes_crud_validation_and_traversal(client, workspace_env):
    resp = client.get("/api/plugins/3d-studio/notes/test-cube")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "design": "test-cube", "readonly": True, "notes": []}

    resp = client.post(
        "/api/plugins/3d-studio/notes/test-cube",
        json={"point": [0, 0, 0], "text": "hi"},
    )
    assert resp.status_code == 400
    assert resp.json()["error"] == "readonly_design"

    resp = client.delete("/api/plugins/3d-studio/notes/test-cube/abc123")
    assert resp.status_code == 400
    assert resp.json()["error"] == "readonly_design"

    assert client.post("/api/plugins/3d-studio/examples/test-cube/copy").status_code == 200
    resp = client.get("/api/plugins/3d-studio/notes/test-cube")
    assert resp.status_code == 200
    assert resp.json()["readonly"] is False
    assert resp.json()["notes"] == []

    resp = client.post(
        "/api/plugins/3d-studio/notes/test-cube",
        json={"point": [12.3456, -3.1, 8], "text": "  edge digs  ", "author": "fares"},
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["ok"] is True
    assert data["design"] == "test-cube"
    note = data["note"]
    assert note["point"] == [12.346, -3.1, 8.0]
    assert note["text"] == "edge digs"
    assert note["author"] == "fares"
    assert data["notes"] == [note]
    assert (workspace_env / "test-cube" / "notes.json").is_file()

    resp = client.get("/api/plugins/3d-studio/notes/test-cube")
    assert resp.status_code == 200
    assert resp.json()["notes"] == [note]

    for body in (
        {"point": [1, 2], "text": "x"},
        {"point": [1, True, 3], "text": "x"},
        {"point": [1, "2", 3], "text": "x"},
        {"point": [1, 2, 3], "text": "   "},
        {"point": [1, 2, 3], "text": "x" * 2001},
    ):
        resp = client.post("/api/plugins/3d-studio/notes/test-cube", json=body)
        assert resp.status_code == 400
        assert resp.json()["ok"] is False
    resp = client.post("/api/plugins/3d-studio/notes/test-cube", json=["not", "object"])
    assert resp.status_code == 400

    resp = client.delete("/api/plugins/3d-studio/notes/test-cube/bad%20id")
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_note_id"

    resp = client.delete(f"/api/plugins/3d-studio/notes/test-cube/{note['id']}")
    assert resp.status_code == 200
    assert resp.json()["deleted"] == note["id"]
    assert resp.json()["notes"] == []
    resp = client.delete(f"/api/plugins/3d-studio/notes/test-cube/{note['id']}")
    assert resp.status_code == 404
    assert resp.json()["error"] == "note_not_found"

    for method, path in (
        ("get", "/api/plugins/3d-studio/notes/bad..name"),
        ("get", "/api/plugins/3d-studio/notes/nested/extra/path"),
        ("post", "/api/plugins/3d-studio/notes/nested/extra/path"),
        ("delete", "/api/plugins/3d-studio/notes/nested/extra/path"),
    ):
        resp = getattr(client, method)(path)
        assert resp.status_code == 400, (method, path)
        assert resp.json()["ok"] is False
        assert resp.json()["error"] == "invalid_name"
    resp = client.delete("/api/plugins/3d-studio/notes/bad..name/abc123")
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_name"
    resp = client.get("/api/plugins/3d-studio/notes/missing")
    assert resp.status_code == 404
    assert resp.json()["error"] == "design_not_found"

    (workspace_env / "test-cube" / "notes.json").write_text("{broken", encoding="utf-8")
    resp = client.get("/api/plugins/3d-studio/notes/test-cube")
    assert resp.status_code == 422
    assert resp.json()["ok"] is False
    assert resp.json()["error"] == "invalid_notes"


def test_notes_survive_render_and_save(client, workspace_env, tmp_path, monkeypatch):
    script = write_fake_openscad(tmp_path, "ok")
    monkeypatch.setenv("OPENSCAD_PATH", str(script))
    assert client.post("/api/plugins/3d-studio/examples/test-cube/copy").status_code == 200
    add = client.post(
        "/api/plugins/3d-studio/notes/test-cube",
        json={"point": [1, 2, 3], "text": "persist"},
    )
    assert add.status_code == 201
    note = add.json()["note"]
    render = client.post(
        "/api/plugins/3d-studio/render",
        json={"design": "test-cube", "params": {"width": 32}},
    )
    assert render.status_code == 200
    save = client.post(
        "/api/plugins/3d-studio/save",
        json={"design": "test-cube", "params": {"width": 28}},
    )
    assert save.status_code == 200
    notes = client.get("/api/plugins/3d-studio/notes/test-cube").json()
    assert notes["readonly"] is False
    assert notes["notes"] == [note]


def test_designs_endpoint_reports_default_printer(client, workspace_env, monkeypatch):
    monkeypatch.setenv("BAMBU_MODEL", "A1 mini")
    resp = client.get("/api/plugins/3d-studio/designs")
    assert resp.status_code == 200
    assert resp.json()["default_printer"] == "a1-mini"


def test_versions_routes_preview_restore_and_errors(
    client, workspace_env, tmp_path, monkeypatch
):
    resp = client.get("/api/plugins/3d-studio/versions/test-cube")
    assert resp.status_code == 200
    assert resp.json() == {
        "ok": True,
        "design": "test-cube",
        "readonly": True,
        "current_version": None,
        "versions": [],
    }

    design_dir = workspace_env / "part"
    (design_dir / "exports").mkdir(parents=True)
    (design_dir / "part.scad").write_text("width = 10;\ncube(width);\n", encoding="utf-8")
    versions_dir = design_dir / "versions"
    versions_dir.mkdir()
    (versions_dir / "0001.scad").write_text("width = 20;\ncube(width);\n", encoding="utf-8")
    (versions_dir / "0001.json").write_text(
        json.dumps(
            {
                "version": 1,
                "timestamp": "2026-01-01T00:00:00Z",
                "source": "viewer-save",
                "note": "checkpoint",
            }
        ),
        encoding="utf-8",
    )

    listed = client.get("/api/plugins/3d-studio/versions/part")
    assert listed.status_code == 200
    data = listed.json()
    assert data["ok"] is True
    assert data["design"] == "part"
    assert data["readonly"] is False
    assert data["current_version"] is None
    assert len(data["versions"]) == 1
    assert data["versions"][0]["id"] == "0001"
    assert data["versions"][0]["note"] == "checkpoint"

    script = write_fake_openscad(tmp_path, "ok")
    monkeypatch.setenv("OPENSCAD_PATH", str(script))

    previewed = client.post("/api/plugins/3d-studio/versions/part/0001/preview")
    assert previewed.status_code == 200, previewed.text
    preview_data = previewed.json()
    assert preview_data["ok"] is True
    assert preview_data["design"] == "part"
    assert preview_data["version"] == "0001"
    assert preview_data["scad"] == "width = 20;\ncube(width);\n"
    assert {p["name"]: p["value"] for p in preview_data["params"]}["width"] == 20
    assert base64.b64decode(preview_data["stl_base64"])

    restored = client.post("/api/plugins/3d-studio/versions/part/0001/restore")
    assert restored.status_code == 200, restored.text
    restore_data = restored.json()
    assert restore_data["ok"] is True
    assert restore_data["restored_version"] == "0001"
    assert restore_data["scad"] == "width = 20;\ncube(width);\n"
    assert [entry["id"] for entry in restore_data["versions"]] == ["0002", "0001"]
    assert (design_dir / "part.scad").read_text(encoding="utf-8") == "width = 20;\ncube(width);\n"
    assert (versions_dir / "0002.scad").is_file()

    missing_preview = client.post("/api/plugins/3d-studio/versions/part/9999/preview")
    assert missing_preview.status_code == 404
    assert missing_preview.json()["error"] == "version_not_found"
    bad_preview = client.post("/api/plugins/3d-studio/versions/part/bad..id/preview")
    assert bad_preview.status_code == 400
    assert bad_preview.json()["error"] == "invalid_version"
    missing_restore = client.post("/api/plugins/3d-studio/versions/part/9999/restore")
    assert missing_restore.status_code == 404
    assert missing_restore.json()["error"] == "version_not_found"
    bad_restore = client.post("/api/plugins/3d-studio/versions/part/bad%20id/restore")
    assert bad_restore.status_code == 400
    assert bad_restore.json()["error"] == "invalid_version"
    readonly_restore = client.post("/api/plugins/3d-studio/versions/test-cube/0001/restore")
    assert readonly_restore.status_code == 400
    assert readonly_restore.json()["error"] == "readonly_design"

    bad_design = client.get("/api/plugins/3d-studio/versions/bad..name")
    assert bad_design.status_code == 400
    assert bad_design.json()["error"] == "invalid_name"
    missing_design = client.get("/api/plugins/3d-studio/versions/missing")
    assert missing_design.status_code == 404
    assert missing_design.json()["error"] == "design_not_found"
    for method in ("get", "post"):
        catchall = getattr(client, method)(
            "/api/plugins/3d-studio/versions/nested/extra/path"
        )
        assert catchall.status_code == 400, method
        assert catchall.json()["ok"] is False
        assert catchall.json()["error"] == "invalid_name"


def test_post_traversal_catchalls_return_400_json(client):
    for path in (
        "/api/plugins/3d-studio/design/..%2Ffoo/source",
        "/api/plugins/3d-studio/examples/..%2Ffoo/copy",
    ):
        resp = client.post(path, json={"scad": "cube(1);"})
        assert resp.status_code == 400
        body = resp.json()
        assert body["ok"] is False
        assert body["error"] == "invalid_name"


# ── v0.2 routes: notes patch, export 3MF, presets, import, profiles, 409 ───


def test_patch_note_route_and_catchalls(client, examples_workspace):
    created = client.post(
        "/api/plugins/3d-studio/notes/test-cube",
        json={"point": [1, 2, 3], "text": "check fillet"},
    )
    assert created.status_code == 201
    note_id = created.json()["note"]["id"]
    assert created.json()["note"]["done"] is False

    done = client.patch(
        f"/api/plugins/3d-studio/notes/test-cube/{note_id}",
        json={"done": True},
    )
    assert done.status_code == 200
    assert done.json()["note"]["done"] is True

    reopened = client.patch(
        f"/api/plugins/3d-studio/notes/test-cube/{note_id}",
        json={"done": False},
    )
    assert reopened.status_code == 200
    assert reopened.json()["note"]["done"] is False

    missing = client.patch(
        "/api/plugins/3d-studio/notes/test-cube/missing-id",
        json={"done": True},
    )
    assert missing.status_code == 404
    assert missing.json()["error"] == "note_not_found"

    bad = client.patch(
        "/api/plugins/3d-studio/notes/nested/extra/path",
        json={"done": True},
    )
    assert bad.status_code == 400
    assert bad.json()["error"] == "invalid_name"


def test_patch_note_readonly_rejected(client, workspace_env):
    resp = client.patch(
        "/api/plugins/3d-studio/notes/test-cube/n1",
        json={"done": True},
    )
    assert resp.status_code == 400
    assert resp.json()["error"] == "readonly_design"


def test_presets_routes_and_catchalls(client, workspace_env):
    ro = client.get("/api/plugins/3d-studio/presets/test-cube")
    assert ro.status_code == 200
    assert ro.json() == {
        "ok": True,
        "design": "test-cube",
        "readonly": True,
        "presets": {},
    }
    ro_save = client.post(
        "/api/plugins/3d-studio/presets/test-cube",
        json={"name": "Draft", "params": {"width": 10}},
    )
    assert ro_save.status_code == 400
    assert ro_save.json()["error"] == "readonly_design"
    ro_del = client.delete("/api/plugins/3d-studio/presets/test-cube/Draft")
    assert ro_del.status_code == 400
    assert ro_del.json()["error"] == "readonly_design"

    copied = client.post("/api/plugins/3d-studio/examples/test-cube/copy")
    assert copied.status_code == 200

    saved = client.post(
        "/api/plugins/3d-studio/presets/test-cube",
        json={"name": "Wide", "params": {"width": 40}},
    )
    assert saved.status_code == 200
    assert saved.json()["preset"] == "Wide"
    assert "Wide" in saved.json()["presets"]

    listed = client.get("/api/plugins/3d-studio/presets/test-cube")
    assert listed.status_code == 200
    assert "Wide" in listed.json()["presets"]

    deleted = client.delete("/api/plugins/3d-studio/presets/test-cube/Wide")
    assert deleted.status_code == 200
    assert deleted.json()["presets"] == {}

    for method in ("get", "post", "delete"):
        catchall = getattr(client, method)(
            "/api/plugins/3d-studio/presets/nested/extra/path"
        )
        assert catchall.status_code == 400
        assert catchall.json()["error"] == "invalid_name"


def test_import_design_route_collision_size_and_validation(
    client, workspace_env, tmp_path, monkeypatch
):
    monkeypatch.setenv("OPENSCAD_PATH", str(tmp_path / "missing-openscad"))
    stl_b64 = base64.b64encode((ROOT / "examples" / "test-cube.stl").read_bytes()).decode("ascii")

    created = client.post(
        "/api/plugins/3d-studio/designs/import",
        json={"name": "imported-cube", "filename": "cube.stl", "data_base64": stl_b64},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["ok"] is True
    assert body["name"] == "imported-cube"

    dup = client.post(
        "/api/plugins/3d-studio/designs/import",
        json={"name": "imported-cube", "filename": "cube.stl", "data_base64": stl_b64},
    )
    assert dup.status_code == 409
    assert dup.json()["error"] == "design_exists"

    bad = client.post(
        "/api/plugins/3d-studio/designs/import",
        json={"name": "../escape", "filename": "cube.stl", "data_base64": stl_b64},
    )
    assert bad.status_code == 400
    assert bad.json()["error"] == "invalid_name"

    big_b64 = base64.b64encode(b"x" * (25 * 1024 * 1024 + 1)).decode("ascii")
    too_big = client.post(
        "/api/plugins/3d-studio/designs/import",
        json={"name": "huge-cube", "filename": "huge.stl", "data_base64": big_b64},
    )
    assert too_big.status_code == 413
    assert too_big.json()["error"] == "model_too_large"


def test_export_3mf_route_and_catchall(client, workspace_env, tmp_path, monkeypatch):
    script = write_fake_openscad(tmp_path, "ok")
    monkeypatch.setenv("OPENSCAD_PATH", str(script))
    monkeypatch.setenv("BAMBU_PROFILES_ROOT", "/nonexistent-profiles-root")

    raw = client.get("/api/plugins/3d-studio/export/test-cube/3mf")
    assert raw.status_code == 200, raw.text
    assert raw.headers["content-type"].startswith("model/3mf")
    assert raw.headers["cache-control"] == "no-store"
    assert raw.content.startswith(b"PK")

    as_json = client.get("/api/plugins/3d-studio/export/test-cube/3mf?format=json")
    assert as_json.status_code == 200, as_json.text
    data = as_json.json()
    assert data["ok"] is True
    assert data["filename"] == "test-cube.3mf"
    assert data["plates"] == 1
    assert data["settle_tier"] == "geometry_only"
    assert base64.b64decode(data["data_base64"]).startswith(b"PK")

    bad = client.get("/api/plugins/3d-studio/export/nested/extra/path")
    assert bad.status_code == 400
    assert bad.json()["error"] == "invalid_name"

    bad_post = client.post("/api/plugins/3d-studio/export/nested/extra/path", json={})
    assert bad_post.status_code == 400
    assert bad_post.json()["error"] == "invalid_name"

    bad_get_params = client.get("/api/plugins/3d-studio/export/test-cube/3mf?params=not-json")
    assert bad_get_params.status_code == 400
    assert bad_get_params.json()["error"] == "invalid_params"

    bad_post_params = client.post(
        "/api/plugins/3d-studio/export/test-cube/3mf",
        json={"params": [1, 2]},
    )
    assert bad_post_params.status_code == 400
    assert bad_post_params.json()["error"] == "invalid_params"


def test_export_3mf_forwards_live_params_without_saving(
    api_module, client, workspace_env, tmp_path, monkeypatch
):
    recorded = []
    real_export = api_module.design_store.export_bambu_3mf
    script = write_fake_openscad(tmp_path, "ok")
    monkeypatch.setenv("OPENSCAD_PATH", str(script))
    monkeypatch.setenv("BAMBU_PROFILES_ROOT", "/nonexistent-profiles-root")

    def spy_export(name, **kwargs):
        recorded.append((name, kwargs))
        return real_export(name, **kwargs)

    monkeypatch.setattr(api_module.design_store, "export_bambu_3mf", spy_export)

    post_res = client.post(
        "/api/plugins/3d-studio/export/test-cube/3mf",
        json={"format": "json", "params": {"width": 40}},
    )
    assert post_res.status_code == 200, post_res.text
    assert post_res.json()["ok"] is True
    assert base64.b64decode(post_res.json()["data_base64"]).startswith(b"PK")
    assert recorded[-1][0] == "test-cube"
    assert recorded[-1][1]["params"] == {"width": 40}

    get_res = client.get(
        '/api/plugins/3d-studio/export/test-cube/3mf?format=json&params=%7B%22width%22%3A40%7D'
    )
    assert get_res.status_code == 200, get_res.text
    assert recorded[-1][1]["params"] == {"width": 40}


def test_profiles_route(client, monkeypatch):
    monkeypatch.setenv("BAMBU_PROFILES_ROOT", "/nonexistent-profiles-root")
    resp = client.get("/api/plugins/3d-studio/profiles")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert isinstance(data["available"], bool)
    assert "machines" in data
    assert resp.headers["cache-control"] == "no-store"


def test_render_route_returns_409_when_superseded(api_module, client, workspace_env, monkeypatch):
    class SupersedingRunner:
        def render_file(self, *args, **kwargs):
            raise api_module.design_store.RenderSupersededError()

    monkeypatch.setattr(api_module.design_store, "get_runner", lambda: SupersedingRunner())
    resp = client.post(
        "/api/plugins/3d-studio/render",
        json={"design": "test-cube", "params": {"width": 25}},
    )
    assert resp.status_code == 409
    data = resp.json()
    assert data["ok"] is False
    assert data["error"] == "render_superseded"


def test_loader_invalidates_stale_sibling_module(api_module, tmp_path):
    import os

    mod_file = tmp_path / "dummy_mod.py"
    mod_file.write_text("VALUE = 1\n", encoding="utf-8")
    mod_key = "hermes_3d_studio_dummy_mod"
    try:
        mod1 = api_module._loader.load_sibling("dummy_mod", tmp_path)
        assert mod1.VALUE == 1
        old_stat = mod_file.stat()
        mod_file.write_text("VALUE = 22\n", encoding="utf-8")
        os.utime(mod_file, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns + 1_000_000))
        evicted = api_module._loader.invalidate_if_stale(tmp_path)
        assert evicted is True
        mod2 = api_module._loader.load_sibling("dummy_mod", tmp_path)
        assert mod2.VALUE == 22
    finally:
        sys.modules.pop(mod_key, None)
