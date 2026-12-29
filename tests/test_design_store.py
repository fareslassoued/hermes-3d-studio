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
    name = "hermes_bambu_lab_design_store"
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
    openscad = Path("/home/far3s/.local/bin/openscad")
    if not openscad.is_file():
        pytest.skip("local OpenSCAD CLI not available")
    monkeypatch.setenv("OPENSCAD_PATH", str(openscad))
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
