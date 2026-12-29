# Desktop 3D viewer — design brief (interactive inspect + tweak inside Hermes Desktop)

> **Historical note:** Original design brief written when the plugin/repo was named `bambu-lab` / `hermes-bambu-lab` (renamed to `3d-studio` / `hermes-3d-studio` before `v0.1.0` launch).

Status: **proposal / hand-off** — to be implemented on the WSL dev box (T3 session, Neon).
Author: Hermes (VPS) for Fares · 29 Dec 2026

## 1. Goal

Give Hermes Desktop an **interactive 3D surface**, like Armin Ronacher's Pi "Tinker Loop"
demo: while the agent works on an OpenSCAD design the user sees the real model in the
app, can orbit it, **change the model's parameters**, **pin comments on points of the
model**, and send that context back into the chat. The agent changes the `.scad`,
saves, and the view refreshes.

User story:
1. Chat: "make the funnel 4 mm taller with a 0.5 mm wall".
2. Hermes calls `openscad` MCP (`update_design`) → new STL in the workspace.
3. The **3D** pane in Hermes Desktop shows the new model (no file dialog, no browser).
4. User drags a slider (`lip_h` 8 → 12), hits Apply → view re-renders in ~1 s.
5. User clicks a spot on the model → "this edge digs into the basket" → Ask Hermes →
   the comment (design, params, point coordinates) lands in the composer and the
   agent gets it as chat input.
6. When it looks right: existing loop — export STL → slice → print.

## 2. Where this repo stands

This repo is a **portable Agent Plugins v1** package (`plugin.json` + `mcp.json` +
`skills/3d-printing/`): `bambu-printer-mcp` + `openscad-mcp-v2` MCP servers and the
workflow skill. The `openscad` MCP writes designs to `$OPENSCAD_MCP_WORKSPACE/<design>/`
(`.scad`, `exports/*.stl|3mf`). Nothing in this repo touches the Desktop UI yet.

## 3. What Hermes Desktop gives us (verified against the SDK docs)

Local docs (full text, read before coding):
`~/.hermes/hermes-agent/apps/docs/content/en/developer-guide/desktop-plugin-sdk.md`
(≈2900 lines) and the bundled agent skill **`hermes-desktop-plugins`** (contract +
`templates/plugin.js`).

Key facts:
- **Desktop plugin = plain ESM file** `$HERMES_HOME/desktop-plugins/<id>/plugin.js`
  (also loaded from a **unified package**: `plugins/<id>/` with `desktop/plugin.js`,
  or the whole package folder when it has a root `plugin.js`). **No build step.**
  Imports allowed: `@hermes/plugin-sdk`, `react/jsx-runtime` (and `haptic`,
  `useValue` etc. from the SDK). Hot-reloads on save.
- **Contribution areas** (`ctx.register({ id, area, render | data })`): `panes`
  (`'panes'`, `data: { placement: 'right'|'left'|'bottom', dock?, width?, height? }`),
  `ROUTES_AREA` (full page + `SIDEBAR_NAV_AREA` row), `PALETTE_AREA`, `KEYBINDS_AREA`,
  `STATUSBAR_AREAS`, `TRANSCRIPT_DIRECTIVE_AREA` (model writes `::name{k="v"}` and the
  plugin renders a React component **inline in the chat transcript** — great for
  `::model3d{design="funnel"}`), `COMPOSER_AREAS`.
- **Embedding web content**: `<SandboxedFrame src title sandbox? />` from the SDK —
  sandboxed iframe (opaque origin, `allow-scripts` by default; accepts `http(s):`
  and `data:` URLs). Never use a raw Electron `<webview>`. For a gateway-served page
  the guest can `postMessage` to `parent` (parent checks `event.source ===
  ref.current.contentWindow`; ready message is `{type:'hermes-guest-loaded'}`).
- **Backend**: `dashboard/manifest.json` (`{"name":"<id>","api":"plugin_api.py"}`) +
  `dashboard/plugin_api.py` exporting a FastAPI `router = APIRouter()` → mounted at
  `/api/plugins/<id>/…`; reachable from the desktop half via `ctx.rest('/…')`.
  Only this backend namespace is shared between desktop and dashboard SDKs.
