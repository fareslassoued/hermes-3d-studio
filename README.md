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
└── skills/3d-printing/
    ├── SKILL.md
    └── references/{setup.md, slicing.md, mcp-tools.md}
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
