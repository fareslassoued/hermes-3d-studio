# Hermes Desktop 3D Viewer — Hand-off (M0–M4)

**Change:** `desktop-3d-viewer`  
**Branch:** `feat/desktop-3d-viewer`  
**Base:** `071d25c` (imported plugin + brief)  
**Commits:** `e2e0ddf` (M0), `4ebd3c0` (M1), `4dded1c` (M2), `d4ec218` (M3), plus the M4 commit on top.

---

## 1. What works (M0–M4)

### M0 — Desktop viewer skeleton
- Portable unified package layout: `dashboard/manifest.json` + `dashboard/plugin_api.py` (gateway half) and `desktop/plugin.js` (Desktop half), keeping `plugin.json` as the sole root manifest (no `plugin.yaml`).
- FastAPI router mounted at `/api/plugins/3d-studio`, desktop `3D` pane (`panes` area, right sidebar, 440 px) loading the viewer into a data-URL `<SandboxedFrame>`.
- Viewer starts with a spinning three.js demo cube before a design loads; `/viewer`, `/viewer-bundle` and `/static/three.module.min.js` serve the HTML/vendored modules.
- Vendored Three.js (`dashboard/static/vendor/`, `three@0.169.0`, MIT, 687,458 bytes) with `STLLoader.js` + `OrbitControls.js`; no external network calls.
- `hermes plugins validate .` and `hermes plugins doctor .` clean.

### M1 — Model serving + interactive viewer
- Workspace discovery (`$OPENSCAD_MCP_WORKSPACE` or `~/openscad-designs`) with read-only bundled `examples/test-cube` fallback when the workspace is empty.
- `GET /designs`, `GET /design/{name}`, `GET /model/{name}` raw STL (`ETag`, `Last-Modified`, `Cache-Control: no-store`), `GET /model/{name}?format=json` (base64 STL + bbox/volume/triangles/watertight), `GET /model/{name}/meta`, `POST /examples/{name}/copy`.
- Viewer: orbit/zoom/pan, double-click or Fit to frame, material (Standard/Normal) toggle, CAD edges overlay, grid/lighting from theme tokens, HUD with dimensions / triangle count / volume / watertightness; dark + light theme tokens via host `postMessage` and computed styles (no hardcoded hex/rgb colors).
- Read-only bundled example badge + **Copy to workspace** button, which reloads the frame correctly even when the same `test-cube` name was already selected (M1/M2 bugfix included in M3).
- Backend-unavailable fallback card with Retry; standalone HTTP viewer at `/viewer?design=…` also works.

### M2 — Parameters, OpenSCAD CLI rendering, editable source
- `dashboard/scad_parser.py`: discovers top-level literal `.scad` parameters (number, boolean, string, `$fn`, `// @param` and Customizer sections/ranges/options/units), losslessly rewrites matched literal spans preserving comments and CRLF.
- `POST /render` runs OpenSCAD CLI with `--backend=Manifold` when supported (feature-detected), `-D name=value …`, per-design lock, ~60 s timeout with process-group kill, validates parameter names/values, writes only to temp preview storage and returns `stl_url` + base64 STL + metrics; never modifies `.scad`/`exports/`.
- `POST /save` rewrites `.scad` parameter defaults and promotes a fresh `exports/<name>.stl` (keeping the previous valid STL if the render fails; returns 422 with `scad_saved: true` + parsed params).
- `POST /design/{name}/source` + Source tab: editable `.scad` with **Save & Render** / **Revert**; syntax errors return HTTP 422 but keep the last valid STL served; read-only hint + Copy to workspace.
- Parameter sidebar: number inputs/sliders/booleans/selects/text, debounced **Auto-apply** toggle (400 ms), Apply / Save to .scad / Reset, dirty badge.

### M3 — Model-space pin notes + Ask Hermes composer bridge
- `notes.json` persistence in `dashboard/design_store.py`:
  - `get_notes(name)`, `add_note(name, payload)`, `delete_note(name, note_id)` with design-name validation + path containment, read-only bundled refusal, point validation (3 finite non-bool numbers rounded to 3 decimals), stripped non-empty text ≤ 2000 chars, optional author default `"user"` ≤ 64 chars, `secrets.token_hex(6)` id, UTC timestamp, atomic `os.replace`, per-design lock, corrupted-JSON clean 422 (`invalid_notes`).
- Routes: `GET /notes/{name}`, `POST /notes/{name}` (201), `DELETE /notes/{name}/{note_id}`, plus GET/POST/DELETE catchalls under `/notes/{rest:path}` for traversal/nested paths (clean 400 `invalid_name`).
- Viewer pin workflow:
  - **Pin** toggle button (`title="Pin note on model (or Shift+Click)"`, `.active` highlight); Shift+Click also works; normal drag/click without Pin/Shift never pins; pointer-distance threshold (5 px) prevents orbiting while Shift is held from creating a pin.
  - Raycasts only the loaded STL `modelMesh` (not the demo cube/grid); converts between world and model space with an explicit `modelOffset` (currently zero because STL geometry is kept in raw model coordinates), so notes stay anchored to STL/OpenSCAD coordinates across parameter re-renders.
  - Inline pin form (no `window.prompt`/modals): shows captured `(x, y, z)`, textarea, Save note / Cancel.
  - Read-only bundled designs keep notes in session memory (`unsaved — copy to workspace to persist`) so `test-cube` pinning + Ask Hermes can be tested; when the design is later copied to the workspace, the viewer migrates those local notes via `notes-add` on reload.
  - 3D sphere markers (`THREE.SphereGeometry` scaled by model bounding sphere) + projected numbered 2D badges updated each frame (hidden when behind camera/outside viewport or in Source tab); click badge/row selects + highlights.
  - Sidebar **Notes** section with `#index`, coordinates, text, delete button, unsaved marker; notes fetched via `api('notes-list')` on every design load/reload and preserved across preview/save re-renders.
  - **Ask Hermes** button: embedded mode posts `{source:'3d-studio-viewer', type:'ask', design, readonly, params:{changed,current,saved}, note, notes}`; standalone mode formats the block, copies to clipboard and shows an inline readout.
- Desktop plugin:
  - `buildRestCall` supports `notes-list`, `notes-add`, `notes-delete`.
  - `formatAskHermesBlock(data)` emits `[3D model tweak request]`, `design: …`, optional `· params: name=new (was old)` (omitted when unchanged), and `note at point (x.x, y.y, z.z): "…"` for the selected note or all notes; coordinates to one decimal.
  - Ask handler validates `event.source === frameWindow` + `data.source === '3d-studio-viewer'`, calls `host.composer.insertText(sessionId ?? null, block, {mode:'block'})`, focuses on success + notifies, warns on no active composer; never calls `host.composer.submit`. For the directive card it targets that transcript's `sessionId`.

### M4 — Auto-reload, `::model3d` directive, docs handoff
- Live polling in `desktop/plugin.js`:
  - `ctx.setInterval` every 2000 ms calls `GET /model/{name}/meta`; skips when no design selected, while a poll is in-flight, and (feature-detected `sdk.host.paneVisibility` + `sdk.useValue`) while the `3d-studio:viewer` pane is hidden/minimized.
  - Signature `${etag || ''}|${mtime_ms || 0}|${scad_mtime_ms || 0}`; baseline seeded on initial design load, manual Reload, host Copy to workspace, and after `save` / `save-source` / viewer `copy-example` RPC completion.
  - Clean change: updates baseline, refetches `/designs`, posts `{source:'3d-studio-host', type:'reload', design}` (viewer keeps camera). Dirty change (unsaved params or source): keeps edits and shows inline theme-token banner `"Updated on disk — "` with **Reload** (adopts new baseline + reloads viewer keeping camera) and **Dismiss** (adopts new baseline without reloading).
