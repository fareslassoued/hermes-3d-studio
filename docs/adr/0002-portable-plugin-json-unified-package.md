---
status: accepted
---

# Keep portable plugin.json without adding plugin.yaml

This repository ships as a portable Agent Plugins v1 package (`plugin.json`, `mcp.json`, `skills/3d-printing/`). Verification against Hermes's plugin loader (`hermes_cli/plugins_discovery.py`, `hermes_cli/web_server_dashboard.py`, and `apps/desktop/electron/desktop-plugins-root.ts`) confirms that adding a `plugin.yaml` would shadow `plugin.json` and stop loading `mcp.json` and portable skills, whereas Hermes natively discovers both `dashboard/manifest.json` + `dashboard/plugin_api.py` and `desktop/plugin.js` inside a `plugin.json`-only package. We therefore keep `plugin.json` as the sole root manifest and add `dashboard/` and `desktop/` directly beside it.

## Considered Options

- **Add a minimal `plugin.yaml` alongside `plugin.json`**: Rejected because Hermes prefers `plugin.yaml` over `plugin.json`, which would break portable MCP server and skill registration.
- **Ship the desktop viewer as a separate standalone plugin repo**: Rejected because unified packaging lets users install one package and keeps the backend routes and Desktop UI version-locked.
- **Portable `plugin.json` unified package (chosen)**: Preserves full Agent Plugins v1 compatibility and green `hermes plugins validate .` / `doctor` checks while delivering both backend and Desktop halves.

## Consequences

- `dashboard/manifest.json` `"name"`, `plugin.json` `"name"`, and `desktop/plugin.js` `id` must all stay `"bambu-lab"` so gateway route mounting, enable-list matching, and desktop-half copying align.
- When Desktop runs on Windows and the gateway runs on a remote VPS, the Desktop half is installed separately into `%LOCALAPPDATA%\hermes\desktop-plugins\bambu-lab\` as documented in `docs/handoff.md`.
