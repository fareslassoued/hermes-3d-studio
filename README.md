# Hermes 3D Studio

> **Independent community hobby plugin** — not affiliated with, sponsored by, or endorsed by Bambu Lab.

[![Agent Plugins v1](https://img.shields.io/badge/Agent%20Plugins-v1-5865F2)](https://agent-plugins.org)
[![Surface](https://img.shields.io/badge/Hermes-Desktop%20%2B%20Gateway-6C5CE7)](https://github.com/fareslassoued/hermes-3d-studio)
[![Mode](https://img.shields.io/badge/Bambu%20LAN--Only-Zero%20Cloud-2EA44F)](#safety-permissions--approval-mode)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Idea → parametric OpenSCAD → interactive 3D inspection & pin notes → Bambu Studio → LAN-only print**, right inside Hermes.

Community 3D printing & OpenSCAD studio for Hermes — currently targeting **Bambu Lab LAN-only printers** (`bambu-printer-mcp` + `openscad-mcp-v2`). A unified portable [Agent Plugins v1](https://agent-plugins.org) package combining a native **Hermes Desktop 3D CAD viewer**, two stdio MCP servers, and a battle-tested `3d-printing` workflow skill — with zero build step and zero runtime CDN calls.

<table>
  <tr>
    <td align="center" width="38%">
      <img src="docs/assets/3d-viewer-pane.png" alt="Hermes Desktop 3D viewer pane showing calibration-test with Build Plate fit check, History, Export, and Slice & Print" />
      <br /><sub><b>3D CAD pane</b> — build-plate fit, History, Export &amp; Slice &amp; Print</sub>
    </td>
    <td align="center" width="38%">
      <img src="docs/assets/pin-notes-loop.png" alt="3D viewport with Pin note #1 placed on rect-plate alongside parametric Customizer sliders" />
      <br /><sub><b>Model-space Pin Notes</b> + live parametric sliders</sub>
    </td>
    <td align="center" width="24%">
      <img src="docs/assets/bambu-a1-print.jpg" alt="Bambu Lab A1 touchscreen showing the calibration cube preparing to print" />
      <br /><sub><b>Bambu Lab A1</b> — LAN-only print queued after explicit go</sub>
    </td>
  </tr>
</table>

---

## The Loop

1. **Describe the part** in Hermes chat (e.g. *"make a 60 × 60 mm rounded plate with a 3 mm corner hole"*). Hermes writes parametric OpenSCAD via `openscad-mcp-v2` and can emit an inline `::model3d{design="..."}` card.
2. **Inspect, tweak & pin in 3D** inside the Desktop **3D** pane — orbit/section-cut, verify build-plate fit, drag Customizer sliders with live OpenSCAD previews, drop **Pin Notes** (`Shift+Click`) directly on a face or edge, and hit **Ask Hermes**.
3. **Auto-reload**: Hermes edits the `.scad` via MCP and saves a new version; the 3D pane polls metadata every 2 s and refreshes in place (keeping your camera) — or shows an **Updated on disk — Reload** banner if you have unsaved tweaks.
4. **Slice**: click **Slice & Print** (never auto-sends) or **Export ▾ → Download STL** into Bambu Studio.
5. **Print & watch**: after reporting print time, filament usage, and printer state — and receiving your explicit **`go`** — Hermes uploads the `.gcode.3mf`, starts the print over LAN, and confirms via status + camera snapshot.

---

## What's Included

| Component | Purpose |
|---|---|
| `desktop/plugin.js` | Plain-ESM **Hermes Desktop** half: collapsible `3D` tool panel (`host.openWorkspace`), status-bar toggle chip, `Ctrl+K` & keybind, inline `::model3d` cards, `<SandboxedFrame>` RPC bridge, and chat composer handoffs. |
| `dashboard/` | **Gateway** FastAPI half: workspace discovery, OpenSCAD CLI Manifold renders, lossless `.scad` parameter rewriting, `notes.json` CRUD, Design Version history preview/restore, static asset serving, and offline `data:` bundle builder. |
| `mcp.json` → `bambu` | [`bambu-printer-mcp`](https://www.npmjs.com/package/bambu-printer-mcp) — status, camera, light, SD files, STL transforms, slicing, and print control (~78 tools). |
| `mcp.json` → `openscad` | [`openscad-mcp-v2`](https://www.npmjs.com/package/openscad-mcp-v2) — create/validate/render/measure/export parametric OpenSCAD designs (~24 tools). |
| `skills/3d-printing/` | Workflow skill covering the full idea → print loop, LAN-only setup, headless Bambu Studio CLI slicing, filament `inherits` flattening, and the MakerWorld 3MF preset-reset pitfall. |

---

## Hermes Desktop 3D Viewer & CAD Tools

Powered by vendored `three@0.169.0` (MIT, zero network requests) inside an opaque `<SandboxedFrame sandbox="allow-scripts allow-downloads">`:

- **Theme-synced viewport & neutral studio lighting** — live post-paint `MutationObserver` syncs dark and light Hermes Desktop skins without lag, with bright neutral studio lighting and CAD edge overlays.
- **Bambu Build Plate presets & fit check** — `A1 mini (180)`, `A1 / P1S / X1C (256)`, `H2D (350×320)`, and `Off`, defaulting from gateway `BAMBU_MODEL` (`default_printer` in `GET /designs`). Draws the bed outline aligned for centered or first-quadrant models and flags overflow axes or `Z < 0` in the HUD.
- **Live parametric sidebar & Source editor** — parses top-level `.scad` literals, `$fn`, `// @param`, and Customizer `[min:step:max]` / `[opt1, opt2]` / `/* [Section] */` hints; debounced 400 ms **Auto-apply** previews non-destructively, **Save to .scad** rewrites only matched literals losslessly, and the **Source** tab saves/re-renders raw `.scad` (HTTP 422 syntax errors preserve the last valid STL).
- **2-point Caliper Measurement** — click two surface points to inspect `distance · ΔX · ΔY · ΔZ` in mm (mutually exclusive with **Pin** mode; `Shift+Click` always pins notes).
- **Quick camera presets & Section Plane** — `View ▾` popover (`Fit`, `Iso`, `Top`, `Front`, `Side`, `Material`, `Build plate`) and interactive `Z / X / Y` clipping slider with mm readout, `Flip`, `Reset`, and a translucent cut-plane guide.
- **Model-space Pin Notes & `Ask Hermes`** — persisted in `<workspace>/<design>/notes.json` across re-renders. **Ask Hermes** inserts a `[3D model tweak request]` block (design, changed params, selected/all notes with coordinates) into the chat composer — never auto-sends.
- **`Slice & Print` & `Export ▾`** — **Slice & Print** inserts a `[Slice & print request]` block with dimensions, volume, watertight check, bed fit, and warnings for unsaved tweaks, open meshes, overflow, or `Z < 0`. **Export ▾** offers **Download STL** (displayed saved, preview, or version STL) and **Snapshot PNG** (composited over the viewer background).
- **Design Version History** — collapsible **History (N)** sidebar list for designs with `versions/*.scad` (compatible with `openscad-mcp-v2`). Preview older snapshots read-only (keeping Pin Notes writable while locking edits/Apply), return with **Back to current**, or click **Restore** (auto-snapshots the current `.scad` first).
- **Inline transcript cards** — emitting `::model3d{design="<name>"}` renders a compact interactive 3D card directly in chat with **Open in 3D pane**. *(Desktop-only: Hermes Mobile does not execute `desktop/plugin.js` plugins and shows the directive as plain text.)*

### Shortcuts & Controls

| Control / Key | Action |
|---|---|
| `3D` status-bar chip · `Ctrl+Alt+D` · `Ctrl+K → Toggle 3D Viewer` | Toggle the `3D` tool panel without disabling the plugin |
| `1` / `2` / `3` / `4` / `F` | Camera presets: `Iso` / `Top` / `Front` / `Side` / `Fit` *(ignored in text inputs)* |
| `M` | Toggle 2-point Caliper **Measure** mode |
| `X` | Toggle interactive **Section** plane clipping |
| `Shift+Click` (or **Pin** button) | Drop a model-space **Pin Note** on the mesh |
| `Esc` | Close popovers / pin dialog / exit Measure or Section mode |

---

## Quick Start

### 1. Single-machine install (Hermes + Desktop on the same PC)

```sh
hermes plugins install fareslassoued/hermes-3d-studio
hermes plugins enable 3d-studio
```

Or from a local clone: `hermes plugins install /path/to/hermes-3d-studio`.

Portable packages install **disabled**. Enabling publishes the skill as `3d-studio:3d-printing`, mounts `/api/plugins/3d-studio/*`, and registers `mcp__bambu__*` + `mcp__openscad__*` after `/reload mcp` (or restarting Hermes).

### 2. Split setup (Windows Desktop ↔ remote Linux VPS gateway)

1. **On the Linux VPS gateway**: install/copy the repo into `~/.hermes/plugins/3d-studio/`, run `hermes plugins enable 3d-studio`, configure `~/.hermes/.env` (below), reload MCP (`/reload mcp`), and **restart the Hermes gateway** so `dashboard/plugin_api.py`, `viewer-tools.js`, `default_printer`, and `/versions/*` load cleanly.
2. **On Windows**: copy `desktop/plugin.js` to:
   ```text
   %LOCALAPPDATA%\hermes\desktop-plugins\3d-studio\plugin.js
   ```
   *(or `$HERMES_HOME\desktop-plugins\3d-studio\plugin.js` if `HERMES_HOME` is customized)*, then enable/reload `3d-studio` in Hermes Desktop.

See [docs/handoff.md](docs/handoff.md) for full split-machine setup and troubleshooting steps.

### 3. Configure (`~/.hermes/.env` — no secrets in `mcp.json`)

```dotenv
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

Ask Hermes: *"set up the 3D Studio plugin"* — the bundled skill walks through printer preparation (LAN Only + Developer Mode), networking (same LAN or Tailscale subnet router), verification calls, and a calibration-cube first print. Detailed guide: [skills/3d-printing/references/setup.md](skills/3d-printing/references/setup.md).

---

## Safety, Permissions & Approval Mode

> [!IMPORTANT]
> **Nothing in `dashboard/` or `desktop/plugin.js` executes commands on your workstation or starts prints on its own.** Every `Ask Hermes` and `Slice & Print` click only inserts text into your chat composer — you always review and press Send.

- **Explicit go for every printer action**: start, pause, stop, temperature, and fan commands wait for your explicit approval in chat after reporting printer status, estimated print time, and filament usage.
- **LAN-only, zero cloud, zero secrets in repo**: `mcp.json` references environment variables only; credentials stay in `~/.hermes/.env`.
- **Slicing lanes & cross-machine transparency**:
  - **Same-machine**: `mcp__bambu__slice_stl` slices directly beside the MCP server.
  - **Remote VPS + desktop (zero-command default)**: click **Export ▾ → Download STL** in the 3D pane and slice in Bambu Studio GUI with your own profiles.
  - **Remote VPS + opt-in headless CLI**: if you want Hermes to slice headless on your desktop via `"Your computer"` (`terminal(device="user")`), Hermes is instructed to **tell you upfront what scripts or cross-host file transfers will run and confirm first**, then clean up temporary scripts/listeners afterwards.
- **Choose your Hermes approval mode**: set `"Your computer"` terminal permissions to **Ask / Step-by-step** if you want to approve every command individually, or **Smart** if you are comfortable letting Hermes proceed once you approve the slice step.

---

## Architecture & Development

```text
hermes-3d-studio/
├── plugin.json                  # Sole root manifest (portable Agent Plugins v1; no plugin.yaml)
├── mcp.json                     # bambu + openscad stdio MCP definitions (env vars only)
├── CONTEXT.md                   # Domain glossary
├── skills/3d-printing/          # Workflow skill + references/{setup,slicing,mcp-tools}.md
├── dashboard/                   # Gateway Half (FastAPI router + OpenSCAD CLI adapter)
│   ├── manifest.json            # {"name":"3d-studio","api":"plugin_api.py"}
│   ├── plugin_api.py            # /api/plugins/3d-studio/* routes + offline bundle builder
│   ├── design_store.py          # Workspace, STL metrics, renders, save, notes, versions
│   ├── scad_parser.py           # Top-level parameter parser + lossless rewriter
│   └── static/
│       ├── viewer.html          # Three.js CAD viewport & UI
│       ├── viewer-tools.js      # Pure-JS CAD helpers (zero deps, node:test covered)
│       └── vendor/              # three@0.169.0 + STLLoader + OrbitControls (MIT)
├── desktop/
│   └── plugin.js                # Desktop Half (plain ESM, no build step)
├── examples/                    # Read-only bundled test-cube.scad/.stl
├── docs/
│   ├── assets/                  # README screenshots
│   ├── adr/                     # Architectural decision records
│   └── handoff.md               # Split-machine setup & troubleshooting
└── tests/                       # pytest + node:test suites
```

Key design docs:
- [CONTEXT.md](CONTEXT.md) — domain vocabulary
- [ADR-0001: Dual-surface backend & data-URL `<SandboxedFrame>`](docs/adr/0001-dual-surface-ctx-rest-sandboxed-frame.md)
- [ADR-0002: Portable `plugin.json` unified package](docs/adr/0002-portable-plugin-json-unified-package.md)
- [Slicing recipes & MakerWorld 3MF preset-reset guide](skills/3d-printing/references/slicing.md)
- [MCP tool reference](skills/3d-printing/references/mcp-tools.md)

### Verify locally

```sh
pytest -q
node --test tests/test_viewer_tools.mjs
node --check desktop/plugin.js
node --check dashboard/static/viewer-tools.js
hermes plugins validate .
hermes plugins doctor .
```

### Requirements

- **Node.js + `npx`** on the Hermes host (first run downloads both npm MCP servers).
- **OpenSCAD ≥ 2024** (Manifold backend recommended) for rendering and parametric previews.
- **Bambu Studio** (optional) for GUI slicing, same-host `slice_stl`, or opt-in headless CLI slicing.
- **Printer reachability** from the Hermes host (same LAN, or Tailscale subnet route).

---

## Credits & License

Inspired by Armin Ronacher's Pi Roam 3D-printing tinker loop (prompt → live 3D view + spatial comments → slicer → printer).

This is an independent community hobby project and is **not affiliated with, sponsored by, or endorsed by Bambu Lab**. "Bambu Lab", "A1", "P1S", "X1C", "H2D", and "Bambu Studio" are trademarks of their respective owners.

**MIT License** ([LICENSE](LICENSE)) for this plugin. `bambu-printer-mcp` and `openscad-mcp-v2` are third-party npm packages under their own licenses (not vendored here). `three@0.169.0` is vendored under `dashboard/static/vendor/` under the MIT license.