- Shared `ViewerBridge` component (bundle fetch, data-URL `SandboxedFrame`, theme/design/reload `postMessage` bridge, RPC request routing, Ask Hermes, polling, dirty banner) used by both `ViewerPane` and `Model3dDirectiveCard`.
- `::model3d{design="<name>"}` transcript directive:
  - `import * as sdk from '@hermes/plugin-sdk'` namespace import; `sdk.TRANSCRIPT_DIRECTIVE_AREA` referenced only inside `typeof === 'string'` guard (older Desktop builds keep the pane and skip the directive).
  - Shared `$paneSelectedDesign` atom (`sdk.atom`, feature-safe fallback) between `ViewerPane` and card; **Open in 3D pane** sets atom + calls `sdk.host.revealPane?.('3d-studio:viewer')` (feature-detected).
  - Strict design attribute validation `/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/` and rejects `..`; invalid/missing returns `null`.
  - Compact card (`height: 340px`, theme tokens) with header design name + **Open in 3D pane**, `sessionId` passed to `ViewerBridge` (Ask Hermes targets that chat).
  - Viewer compact mode: `{source:'3d-studio-host', type:'design', design, compact:true}` collapses the parameter sidebar (`paramPanelOpen = false`); user can reopen Parameters or pin notes. Standalone also supports `?compact=1`.
- Docs updated: `skills/3d-printing/SKILL.md` (Desktop 3D pane + `::model3d` instruction), `README.md` (tree + Desktop 3D Viewer section + split setup overview), this `docs/handoff.md`.

### Strict guardrails compliance
- No `plugin.yaml` added; `plugin.json` and `mcp.json` untouched; `master`/`main` untouched; no push/PR.
- `desktop/plugin.js`: plain ESM, imports only `@hermes/plugin-sdk`, `react`, `react/jsx-runtime`; no `<script`, `eval(`, `new Function(`, `<webview>`, `allow-same-origin`, `srcdoc`, `window.hermesDesktop`, forbidden `[data-*]`/tour/sidebar selectors; tracked `ctx.setInterval`/`ctx.addEventListener`; zero hardcoded hex/rgb colors.
- `dashboard/static/viewer.html`: zero hardcoded hex/rgb colors, no `window.prompt`/`confirm`/`alert`.
- `dashboard/plugin_api.py`: sync `def` handlers, clean JSON errors (no stack traces), no `StreamingResponse` / `EventSourceResponse` / `.websocket(`.

---

## 2. Exact files added / modified

Relative to base `071d25c`:

**Added**
- `.gitignore`
- `CONTEXT.md`
- `dashboard/design_store.py`
- `dashboard/manifest.json`
- `dashboard/plugin_api.py`
- `dashboard/scad_parser.py`
- `dashboard/static/viewer.html`
- `dashboard/static/vendor/LICENSE`
- `dashboard/static/vendor/VERSION.txt`
- `dashboard/static/vendor/three.module.min.js`
- `dashboard/static/vendor/STLLoader.js`
- `dashboard/static/vendor/OrbitControls.js`
- `desktop/plugin.js`
- `examples/test-cube.scad`
- `examples/test-cube.stl`
- `tests/conftest.py`
- `tests/test_design_store.py`
- `tests/test_plugin_api.py`
- `tests/test_scad_parser.py`
- `docs/adr/0001-dual-surface-ctx-rest-sandboxed-frame.md`
- `docs/adr/0002-portable-plugin-json-unified-package.md`
- `docs/handoff.md`

**Modified**
- `README.md` (repo tree + Desktop 3D Viewer section)
- `skills/3d-printing/SKILL.md` (Desktop 3D pane + `::model3d` directive)

**Untouched**
- `plugin.json`, `mcp.json`, `docs/desktop-3d-viewer.md`, `dashboard/manifest.json` contract.

---

## 3. Backend routes implemented

Base path: `/api/plugins/3d-studio` (router in `dashboard/plugin_api.py`; standalone tests mount the same prefix).

| Method | Path | Purpose | Error codes / statuses |
|---|---|---|---|
| GET | `/viewer` | Serve `dashboard/static/viewer.html` (`no-store`) | 500 `internal_error` |
| GET | `/viewer-bundle` | JSON `{ok, html, version}` with vendored JS inlined as `data:text/javascript;base64,…` for data-URL Desktop frame | 500 `viewer_bundle_failed` |
| GET | `/static/{file}` | Allowlisted vendor assets (`three.module.min.js`, `STLLoader.js`, `OrbitControls.js`, `LICENSE`, `VERSION.txt`) | 404 `not_found`, 500 `internal_error` |
| GET | `/designs?include_examples=1` | List workspace designs; bundled `test-cube` fallback if workspace empty | 500 `internal_error` |
| POST | `/examples/{name}/copy` | Copy bundled example into workspace | 400 `invalid_name`, 404 `unknown_example`, 409 `design_exists`, 500 `copy_failed` |
| GET | `/design/{name}` | `.scad` source + parsed `params` + `model_meta` | 400 `invalid_name`, 404 `design_not_found`/`no_source`, 422 `invalid_stl`, 500 `internal_error` |
| POST | `/design/{name}/source` | Validate + atomically save `.scad`, render + promote new STL; syntax errors keep prior STL | 400 `invalid_name`/`invalid_payload`/`invalid_source`/`readonly_design`/`invalid_params`, 404 `design_not_found`/`no_source`, 413 `source_too_large`, 422 `render_failed` (`scad_saved:true`, `params`)/`invalid_stl`, 503 `openscad_not_found`, 504 `render_timeout`, 500 `internal_error` |
| GET | `/model/{name}/meta` | Metadata for auto-reload: `has_model`, `etag`, `mtime_ms`, `size`, `filename`, `scad_mtime_ms` | 400 `invalid_name`, 404 `design_not_found`, 500 `internal_error` |
| GET | `/model/{name}` | Raw STL (`application/sla`, `ETag`, `Last-Modified`, `no-store`); `?format=json` returns base64 STL + metrics; `&auto_render=1` preview-renders `.scad`-only designs without promoting export | 400 `invalid_name` (including catchall), 404 `design_not_found`/`no_model`, 413 `model_too_large`, 422 `invalid_stl`/`render_failed`, 503 `openscad_not_found`, 504 `render_timeout`, 500 `internal_error` |
| GET | `/renders/{token}` | Serve a temporary preview STL token | 400 `invalid_token`, 404 `render_not_found`, 500 `internal_error` |
| POST | `/render` | Non-destructive OpenSCAD preview render `{design, params}` → `stl_url`, `stl_base64`, metrics, elapsed/backend | 400 `invalid_payload`/`invalid_design`/`invalid_name`/`invalid_params`, 404 `design_not_found`/`no_source`, 422 `render_failed`/`invalid_stl`, 503 `openscad_not_found`, 504 `render_timeout`, 500 `internal_error` |
| POST | `/save` | Rewrite matched top-level parameter defaults in `.scad` + render/promote `exports/<name>.stl` | Same as `/save` path: 400 `invalid_payload`/`invalid_design`/`invalid_name`/`invalid_params`/`readonly_design`, 404 `design_not_found`/`no_source`, 422 `render_failed` (`scad_saved:true`, `params`)/`invalid_stl`, 503 `openscad_not_found`, 504 `render_timeout`, 500 `internal_error` |
| GET | `/notes/{name}` | List pin notes (`readonly:true, notes:[]` for bundled examples; missing/empty `notes.json` → `[]`) | 400 `invalid_name`, 404 `design_not_found`, 422 `invalid_notes`, 500 `notes_unreadable`/`internal_error` |
| POST | `/notes/{name}` | Add pin note (HTTP 201) `{point:[x,y,z], text, author?}`; atomic `notes.json` with per-design lock | 400 `invalid_name`/`invalid_note`/`readonly_design`, 404 `design_not_found`, 422 `invalid_notes`, 500 `notes_write_failed`/`internal_error` |
| DELETE | `/notes/{name}/{note_id}` | Delete pin note by id (`^[A-Za-z0-9_-]{1,64}$`) | 400 `invalid_name`/`invalid_note_id`/`readonly_design`, 404 `design_not_found`/`note_not_found`, 422 `invalid_notes`, 500 `notes_write_failed`/`internal_error` |
| GET/POST/DELETE | `/notes/{rest:path}` | Catchall for nested/traversal note paths | 400 `invalid_name` |
| GET | `/model/{rest:path}` | Catchall for nested/traversal model paths | 400 `invalid_name` |
| GET | `/design/{rest:path}` | Catchall for nested/traversal design paths | 400 `invalid_name` |

