# Bambu Lab 3D Studio

Domain vocabulary for the Hermes Bambu Lab plugin, which pairs parametric OpenSCAD modeling and Bambu Lab LAN printing with an interactive 3D inspection surface inside Hermes Desktop.

## Language

**Workspace**:
The directory on the Hermes gateway host (`$OPENSCAD_MCP_WORKSPACE`, defaulting to `~/openscad-designs`) that holds all user-owned Designs.
_Avoid_: Project folder, repo root, data dir

**Design**:
A named OpenSCAD model inside the Workspace (`<workspace>/<name>/`), owning a primary `.scad` source file, exported meshes under `exports/`, and a sidecar `notes.json`.
_Avoid_: Model folder, project, part file

**Bundled Example**:
A read-only sample Design shipped inside the plugin (`examples/test-cube.scad`) shown as a fallback when the Workspace is empty, which can be copied into the Workspace to become a writable Design.
_Avoid_: Mock design, dummy file, sample

**Parameter**:
A top-level literal variable assignment in a Design's `.scad` source (number, boolean, string, or `$fn`) optionally annotated with range, step, unit, option, or section hints.
_Avoid_: Setting, knob, config field

**Preview Render**:
A non-destructive OpenSCAD render (`Apply`) invoked with `-D` Parameter overrides into temporary storage, leaving the Design's `.scad` source and `exports/` untouched.
_Avoid_: Draft export, quick build

**Saved Design**:
The committed on-disk state of a Design after `Save` rewrites matched top-level Parameter literals in `.scad` (preserving formatting and comments) and exports a fresh STL into `exports/`.
_Avoid_: Persisted model, final render

**Pin Note**:
A persistent model-space annotation (`point: [x, y, z]` in millimeters, text, timestamp, author) stored in a Design's `notes.json` that survives re-renders and can be sent into chat via Ask Hermes.
_Avoid_: Comment, marker, sticky note

**Tweak Request**:
The structured `[3D model tweak request]` block inserted into the Hermes chat composer summarizing the Design, changed Parameters (`new (was old)`), and Pin Notes with coordinates.
_Avoid_: Prompt snippet, feedback message

**Desktop Half**:
The plain-ESM Hermes Desktop UI extension (`desktop/plugin.js`) running on the user's workstation and communicating exclusively through the Hermes SDK.
_Avoid_: Frontend app, client plugin

**Gateway Half**:
The agent skills, MCP server wiring, and FastAPI backend (`dashboard/plugin_api.py`) running on the Hermes gateway host beside the Workspace and OpenSCAD CLI.
_Avoid_: Server plugin, sidecar
