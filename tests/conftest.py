"""Shared pytest fixtures for the Bambu Lab plugin tests."""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def workspace_env(tmp_path, monkeypatch):
    """Isolate every test's workspace from the real ~/openscad-designs."""
    workspace = tmp_path / "workspace"
    monkeypatch.setenv("OPENSCAD_MCP_WORKSPACE", str(workspace))
    return workspace


@pytest.fixture()
def examples_workspace(workspace_env):
    """Populate a workspace design from the bundled test-cube example without OpenSCAD."""
    workspace = workspace_env
    examples = ROOT / "examples"
    design_dir = workspace / "test-cube"
    exports = design_dir / "exports"
    exports.mkdir(parents=True, exist_ok=True)
    (design_dir / "test-cube.scad").write_bytes((examples / "test-cube.scad").read_bytes())
    (exports / "test-cube.stl").write_bytes((examples / "test-cube.stl").read_bytes())
    return workspace