All error bodies use the clean JSON shape `{"ok": false, "error": "<code>", "message": "…", ...extra}`; stack traces are logged server-side only. Notes errors can include extra fields only where noted for save/source (`scad_saved`, `params`).

---

## 4. Deviations from `docs/desktop-3d-viewer.md` & rationale

1. **Dual-surface backend + data-URL `<SandboxedFrame>` over `ctx.rest` + `postMessage` (ADR-0001)** instead of the brief's direct gateway URL `<SandboxedFrame src={gatewayBase + '/api/plugins/3d-studio/viewer?design=…'}>`.
   - Hermes gates every `/api/plugins/<id>/*` route behind auth; raw gateway URLs/credentials are not exposed to desktop plugins; opaque-origin iframes cannot attach gateway auth headers; remote VPS requests would 401.
   - The standard HTTP routes from the brief still exist for curl/standalone/webapp use; JSON endpoints `/viewer-bundle`, `/model/{name}?format=json`, `/model/{name}/meta` carry the same data over `ctx.rest`. Viewer HTML is loaded as `data:text/html;base64,…` with import-map entries rewritten to `data:text/javascript;base64,…` vendor modules.
2. **Portable `plugin.json` without `plugin.yaml` (ADR-0002)**.
   - Adding `plugin.yaml` would shadow `plugin.json` in Hermes's plugin loader and stop `mcp.json`/portable skills from loading; Hermes natively discovers `dashboard/manifest.json` + `dashboard/plugin_api.py` and `desktop/plugin.js` inside a `plugin.json`-only package. `dashboard/manifest.json` `"name"`, `plugin.json` `"name"` and desktop `id` are all `3d-studio`.
3. **Vendored `three@0.169.0` single-file ESM** (687,458 bytes, MIT, `VERSION.txt`) rather than `0.170.0` named in the brief.
   - Keeps a single-file ESM module that works both in the import map (`./static/three.module.min.js`) and inlined as a `data:` URL in `/viewer-bundle` (verified with STLLoader/OrbitControls and the full route smoke test). Upgrading later is a drop-in replacement of `three.module.min.js` + `VERSION.txt` (bundle cache keys on mtime).
4. **Editable Source tab + debounced Auto-apply toggle** (`POST /design/{name}/source`, 400 ms debounce) beyond the brief's Apply/Save-only panel.
   - Confirmed with the user during M2: direct `.scad` editing is needed for tweaks outside parsed literal parameters; saving source renders + promotes a new STL, and a syntax/render failure returns 422 with `scad_saved: true` while preserving the previous valid STL so the viewer keeps showing a usable mesh. Auto-apply debounces preview renders to avoid OpenSCAD spam while dragging sliders.
5. **Additional supporting endpoints** not spelled out in the brief's route table:
   - `GET /model/{name}/meta` (auto-reload polling signature), `GET /viewer-bundle` (Desktop data-URL transport), `DELETE /notes/{name}/{note_id}` (notes deletion), `POST /design/{name}/source` (Source tab), and explicit catchall routes for `/model`, `/design`, `/notes` traversal paths.
6. **No SSE/WebSocket streaming**: brief allowed "poll headers every 2 s (or backend SSE)"; implementation uses 2 s `ctx.setInterval` polling + `/model/{name}/meta` to comply with the sync-FastAPI/custom-surface guardrails (no `StreamingResponse`/`EventSourceResponse`/`.websocket(`).
7. **Inline `::model3d` card compact mode**: `{source:'3d-studio-host', type:'design', design, compact:true}` collapses the parameter sidebar in `viewer.html`; clicking **Open in 3D pane** selects the design via shared atom and reveals `3d-studio:viewer` when `host.revealPane` exists (feature-detected for older Desktop builds).
8. **Read-only bundled example pin notes**: stored in viewer session memory (`unsaved — copy to workspace to persist`) rather than rejected, so M3 can be exercised on `test-cube` before copying. Copying to workspace lets the viewer migrate those local notes to `notes.json` via `notes-add` on the next writable load.

---

## 5. Step-by-step test instructions (Windows Hermes Desktop + remote Linux VPS gateway)

### 5.1 Windows Desktop half install

Copy only the desktop half (`desktop/plugin.js`) into the per-user Desktop plugins folder. On Windows, Hermes Desktop uses `%LOCALAPPDATA%\hermes\desktop-plugins\<id>\plugin.js` by default (falling back to legacy `%USERPROFILE%\.hermes` only if `%LOCALAPPDATA%\hermes` does not exist, or `$HERMES_HOME` when explicitly set) and hot-reloads on save.

**PowerShell (from a Windows checkout of the repo):**

```powershell
New-Item -ItemType Directory -Force -Path "$env:LOCALAPPDATA\hermes\desktop-plugins\3d-studio" | Out-Null
Copy-Item -Force .\desktop\plugin.js "$env:LOCALAPPDATA\hermes\desktop-plugins\3d-studio\plugin.js"
Get-Item "$env:LOCALAPPDATA\hermes\desktop-plugins\3d-studio\plugin.js"
```

**Or from the Linux repo/VPS over `scp` to Windows:**

```sh
scp desktop/plugin.js '<windows-user>@<windows-host>:C:/Users/<windows-user>/AppData/Local/hermes/desktop-plugins/3d-studio/plugin.js'
```

Then in Hermes Desktop:
1. Open **Settings → Plugins** (or save/reload plugins in the app; restart Desktop if it was not already watching the `desktop-plugins` root).
2. Confirm **3D Studio** (`3d-studio`) is listed/enabled. If disabled, enable it.
3. Open a chat and reveal the right-sidebar **3D** pane (pane id `3d-studio:viewer`). Saving `plugin.js` again hot-reloads the desktop half.

### 5.2 Linux VPS gateway backend half install / enable

Run on the Linux VPS (same host as OpenSCAD and `$OPENSCAD_MCP_WORKSPACE`):

```sh
# From a checkout of the repo:
mkdir -p ~/.hermes/plugins/3d-studio
rsync -a --delete --exclude .git --exclude tests --exclude .pytest_cache ./ ~/.hermes/plugins/3d-studio/

# Validate/doctor the installed copy, then enable the portable plugin:
hermes plugins validate ~/.hermes/plugins/3d-studio
hermes plugins doctor ~/.hermes/plugins/3d-studio
hermes plugins enable 3d-studio
hermes plugins list
```

Alternative install path if you prefer Hermes's installer instead of the manual copy:

```sh
hermes plugins install <repo>
hermes plugins enable 3d-studio
```

Set environment variables in `~/.hermes/.env` (env only — no secrets in `mcp.json`):

```dotenv
OPENSCAD_PATH=/home/<vps-user>/.local/bin/openscad
OPENSCAD_MCP_WORKSPACE=/home/<vps-user>/openscad-designs
```

Verify the OpenSCAD binary and Manifold support:

```sh
/home/<vps-user>/.local/bin/openscad --version
/home/<vps-user>/.local/bin/openscad --help | grep -i manifold
```

Reload MCP + gateway so the `openscad`/`bambu` MCP servers and the dashboard router are active:

