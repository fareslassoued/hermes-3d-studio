---
name: 3d-printing
description: "Use when 3D-printing on a Bambu Lab: idea to part."
version: 0.2.0
license: MIT
---

# Bambu Lab 3D printing — idea → model → printed part

## When to use

The user wants to print something on a Bambu Lab printer (A1, A1 mini, P1S, X1C, …):
a functional part from a description ("a bracket for …", "a 54 mm dosing funnel"), a fix of
an existing model (scale/orient/repair), a status check, camera look, or a parameter tweak.
Covers the whole loop: **idea → OpenSCAD (MCP) → STL → slice → print → watch**.

## The toolchain this plugin gives you

| server | package | tools (after `mcp.reload`) |
|---|---|---|
| `bambu` | `bambu-printer-mcp` (npm) | `mcp__bambu__get_printer_status`, `camera_snapshot`, `set_light`, `list_printer_files`, `get_printer_filaments`, `print_3mf`, `start_print`, `set_temperature`, `set_fan_speed`, `pause_print`, `inspect_print_file`, STL ops (`scale_stl`, `rotate_stl`, `lay_flat`, `center_model`, `extend_stl_base`, `get_stl_info`), `slice_stl`, `slice_with_template`, `counterpart_setup_fields`, … |
| `openscad` | `openscad-mcp-v2` (npm + OpenSCAD binary) | `mcp__openscad__check_setup`, `create_design`, `update_design`, `set_parameters`, `render_views`, `analyze_design`, `measure_design`, `export_design`, `list_designs`, `get_design`, … |

Tools are usually hidden behind Hermes' tool-search deferral — find them with
`tool_search` ("bambu status", "openscad design") and call them via `tool_call`.

Prerequisites and credentials live in the environment (`~/.hermes/.env`), never in
`mcp.json`: `BAMBU_HOST`, `BAMBU_SERIAL`, `BAMBU_ACCESS_CODE`, `BAMBU_MODEL`, and
optionally `BAMBU_STUDIO_PATH`, `OPENSCAD_PATH`, `OPENSCAD_MCP_WORKSPACE`,
`OPENSCAD_MCP_PRINTERS`. **Walk the user through `references/setup.md` if anything
is missing — including the printer-side LAN-only mode switch — before guessing.**

## Hermes Desktop 3D pane & inline cards

When the user runs Hermes Desktop, the packaged **3D** pane (right sidebar) shows the
workspace design live:

- **Auto-refresh**: polls the design metadata (~2 s) and reloads the model, keeping the
  camera, when the `openscad` MCP writes a new `.scad`/STL to `OPENSCAD_MCP_WORKSPACE`.
  If the user has unsaved parameter/source edits, an "Updated on disk — Reload /
  Dismiss" banner appears instead of discarding them.
- **Live parameter tweaks & Presets**: merges native `openscad --export-format param` metadata (including `#RRGGBB` color pickers and Customizer ranges/options/sections) with lossless `.scad` spans. **Apply** runs a non-destructive Preview Render (superseding stale in-flight previews cleanly); **Save to .scad** rewrites matched literals losslessly and derives `exports/<design>.stl` from the single Manifold 3MF render. Per-parameter **Reset**, **Presets** (`<design>.json` `parameterSets`, loaded as a live Preview Render until Save), and a collapsible **Warnings & Echo** console sit in the sidebar.
- **Multi-color 3MF preview & markers**: OpenSCAD `color()` renders up to 9 filaments in the viewer (smart monochrome keeps uncolored `#F9D72C` parts on `--viewer-accent` and 1 extruder). `echo("3d:plates", "Plate", count, current)` (alias `pi:plates`) exports multi-plate `.3mf` projects (up to 16 plates / 9 combined filaments), and `echo("3d:solid", [xmin, ymin, xmax, ymax])` (alias `pi:solid`) splits detached pieces with 100% zig-zag infill.
- **Pin notes**: toggle **Pin** (or Shift+Click) on the mesh to place a note at exact model-space `[x, y, z]` coordinates stored in `<design>/notes.json`; toggle **Done / Reopen** (`PATCH /notes/{name}/{note_id}`) to mute addressed pins and exclude them from **Ask Hermes** unless selected. Read-only bundled examples keep notes only in the current session until copied to the workspace.
- **Ask Hermes**: sends the design, changed parameters, and selected (or all) pin notes
  as a `[3D model tweak request]` block into the chat composer — it never sends the
  message automatically.