- **Files / media**: model-sized files are *meant* to be served by your own
  `plugin_api.py` route (docs: "A large file (a 3D model) is better served by your own
  plugin_api.py route, called with ctx.rest and the path").
- **Chat bridge**: `host.composer.insertText(null, text, {mode:'block'})`,
  `host.composer.focus(null)`, `host.notify(...)`, `host.sessions...`.
- **Theme**: never hardcode colours — use `var(--ui-text-secondary)`, `var(--ui-accent)`,
  `var(--ui-stroke-secondary)` and the app tokens `--foreground`, `--muted-foreground`,
  `--accent`, `--border`, `--card`; for canvas resolve with
  `getComputedStyle(el).getPropertyValue('--ui-accent')`.
- **Dev loop**: link the repo as `ln -s <repo> ~/.hermes/plugins/bambu-lab` → the
  desktop half is synced and hot-reloaded; `hermes plugins doctor <path>` warns about a
  stale copy; `hermes plugins validate <path>` is the CI gate.

## 4. Proposed architecture

```
hermes-bambu-lab/                 (one installable folder, existing portable package)
├── plugin.json / mcp.json / skills/…            ← unchanged
├── dashboard/
│   ├── manifest.json   {"name":"bambu-lab","api":"plugin_api.py"}
│   ├── plugin_api.py   FastAPI router → /api/plugins/bambu-lab/…
│   └── static/
│       ├── viewer.html          three.js viewer UI (I import; no build)
│       ├── vendor/three.module.min.js
│       ├── vendor/STLLoader.js  (+ OrbitControls.js as needed)
└── desktop/
    └── plugin.js                pane "3D" + SandboxedFrame + chat bridge
```

### 4.1 Backend routes (`plugin_api.py`)

| route | does |
|---|---|
| `GET /viewer` | returns `viewer.html` (same origin as gateway → normal CSP, can `import` `/api/plugins/bambu-lab/static/…`) |
| `GET /static/{file}` | serves vendored three.js modules |
| `GET /designs` | list design folders in workspace (`$OPENSCAD_MCP_WORKSPACE` or `~/openscad-designs`) |
| `GET /design/{name}` | `.scad` source + parsed top-level parameters `[{name, value, min?, max?, step?, unit?, comment?}]` (parse `name = value;` lines; treat `// @param min=… max=… step=…` trailing comments as hints; ignore non-literal expressions) |
| `GET /model/{name}` | newest STL (or 3MF) bytes for the design from `exports/`; `ETag`/`Last-Modified`; `Cache-Control: no-store` |
| `POST /render` `{design, params}` | `openscad` CLI (`$OPENSCAD_PATH` → else PATH → else common install paths) with `-D name=value … -o /tmp/…stl` (Manifold when available) → returns `{stl_url, bbox, volume, watertight, elapsed_ms}`; **does not modify the .scad** |
| `POST /save` `{design, params}` | rewrite only the default values of those top-level variables in the `.scad` (keep comments/format), bump nothing else; then render |
| `GET/POST /notes/{name}` | sidecar `<workspace>/<design>/notes.json`: `[{id, point:[x,y,z] (STL/plate coords), text, created, author}]` — survives re-renders (points stay in model space) |

Safety: sanitize `name` (reject path separators, `..`), cap upload/body size, render
concurrency lock per design, kill hung openscad after ~60 s, no shell=True.

### 4.2 Viewer (`viewer.html`, three.js)

- Loads STL via STLLoader → `MeshStandardMaterial`, `MeshNormalMaterial` toggle,
  hemisphere + directional light, `GridHelper`, `OrbitControls` (orbit/zoom/pan, double
  click re-fit), auto-frame on load.
- Optional crisp look: `EdgesGeometry` overlay (threshold 30°) — cheap "CAD" feel.
- Right panel (inside the viewer): parameters form (number inputs + sliders when
  min/max present), **Apply** (POST /render → swap geometry, keep camera), **Save to
  .scad** (POST /save), **Reset**; a badge "modified vs saved".
- Tools: click on mesh → raycast → pin marker (small sphere + label); notes list with
  delete; **Ask Hermes** button.
- `postMessage` to parent: `{source:'bambu-viewer', type:'ask', design, params, note?}`,
  `{type:'ready'}`, `{type:'dirty', changed:[…]}`.
- Theme: read host tokens via `postMessage` or query params; default transparent
  background so it blends into the app; no hardcoded colours.

### 4.3 Desktop plugin (`desktop/plugin.js`)

- Registers pane `3D` (`placement:'right'`, width ~420 px) → toolbar (design picker
  from `/designs`, reload button, status chip) + `<SandboxedFrame src={gatewayBase +
  '/api/plugins/bambu-lab/viewer?design=…'} title="3D model">`.
- `window.addEventListener('message', …)` with `event.source === frame.contentWindow`
  filter; on `ask` → `host.composer.insertText(null, block, {mode:'block'})` +
  `host.composer.focus(null)`:
  ```
  [3D model tweak request]
  design: sage-funnel · params: lip_h=12 (was 8), wall=0.5 (was 0.6)
  note at point (12.4, -3.1, 8.0): "this edge digs into the basket"
  ```
- Poll `/model/<name>` headers every 2 s (or backend SSE) → reload when mtime changes
  (covers the agent updating the design via the OpenSCAD MCP while the user looks).
- Phase 2: `TRANSCRIPT_DIRECTIVE_AREA` directive `::model3d{design="…"}` → smaller
  embedded viewer in chat, plus a "screenshot model into chat" action.
- Relative URLs: use `host`/gateway base the SDK exposes (see docs "Requests" /
  `ctx.rest`); don't hardcode `localhost`.

## 5. Milestones

| # | deliverable | acceptance |
|---|---|---|
| M0 | plugin skeleton loads in Desktop | pane "3D" appears; SandboxedFrame shows a spinning three.js cube; `hermes plugins validate` + `doctor` clean |
| M1 | model serving + viewer | design picker lists workspace designs; newest STL renders, orbit/zoom/fit works, theme-consistent; no external network calls |
| M2 | parameters | params panel lists top-level vars; Apply re-renders via OpenSCAD CLI (≥1 s→<2 s typical part); Save writes the `.scad` and MCP reload shows the new defaults |
| M3 | notes + chat bridge | click-pin notes persist in `notes.json`; Ask Hermes inserts the block; sending it triggers the normal agent turn |
| M4 | polish | auto-reload when agent saves via openscad MCP; `::model3d` directive; README + screenshots; validate passes |

## 6. Constraints / gotchas

- **No build step** for desktop JS (plain ESM, JSX via `react/jsx-runtime`). The viewer
  page is plain HTML+ESM with an import map to the vendored three.js files.
- **Keep repo < 64 MB** (unified package copy limit). three.module.min.js is ~0.7 MB.
- Sandboxed iframe = **opaque origin**: no localStorage/cookies — keep state in memory or
  in the backend; talking to the parent only through `postMessage`.
- Don't use `<webview>`, `allow-same-origin`, inline `srcdoc` etc. (not allowed by SDK).
- OpenSCAD binary may be absent → route must answer a clean JSON error the pane shows
  ("OpenSCAD not found — set OPENSCAD_PATH"), never a 500 stack.
- On Windows Hermes Desktop the gateway runs wherever the backend is; `plugin_api.py`
  runs there (same host as the MCP servers), so workspace paths are available to it.
- The existing portable package (plugin.json) has no python; adding `dashboard/` +
  `desktop/` makes it a unified package — confirm with `hermes plugins doctor` whether
  `plugin.yaml` is required in addition to `plugin.json` for the desktop half to be
  picked up; if yes add a minimal `plugin.yaml` wrapper or ship the desktop half as a
  standalone `desktop-plugins/bambu-viewer/` disk plugin (fallback: `<SandboxedFrame
  src="data:…">` with inline HTML — no backend, viewer reads a bundled STL only).

## 7. Test plan

- Unit: SCAD parameter parser (numbers, negative, expressions skipped, `$fn`, strings),
  path sanitising, save round-trip keeps formatting.
- Integration: curl every route against a real workspace design
  (`calibration-test`); render with param change → compare bbox.
- Manual (Fares' Windows Desktop): the M0–M4 checklist; dark + light theme; narrow
  window (<640 px, collapsible pane); remote backend over Tailscale; plugin disabled →
  no errors.
- `hermes plugins validate <path>` and `hermes plugins doctor <path>` clean before hand-off.