1. In Hermes chat, send `/reload mcp` (publishes `mcp__openscad__*` / `mcp__bambu__*`).
2. Restart the gateway service: `hermes gateway restart`, then `hermes gateway status`.
3. Hot-mount verification: if the running gateway supports plugin hot-mount, wait for the `3d-studio` router to appear without restarting; otherwise the restart above mounts `dashboard/plugin_api.py` at `/api/plugins/3d-studio/*`. The Desktop half authenticates through `ctx.rest`, so verify end-to-end in Desktop → 3D pane (the pane loading designs/status **Ready** proves the backend mount). For a direct local check of the router independent of gateway auth, the repo tests + uvicorn smoke below exercise every route.

### 5.3 M0–M4 verification checklist (Windows Desktop ↔ VPS)

**M0 — skeleton**
- [ ] `hermes plugins validate .` and `hermes plugins doctor .` pass in the repo (and on `~/.hermes/plugins/3d-studio`).
- [ ] Right-sidebar **3D** pane appears in Desktop with toolbar/status bar/frame; if no designs exist yet, the spinning cube shows in the frame.
- [ ] `ctx.rest` calls succeed (`Ready` status, no "3D backend unavailable"); toggle dark/light theme → viewer grid/cube/materials follow theme tokens.

**M1 — model serving + viewer**
- [ ] Design picker lists workspace designs; empty workspace shows `test-cube (bundled)` + `read-only` badge + **Copy to workspace**.
- [ ] Select design → STL renders; orbit (drag), zoom (wheel), pan (right-drag), **Fit** and double-click re-fit; **Material** toggles Standard/Normal; **Edges** toggles CAD lines; HUD shows `W × D × H mm · N tris · V mm³ · watertight/open`.
- [ ] Resize window narrow (`< 640px`): toolbar wraps/remains usable; **Parameters** toggle collapses/expands the right panel.
- [ ] Backend-disabled fallback: disable `3d-studio` on the gateway (or stop the backend) → existing frame/pane shows **"3D backend unavailable"** with **Retry**; re-enable + Retry recovers. No unhandled errors/stack traces.
- [ ] Copy to workspace on bundled `test-cube` (even when already selected) reloads as writable (badge disappears, Source/params become editable).

**M2 — parameters + source**
- [ ] Select writable `test-cube`; params panel lists `width`, `depth`, `height`, `chamfer`, `label_style`, `$fn` with groups/comments/ranges.
- [ ] Change `width` 20 → 35, click **Apply** → HUD dims update to `35 × 20 × 15` (preview keeps camera; `.scad` unchanged). Toggle **Auto-apply** and drag a slider → preview renders after debounce.
- [ ] **Save to .scad** → source defaults updated (`width = 30;` etc.) and HUD/metrics match new export; status/Ready; no false reload banner.
- [ ] **Reset** restores saved values + re-previews if changed.
- [ ] **Source** tab: edit `width = 42;` → **Save & Render** → HUD shows `42 × 20 × 22` etc.; break syntax (`cube([;`) → **Save & Render** shows the 422 render error, source is kept/dirty state synced, previous valid STL remains displayed/served.
- [ ] **Revert** restores last saved source; read-only bundled design disables Save and shows read-only hint + Copy to workspace.

**M3 — pin notes + Ask Hermes**
- [ ] With Pin mode OFF and Shift not held, click/drag always orbits/pans; no accidental pin.
- [ ] Enable **Pin** toggle (`.active`) or hold **Shift** and click the STL mesh → inline note form appears with captured `(x, y, z)`; Save Note adds note; Cancel/Escape closes without saving. Shift-dragging does not create a pin.
- [ ] Notes sidebar lists `#1 (x, y, z)` + text; numbered sphere + 2D badge appear on model; moving camera updates badge projection and hides behind-camera badges; clicking badge/row selects/highlights both.
- [ ] Change params / Apply / Save → note markers re-project at the same model-space coordinates (survive re-renders). Reload design → notes persist from `<workspace>/<design>/notes.json`. Delete note removes it from list/model/`notes.json`.
- [ ] On bundled read-only `test-cube`, adding a note keeps it locally with `(unsaved — copy to workspace to persist)` and Ask Hermes includes it; after **Copy to workspace** + reload, local note migrates to `notes.json`.
- [ ] Change a param (e.g. `width=35`, unsaved) and select a note → **Ask Hermes** inserts into active chat composer:
  ```text
  [3D model tweak request]
  design: test-cube · params: width=35 (was 20)
  note at point (12.4, -3.1, 8.0): "this edge digs into the basket"
  ```
  and focuses the composer; message is **not** auto-sent. With no active composer, warning toast **"No active chat composer"** appears. Standalone `/viewer` mode shows inline readout/copy.
- [ ] Notes API errors in Desktop stay readable (e.g. invalid/read-only/traversal → clean message, no stack).

**M4 — auto-reload + directive**
- [ ] Open a design in the 3D pane. From another process, modify the design via `openscad` MCP (`update_design`) or edit/replace its `.scad`/exported STL. With a clean viewer, the pane auto-reloads within ~2 s (camera stays put; design metadata in HUD updates).
- [ ] Make an unsaved parameter tweak (or edit source) and trigger an external disk update → **"Updated on disk — Reload / Dismiss"** banner appears above the frame. **Dismiss** keeps edits and adopts the new baseline; **Reload** loads the disk version (camera preserved) and adopts the baseline. Saving via viewer/Copy to workspace does not trigger a false banner.
- [ ] Hide/minimize/switch away from the `3d-studio:viewer` pane (desktop build with `paneVisibility`) → polling skips while hidden; returning/shown resumes polling.
- [ ] In a chat where Hermes created/updated a design, have it emit a standalone paragraph:
  ```text
  ::model3d{design="test-cube"}
  ```
  → compact 340 px bordered card renders inline with design header + **Open in 3D pane** + interactive viewer (Parameters collapsed; expandable; Pin/Ask Hermes work). Clicking **Open in 3D pane** reveals the 3D pane with that design selected.
- [ ] Ask Hermes inside the inline card targets **that chat's composer** (`sessionId`), not whichever chat is active side-by-side.
- [ ] Invalid directive design (`::model3d{design="../secret"}`) renders nothing; on an older Desktop without `TRANSCRIPT_DIRECTIVE_AREA`, the 3D pane still loads and the directive shows as plain text.
- [ ] Dark + light theme toggle across pane + directive card; no hardcoded color artifacts; narrow window `< 640px` still usable.

---

## 6. What was verified (exact commands + pasted outputs)

### 6.1 Full `pytest -v` output

Command:

```sh
python3 -m pytest -v
```

Output:

