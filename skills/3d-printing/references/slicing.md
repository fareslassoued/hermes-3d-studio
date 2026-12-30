# Slicing: Bambu Studio CLI, parameter tweaks, editing a downloaded 3MF

## 1. Two slicing lanes

- **MCP lane** — `mcp__bambu__slice_stl`, `slice_with_template`, `get_slice_settings`,
  `list_templates`. These drive a Bambu Studio / Orca CLI **next to the MCP server**.
  Works when Hermes runs on the same machine as Bambu Studio; set `SLICER_PATH` /
  `BAMBU_STUDIO_PATH` if auto-detection fails. `print_3mf` then uploads (FTPS) and
  starts the job (MQTT).
- **GUI / CLI-on-desktop lane** — when Hermes is a remote VPS and Bambu Studio is on
  the user's desktop: the zero-command default is **Export ▾ → Download STL** and
  slicing in the Bambu Studio GUI. Only run the CLI headless on the desktop via
  `terminal(device="user")` after telling the user upfront what will run (including
  any temporary helper scripts or `.gcode.3mf` transfer back to the VPS) and getting
  confirmation; clean up temporary scripts and listeners afterwards.

## 2. Bambu Studio CLI headless (verified recipe)

Profiles live in `<Studio install>/resources/profiles/BBL/`:
`machine/Bambu Lab A1 0.4 nozzle.json`, `process/0.20mm Standard @BBL A1.json` (or
`0.20mm Strength …`, `0.16mm …`), `filament/Bambu PLA Basic @BBL A1.json`.

```powershell
# Windows / PowerShell — build ONE pre-quoted argument string (see pitfall)
$argstr = '--slice 0 --outputdir "C:\temp\out" --export-3mf "out.gcode.3mf" ' +
          '--load-settings "C:\Program Files\Bambu Studio\resources\profiles\BBL\machine\Bambu Lab A1 0.4 nozzle.json;C:\Program Files\Bambu Studio\resources\profiles\BBL\process\0.20mm Standard @BBL A1.json" ' +
          '--allow-newer-file --load-filaments "C:\Program Files\Bambu Studio\resources\profiles\BBL\filament\Bambu PLA Basic @BBL A1.json" ' +
          '--load-defaultfila "C:\temp\part.3mf"'
Start-Process 'C:\Program Files\Bambu Studio\bambu-studio.exe' -ArgumentList $argstr -Wait -NoNewWindow
```

```bash
# Linux/macOS equivalent
bambu-studio --slice 0 --outputdir /tmp/out --export-3mf out.gcode.3mf \
  --load-settings "/path/BBL/machine/Bambu Lab A1 0.4 nozzle.json;/path/BBL/process/0.20mm Standard @BBL A1.json" \
  --allow-newer-file --load-filaments "/path/BBL/filament/Bambu PLA Basic @BBL A1.json" \
  --load-defaultfila /tmp/part.3mf
```

Outputs in `--outputdir`: `out.gcode.3mf`, `plate_1.gcode`, `result.json`
(`error_string` = "Success.", `wall_loops`, `sparse_infill_density`, `layer_height`,
`sliced_plates[0].total_predication` seconds, `filaments[0].total_used_g` grams,
`feature_type_times` per feature incl. `Support`, `warning_message`).
A GUI-subsystem exe prints nothing to the console on Windows — read `result.json`.

**Pitfall (Windows):** `Start-Process -ArgumentList @(...)` joins args with plain
spaces and does NOT quote paths containing spaces → the slicer fails with
`The input files to the slicer are not found.` Build one argument string with
embedded quotes, as above.

**Pitfall (Filament `inherits` chain):** raw `@BBL <model>` filament presets can
reference a parent `@base` JSON that the CLI does not always flatten (yielding `0 g`
filament weight and a wrong time estimate). Merging `@base` + `@BBL <model>` into one
resolved filament JSON before passing `--load-filaments` yields accurate weight and time.

## 2b. Automated cross-OS settling CLI (`scripts/bambu_settle.py`)

For reproducible cross-OS settling and slicing (Windows, macOS, Linux; single external
spool or AMS), the plugin ships a stdlib-only helper that flattens `inherits` chains,
handles single pre-quoted Windows command strings, preserves overrides with `- Copy` +
`different_settings_to_system[0]`, and runs the 20 mm cube-template Tier 1 CLI pass when
Bambu Studio is installed (Tier 2 pure-Python `project_settings.config` when only
`$BAMBU_PROFILES_ROOT` JSONs exist):

```bash
python3 scripts/bambu_settle.py profiles [--profiles-root DIR]
python3 scripts/bambu_settle.py settle part.3mf -o settled.3mf \
  --printer "Bambu Lab A1 0.4 nozzle" --single-spool \
  [--process "0.20mm Standard @BBL A1"] [--filament "Bambu PLA Basic @BBL A1"] \
  [--ams-json trays.json] [--override wall_loops=3] [--studio-path PATH]
python3 scripts/bambu_settle.py slice part.3mf --outputdir ./out \
  --export-3mf out.gcode.3mf --printer "Bambu Lab A1 0.4 nozzle" --single-spool
```

Cross-machine confirmation rules still apply: when Hermes runs on a VPS and Bambu Studio
lives on the user's desktop, state upfront what will run via `terminal(device="user")`
and confirm first (or offer **Export ▾ → Download Bambu `.3mf` / Download STL** into the
Bambu Studio GUI).

