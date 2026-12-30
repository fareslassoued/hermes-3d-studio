---
status: accepted
---

# Dual-mode, two-tier Bambu profile resolution and .3mf project settling

Bambu Studio's headless CLI does not always flatten `@BBL <model>` filament `inherits` chains from `@base` (causing `0 g` filament weight and bogus print times), and opening a `.3mf` whose `print_settings_id` matches a system preset silently resets overrides omitted from `different_settings_to_system`. Because Hermes 3D Studio runs both co-located on one desktop and split between a headless Linux VPS (no Bambu Studio installed) and a Windows/macOS Desktop, we implement `inherits` flattening and `.3mf` settling in a dual-mode, two-tier design: shared stdlib `dashboard/bambu_profiles.py` + `dashboard/mesh_3mf.py` paired with the standalone cross-OS CLI `scripts/bambu_settle.py`.

## Considered Options

- **Gateway-only settling requiring Bambu Studio on the server**: Rejected because headless 4 GB Linux VPS gateways cannot practically run Bambu Studio, breaking the split-machine deployment documented in `docs/handoff.md`.
- **Desktop script only (viewer emits raw painted geometry `.3mf`)**: Rejected because single-machine and VPS-with-copied-profiles setups benefit directly from server-settled `.3mf` exports without an extra manual command.
- **Pure-Python `project_settings.config` everywhere (skip Studio CLI cube pass)**: Rejected as the sole tier because Bambu Studio CLI's own generated config contains version-specific defaults and multi-nozzle wipe-tower parameters that only the CLI reliably emits.
- **Dual-mode, two-tier settling (chosen)**: Tier 1 runs the canonical 20 mm `cube.stl` template pass via Bambu Studio CLI when present (co-located host or `scripts/bambu_settle.py` on desktop); Tier 2 writes a pure-Python flattened `project_settings.config` + bed placement when only `$BAMBU_PROFILES_ROOT` / OS profile JSONs exist; fallback emits a painted, bed-centered geometry `.3mf` when neither is present.

## Consequences

- Single-spool printers (external spool, no AMS) work cleanly as the default (`extruder = 1`, optional `--single-spool` override); when AMS tray colors are provided, colors match by RGB distance (`< 120`) and `filament_id` lookup.
- Any override applied during settling renames `print_settings_id` with a non-system `- Copy` suffix and records modified keys in `different_settings_to_system[0]` so Bambu Studio GUI preserves them on open.
- Running `scripts/bambu_settle.py` across machines on the user's desktop remains gated by the upfront confirmation rule in `skills/3d-printing/SKILL.md`, and Windows invocation builds a single pre-quoted command string to avoid `Start-Process -ArgumentList @(...)` space-splitting bugs.
- Gateway `Download Bambu .3mf` defaults to Tier 1 (Bambu Studio CLI) or clean geometry+color+plates (`geometry_only`) so Bambu Studio does not synthesize a "Project-inside preset" / G-code safety warning from partial pure-Python configs; Tier-2 `profile_json` remains opt-in via `settle=profile_json` or `scripts/bambu_settle.py`.