```text
============================= test session starts ==============================
platform linux -- Python 3.11.15, pytest-9.0.2, pluggy-1.6.0 -- python3
cachedir: .pytest_cache
rootdir: <repo>
plugins: asyncio-1.3.0, anyio-4.12.1, timeout-2.4.0
asyncio: mode=Mode.STRICT, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 68 items

tests/test_design_store.py::test_validate_design_name_accepts_and_rejects PASSED [  1%]
tests/test_design_store.py::test_workspace_root_env_or_default PASSED    [  2%]
tests/test_design_store.py::test_analyze_stl_binary_cube_metrics PASSED  [  4%]
tests/test_design_store.py::test_analyze_stl_ascii_matches_binary PASSED [  5%]
tests/test_design_store.py::test_analyze_stl_open_mesh_not_watertight PASSED [  7%]
tests/test_design_store.py::test_analyze_stl_invalid_and_empty PASSED    [  8%]
tests/test_design_store.py::test_list_designs_missing_workspace_falls_back_to_bundled PASSED [ 10%]
tests/test_design_store.py::test_list_designs_empty_workspace_dir_falls_back PASSED [ 11%]
tests/test_design_store.py::test_list_designs_workspace_and_include_examples PASSED [ 13%]
tests/test_design_store.py::test_list_designs_does_not_duplicate_workspace_test_cube PASSED [ 14%]
tests/test_design_store.py::test_copy_example_creates_workspace_design PASSED [ 16%]
tests/test_design_store.py::test_resolve_model_prefers_newest_export_and_falls_back PASSED [ 17%]
tests/test_design_store.py::test_resolve_model_bundled_readonly_and_missing PASSED [ 19%]
tests/test_design_store.py::test_model_meta_and_model_json PASSED        [ 20%]
tests/test_design_store.py::test_model_json_too_large PASSED             [ 22%]
tests/test_design_store.py::test_symlink_escape_rejected PASSED          [ 23%]
tests/test_design_store.py::test_missing_openscad_returns_503 PASSED     [ 25%]
tests/test_design_store.py::test_render_preview_with_fake_cli_and_preview_route_token PASSED [ 26%]
tests/test_design_store.py::test_render_timeout_returns_504_and_releases_lock PASSED [ 27%]
tests/test_design_store.py::test_save_source_fake_syntax_error_preserves_previous_stl PASSED [ 29%]
tests/test_design_store.py::test_save_and_source_validation_and_readonly PASSED [ 30%]
tests/test_design_store.py::test_per_design_lock_serializes_concurrent_renders PASSED [ 32%]
tests/test_design_store.py::test_per_design_lock_released_after_error PASSED [ 33%]
tests/test_design_store.py::test_rewrite_preserves_crlf_and_save_live_local_openscad PASSED [ 35%]
tests/test_design_store.py::test_notes_bundled_readonly_and_workspace_crud PASSED [ 36%]
tests/test_design_store.py::test_notes_validation_and_corrupt_file PASSED [ 38%]
tests/test_design_store.py::test_notes_survive_render_preview_and_save PASSED [ 39%]
tests/test_design_store.py::test_notes_path_escape_rejected PASSED       [ 41%]
tests/test_design_store.py::test_list_designs_skips_inner_symlink_escape PASSED [ 42%]
tests/test_design_store.py::test_json_model_size_cap_enforced_across_render_auto_render_and_save PASSED [ 44%]
tests/test_design_store.py::test_param_override_caps_and_private_render_dir PASSED [ 45%]
tests/test_plugin_api.py::test_manifest_contract PASSED                  [ 47%]
tests/test_plugin_api.py::test_standalone_load_exports_router_without_dashboard_on_sys_path PASSED [ 48%]
tests/test_plugin_api.py::test_viewer_route_headers_and_html PASSED      [ 50%]
tests/test_plugin_api.py::test_static_vendor_allowlist_and_content_types PASSED [ 51%]
tests/test_plugin_api.py::test_static_unknown_and_traversal_are_json_404 PASSED [ 52%]
tests/test_plugin_api.py::test_viewer_bundle_inlines_vendored_modules_without_external_urls PASSED [ 54%]
tests/test_plugin_api.py::test_viewer_bundle_stable_and_cached PASSED    [ 55%]
tests/test_plugin_api.py::test_designs_empty_workspace_falls_back_to_bundled PASSED [ 57%]
tests/test_plugin_api.py::test_designs_lists_workspace_and_include_examples PASSED [ 58%]
tests/test_plugin_api.py::test_copy_example_endpoint PASSED              [ 60%]
tests/test_plugin_api.py::test_model_raw_json_and_meta PASSED            [ 61%]
tests/test_plugin_api.py::test_model_traversal_names_are_clean_400_json PASSED [ 63%]
tests/test_plugin_api.py::test_model_json_size_cap PASSED                [ 64%]
tests/test_plugin_api.py::test_design_info_route_read_only_source PASSED [ 66%]
tests/test_plugin_api.py::test_model_meta_no_model_workspace_design PASSED [ 67%]
tests/test_plugin_api.py::test_design_endpoint_includes_parsed_params PASSED [ 69%]
tests/test_plugin_api.py::test_render_missing_openscad_and_timeout_are_clean_json PASSED [ 70%]
tests/test_plugin_api.py::test_live_render_save_and_edit_source PASSED   [ 72%]
tests/test_plugin_api.py::test_source_syntax_error_is_422_and_preserves_last_valid_export PASSED [ 73%]
tests/test_plugin_api.py::test_readonly_save_source_and_validation_errors PASSED [ 75%]
tests/test_plugin_api.py::test_live_bundled_readonly_preview_works_without_touching_example PASSED [ 76%]
tests/test_plugin_api.py::test_auto_render_creates_preview_for_scad_only_design PASSED [ 77%]
tests/test_plugin_api.py::test_notes_routes_crud_validation_and_traversal PASSED [ 79%]
tests/test_plugin_api.py::test_notes_survive_render_and_save PASSED      [ 80%]
tests/test_plugin_api.py::test_post_traversal_catchalls_return_400_json PASSED [ 82%]
tests/test_scad_parser.py::test_parse_literal_types_negatives_and_special PASSED [ 83%]
tests/test_scad_parser.py::test_skips_computed_expressions_arrays_calls_and_bodies PASSED [ 85%]
tests/test_scad_parser.py::test_sections_and_hidden PASSED               [ 86%]
tests/test_scad_parser.py::test_param_directive_and_customizer_ranges PASSED [ 88%]
tests/test_scad_parser.py::test_real_bundled_example_parameters PASSED   [ 89%]
tests/test_scad_parser.py::test_comment_markers_inside_strings_do_not_confuse_parser PASSED [ 91%]
tests/test_scad_parser.py::test_value_offsets_point_at_literal_spans PASSED [ 92%]
tests/test_scad_parser.py::test_rewrite_is_lossless_and_only_changes_matched_spans PASSED [ 94%]
tests/test_scad_parser.py::test_rewrite_multiple_and_noop PASSED         [ 95%]
tests/test_scad_parser.py::test_rewrite_rejects_bad_value_types PASSED   [ 97%]
tests/test_scad_parser.py::test_public_parameters_strip_offsets PASSED   [ 98%]
tests/test_scad_parser.py::test_parse_and_rewrite_after_include_and_use PASSED [100%]

============================== 68 passed in 2.57s ==============================
```

### 6.2 `hermes plugins validate .`

Command:

```sh
hermes plugins validate .
```

Output:

```text
✓ portable manifest — plugin.json parses (Agent Plugins v1)
✓ manifest fields — name present
✓ config schema — not declared
✓ security scan — safe
✓ desktop surface — stays inside the plugin SDK surface
◆ Isolation — portable plugin (no Python): runs anywhere

Validation passed.
```

### 6.3 `hermes plugins doctor .`

Command:

```sh
hermes plugins doctor .
```

Output:

```text
Plugin Doctor: <repo>
  manifest: 3d-studio 0.1.0 (standalone)
  OK: runtime discovery, manifest parsing, import, and registration passed
  registrations: 0 tool(s), 0 hook(s)
```

### 6.4 Live `uvicorn` + `curl` end-to-end smoke test

Environment used:
- Workspace: `/tmp/opencode/m4-smoke` (empty at start; populated via `/examples/test-cube/copy`).
- OpenSCAD: `~/.local/bin/openscad` (`OpenSCAD version 2026.12.29`, Manifold backend).
- Server: temporary `/tmp/opencode/run_m4_server.py` mounts `dashboard/plugin_api.py`'s router standalone under `/api/plugins/3d-studio` on `127.0.0.1:18765`.

Server start command:

```sh
OPENSCAD_MCP_WORKSPACE=/tmp/opencode/m4-smoke \
OPENSCAD_PATH=~/.local/bin/openscad \
python3 /tmp/opencode/run_m4_server.py
```

**`GET /viewer`**

```sh
curl -sS -D - -o /tmp/opencode/viewer.html http://127.0.0.1:18765/api/plugins/3d-studio/viewer
```

