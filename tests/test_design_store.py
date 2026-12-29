"""Tests for workspace discovery, STL analysis, and design model resolution."""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import re
import shutil
import struct
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STORE_PATH = ROOT / "dashboard" / "design_store.py"


def load_design_store():
    name = "hermes_3d_studio_design_store"
    existing = sys.modules.get(name)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(name, STORE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def ds():
    return load_design_store()


def cube_triangles(dx=2.0, dy=3.0, dz=4.0):
    p = [
        (0.0, 0.0, 0.0),
        (dx, 0.0, 0.0),
        (dx, dy, 0.0),
        (0.0, dy, 0.0),
        (0.0, 0.0, dz),
        (dx, 0.0, dz),
        (dx, dy, dz),
        (0.0, dy, dz),
    ]
    faces = [
        (0, 3, 2), (0, 2, 1),
        (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4),
        (3, 7, 6), (3, 6, 2),
        (0, 4, 7), (0, 7, 3),
        (1, 2, 6), (1, 6, 5),
    ]
    return [(p[a], p[b], p[c]) for a, b, c in faces]


def make_ascii_stl(triangles):
    lines = ["solid test"]
    for tri in triangles:
        lines.append(" facet normal 0 0 0")
        lines.append("  outer loop")
        for vertex in tri:
            lines.append(f"   vertex {vertex[0]} {vertex[1]} {vertex[2]}")
        lines.append("  endloop")
        lines.append(" endfacet")
    lines.append("endsolid test")
    return ("\n".join(lines) + "\n").encode("ascii")


def make_binary_stl(triangles):
    out = bytearray(b"binary test".ljust(80, b" "))
    out += struct.pack("<I", len(triangles))
    for a, b, c in triangles:
        out += struct.pack("<12fH", 0.0, 0.0, 0.0, *a, *b, *c, 0)
    return bytes(out)


def write_design(workspace: Path, name: str, scad: str = "cube(10);\n", stl_bytes: bytes | None = None):
    design_dir = workspace / name
    exports = design_dir / "exports"
    exports.mkdir(parents=True, exist_ok=True)
    (design_dir / f"{name}.scad").write_text(scad, encoding="utf-8")
    if stl_bytes is not None:
        (exports / f"{name}.stl").write_bytes(stl_bytes)
    return design_dir


def test_validate_design_name_accepts_and_rejects(ds):
    for good in ("test-cube", "A1.foo_bar", "x", "a" * 64):
        assert ds.validate_design_name(good) == good
    for bad in ("", "..", "a..b", "a/b", "a\\b", "a\x00b", ".hidden", "-x", "_x", "a" * 65, "a b"):
        with pytest.raises(ds.DesignStoreError) as excinfo:
            ds.validate_design_name(bad)
        assert excinfo.value.status == 400
        assert excinfo.value.code == "invalid_name"


def test_workspace_root_env_or_default(ds, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENSCAD_MCP_WORKSPACE", str(tmp_path / "custom"))
    assert ds.workspace_root() == tmp_path / "custom"
    monkeypatch.setenv("OPENSCAD_MCP_WORKSPACE", "   ")
    assert ds.workspace_root() == Path.home() / "openscad-designs"


def test_analyze_stl_binary_cube_metrics(ds):
    data = make_binary_stl(cube_triangles(2, 3, 4))
    metrics = ds.analyze_stl(data)
    assert metrics["bbox"]["min"] == [0.0, 0.0, 0.0]
    assert metrics["bbox"]["max"] == [2.0, 3.0, 4.0]
    assert metrics["bbox"]["size"] == [2.0, 3.0, 4.0]
    assert metrics["triangles"] == 12
    assert metrics["watertight"] is True
    assert metrics["volume"] == pytest.approx(24.0, rel=1e-5)


def test_analyze_stl_ascii_matches_binary(ds):
    triangles = cube_triangles(5, 6, 7)
    binary = ds.analyze_stl(make_binary_stl(triangles))
    ascii_metrics = ds.analyze_stl(make_ascii_stl(triangles))
    assert ascii_metrics["bbox"] == binary["bbox"]
    assert ascii_metrics["triangles"] == 12
    assert ascii_metrics["watertight"] is True
    assert ascii_metrics["volume"] == pytest.approx(210.0, rel=1e-5)


def test_analyze_stl_open_mesh_not_watertight(ds):
    triangles = cube_triangles(1, 1, 1)[:-2]  # remove one face (2 triangles)
    metrics = ds.analyze_stl(make_ascii_stl(triangles))
    assert metrics["triangles"] == 10
    assert metrics["watertight"] is False
    single = ds.analyze_stl(make_ascii_stl([((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0))]))
    assert single["triangles"] == 1
    assert single["watertight"] is False


def test_analyze_stl_invalid_and_empty(ds):
    for data in (b"", b"not an stl", b"solid x\nendsolid x\n"):
        with pytest.raises(ValueError):
            ds.analyze_stl(data)


def test_list_designs_missing_workspace_falls_back_to_bundled(ds, workspace_env, monkeypatch):
    monkeypatch.setenv("OPENSCAD_PATH", str(workspace_env.parent / "missing-openscad"))
    result = ds.list_designs()
    assert result["ok"] is True
    assert result["workspace_empty"] is True
    assert result["has_openscad"] is False
    names = [d["name"] for d in result["designs"]]
    assert names == ["test-cube"]
    entry = result["designs"][0]
    assert entry["readonly"] is True
    assert entry["source"] == "bundled"
    assert entry["has_scad"] is True
    assert entry["has_model"] is True


def test_list_designs_empty_workspace_dir_falls_back(ds, workspace_env):
    workspace_env.mkdir(parents=True)
    result = ds.list_designs()
    assert result["workspace_empty"] is True
    assert [d["source"] for d in result["designs"]] == ["bundled"]


def test_list_designs_workspace_and_include_examples(ds, workspace_env):
    write_design(workspace_env, "funnel", stl_bytes=make_ascii_stl(cube_triangles(1, 1, 1)))
    plain = ds.list_designs()
    assert plain["workspace_empty"] is False
    assert [d["name"] for d in plain["designs"]] == ["funnel"]
    funnel = plain["designs"][0]
    assert funnel["readonly"] is False
    assert funnel["source"] == "workspace"
    assert funnel["has_scad"] is True
    assert funnel["has_model"] is True

    with_examples = ds.list_designs(include_examples=True)
    assert [d["name"] for d in with_examples["designs"]] == ["funnel", "test-cube"]
    assert with_examples["designs"][1]["readonly"] is True


def test_list_designs_does_not_duplicate_workspace_test_cube(ds, workspace_env):
    write_design(workspace_env, "test-cube", stl_bytes=make_ascii_stl(cube_triangles(1, 1, 1)))
    result = ds.list_designs(include_examples=True)
    assert [d["name"] for d in result["designs"]] == ["test-cube"]
    assert result["designs"][0]["readonly"] is False


def test_copy_example_creates_workspace_design(ds, workspace_env):
    result = ds.copy_example("test-cube")
    assert result["ok"] is True
    assert result["readonly"] is False
    design_dir = workspace_env / "test-cube"
    assert (design_dir / "test-cube.scad").is_file()
    assert (design_dir / "exports" / "test-cube.stl").is_file()
    assert (design_dir / "test-cube.scad").read_bytes() == (ROOT / "examples" / "test-cube.scad").read_bytes()

    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.copy_example("test-cube")
    assert excinfo.value.status == 409
    assert excinfo.value.code == "design_exists"

    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.copy_example("nope")
    assert excinfo.value.status == 404
    assert excinfo.value.code == "unknown_example"

    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.copy_example("../evil")
    assert excinfo.value.status == 400


def test_resolve_model_prefers_newest_export_and_falls_back(ds, workspace_env):
    design_dir = write_design(workspace_env, "multi")
    exports = design_dir / "exports"
    old = exports / "old.stl"
    new = exports / "new.stl"
    old.write_bytes(make_ascii_stl(cube_triangles(1, 1, 1)))
    new.write_bytes(make_ascii_stl(cube_triangles(2, 2, 2)))
    os.utime(old, (1_000_000_000, 1_000_000_000))
    os.utime(new, (1_000_000_100, 1_000_000_100))
    info = ds.resolve_model("multi")
    assert info["filename"] == "new.stl"
    assert info["readonly"] is False
    assert info["metrics"]["bbox"]["size"] == [2.0, 2.0, 2.0]
    assert info["etag"].startswith('"')
    assert info["last_modified"].endswith("GMT")
    assert info["mtime_ms"] == 1_000_000_100_000

    # Fallback to <design>/<design>.stl when exports/ has no STL.
    fallback = design_dir / "multi.stl"
    fallback.write_bytes(make_ascii_stl(cube_triangles(3, 3, 3)))
    for entry in exports.iterdir():
        entry.unlink()
    info = ds.resolve_model("multi")
    assert info["filename"] == "multi.stl"
    assert info["metrics"]["bbox"]["size"] == [3.0, 3.0, 3.0]


def test_resolve_model_bundled_readonly_and_missing(ds, workspace_env):
    info = ds.resolve_model("test-cube")
    assert info["readonly"] is True
    assert info["source"] == "bundled"
    assert info["filename"] == "test-cube.stl"
    assert info["metrics"]["watertight"] is True
    assert info["metrics"]["bbox"]["size"] == [20.0, 20.0, 15.0]

    write_design(workspace_env, "empty", scad="cube(1);\n")
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.resolve_model("empty")
    assert excinfo.value.status == 404
    assert excinfo.value.code == "no_model"

    meta = ds.model_meta("empty")
    assert meta["has_model"] is False
    assert meta["etag"] is None
    assert meta["size"] == 0
    assert meta["filename"] is None
    assert meta["scad_mtime_ms"] is not None


def test_model_meta_and_model_json(ds, workspace_env):
    stl = make_ascii_stl(cube_triangles(2, 3, 4))
    write_design(workspace_env, "part", stl_bytes=stl)
    meta = ds.model_meta("part")
    assert meta["ok"] is True
    assert meta["has_model"] is True
    assert meta["readonly"] is False
    assert meta["size"] == len(stl)
    assert meta["filename"] == "part.stl"
    assert meta["etag"]
    payload = ds.model_json("part")
    assert payload["ok"] is True
    assert payload["etag"] == meta["etag"]
    assert payload["metrics"]["triangles"] == 12
    assert payload["bbox"]["size"] == [2.0, 3.0, 4.0]
    assert payload["volume"] == pytest.approx(24.0, rel=1e-5)
    assert payload["watertight"] is True
    assert base64.b64decode(payload["stl_base64"]) == stl


def test_model_json_too_large(ds, workspace_env, monkeypatch):
    write_design(workspace_env, "part", stl_bytes=make_ascii_stl(cube_triangles(1, 1, 1)))
    monkeypatch.setattr(ds, "MAX_JSON_MODEL_BYTES", 10)
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.model_json("part")
    assert excinfo.value.status == 413
    assert excinfo.value.code == "model_too_large"


def test_symlink_escape_rejected(ds, workspace_env, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.scad").write_text("cube(1);\n", encoding="utf-8")
    workspace_env.mkdir(parents=True)
    link = workspace_env / "evil"
    link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.resolve_model("evil")
    assert excinfo.value.status == 400
    assert excinfo.value.code == "invalid_name"
    with pytest.raises(ds.DesignStoreError):
        ds.get_design_info("evil")

    # A symlinked export file pointing outside is also rejected.
    design_dir = write_design(workspace_env, "good", scad="cube(1);\n")
    (design_dir / "exports").rmdir()
    (design_dir / "exports").symlink_to(outside, target_is_directory=True)
    (outside / "good.stl").write_bytes(make_ascii_stl(cube_triangles(1, 1, 1)))
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.resolve_model("good")
    assert excinfo.value.status == 400


# ── M2: OpenSCAD runner, render, save, source ──────────────────────────────


def write_fake_openscad(tmp_path: Path, mode: str) -> Path:
    script = tmp_path / f"fake-openscad-{mode}.py"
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


def test_missing_openscad_returns_503(ds, workspace_env, monkeypatch):
    monkeypatch.setenv("OPENSCAD_PATH", str(workspace_env.parent / "no-such-openscad"))
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.render_preview("test-cube", {"width": 30})
    assert excinfo.value.status == 503
    assert excinfo.value.code == "openscad_not_found"
    assert "OPENSCAD_PATH" in excinfo.value.message


def test_render_preview_with_fake_cli_and_preview_route_token(ds, workspace_env, tmp_path, monkeypatch):
    script = write_fake_openscad(tmp_path, "ok")
    monkeypatch.setenv("OPENSCAD_PATH", str(script))
    result = ds.render_preview("test-cube", {"width": 30})
    assert result["ok"] is True
    assert result["backend"] == "manifold"
    assert result["triangles"] == 20
    assert result["watertight"] is True
    assert result["bbox"]["size"] == [20.0, 20.0, 15.0]
    assert base64.b64decode(result["stl_base64"]) == (ROOT / "examples" / "test-cube.stl").read_bytes()
    token = result["stl_url"].rsplit("/", 1)[-1]
    assert len(token) == 32
    assert ds.read_preview(token) == base64.b64decode(result["stl_base64"])
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.read_preview("../bad")
    assert excinfo.value.status == 400
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.read_preview("0" * 32)
    assert excinfo.value.status == 404


def test_render_timeout_returns_504_and_releases_lock(ds, workspace_env, tmp_path, monkeypatch):
    slow = write_fake_openscad(tmp_path, "sleep")
    ok = write_fake_openscad(tmp_path, "ok")
    monkeypatch.setenv("OPENSCAD_PATH", str(slow))
    monkeypatch.setenv("OPENSCAD_RENDER_TIMEOUT", "0.25")
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.render_preview("test-cube", {})
    assert excinfo.value.status == 504
    assert excinfo.value.code == "render_timeout"

    monkeypatch.setenv("OPENSCAD_PATH", str(ok))
    result = ds.render_preview("test-cube", {})
    assert result["ok"] is True


def test_save_source_fake_syntax_error_preserves_previous_stl(ds, examples_workspace, tmp_path, monkeypatch):
    design_dir = examples_workspace / "test-cube"
    exports_stl = design_dir / "exports" / "test-cube.stl"
    original_stl = exports_stl.read_bytes()
    original_scad = (design_dir / "test-cube.scad").read_text(encoding="utf-8")

    script = write_fake_openscad(tmp_path, "fail")
    monkeypatch.setenv("OPENSCAD_PATH", str(script))
    bad_source = original_scad.replace("width = 20;", "width = 99;") + "\ncube([; // broken\n"
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.save_source("test-cube", bad_source)
    exc = excinfo.value
    assert exc.status == 422
    assert exc.code == "render_failed"
    assert exc.extra.get("scad_saved") is True
    assert "syntax error" in exc.message.lower()
    assert isinstance(exc.extra.get("params"), list)
    # The source was saved, but the previous valid export is untouched.
    assert (design_dir / "test-cube.scad").read_text(encoding="utf-8") == bad_source
    assert exports_stl.read_bytes() == original_stl


def test_save_and_source_validation_and_readonly(ds, workspace_env):
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.save_design("test-cube", {"width": 10})
    assert excinfo.value.status == 400
    assert excinfo.value.code == "readonly_design"
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.save_source("test-cube", "cube(1);\n")
    assert excinfo.value.status == 400
    assert excinfo.value.code == "readonly_design"

    write_design(workspace_env, "part", scad="width = 10;\ncube(width);\n")
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.save_source("part", "cube(1);\x00broken")
    assert excinfo.value.status == 400
    assert excinfo.value.code == "invalid_source"
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.save_source("part", "x" * (512 * 1024 + 1))
    assert excinfo.value.status == 413
    assert excinfo.value.code == "source_too_large"
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.render_preview("part", {"bad key": 1})
    assert excinfo.value.status == 400
    assert excinfo.value.code == "invalid_params"


def test_per_design_lock_serializes_concurrent_renders(ds, workspace_env, monkeypatch):
    class BlockingRunner:
        def __init__(self):
            self.guard = threading.Lock()
            self.active = 0
            self.max_active = 0
            self.gate = threading.Event()
            self.entered = threading.Event()

        def render_file(self, scad_path, out_stl, params=None):
            with self.guard:
                self.active += 1
                self.max_active = max(self.max_active, self.active)
                self.entered.set()
            self.gate.wait(3)
            shutil.copyfile(ROOT / "examples" / "test-cube.stl", out_stl)
            with self.guard:
                self.active -= 1
            return {"elapsed_ms": 1, "backend": "manifold"}

    runner = BlockingRunner()
    monkeypatch.setattr(ds, "get_runner", lambda: runner)
    results = []
    errors = []

    def worker():
        try:
            results.append(ds.render_preview("test-cube", {"width": 21}))
        except Exception as exc:  # pragma: no cover - surfaced in assertion
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    assert runner.entered.wait(2)
    time.sleep(0.25)
    assert runner.max_active == 1
    runner.gate.set()
    for thread in threads:
        thread.join(5)
        assert not thread.is_alive()
    assert not errors
    assert len(results) == 2
    assert runner.max_active == 1


def test_per_design_lock_released_after_error(ds, workspace_env, monkeypatch):
    class FlakyRunner:
        def __init__(self):
            self.calls = 0

        def render_file(self, scad_path, out_stl, params=None):
            self.calls += 1
            if self.calls == 1:
                raise ds.RenderFailedError("boom")
            shutil.copyfile(ROOT / "examples" / "test-cube.stl", out_stl)
            return {"elapsed_ms": 1, "backend": "default"}

    runner = FlakyRunner()
    monkeypatch.setattr(ds, "get_runner", lambda: runner)
    with pytest.raises(ds.DesignStoreError):
        ds.render_preview("test-cube", {})
    result = ds.render_preview("test-cube", {})
    assert result["ok"] is True
    assert runner.calls == 2


def test_rewrite_preserves_crlf_and_save_live_local_openscad(ds, workspace_env, monkeypatch):
    openscad = ds.resolve_openscad_binary()
    if not openscad:
        pytest.skip("local OpenSCAD CLI not available")
    monkeypatch.setenv("OPENSCAD_PATH", openscad)
    ds.copy_example("test-cube")
    design_dir = workspace_env / "test-cube"
    scad_path = design_dir / "test-cube.scad"
    # Keep CRLF line endings through a rewrite.
    scad_path.write_bytes(scad_path.read_bytes().replace(b"\n", b"\r\n"))
    preview = ds.render_preview("test-cube", {"width": 35, "height": 25})
    assert preview["ok"] is True
    assert preview["bbox"]["size"] == pytest.approx([35.0, 20.0, 25.0], abs=1e-4)
    # Preview is non-destructive.
    assert b"width = 20;" in scad_path.read_bytes()
    assert ds.resolve_model("test-cube")["metrics"]["bbox"]["size"] == pytest.approx(
        [20.0, 20.0, 15.0], abs=1e-4
    )

    saved = ds.save_design("test-cube", {"width": 30, "height": 22})
    assert saved["ok"] is True
    assert saved["bbox"]["size"] == pytest.approx([30.0, 20.0, 22.0], abs=1e-4)
    assert saved["watertight"] is True
    scad_bytes = scad_path.read_bytes()
    assert b"width = 30;" in scad_bytes
    assert b"height = 22;" in scad_bytes
    assert b"\r\n" in scad_bytes
    assert b"/* [Dimensions] */" in scad_bytes
    assert b"// @param min=5 max=100 step=1 unit=mm" in scad_bytes
    assert saved["model_meta"]["has_model"] is True

    saved_source = ds.save_source("test-cube", saved["scad"].replace("width = 30;", "width = 42;"))
    assert saved_source["bbox"]["size"] == pytest.approx([42.0, 20.0, 22.0], abs=1e-4)
    parsed = {p["name"]: p for p in saved_source["params"]}
    assert parsed["width"]["value"] == 42
    assert parsed["height"]["value"] == 22


# ── M3: pin notes ───────────────────────────────────────────────────────────


def test_notes_bundled_readonly_and_workspace_crud(ds, workspace_env):
    bundled = ds.get_notes("test-cube")
    assert bundled == {"ok": True, "design": "test-cube", "readonly": True, "notes": []}
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.add_note("test-cube", {"point": [0, 0, 0], "text": "hi"})
    assert excinfo.value.status == 400
    assert excinfo.value.code == "readonly_design"
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.delete_note("test-cube", "abc123")
    assert excinfo.value.status == 400
    assert excinfo.value.code == "readonly_design"

    write_design(workspace_env, "part")
    empty = ds.get_notes("part")
    assert empty == {"ok": True, "design": "part", "readonly": False, "notes": []}
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.get_notes("missing-design")
    assert excinfo.value.status == 404
    assert excinfo.value.code == "design_not_found"

    added = ds.add_note(
        "part",
        {"point": [1.23456, -2.5, 3], "text": "  edge digs into basket  "},
    )
    assert added["ok"] is True
    assert added["design"] == "part"
    note = added["note"]
    assert re.fullmatch(r"[0-9a-f]{12}", note["id"])
    assert note["point"] == [1.235, -2.5, 3.0]
    assert note["text"] == "edge digs into basket"
    assert note["author"] == "user"
    assert note["created"].endswith("Z")
    assert added["notes"] == [note]

    notes_file = workspace_env / "part" / "notes.json"
    assert notes_file.is_file()
    assert json.loads(notes_file.read_text(encoding="utf-8")) == [note]

    second = ds.add_note("part", {"point": [0, 0.5, 2], "text": "second", "author": "fares"})
    assert second["note"]["author"] == "fares"
    assert len(second["notes"]) == 2
    assert ds.get_notes("part")["notes"] == second["notes"]

    deleted = ds.delete_note("part", note["id"])
    assert deleted["ok"] is True
    assert deleted["deleted"] == note["id"]
    assert [item["id"] for item in deleted["notes"]] == [second["note"]["id"]]
    assert ds.get_notes("part")["notes"] == deleted["notes"]

    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.delete_note("part", note["id"])
    assert excinfo.value.status == 404
    assert excinfo.value.code == "note_not_found"


def test_notes_validation_and_corrupt_file(ds, workspace_env):
    write_design(workspace_env, "part")
    bad_points = [
        [1, 2],
        [1, 2, 3, 4],
        [1, True, 3],
        [1, float("nan"), 3],
        [1, float("inf"), 3],
        [1, float("-inf"), 3],
        "1,2,3",
        {"x": 1, "y": 2, "z": 3},
        [1, "2", 3],
    ]
    for point in bad_points:
        with pytest.raises(ds.DesignStoreError) as excinfo:
            ds.add_note("part", {"point": point, "text": "ok"})
        assert excinfo.value.status == 400
        assert excinfo.value.code == "invalid_note"

    for payload in (
        None,
        [],
        {"point": [1, 2, 3], "text": ""},
        {"point": [1, 2, 3], "text": "   "},
        {"point": [1, 2, 3], "text": 42},
        {"point": [1, 2, 3], "text": "x" * 2001},
        {"point": [1, 2, 3], "text": "ok", "author": 7},
        {"point": [1, 2, 3], "text": "ok", "author": "a" * 65},
    ):
        with pytest.raises(ds.DesignStoreError) as excinfo:
            ds.add_note("part", payload)
        assert excinfo.value.status == 400
        assert excinfo.value.code == "invalid_note"

    for note_id in ("", "../x", "a/b", "bad id", "a" * 65, "x.y"):
        with pytest.raises(ds.DesignStoreError) as excinfo:
            ds.delete_note("part", note_id)
        assert excinfo.value.status == 400
        assert excinfo.value.code == "invalid_note_id"

    notes_file = workspace_env / "part" / "notes.json"
    notes_file.write_text("", encoding="utf-8")
    assert ds.get_notes("part")["notes"] == []
    notes_file.write_text("   \n", encoding="utf-8")
    assert ds.get_notes("part")["notes"] == []
    notes_file.write_text("{not json", encoding="utf-8")
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.get_notes("part")
    assert excinfo.value.status == 422
    assert excinfo.value.code == "invalid_notes"
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.add_note("part", {"point": [0, 0, 0], "text": "ok"})
    assert excinfo.value.status == 422
    notes_file.write_text('{"not": "a list"}', encoding="utf-8")
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.get_notes("part")
    assert excinfo.value.status == 422


def test_notes_survive_render_preview_and_save(ds, workspace_env, tmp_path, monkeypatch):
    write_design(
        workspace_env,
        "part",
        scad="width = 10;\ncube(width);\n",
        stl_bytes=(ROOT / "examples" / "test-cube.stl").read_bytes(),
    )
    added = ds.add_note("part", {"point": [5.5, -2.25, 1], "text": "keep me"})
    note = added["note"]
    script = write_fake_openscad(tmp_path, "ok")
    monkeypatch.setenv("OPENSCAD_PATH", str(script))
    preview = ds.render_preview("part", {"width": 20})
    assert preview["ok"] is True
    assert ds.get_notes("part")["notes"] == [note]
    saved = ds.save_design("part", {"width": 12})
    assert saved["ok"] is True
    assert ds.get_notes("part")["notes"] == [note]
    assert (
        json.loads((workspace_env / "part" / "notes.json").read_text(encoding="utf-8")) == [note]
    )


def test_notes_path_escape_rejected(ds, workspace_env, tmp_path):
    design_dir = write_design(workspace_env, "part")
    outside = tmp_path / "outside-notes.json"
    outside.write_text("[]", encoding="utf-8")
    (design_dir / "notes.json").symlink_to(outside)
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.get_notes("part")
    assert excinfo.value.status == 400
    assert excinfo.value.code == "invalid_name"


def test_list_designs_skips_inner_symlink_escape(ds, workspace_env, tmp_path):
    write_design(workspace_env, "good", scad="w = 10;\ncube(w);\n")
    bad_dir = workspace_env / "escaped"
    bad_dir.mkdir()
    outside = tmp_path / "secret.scad"
    outside.write_text("cube(1);\n", encoding="utf-8")
    (bad_dir / "escaped.scad").symlink_to(outside)
    result = ds.list_designs()
    assert [item["name"] for item in result["designs"]] == ["good"]


def test_json_model_size_cap_enforced_across_render_auto_render_and_save(
    ds, workspace_env, tmp_path, monkeypatch
):
    write_design(
        workspace_env,
        "bigpart",
        scad="width = 10;\ncube(width);\n",
    )
    script = write_fake_openscad(tmp_path, "ok")
    monkeypatch.setenv("OPENSCAD_PATH", str(script))
    monkeypatch.setattr(ds, "MAX_JSON_MODEL_BYTES", 64)

    with pytest.raises(ds.DesignStoreError) as preview_exc:
        ds.render_preview("bigpart", {"width": 12})
    assert preview_exc.value.status == 413
    assert preview_exc.value.code == "model_too_large"

    with pytest.raises(ds.DesignStoreError) as auto_exc:
        ds.model_json("bigpart", auto_render=True)
    assert auto_exc.value.status == 413
    assert auto_exc.value.code == "model_too_large"

    with pytest.raises(ds.DesignStoreError) as save_exc:
        ds.save_design("bigpart", {"width": 14})
    assert save_exc.value.status == 413
    assert save_exc.value.code == "model_too_large"
    assert save_exc.value.extra.get("scad_saved") is True

    with pytest.raises(ds.DesignStoreError) as source_exc:
        ds.save_source("bigpart", "width = 16;\ncube(width);\n")
    assert source_exc.value.status == 413
    assert source_exc.value.code == "model_too_large"
    assert source_exc.value.extra.get("scad_saved") is True


def test_param_override_caps_and_private_render_dir(ds, workspace_env, tmp_path, monkeypatch):
    import stat

    write_design(workspace_env, "part", scad="width = 10;\ncube(width);\n")
    script = write_fake_openscad(tmp_path, "ok")
    monkeypatch.setenv("OPENSCAD_PATH", str(script))

    too_many = {f"p{i}": i for i in range(ds.MAX_PARAM_OVERRIDES + 1)}
    with pytest.raises(ds.DesignStoreError) as many_exc:
        ds.render_preview("part", too_many)
    assert many_exc.value.status == 413
    assert many_exc.value.code == "params_too_large"

    with pytest.raises(ds.DesignStoreError) as long_exc:
        ds.render_preview("part", {"label": "x" * (ds.MAX_PARAM_STRING_CHARS + 1)})
    assert long_exc.value.status == 413
    assert long_exc.value.code == "params_too_large"

    render_dir = ds._render_dir()
    assert render_dir.is_dir()
    assert not render_dir.is_symlink()
    assert stat.S_IMODE(render_dir.stat().st_mode) == 0o700


# ── M4: default printer and design version history ──────────────────────────


def test_default_printer_env_normalization_and_listing(ds, workspace_env, monkeypatch):
    monkeypatch.delenv("BAMBU_MODEL", raising=False)
    assert ds.default_printer() == "a1-p1s-x1c"
    cases = {
        "A1 mini": "a1-mini",
        "a1_mini": "a1-mini",
        "A1MINI": "a1-mini",
        "mini": "a1-mini",
        "h2d": "h2d",
        "H2-D": "h2d",
        "a1": "a1-p1s-x1c",
        "p1s": "a1-p1s-x1c",
        "x1c": "a1-p1s-x1c",
        "none": "a1-p1s-x1c",
        "": "a1-p1s-x1c",
    }
    for raw, expected in cases.items():
        monkeypatch.setenv("BAMBU_MODEL", raw)
        assert ds.default_printer() == expected, raw
    monkeypatch.setenv("BAMBU_MODEL", "A1 mini")
    result = ds.list_designs()
    assert result["default_printer"] == "a1-mini"


def test_validate_version_id_accepts_and_rejects(ds):
    for good in ("0001", "v1.2_3-A", "a" * 64, "1"):
        assert ds.validate_version_id(good) == good
    for bad in (
        "",
        "..",
        "a..b",
        "a/b",
        "a\\b",
        "a\x00b",
        ".hidden",
        "-x",
        "_x",
        "a b",
        "a" * 65,
        None,
        1,
    ):
        with pytest.raises(ds.DesignStoreError) as excinfo:
            ds.validate_version_id(bad)
        assert excinfo.value.status == 400
        assert excinfo.value.code == "invalid_version"


def test_list_versions_bundled_empty_and_missing(ds, workspace_env):
    bundled = ds.list_versions("test-cube")
    assert bundled == {
        "ok": True,
        "design": "test-cube",
        "readonly": True,
        "current_version": None,
        "versions": [],
    }
    write_design(workspace_env, "part")
    empty = ds.list_versions("part")
    assert empty == {
        "ok": True,
        "design": "part",
        "readonly": False,
        "current_version": None,
        "versions": [],
    }
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.list_versions("missing")
    assert excinfo.value.status == 404
    assert excinfo.value.code == "design_not_found"
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.list_versions("bad..name")
    assert excinfo.value.status == 400
    assert excinfo.value.code == "invalid_name"


def test_list_versions_reads_metadata_current_version_and_sorting(ds, workspace_env, tmp_path):
    design_dir = write_design(workspace_env, "part")
    versions_dir = design_dir / "versions"
    versions_dir.mkdir()
    (design_dir / "design.json").write_text(
        json.dumps({"version": 2, "keep": "yes"}), encoding="utf-8"
    )

    (versions_dir / "0001.scad").write_text("cube(1);\n", encoding="utf-8")
    (versions_dir / "0001.json").write_text(
        json.dumps(
            {
                "version": 1,
                "timestamp": "2026-01-01T00:00:00Z",
                "source": "viewer-save",
                "note": "first",
            }
        ),
        encoding="utf-8",
    )
    (versions_dir / "0002.scad").write_text("cube(2);\n", encoding="utf-8")
    (versions_dir / "0002.json").write_text(
        json.dumps(
            {
                "version": 2,
                "created": "2026-01-02T00:00:00Z",
                "source": "viewer-backup",
                "message": "second",
            }
        ),
        encoding="utf-8",
    )
    (versions_dir / "0003.scad").write_text("cube(3);\n", encoding="utf-8")
    alpha = versions_dir / "alpha.scad"
    alpha.write_text("cube(4);\n", encoding="utf-8")
    (versions_dir / "alpha.json").write_text(
        json.dumps({"notes": "alpha note"}), encoding="utf-8"
    )
    beta = versions_dir / "beta.scad"
    beta.write_text("cube(5);\n", encoding="utf-8")
    os.utime(alpha, (2_000_000_000, 2_000_000_000))
    os.utime(beta, (2_000_000_100, 2_000_000_100))

    # Corrupt metadata is tolerated defensively.
    (versions_dir / "0003.json").write_text("{not json", encoding="utf-8")
    # Non-.scad and hidden files are ignored, and escaping symlinks are skipped.
    (versions_dir / "README.txt").write_text("ignore", encoding="utf-8")
    (versions_dir / ".hidden.scad").write_text("cube(0);\n", encoding="utf-8")
    outside = tmp_path / "outside.scad"
    outside.write_text("cube(99);\n", encoding="utf-8")
    (versions_dir / "evil.scad").symlink_to(outside)

    result = ds.list_versions("part")
    assert result["ok"] is True
    assert result["readonly"] is False
    assert result["current_version"] == 2
    assert [entry["id"] for entry in result["versions"]] == [
        "0003",
        "0002",
        "0001",
        "beta",
        "alpha",
    ]
    by_id = {entry["id"]: entry for entry in result["versions"]}
    assert by_id["0001"] == {
        "id": "0001",
        "label": "v0001",
        "filename": "0001.scad",
        "mtime_ms": by_id["0001"]["mtime_ms"],
        "size": len("cube(1);\n"),
        "timestamp": "2026-01-01T00:00:00Z",
        "source": "viewer-save",
        "note": "first",
    }
    assert by_id["0002"]["timestamp"] == "2026-01-02T00:00:00Z"
    assert by_id["0002"]["source"] == "viewer-backup"
    assert by_id["0002"]["note"] == "second"
    assert by_id["0003"]["timestamp"] is None
    assert by_id["0003"]["source"] is None
    assert by_id["0003"]["note"] is None
    assert by_id["alpha"]["note"] == "alpha note"
    assert by_id["beta"]["note"] is None
    assert by_id["beta"]["mtime_ms"] > by_id["alpha"]["mtime_ms"]

    # currentVersion key and corrupt design.json defensively handled.
    (design_dir / "design.json").write_text(
        json.dumps({"currentVersion": "0001"}), encoding="utf-8"
    )
    assert ds.list_versions("part")["current_version"] == "0001"
    (design_dir / "design.json").write_text("{broken", encoding="utf-8")
    assert ds.list_versions("part")["current_version"] is None


def test_snapshot_helper_dedupes_and_updates_design_json(ds, workspace_env):
    design_dir = write_design(workspace_env, "part")
    versions_dir = design_dir / "versions"
    versions_dir.mkdir()
    (design_dir / "design.json").write_text(
        json.dumps({"version": 0, "keep": True}), encoding="utf-8"
    )
    ctx = ds._design_context("part")
    lock = ds._design_lock("part", ctx["root"])
    with lock:
        first = ds._snapshot_current_version_if_needed(
            ctx, "cube(1);\n", source_tag="viewer-save", note="snap one"
        )
        assert first is not None
        assert first["id"] == "0001"
        assert (versions_dir / "0001.scad").read_text(encoding="utf-8") == "cube(1);\n"
        meta = json.loads((versions_dir / "0001.json").read_text(encoding="utf-8"))
        assert meta["version"] == 1
        assert meta["source"] == "viewer-save"
        assert meta["note"] == "snap one"
        assert meta["timestamp"].endswith("Z")
        design_meta = json.loads((design_dir / "design.json").read_text(encoding="utf-8"))
        assert design_meta == {"version": 1, "keep": True}

        skipped = ds._snapshot_current_version_if_needed(
            ctx, "cube(1);\n", source_tag="viewer-save", note="duplicate"
        )
        assert skipped is None
        assert sorted(p.name for p in versions_dir.glob("*.scad")) == ["0001.scad"]

        second = ds._snapshot_current_version_if_needed(
            ctx, "cube(2);\n", source_tag="viewer-backup", note="snap two"
        )
        assert second["id"] == "0002"
        design_meta = json.loads((design_dir / "design.json").read_text(encoding="utf-8"))
        assert design_meta == {"version": 2, "keep": True}

    # currentVersion key is preserved/updated, and corrupt design.json is untouched.
    (design_dir / "design.json").write_text(
        json.dumps({"currentVersion": 0, "other": "x"}), encoding="utf-8"
    )
    with lock:
        third = ds._snapshot_current_version_if_needed(
            ctx, "cube(3);\n", source_tag="viewer-save", note="snap three"
        )
    assert third["id"] == "0003"
    assert json.loads((design_dir / "design.json").read_text(encoding="utf-8")) == {
        "currentVersion": 3,
        "other": "x",
    }
    (design_dir / "design.json").write_text("{broken", encoding="utf-8")
    with lock:
        fourth = ds._snapshot_current_version_if_needed(
            ctx, "cube(4);\n", source_tag="viewer-save", note="snap four"
        )
    assert fourth["id"] == "0004"
    assert (design_dir / "design.json").read_text(encoding="utf-8") == "{broken"


def test_save_design_and_source_snapshot_only_when_versions_dir_exists(
    ds, workspace_env, tmp_path, monkeypatch
):
    script = write_fake_openscad(tmp_path, "ok")
    monkeypatch.setenv("OPENSCAD_PATH", str(script))

    # No versions/ directory -> no snapshot directory created.
    write_design(workspace_env, "plain", scad="width = 10;\ncube(width);\n")
    ds.save_source("plain", "width = 12;\ncube(width);\n")
    assert not (workspace_env / "plain" / "versions").exists()

    design_dir = write_design(workspace_env, "part", scad="width = 10;\ncube(width);\n")
    (design_dir / "versions").mkdir()
    saved = ds.save_design("part", {"width": 12})
    assert saved["ok"] is True
    versions_dir = design_dir / "versions"
    assert (versions_dir / "0001.scad").read_text(encoding="utf-8") == (
        "width = 10;\ncube(width);\n"
    )
    meta = json.loads((versions_dir / "0001.json").read_text(encoding="utf-8"))
    assert meta["source"] == "viewer-save"
    assert meta["note"] == "Auto-snapshot before viewer save"
    assert "width = 12;" in (design_dir / "part.scad").read_text(encoding="utf-8")

    ds.save_source("part", "width = 14;\ncube(width);\n")
    assert (versions_dir / "0002.scad").read_text(encoding="utf-8").startswith("width = 12;")
    meta2 = json.loads((versions_dir / "0002.json").read_text(encoding="utf-8"))
    assert meta2["version"] == 2
    assert meta2["source"] == "viewer-save"


def test_preview_version_renders_snapshot_without_touching_design(
    ds, workspace_env, tmp_path, monkeypatch
):
    design_dir = write_design(workspace_env, "part", scad="width = 10;\ncube(width);\n")
    versions_dir = design_dir / "versions"
    versions_dir.mkdir()
    (versions_dir / "0001.scad").write_text("width = 15;\ncube(width);\n", encoding="utf-8")
    (versions_dir / "0001.json").write_text("{broken", encoding="utf-8")
    script = write_fake_openscad(tmp_path, "ok")
    monkeypatch.setenv("OPENSCAD_PATH", str(script))

    result = ds.preview_version("part", "0001")
    assert result["ok"] is True
    assert result["design"] == "part"
    assert result["version"] == "0001"
    assert result["scad"] == "width = 15;\ncube(width);\n"
    assert {p["name"]: p["value"] for p in result["params"]}["width"] == 15
    assert base64.b64decode(result["stl_base64"]) == (ROOT / "examples" / "test-cube.stl").read_bytes()
    assert result["stl_url"].startswith("/api/plugins/3d-studio/renders/")
    assert result["elapsed_ms"] >= 0
    assert result["backend"] == "manifold"
    token = result["stl_url"].rsplit("/", 1)[-1]
    assert ds.read_preview(token) == base64.b64decode(result["stl_base64"])
    # The live design is untouched.
    assert (design_dir / "part.scad").read_text(encoding="utf-8") == "width = 10;\ncube(width);\n"

    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.preview_version("part", "9999")
    assert excinfo.value.status == 404
    assert excinfo.value.code == "version_not_found"
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.preview_version("part", "../0001")
    assert excinfo.value.status == 400
    assert excinfo.value.code == "invalid_version"
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.preview_version("test-cube", "0001")
    assert excinfo.value.status == 404
    assert excinfo.value.code == "version_not_found"


def test_restore_version_backs_up_restores_and_returns_versions(
    ds, workspace_env, tmp_path, monkeypatch
):
    design_dir = write_design(workspace_env, "part", scad="width = 10;\ncube(width);\n")
    versions_dir = design_dir / "versions"
    versions_dir.mkdir()
    (versions_dir / "0001.scad").write_text("width = 20;\ncube(width);\n", encoding="utf-8")
    (versions_dir / "0001.json").write_text(
        json.dumps({"version": 1, "source": "viewer-save", "note": "target"}),
        encoding="utf-8",
    )
    (design_dir / "design.json").write_text(
        json.dumps({"version": 1, "keep": "ok"}), encoding="utf-8"
    )
    script = write_fake_openscad(tmp_path, "ok")
    monkeypatch.setenv("OPENSCAD_PATH", str(script))

    restored = ds.restore_version("part", "0001")
    assert restored["ok"] is True
    assert restored["restored_version"] == "0001"
    assert restored["scad"] == "width = 20;\ncube(width);\n"
    assert {p["name"]: p["value"] for p in restored["params"]}["width"] == 20
    assert (design_dir / "part.scad").read_text(encoding="utf-8") == "width = 20;\ncube(width);\n"
    assert (design_dir / "exports" / "part.stl").is_file()
    assert base64.b64decode(restored["stl_base64"]) == (design_dir / "exports" / "part.stl").read_bytes()

    # Current source was backed up as the next numeric snapshot before restoring.
    assert (versions_dir / "0002.scad").read_text(encoding="utf-8") == (
        "width = 10;\ncube(width);\n"
    )
    backup_meta = json.loads((versions_dir / "0002.json").read_text(encoding="utf-8"))
    assert backup_meta["source"] == "viewer-backup"
    assert backup_meta["note"] == "Auto-backup before restoring 0001"
    assert [v["id"] for v in restored["versions"]] == ["0002", "0001"]
    design_meta = json.loads((design_dir / "design.json").read_text(encoding="utf-8"))
    assert design_meta == {"version": 2, "keep": "ok"}

    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.restore_version("part", "9999")
    assert excinfo.value.status == 404
    assert excinfo.value.code == "version_not_found"
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.restore_version("part", "bad/id")
    assert excinfo.value.status == 400
    assert excinfo.value.code == "invalid_version"
    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.restore_version("test-cube", "0001")
    assert excinfo.value.status == 400
    assert excinfo.value.code == "readonly_design"


def test_restore_version_render_failure_preserves_last_valid_stl(
    ds, workspace_env, tmp_path, monkeypatch
):
    original_stl = (ROOT / "examples" / "test-cube.stl").read_bytes()
    design_dir = write_design(
        workspace_env, "part", scad="width = 10;\ncube(width);\n", stl_bytes=original_stl
    )
    versions_dir = design_dir / "versions"
    versions_dir.mkdir()
    (versions_dir / "0001.scad").write_text("cube([; // broken\n", encoding="utf-8")
    script = write_fake_openscad(tmp_path, "fail")
    monkeypatch.setenv("OPENSCAD_PATH", str(script))

    with pytest.raises(ds.DesignStoreError) as excinfo:
        ds.restore_version("part", "0001")
    exc = excinfo.value
    assert exc.status == 422
    assert exc.code == "render_failed"
    assert exc.extra.get("scad_saved") is True
    assert isinstance(exc.extra.get("params"), list)
    assert (design_dir / "part.scad").read_text(encoding="utf-8") == "cube([; // broken\n"
    assert (design_dir / "exports" / "part.stl").read_bytes() == original_stl
    # Backup snapshot of the pre-restore source still exists.
    assert (versions_dir / "0002.scad").read_text(encoding="utf-8") == (
        "width = 10;\ncube(width);\n"
    )


def test_list_versions_blocks_escaping_symlinks(ds, workspace_env, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    secret_json = outside / "secret.json"
    secret_json.write_text(
        json.dumps({"version": 99, "note": "secret-leak", "source": "external"}),
        encoding="utf-8",
    )
    outside_versions = outside / "versions"
    outside_versions.mkdir()
    (outside_versions / "0001.scad").write_text("cube(1);\n", encoding="utf-8")

    # Escaping versions/ symlink is ignored safely.
    escaped_design = write_design(workspace_env, "escaped-dir", scad="cube(1);\n")
    (escaped_design / "versions").symlink_to(outside_versions)
    data = ds.list_versions("escaped-dir")
    assert data["versions"] == []
    assert data["current_version"] is None

    # Escaping sibling metadata JSON and design.json symlinks are never followed.
    meta_design = write_design(workspace_env, "escaped-meta", scad="cube(1);\n")
    versions_dir = meta_design / "versions"
    versions_dir.mkdir()
    (versions_dir / "0001.scad").write_text("cube(1);\n", encoding="utf-8")
    (versions_dir / "0001.json").symlink_to(secret_json)
    (meta_design / "design.json").symlink_to(secret_json)
    meta_data = ds.list_versions("escaped-meta")
    assert meta_data["current_version"] is None
    assert len(meta_data["versions"]) == 1
    assert meta_data["versions"][0]["note"] is None
    assert meta_data["versions"][0]["source"] is None


def test_save_design_invalid_param_skips_snapshot_and_returns_refreshed_versions(
    ds, workspace_env, tmp_path, monkeypatch
):
    design_dir = write_design(workspace_env, "part", scad="width = 10;\ncube(width);\n")
    versions_dir = design_dir / "versions"
    versions_dir.mkdir()
    (versions_dir / "0001.scad").write_text("width = 5;\ncube(width);\n", encoding="utf-8")
    (design_dir / "design.json").write_text(
        json.dumps({"current_version": 5, "keep": True}), encoding="utf-8"
    )
    script = write_fake_openscad(tmp_path, "ok")
    monkeypatch.setenv("OPENSCAD_PATH", str(script))

    # Rewrite failure raises InvalidParamsError before snapshotting.
    def fail_rewrite(_source, _updates):
        raise ValueError("invalid rewrite value")

    with monkeypatch.context() as mp:
        mp.setattr(ds.scad_parser, "rewrite_parameters", fail_rewrite)
        with pytest.raises(ds.InvalidParamsError):
            ds.save_design("part", {"width": 18})
    assert sorted(p.name for p in versions_dir.iterdir()) == ["0001.scad"]
    assert json.loads((design_dir / "design.json").read_text(encoding="utf-8")) == {
        "current_version": 5,
        "keep": True,
    }

    saved = ds.save_design("part", {"width": 18})
    assert saved["ok"] is True
    assert [v["id"] for v in saved["versions"]] == ["0002", "0001"]
    assert saved["current_version"] == 6
    assert json.loads((design_dir / "design.json").read_text(encoding="utf-8")) == {
        "current_version": 6,
        "keep": True,
    }

    saved_src = ds.save_source("part", "width = 24;\ncube(width);\n")
    assert saved_src["ok"] is True
    assert [v["id"] for v in saved_src["versions"]] == ["0003", "0002", "0001"]
    assert saved_src["current_version"] == 7