Slicing a .3mf that has its own settings: pass only `--slice 0 --outputdir … --export-3mf … --allow-newer-file <file.3mf>`
(no `--load-settings`) → the embedded project settings are used. Passing
`--load-settings` replaces the process profile with the given preset.

## 3. Tweaking slice parameters without the GUI

Process presets are flat JSON. Copy the preset file, patch keys, pass the copy via
`--load-settings`.

| want | key |
|---|---|
| infill % / pattern | `sparse_infill_density` ("20%"), `sparse_infill_pattern` (`gyroid`, `cubic`, `honeycomb`) |
| perimeters | `wall_loops` |
| layers | `layer_height`, `initial_layer_height`, `top_shell_layers`, `bottom_shell_layers` |
| fit | `xy_contour_compensation` (outer), `xy_hole_compensation` (holes) |
| supports | `enable_support` ("1"/"0"), `support_type` (`tree(auto)`), `support_threshold_angle` |
| adhesion | `brim_type`, `brim_width` |
| seam | `seam_position` (`aligned`/`nearest`/`back`), `seam_slope_entire_loop` |
| temps | `nozzle_temperature`, `hot_plate_temp` (plate-type-specific arrays) |
| wall algorithm | `wall_generator` (`arachne`/`classic`), `detect_thin_wall` |

## 4. Editing a downloaded MakerWorld 3MF — the preset-reset rule (hard-won)

A MakerWorld 3MF **is a Bambu Studio project**: `Metadata/project_settings.config` is a
flat JSON (500–650 keys) with printer + process + filament settings. Typically authored
for a P1S/X1C while the user owns an A1 → opening shows **"Sync Printer Information →
Adapt Settings"**, which replaces the project process preset with the target printer's
system preset ("0.20mm Strength @BBL A1") and **resets every key whose name is not in
`different_settings_to_system`** (BambuStudio source: `PresetCollection::load_external_preset`
→ `DynamicPrintConfig::update_non_diff_values_to_base_config`).

Consequences seen in practice (two rounds of "my edits vanished"):
1. An edit to a key that came from the preset default (e.g. `wall_loops 6→3`) is
   silently reverted unless the key is listed.
2. Worse: the **author's own overrides** (`enable_support=1`, `detect_thin_wall=1`,
   `seam_position=nearest`) are not in `different_settings_to_system` in MakerWorld
   exports either → after adapting they reset to system defaults (support OFF for the
   `0.20mm Strength` preset) → Studio then warns "object has floating regions, please
   re-enable support generation".

### The reliable recipe

1. **Rebase on the target printer with the CLI** (do it once, on the machine with Studio):
   slice the original with `--load-settings "<A1 machine>;<A1 process>" --load-filaments "<A1 filament>"`
   and `--export-3mf a1_sliced.gcode.3mf`. Take `Metadata/project_settings.config` out of
   the exported `.gcode.3mf` — it's the flattened target-printer config (~640 keys, all
   values strings, `printer_settings_id = Bambu Lab A1 0.4 nozzle`, no `inherits`).
2. Put that config into the original 3mf zip (replace the old one, keep everything else)
   and apply your edits as strings. Keep the author's overrides in the values.
3. **Rename the project preset**: `print_settings_id = "0.20mm Strength @BBL A1 - Copy"`
   (the `- Copy` suffix MakerWorld itself uses). With a non-system name `load_external_preset`
   does not find a matching system preset and keeps the stored values as-is. This is
   what finally made Studio show `3 walls / 20 % gyroid / tree supports` instead of
   reverting.
4. List your changed keys (plus the author's: `detect_thin_wall;enable_support;seam_position;seam_slope_entire_loop;skeleton_infill_density;skin_infill_density;sparse_infill_density;sparse_infill_pattern;wall_loops`)
   in `different_settings_to_system[0]` — that's the `;`-joined first slot (slots:
   process, filaments…, printer) and it drives Studio's orange "modified" markers.
5. `enable_prime_tower` also lives in that slot in a fresh export (`['enable_prime_tower','','','']`).
6. **Verify with the CLI (no `--load-settings`)** → `result.json` echoes `wall_loops` /
   `sparse_infill_density` and `feature_type_times.Support` — but remember **CLI ≠ GUI**:
   the CLI kept the values even when the GUI reset them. Treat a GUI screenshot as the
   only proof of what Studio shows. If values still revert, check whether
   `print_settings_id` is a system name again.

Also: a 3MF can carry two filament slots (PLA Basic + PLA Matte) though the model
uses one; on a single-spool printer the second slot is unused — remove it in Studio
(or ignore). Colour mismatch is cosmetic (no AMS → printer doesn't know the spool).
`hermes_changes.txt` inside the zip is a nice place to log what you changed.

## 5. Fit tuning (no mesh edit)

- `xy_contour_compensation` (outer size) / `xy_hole_compensation` (holes): ±0.05–0.2 mm.
- Whole-mesh scale 99–101 % only when the design is off proportionally (it also
  scales wall thicknesses).
- Measure the printed calibration cube and use the real offset as the default.

## 6. After slicing

`result.json` → total time, grams, per-feature time. Compare before/after a tweak.
Print: user presses **Print** in Studio, or `mcp__bambu__print_3mf` with the sliced file
reachable from Hermes (upload FTPS + MQTT start; only on explicit go). Then
`get_printer_status` + `camera_snapshot` to confirm a real state change; watch loop in
the main skill.