```text
HTTP/1.1 200 OK
date: Tue, 29 Dec 2026 13:25:26 GMT
server: uvicorn
cache-control: no-store
content-length: 75850
content-type: text/html; charset=utf-8
```

**`GET /viewer-bundle`**

```sh
curl -sS -o /tmp/opencode/viewer-bundle.json -w '%{http_code} %{size_download}\n' http://127.0.0.1:18765/api/plugins/3d-studio/viewer-bundle
python3 -c "import json; d=json.load(open('/tmp/opencode/viewer-bundle.json')); print('ok=', d['ok'], 'version=', d['version'], 'html_bytes=', len(d['html']), 'data_urls=', d['html'].count('data:text/javascript;base64,'), 'static_refs=', d['html'].count('./static/'), 'http_refs=', d['html'].count('http://') + d['html'].count('https://'))"
```

```text
200 1051434
ok= True version= 0.1.0 html_bytes= 1047974 data_urls= 3 static_refs= 0 http_refs= 0
```

**`GET /static/three.module.min.js`**

```sh
curl -sS -D - -o /tmp/opencode/three.module.min.js http://127.0.0.1:18765/api/plugins/3d-studio/static/three.module.min.js
```

```text
HTTP/1.1 200 OK
date: Tue, 29 Dec 2026 13:25:29 GMT
server: uvicorn
cache-control: no-store
content-length: 687458
content-type: application/javascript; charset=utf-8
```

**`GET /designs` (empty workspace fallback to bundled `test-cube`)**

```sh
curl -sS http://127.0.0.1:18765/api/plugins/3d-studio/designs
```

```json
{"ok":true,"workspace":"/tmp/opencode/m4-smoke","workspace_empty":true,"has_openscad":true,"designs":[{"name":"test-cube","readonly":true,"source":"bundled","has_scad":true,"has_model":true,"scad_file":"test-cube.scad","model_file":"test-cube.stl","updated_ms":1798549387209,"scad_mtime_ms":1798549387061,"model_mtime_ms":1798549387209}]}
```

**`POST /examples/test-cube/copy`**

```sh
curl -sS -w '\nHTTP %{http_code}\n' -X POST http://127.0.0.1:18765/api/plugins/3d-studio/examples/test-cube/copy
```

```text
{"ok":true,"name":"test-cube","readonly":false,"source":"workspace","workspace":"/tmp/opencode/m4-smoke"}
HTTP 200
```

**`GET /design/test-cube`**

```sh
curl -sS -o /tmp/opencode/design.json -w 'GET /design/test-cube -> HTTP %{http_code} %{size_download} bytes\n' http://127.0.0.1:18765/api/plugins/3d-studio/design/test-cube
python3 -c "import json; d=json.load(open('/tmp/opencode/design.json')); print('ok=', d['ok'], 'readonly=', d['readonly'], 'params=', [(p['name'], p['value']) for p in d['params']], 'has_model=', d['has_model'])"
```

```text
GET /design/test-cube -> HTTP 200 2548 bytes
ok= True readonly= False params= [('width', 20), ('depth', 20), ('height', 15), ('chamfer', True), ('label_style', 'clean'), ('$fn', 32)] has_model= True
```

**`GET /model/test-cube` (raw STL)**

```sh
curl -sS -D /tmp/opencode/model-headers.txt -o /tmp/opencode/model.stl -w 'GET /model/test-cube -> HTTP %{http_code} %{size_download} bytes\n' http://127.0.0.1:18765/api/plugins/3d-studio/model/test-cube
cat /tmp/opencode/model-headers.txt
sha256sum /tmp/opencode/model.stl
```

```text
GET /model/test-cube -> HTTP 200 2801 bytes
HTTP/1.1 200 OK
date: Tue, 29 Dec 2026 13:25:42 GMT
server: uvicorn
etag: "045b72f36a6ac68219b1182daaecc571"
last-modified: Tue, 29 Dec 2026 13:25:38 GMT
cache-control: no-store
content-length: 2801
content-type: application/sla

045b72f36a6ac68219b1182daaecc571de55171af447e800a504aa2f8e727fa5  /tmp/opencode/model.stl
```

**`GET /model/test-cube?format=json`**

```sh
curl -sS -o /tmp/opencode/model.json -w 'GET /model/test-cube?format=json -> HTTP %{http_code} %{size_download} bytes\n' 'http://127.0.0.1:18765/api/plugins/3d-studio/model/test-cube?format=json'
python3 -c "import json; d=json.load(open('/tmp/opencode/model.json')); print('ok=', d['ok'], 'bbox_size=', d['bbox']['size'], 'triangles=', d['triangles'], 'watertight=', d['watertight'], 'volume=', round(d['volume'], 2), 'etag=', d['etag'])"
```

```text
GET /model/test-cube?format=json -> HTTP 200 4214 bytes
ok= True bbox_size= [20.0, 20.0, 15.0] triangles= 20 watertight= True volume= 5420.39 etag= "045b72f36a6ac68219b1182daaecc571"
```

**`GET /model/test-cube/meta` (before edits)**

```sh
curl -sS -w '\nHTTP %{http_code}\n' http://127.0.0.1:18765/api/plugins/3d-studio/model/test-cube/meta
```

```json
{"ok":true,"name":"test-cube","readonly":false,"source":"workspace","has_model":true,"etag":"\"045b72f36a6ac68219b1182daaecc571\"","mtime_ms":1798550738159,"size":2801,"filename":"test-cube.stl","scad_mtime_ms":1798550738159}
HTTP 200
```

**`POST /render` with real OpenSCAD (`width=35`) + non-destructive check**

```sh
curl -sS -o /tmp/opencode/render.json -w 'POST /render width=35 -> HTTP %{http_code} %{time_total}s\n' \
  -X POST -H 'Content-Type: application/json' \
  -d '{"design":"test-cube","params":{"width":35}}' \
  http://127.0.0.1:18765/api/plugins/3d-studio/render
python3 -c "import json; d=json.load(open('/tmp/opencode/render.json')); print('ok=', d['ok'], 'bbox_size=', d['bbox']['size'], 'triangles=', d['triangles'], 'watertight=', d['watertight'], 'backend=', d['backend'], 'elapsed_ms=', d['elapsed_ms'], 'stl_url=', d['stl_url'])"
curl -sS -o /tmp/opencode/design-after-render.json http://127.0.0.1:18765/api/plugins/3d-studio/design/test-cube
python3 -c "import json; d=json.load(open('/tmp/opencode/design-after-render.json')); print('after preview: width=', {p['name']: p['value'] for p in d['params']}['width'])"
```

```text
POST /render width=35 -> HTTP 200 0.049151s
ok= True bbox_size= [35.0, 20.0, 15.0] triangles= 20 watertight= True backend= manifold elapsed_ms= 22 stl_url= /api/plugins/3d-studio/renders/0af3d4bb0e3df24b17af6663878048fa
after preview: width= 20
```

**`POST /save` (`width=30, height=22`) + meta/model after save**

```sh
curl -sS -o /tmp/opencode/save.json -w 'POST /save width=30 height=22 -> HTTP %{http_code} %{time_total}s\n' \
  -X POST -H 'Content-Type: application/json' \
  -d '{"design":"test-cube","params":{"width":30,"height":22}}' \
  http://127.0.0.1:18765/api/plugins/3d-studio/save
python3 -c "import json; d=json.load(open('/tmp/opencode/save.json')); print('ok=', d['ok'], 'design=', d['design'], 'bbox_size=', d['bbox']['size'], 'width_in_scad=', 'width = 30;' in d['scad'], 'height_in_scad=', 'height = 22;' in d['scad'], 'model_meta_etag=', d['model_meta']['etag'], 'elapsed_ms=', d['elapsed_ms'])"
curl -sS -w '\nHTTP %{http_code}\n' http://127.0.0.1:18765/api/plugins/3d-studio/model/test-cube/meta
curl -sS -o /tmp/opencode/model-after-save.json -w 'GET /model/test-cube?format=json -> HTTP %{http_code}\n' 'http://127.0.0.1:18765/api/plugins/3d-studio/model/test-cube?format=json'
python3 -c "import json; d=json.load(open('/tmp/opencode/model-after-save.json')); print('after save: bbox_size=', d['bbox']['size'], 'etag=', d['etag'])"
```