- **Build Plate**: choose `A1 mini`, `A1/P1S/X1C`, `H2D`, or `Off` in **View ▾ → Build
  plate**. The viewer draws the bed outline/grid and appends a fit check to the HUD
  (`Fits …`, destructive overflow warning, and `Z < 0` notice when below the bed). The
  default comes from `BAMBU_MODEL` / `/designs` (`default_printer`), and a manual choice
  is remembered (host storage in Desktop, `localStorage` in standalone).
- **Caliper Measurement**: toggle **Measure** (`M`) and click two surface points (no
  Shift) to draw a 3D line and floating pill with Euclidean distance plus
  `ΔX / ΔY / ΔZ` in millimeters. Next click starts a fresh pair; `Esc` exits.
  `Shift+Click` remains strictly for Pin Notes.
- **Section Plane**: toggle **Section** (`X`) to clip along `Z`, `X`, or `Y` with a
  slider, live mm readout, **Flip**, and **Reset** — useful for internal cavities and
  through-holes without changing the design.
- **Camera presets**: **View ▾ → Fit / Iso / Top / Front / Side** (or `1` Iso, `2` Top,
  `3` Front, `4` Side, `F` Fit).
- **Export**: **Export ▾ → Download STL** downloads the current mesh; **Download Bambu `.3mf`** exports a painted multi-color/multi-plate Bambu Project (settled automatically when `$BAMBU_PROFILES_ROOT` or Bambu Studio profiles exist; fallback painted geometry `.3mf` otherwise); **Snapshot PNG** downloads a themed snapshot of the current viewport.
- **Layout & Import**: toggle **Preview above** / **Side by side** (persisted across reloads) for narrow tool panels, or click **Import…** to upload an external `.stl`/`.3mf` (≤ 25 MiB) into a new parametric wrapper Design (`scale_percent`, `turn`, `on_side`, `model_color`; HTTP 409 on colliding names).
- **Version History**: when a design has snapshots under `<design>/versions/`, the
  sidebar shows **History (N)**. Clicking a version previews its STL, source, and
  parameters read-only (`Previewing v… (read-only)` banner); **Restore** backs up the
  current `.scad` and promotes the selected version, while **Back to current** returns
  to the live design.
- **Slice & Print**: inserts a structured `[Slice & print request]` block into the
  Hermes chat composer (design, active Build Plate, dimensions, volume, watertightness,
  bed fit, and warnings for unsaved parameter tweaks, non-watertight mesh, overflow, or
  `Z < 0`). It never auto-sends. When such a request arrives, if slicing requires running
  headless Bambu Studio CLI on another machine (`terminal(device="user")`, helper
  scripts, or cross-host file transfers), state upfront what will run and confirm first
  (or offer the zero-command alternative: **Export ▾ → Download STL** into Bambu Studio
  GUI). Always report estimated print time and filament usage and wait for explicit user
  go before starting a print.

After creating or updating a design (`create_design` / `update_design` /
`export_design`), you can add a standalone paragraph to the reply:

```text
::model3d{design="<design-name>"}
```

Hermes Desktop renders it as a compact interactive 3D card inline in the transcript
(parameters panel collapsed, expandable) with **Open in 3D pane** and Ask Hermes
targeting that chat's composer. Use the exact workspace design folder name (no path
separators or `..`). Non-Desktop clients see a plain paragraph, so keep the normal
text summary alongside it.

## The loop

1. **Status first.** `mcp__bambu__get_printer_status` → state (IDLE/RUNNING), temps,
   firmware, job filename, layer, remaining time, `hms` errors. `camera_snapshot`
   gives a JPEG (takes the light on/off into account — `mcp__bambu__set_light`
   `chamber_light` `on` if the frame is black). If the printer is unreachable, go to
   `references/setup.md` → Troubleshooting.
2. **Model (default lane: parametric OpenSCAD).**
   - `mcp__openscad__create_design(name, code, views=[...])` → validates, reports
     syntax errors with line numbers, renders preview PNGs you can view.
   - Iterate with `update_design` / `set_parameters` (keep tunables as top-of-file
     variables so "make it 2 mm taller" is one number).
   - `analyze_design` → closed solid? volume, bbox, sits on z=0, fits the printer
     profile (set `OPENSCAD_MCP_PRINTERS`). `measure_design` for critical dims.
   - `export_design(format="stl")` for single-colour parts (see gotcha below);
     `format="3mf", parts=true` only for multi-part assemblies.
   - Organic shapes (figurines, sculptures) are NOT OpenSCAD territory; say so and
     point to image-to-3D services instead of burning time.
