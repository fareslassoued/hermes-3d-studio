# MCP tools worth knowing

## `bambu` → `bambu-printer-mcp` (npm, ~78 tools)

Read / monitor (always safe):
- `get_printer_status` — state (IDLE/RUNNING/PAUSE/FINISH), nozzle/bed temps, wifi,
  firmware, current filename, layer/total layers, percent, remaining minutes, `hms` errors.
- `camera_snapshot` (JPEG; `camera_frame` waits for next frame; `camera_stream_start/stop`),
  `get_printer_filaments`, `list_printer_files`, `inspect_print_file` (reads a sliced
  `.gcode.3mf` / G-code: estimates, warnings).
- `counterpart_setup_fields` — what this server needs (env names, model choices).
- `get_stl_info` — bbox, volume, manifold flags for an STL.

State-changing (only with the user's explicit go):
- `print_3mf` (upload + start a sliced file), `start_print`, `pause_print`,
  `resume_print`, `cancel_print`, `set_temperature`, `set_fan_speed`, `set_light`
  (`chamber_light` on/off/flashing — harmless, useful for camera), `set_print_speed`,
  `skip_objects`, `set_ams_slot`, `set_ams_drying`.

STL manipulation:
- `scale_stl`, `rotate_stl`, `lay_flat`, `center_model`, `extend_stl_base`,
  `merge_vertices`, `get_stl_info`.

Slicing (needs a Bambu Studio/Orca CLI on the MCP host — see slicing.md):
- `slice_stl`, `slice_with_template`, `get_slice_settings`, `list_templates`,
  `save_template`, `resolve_3mf_ams_slots`, `list_3mf_plates`.

## `openscad` → `openscad-mcp-v2` (npm, ~24 tools)

- `check_setup` — binary version, backend, libraries, workspace, printers.
- `create_design(name, code, description?, views?, preview?)` — save v1 + validate + render previews.
- `update_design(name, code, …)` — new version; `set_parameters(name, {...})` — edit top-of-file vars.
- `get_design`, `list_designs`, `list_versions`, `restore_version`, `validate_design`.
- `render_views(name, views=[iso, front, top, …])` — PNGs for visual checks.
- `analyze_design` — closed solid / volume / bbox / z=0 / printer fit.
- `measure_design`, `check_parameters`, `check_assembly`.
- `export_design(name, format="stl"|"3mf", parts?)` → file in `<workspace>/<design>/exports/`.
- `record_learning` / `list_learnings` — the server keeps design lessons per workspace.

Env: `OPENSCAD_PATH` (binary), `OPENSCAD_MCP_PRINTERS` (e.g. `a1`), `OPENSCAD_MCP_WORKSPACE`.

## Gotcha: OpenSCAD 3MF colours

The dev-snapshot 3MF exporter writes two default `<basematerials>` colours; Bambu Studio
then shows an "Import Model — Simplify Colors" dialog. Cosmetic only — prefer
`export_design(format="stl")` for single-colour parts (no dialog at all). Use 3MF only
for multi-part assemblies (`parts: true`).