```text
POST /save width=30 height=22 -> HTTP 200 0.033539s
ok= True design= test-cube bbox_size= [30.0, 20.0, 22.0] width_in_scad= True height_in_scad= True model_meta_etag= "e13a8689ff8fd573630370b0e651a61b" elapsed_ms= 26
{"ok":true,"name":"test-cube","readonly":false,"source":"workspace","has_model":true,"etag":"\"e13a8689ff8fd573630370b0e651a61b\"","mtime_ms":1798550746807,"size":2813,"filename":"test-cube.stl","scad_mtime_ms":1798550746785}
HTTP 200
GET /model/test-cube?format=json -> HTTP 200
after save: bbox_size= [30.0, 20.0, 22.0] etag= "e13a8689ff8fd573630370b0e651a61b"
```

**`POST /design/test-cube/source` — valid source edit**

```sh
curl -sS -o /tmp/opencode/source-valid.json -w 'POST /design/test-cube/source (valid) -> HTTP %{http_code} %{time_total}s\n' \
  -X POST -H 'Content-Type: application/json' \
  -d '{"scad":"width = 42;\ndepth = 20;\nheight = 22;\nchamfer = true;\nlabel_style = \"clean\";\n$fn = 32;\ncube([width, depth, height]);\n"}' \
  http://127.0.0.1:18765/api/plugins/3d-studio/design/test-cube/source
python3 -c "import json; d=json.load(open('/tmp/opencode/source-valid.json')); print('ok=', d['ok'], 'bbox_size=', d['bbox']['size'], 'width=', {p['name']: p['value'] for p in d['params']}['width'], 'model_meta_etag=', d['model_meta']['etag'])"
```

```text
POST /design/test-cube/source (valid) -> HTTP 200 0.032295s
ok= True bbox_size= [42.0, 20.0, 22.0] width= 42 model_meta_etag= "484225a1e4bd323c7231dfe1478a82a6"
```

**`POST /design/test-cube/source` — invalid syntax → 422, previous STL preserved**

```sh
curl -sS -o /tmp/opencode/model-before-bad.stl http://127.0.0.1:18765/api/plugins/3d-studio/model/test-cube
sha256sum /tmp/opencode/model-before-bad.stl
curl -sS -w '\nHTTP %{http_code}\n' -X POST -H 'Content-Type: application/json' \
  -d '{"scad":"width = 42;\ncube([; // broken\n"}' \
  http://127.0.0.1:18765/api/plugins/3d-studio/design/test-cube/source
curl -sS -o /tmp/opencode/model-after-bad.stl -w 'GET /model/test-cube after bad source -> HTTP %{http_code}\n' http://127.0.0.1:18765/api/plugins/3d-studio/model/test-cube
sha256sum /tmp/opencode/model-before-bad.stl /tmp/opencode/model-after-bad.stl
curl -sS http://127.0.0.1:18765/api/plugins/3d-studio/model/test-cube/meta
```

```text
484225a1e4bd323c7231dfe1478a82a6f0e3f306d96a52f0f3018b23043d463c  /tmp/opencode/model-before-bad.stl
{"ok":false,"error":"render_failed","message":"ERROR: Parser error: syntax error in file test-cube.scad, line 2\nERROR: Can't parse file '/tmp/opencode/m4-smoke/test-cube/test-cube.scad'!","scad_saved":true,"params":[{"name":"width","value":42,"type":"number","section":null,"comment":null,"min":null,"max":null,"step":null,"unit":null,"options":null}]}
HTTP 422
GET /model/test-cube after bad source -> HTTP 200
484225a1e4bd323c7231dfe1478a82a6f0e3f306d96a52f0f3018b23043d463c  /tmp/opencode/model-before-bad.stl
484225a1e4bd323c7231dfe1478a82a6f0e3f306d96a52f0f3018b23043d463c  /tmp/opencode/model-after-bad.stl
{"ok":true,"name":"test-cube","readonly":false,"source":"workspace","has_model":true,"etag":"\"484225a1e4bd323c7231dfe1478a82a6\"","mtime_ms":1798550749915,"size":1497,"filename":"test-cube.stl","scad_mtime_ms":1798550752206}
```

**Notes CRUD: `POST /notes/test-cube` → `GET /notes/test-cube` → `DELETE /notes/test-cube/{id}`**

```sh
curl -sS -w '\nHTTP %{http_code}\n' -X POST -H 'Content-Type: application/json' \
  -d '{"point":[12.4,-3.1,8.0],"text":"this edge digs into the basket"}' \
  http://127.0.0.1:18765/api/plugins/3d-studio/notes/test-cube
```

```text
{"ok":true,"design":"test-cube","note":{"id":"5c5fd203a5fc","point":[12.4,-3.1,8.0],"text":"this edge digs into the basket","author":"user","created":"2026-12-29T13:25:55.100Z"},"notes":[{"id":"5c5fd203a5fc","point":[12.4,-3.1,8.0],"text":"this edge digs into the basket","author":"user","created":"2026-12-29T13:25:55.100Z"}]}
HTTP 201
```

```sh
curl -sS -w '\nHTTP %{http_code}\n' http://127.0.0.1:18765/api/plugins/3d-studio/notes/test-cube
```

```text
{"ok":true,"design":"test-cube","readonly":false,"notes":[{"id":"5c5fd203a5fc","point":[12.4,-3.1,8.0],"text":"this edge digs into the basket","author":"user","created":"2026-12-29T13:25:55.100Z"}]}
HTTP 200
```

```sh
curl -sS -w '\nHTTP %{http_code}\n' -X DELETE http://127.0.0.1:18765/api/plugins/3d-studio/notes/test-cube/5c5fd203a5fc
```

```text
{"ok":true,"design":"test-cube","deleted":"5c5fd203a5fc","notes":[]}
HTTP 200
```

Clean teardown: `kill <uvicorn-pid>` (SIGTERM, exit 143) and `rm -rf /tmp/opencode/m4-smoke /tmp/opencode/run_m4_server.py` plus temporary JSON/STL files.

### 6.5 Static guardrail checks

- `node --check desktop/plugin.js` → exit 0 (no output).
- Extracted `<script type="module">` from `dashboard/static/viewer.html` → `node --check /tmp/opencode/viewer-check.mjs` → exit 0.
- `grep -nE "#[0-9a-fA-F]{3,8}\b|rgb\(|rgba\(" desktop/plugin.js dashboard/static/viewer.html` → no matches.
- `grep -nE "window\.(prompt|confirm|alert)|allow-same-origin|srcdoc|window\.hermesDesktop|StreamingResponse|EventSourceResponse|\.websocket\(" desktop/plugin.js dashboard/static/viewer.html dashboard/plugin_api.py` → no matches.
- `grep -nE "<script|createElement\('script'\)|<webview>|\[data-slot|titlebar-cluster|pane-host|tree-" desktop/plugin.js` → no matches.
- `hermes plugins validate .` / `hermes plugins doctor .` → pass (outputs in §6.2–6.3).

---

## 7. Known limitations & open questions