3. **Deliver the file to the slicer.** Print the export path + key dimensions. If
   Hermes and the user share a filesystem (Hermes Desktop on the same PC), the file
   is right there. If Hermes is remote (VPS), serve it: `tailscale serve --set-path
   /parts <dir>` (tailnet-only, read-only) or `tailscale file cp`. The user opens it
   in Bambu Studio.
4. **Slice.**
   - If a Bambu Studio CLI is installed where the MCP server runs (Desktop-on-the-same-PC
     setups): the MCP's `slice_stl` / `slice_with_template` work directly.
   - Otherwise (remote VPS + separate desktop): default to guiding the user to
     **Export ▾ → Download STL** or **Download Bambu `.3mf`** in the 3D pane and slice
     in the Bambu Studio GUI (their profiles, their click, zero commands on their PC).
     If they want an automated settled `.3mf` or headless slice on the desktop,
     `scripts/bambu_settle.py` (`profiles`, `settle`, `slice`, `--single-spool`,
     `--ams-json`) flattens `inherits` chains cross-OS — still state upfront what will
     run (including any temporary helper scripts or `.gcode.3mf` transfer between hosts)
     and confirm first, then clean up temporary scripts and listeners afterwards. Exact
     commands, profile paths, `result.json` fields, and CLI pitfalls are in
     `references/slicing.md`.
   - Read-back the slice: `result.json` (`error_string`, `total_predication`,
     `filaments[].total_used_g`, `feature_type_times`) or `inspect_print_file`.
5. **Print — only on explicit user go.** Never start, pause, stop, reheat or clear
   alone unless the user just told you to. When they say go: `print_3mf` (needs the
   sliced `.gcode.3mf` reachable from Hermes) or they press Print themselves. Then
   `get_printer_status` + `camera_snapshot` to confirm it really started — a sent
   MQTT command is not a changed printer state. Watch loop: status + camera every
   few minutes, report progress/ETA/errors; first-layer check via camera early.
6. **Tolerances.** After the first calibration print (20 mm cube + 5 mm hole), ask
   for caliper numbers and reuse the measured offset (e.g. +0.15 mm holes) in later
   designs. `xy_hole_compensation` / `xy_contour_compensation` in the slicer fix fit
   without touching the mesh.

## Editing an existing STL/3MF (downloaded from MakerWorld/Printables)

- STL = frozen mesh: only transforms (`scale_stl`, `rotate_stl`, `lay_flat`,
  `center_model`, `extend_stl_base`, repair) — `get_stl_info` first (dots per
  bounding box, volume, watertight). True re-parametrisation only for parametric
  sources (SCAD/STEP/OpenSCAD Customizer).
- **A MakerWorld 3MF is a Bambu Studio project: it carries full slicer settings in
  `Metadata/project_settings.config` (flat JSON, 500–650 keys) that you can edit —
  BUT Studio resets every key that is not listed in `different_settings_to_system`
  when it re-opens a project whose preset name matches a system preset.** Chasing
  this cost a full evening once: read `references/slicing.md` → "Editing a 3MF"
  before touching a downloaded project.

## Hard rules

- **No surprise cross-machine scripts or transfer listeners.** Before running headless
  Bambu Studio CLI on a separate desktop (`terminal(device="user")`), writing helper
  scripts, or starting a temporary file-transfer server between hosts, tell the user
  upfront what will run and confirm (and note that the user's Hermes approval mode —
  e.g. Ask/Step-by-step vs. Smart — governs per-command execution). Clean up temporary
  listeners and scripts afterwards.
- **No unsupervised print actions.** Start/pause/stop/temperature/fans only with the
  user's go in this conversation. Reading status/camera/files is always fine.
- **Secrets never in chat or `mcp.json`.** The access code goes in `~/.hermes/.env`
  or the user's shell — have the user edit the file themselves if unsure.
- **LAN-only, on purpose.** Prefer the LAN-only + Developer-Mode setup (no cloud).
- **Say what is unverified.** CLI success ≠ GUI behaviour (they differ on preset
  resets; see slicing.md). Ask for a screenshot when the GUI state matters.
- **Bambu Studio does not run on small headless servers.** Don't install it on a
  4 GB VPS; slice where the GPU/desktop is.

## References

- `references/setup.md` — printer prep (LAN-only + Developer Mode + access code),
  network paths (same LAN vs. remote Hermes via Tailscale subnet router), env vars,
  install/enable, verification checklist, troubleshooting.
- `references/slicing.md` — Bambu Studio CLI recipe (Win/macOS/Linux), preset JSON
  tweaks, `result.json` fields, editing a MakerWorld 3MF safely, XY compensation.
- `references/mcp-tools.md` — the MCP tools worth knowing, with args.
