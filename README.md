# Hermes Bambu Lab plugin

A portable **[Agent Plugins v1](../)** package for Hermes: drive a Bambu Lab printer
end-to-end from chat — *idea → parametric OpenSCAD model → STL → slice → print → watch*.

It ships two stdio MCP servers and one workflow skill:

| component | what |
|---|---|
| `mcp.json` → `bambu` | [`bambu-printer-mcp`](https://www.npmjs.com/package/bambu-printer-mcp) — status, camera, light, SD files, STL transforms, slicing, print start (~78 tools) |
| `mcp.json` → `openscad` | [`openscad-mcp-v2`](https://www.npmjs.com/package/openscad-mcp-v2) — write/validate/render/measure/export OpenSCAD designs (~24 tools) |
| `skills/3d-printing/` | the workflow skill: the loop, hard safety rules, slicing recipes and the 3MF preset-reset pitfall |

```
hermes-bambu-lab/
├── plugin.json
├── mcp.json
├── skills/3d-printing/
│   ├── SKILL.md
│   └── references/{setup.md, slicing.md, mcp-tools.md}
├── dashboard/                 # Gateway half (remote VPS / gateway host)
│   ├── manifest.json          # {"name":"bambu-lab","api":"plugin_api.py"}
│   ├── plugin_api.py          # FastAPI router at /api/plugins/bambu-lab/*
│   ├── design_store.py        # workspace, OpenSCAD renders, save, notes
│   ├── scad_parser.py         # parameter discovery + lossless rewrite
│   └── static/
│       ├── viewer.html        # Three.js viewer UI
│       └── vendor/            # three@0.169.0 + STLLoader + OrbitControls (MIT)
├── desktop/
│   └── plugin.js              # Hermes Desktop half (plain ESM, no build step)
├── examples/                  # bundled read-only test-cube.scad/.stl
├── docs/                      # brief, ADRs, handoff.md
├── tests/
└── CONTEXT.md
```

## Install

```sh
hermes plugins install fareslassoued/hermes-bambu-lab
hermes plugins enable bambu-lab
```

Or from a local clone: `hermes plugins install /path/to/hermes-bambu-lab`.

Portable packages install **disabled**; enabling publishes the skill as
`bambu-lab:3d-printing` and the two MCP servers as `mcp__bambu__*` and `mcp__openscad__*`
on the next MCP reload (`/reload mcp` in chat) or Hermes restart.

## Configure (env only — no secrets in `mcp.json`)

Put these in `~/.hermes/.env`:

```
BAMBU_HOST=<printer IP, LAN mode>
BAMBU_SERIAL=<15-char serial>
BAMBU_ACCESS_CODE=<8-char LAN access code>
BAMBU_MODEL=a1
# optional
BAMBU_STUDIO_PATH=<path to Bambu Studio / bambu-studio executable>
OPENSCAD_PATH=<path to openscad binary>
OPENSCAD_MCP_PRINTERS=a1
OPENSCAD_MCP_WORKSPACE=/path/to/designs
```

Then ask Hermes: *"set up the Bambu Lab plugin"* — the bundled skill walks through
printer prep (LAN Only + Developer Mode, access code), network path (same LAN, or
Tailscale subnet router if Hermes is on a VPS), install, verification calls
(status, camera, check_setup) and a calibration-cube first print.

Detailed: `skills/3d-printing/references/setup.md`.

## Desktop 3D Viewer (unified package)

The same repo ships a **Hermes Desktop 3D pane** alongside the portable skills/MCP
package. The package stays a portable `plugin.json` (no `plugin.yaml`); Hermes discovers
`dashboard/manifest.json` + `dashboard/plugin_api.py` on the gateway and
`desktop/plugin.js` on the Desktop side (see `docs/adr/0002-portable-plugin-json-unified-package.md`).

What it does:

- **Interactive viewer** (`dashboard/static/viewer.html`, vendored `three@0.169.0`):
  orbit/zoom/pan/fit, material + CAD edge toggles, bounding-box/triangle/volume HUD,
  theme tokens with no hardcoded colours.
- **Live parameters**: discovers top-level `.scad` parameters, previews with OpenSCAD CLI
  (`/render`, non-destructive), saves defaults back to `.scad` and promotes the new STL
  (`/save`), plus an editable **Source** tab (`/design/{name}/source`) with 422 error
  handling that preserves the last valid STL.
- **Pin notes**: Pin toggle or Shift+Click raycasts the mesh; notes persist in
  `<workspace>/<design>/notes.json` in model-space millimetres and re-anchor across
  re-renders.
- **Ask Hermes**: inserts a `[3D model tweak request]` block (design, changed params,
  selected/all notes) into the chat composer via `host.composer.insertText` — never
  auto-sends.
- **Auto-reload**: 2 s metadata polling refreshes the view when the `openscad` MCP
  updates a design; unsaved edits get an "Updated on disk — Reload / Dismiss" banner.
- **Inline transcript card**: `::model3d{design="<name>"}` renders a compact viewer in
  chat with **Open in 3D pane**, via `TRANSCRIPT_DIRECTIVE_AREA` (feature-detected).
- **Transport**: Desktop loads the viewer as a data-URL `<SandboxedFrame>` and routes
  all STL/render/save/notes calls over `ctx.rest` + `postMessage`, so the same package
  works on a local gateway or Windows Desktop ↔ remote Linux VPS (see
  `docs/adr/0001-dual-surface-ctx-rest-sandboxed-frame.md`).

Split setup overview (Windows Desktop + remote Linux VPS gateway):

1. On the Linux VPS gateway, install/copy the package into `~/.hermes/plugins/bambu-lab/`,
   run `hermes plugins enable bambu-lab`, reload MCP (`/reload mcp`) and restart the
   gateway; set `OPENSCAD_PATH` and `OPENSCAD_MCP_WORKSPACE` in `~/.hermes/.env`.
2. On Windows, copy `desktop/plugin.js` to
   `%LOCALAPPDATA%\hermes\desktop-plugins\bambu-lab\plugin.js` (or
   `$HERMES_HOME\desktop-plugins\bambu-lab\plugin.js` if set) and reload/enable the
   `bambu-lab` desktop plugin in Hermes Desktop.
3. Full commands, verification checklist, and known limitations: **`docs/handoff.md`**.

## What this is (and isn't)

- **Is:** a thin wiring + the workflow knowledge (including what actually broke when
  editing MakerWorld 3MFs and how to slice headless with the Bambu Studio CLI when the
  MCP server has no Studio next to it).
- **Isn't:** a replacement for Bambu Studio's GUI, and it does not start prints on its
  own — the skill's rule is that every state-changing command (print, pause, stop,
  temperature) needs the user's explicit go.
- No Bambu cloud account is required: LAN-only mode only.

## Requirements

- Node.js + `npx` on the Hermes host (the first run downloads both npm packages).
- Optional: OpenSCAD ≥2024 (Manifold backend) for the `openscad` server.
- Optional: Bambu Studio for the CLI slicing lane / same-host `slice_stl`.
- Printer reachable from the Hermes host (same LAN, or Tailscale subnet route).

## License

MIT (this package). `bambu-printer-mcp` and `openscad-mcp-v2` are third-party npm
packages under their own licenses; they are not vendored here.
