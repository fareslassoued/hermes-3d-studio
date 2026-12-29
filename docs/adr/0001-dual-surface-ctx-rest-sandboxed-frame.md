---
status: accepted
---

# Dual-surface backend with ctx.rest and data-URL SandboxedFrame bridge

Hermes authenticates every `/api/plugins/<id>/*` route behind header, native-ticket, or OAuth cookie gates, withholds raw gateway URLs and credentials from desktop plugins, and restricts `ctx.rest` to JSON responses while `<SandboxedFrame>` enforces an opaque iframe origin (`sandbox="allow-scripts"`, no `allow-same-origin`). We therefore serve both the brief's standard HTTP routes (for `curl` and direct testing) and JSON endpoints (`/viewer-bundle`, `/model/{name}?format=json`, `/model/{name}/meta`), loading the viewer into `<SandboxedFrame src="data:text/html;base64,...">` and routing all STL, render, save, note, and theme operations over `postMessage` ↔ `ctx.rest`.

## Considered Options

- **Direct gateway URL in `<SandboxedFrame src={gatewayBase + '/api/plugins/bambu-lab/viewer'}>`**: Rejected because raw gateway URLs and tokens are not exposed by the Desktop SDK, opaque-origin iframes cannot attach gateway auth headers, and remote VPS requests fail with HTTP 401.
- **Unauthenticated static/viewer routes or raw `window.hermesDesktop` bridge reach-in**: Rejected because Hermes's middleware gates `/api/plugins/*` before plugin routers run, and reaching into `window.hermesDesktop` triggers Desktop surface lint review warnings and breaks Webapp compatibility.
- **Dual-surface backend + `data:`-URL `<SandboxedFrame>` over `ctx.rest` + `postMessage` (chosen)**: Works identically on Windows Desktop ↔ remote Linux VPS, local Desktop, and browser Webapp with zero hardcoded URLs, zero runtime network calls, and zero SDK surface violations.

## Consequences

- `dashboard/plugin_api.py` builds `/viewer-bundle` dynamically from `dashboard/static/viewer.html` and `dashboard/static/vendor/*.js` by rewriting the import map to `data:text/javascript;base64,...` specifiers, keeping a single source of truth for both HTTP and Desktop modes.
- STL bytes cross `ctx.rest` as base64 inside JSON responses (capped at 25 MB) and are parsed in memory via `STLLoader.parse(...)` inside the frame.