- **STL-only viewer**: 3MF exports from `openscad-mcp-v2` are not rendered in the three.js viewer yet; the brief scopes `/model/{name}` to STL (a 3MF converter/extractor or slicer-side path would be a follow-up).
- **Base64 JSON transport cap**: Desktop transfers STL over `ctx.rest` as base64 inside JSON, capped at 25 MB (`MAX_JSON_MODEL_BYTES`, 413 `model_too_large`). The raw `/model/{name}` route has no such JSON cap for curl/web use. `/viewer-bundle` is ~1 MB of JSON each open (includes three.js as data URLs), cached in React Query per pane/window.
- **2 s metadata polling instead of push**: up to ~2 s latency for external updates, and one `GET /model/{name}/meta` per 2 s while the pane is visible with a design selected (skipped when hidden/minimized on Desktop builds exposing `paneVisibility`; skipped in-flight). No SSE/WebSocket to keep sync FastAPI and guardrail compliance.
- **Pin notes are not live-synced from other clients**: loaded on design load/reload and after local add/delete; another window adding notes won't appear until reload. Bundled read-only notes are session-local; viewer migrates them to `notes.json` after copying the design to workspace, but that browser-side migration is covered by code inspection + unit-level notes tests rather than an automated Electron test.
- **Corrupted `notes.json`**: returns clean 422 `invalid_notes`; requires manual repair/removal (no auto-recovery/backup).
- **UI interaction verification is manual**: this environment has no Hermes Desktop/Electron GUI harness; verified via pytest (68 tests), live uvicorn+curl against real OpenSCAD, `hermes plugins validate` / `doctor`, `node --check`, and static color/surface greps. Orbit/pan/pin raycast/badge projection/theme toggle/narrow layout/dark-light/`::model3d` card need the Windows Desktop checklist in §5.3. Screenshots still need to be captured in the real Desktop for PR/docs.
- **Directive on older Desktop builds**: `::model3d` requires a build exporting `TRANSCRIPT_DIRECTIVE_AREA`; older builds load the 3D pane normally and render the directive line as plain text (no card). Similarly `sdk.atom`/`sdk.useValue`/`host.revealPane`/`host.paneVisibility` are feature-detected with graceful fallbacks.
- **Composer addressing**: the 3D pane addresses `null` (active composer); inline cards address `sessionId ?? null` so Ask Hermes targets that chat. If no mounted composer answers, `insertText` returns `false` and the warning toast appears — no auto-send ever.
- **Open questions for reviewer/owner**:
  - Should the viewer also display 3MF or only STL?
  - Should `::model3d` accept optional attrs (e.g. preset params / read-only mode) or always load the saved design?
  - Should polling also watch `notes.json` for cross-window note sync?
  - Do you want a `three@0.170.0` bump (drop-in vendor swap) before merge, or keep verified `0.169.0`?
  - Are screenshots required in README/PR before merge, or can they be added from the Windows verification pass?

---

## 8. Pre-PR checklist for Hermes (VPS)

- [ ] Branch `feat/desktop-3d-viewer` contains M0–M4 commits cleanly; worktree clean; `plugin.json` / `mcp.json` unchanged; **no `plugin.yaml`** added; repo size < 64 MB.
- [ ] `git diff --stat 071d25c..HEAD` reviewed against §2 (no stray files, `.pytest_cache`/`__pycache__` ignored).
- [ ] Full unit/integration suite: `python3 -m pytest -v` → **all passed**.
- [ ] `hermes plugins validate .` → Validation passed.
- [ ] `hermes plugins doctor .` → OK.
- [ ] On VPS installed copy (`~/.hermes/plugins/3d-studio/`): `hermes plugins doctor ~/.hermes/plugins/3d-studio`, `hermes plugins validate ~/.hermes/plugins/3d-studio`, `hermes plugins enable 3d-studio`, `/reload mcp`, `hermes gateway restart`; confirm `OPENSCAD_PATH` + `OPENSCAD_MCP_WORKSPACE` in `~/.hermes/.env` and OpenSCAD Manifold available.
- [ ] Copy `desktop/plugin.js` to Windows `%LOCALAPPDATA%\hermes\desktop-plugins\3d-studio\plugin.js` (or `$HERMES_HOME\desktop-plugins\3d-studio\plugin.js` if overridden); reload/enable in Desktop; run full §5.3 M0–M4 checklist including dark/light theme, narrow `< 640px`, backend-disabled fallback, `::model3d{design="test-cube"}`, Ask Hermes no-auto-send, pin notes persistence, auto-reload clean + dirty banner.
- [ ] Confirm no secrets/tokens in repo or docs; vendored Three.js LICENSE/VERSION kept; README + SKILL + handoff accurate after any final fixes.
- [ ] Capture Windows Desktop screenshots (pane, pin note + Ask Hermes, inline `::model3d` card) if required for the PR description; note they are not in this branch yet.
- [ ] Final reviewer sign-off on the deviations in §4 (especially ADR-0001 data-URL transport, ADR-0002 no `plugin.yaml`, `three@0.169.0`, editable Source tab) and open questions in §7.

---

## 9. v0.2 Studio Upgrade notes & verification

v0.2 (`plugin.json` version `0.2.0`) keeps the exact unified portable layout and Windows Desktop install path (`%LOCALAPPDATA%\hermes\desktop-plugins\3d-studio\plugin.js`) while adding:

- **Multi-color 3MF preview & export** (ADR-0003): single Manifold 3MF render per save/preview deriving binary `exports/<design>.stl` in pure Python; `GET /export/{name}/3mf` and **Export ▾ → Download Bambu `.3mf`** support `3d:plates`/`pi:plates` and `3d:solid`/`pi:solid` markers.
- **Cross-OS Bambu profile settling** (ADR-0004): optional `BAMBU_PROFILES_ROOT` enables Tier 2 pure-Python `project_settings.config` settling on a headless VPS; `scripts/bambu_settle.py` provides standalone `profiles`, `settle`, and `slice` commands (`--single-spool`, `--ams-json`, `--override`) on Windows/macOS/Linux.
- **Hybrid Customizer, Presets & diagnostics**: cached `openscad --export-format param` merged with lossless `scad_parser.py` spans, `#RRGGBB` color pickers, `<design>.json` `parameterSets` Presets (preview-first), and a collapsible Warnings & Echo console.
- **UX polish**: persisted `Preview above` layout toggle (`3d-studio:layout-mode`), Pin Note `Done`/`Reopen` (`PATCH /notes/{name}/{note_id}`), toolbar `Import…` (`.stl`/`.3mf` ≤ 25 MiB → parametric wrapper, `409 design_exists`), and `killpg` Preview Render coalescing (`409 render_superseded`).

Verify on Windows Desktop + VPS:

1. Copy updated `desktop/plugin.js` to `%LOCALAPPDATA%\hermes\desktop-plugins\3d-studio\plugin.js`, sync gateway files to `~/.hermes/plugins/3d-studio/`, and restart the Hermes gateway so `viewer-scene.js` and the new routes load.
2. Open a colored `.scad` design (`color("#...")`) — verify multi-color sub-meshes, filament palette chips, Standard ↔ Normal toggle preserving colors, and Section Plane clipping across all sub-meshes.
3. Verify uncolored default `.scad` renders monochrome tinted with `--viewer-accent`.
4. Save/load/delete a Parameter Preset (`<design>.json`), confirm load previews without modifying `.scad` until **Save to .scad**, and check **Warnings & Echo** console on an `echo("hello");` design.
5. Toggle a Pin Note **Done / Reopen** — confirm muted marker and exclusion from **Ask Hermes** unless selected.
6. Toggle **Layout: Preview above**, reload, and confirm persistence.
7. Click **Import…**, upload an `.stl`/`.3mf`, confirm new parametric Design loads and duplicate name shows inline collision error.
8. Run **Export ▾ → Download Bambu `.3mf`** and open in Bambu Studio; optionally test `python3 scripts/bambu_settle.py settle <file>.3mf -o out.3mf --printer "Bambu Lab A1 0.4 nozzle" --single-spool` on the workstation.
