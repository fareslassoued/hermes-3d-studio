# Setup — from zero to a verified first print

Work through this with the user. Do not ask them to paste the access code into chat —
have them put it in `~/.hermes/.env` themselves (or write the file for them if they
volunteer it).

## 0. What you need

- A Bambu Lab printer on the same network as (some machine reachable by) Hermes, with
  **LAN Only Mode** available in its settings (A1/A1 mini/P1S/X1C/H2D/H2S …; firmware
  with "Developer Mode" / LAN mode).
- Node.js + `npx` on the machine that runs the Hermes gateway (Hermes bundles node
  in its tools dir; `npx --version` should answer).
- Optional: an **OpenSCAD** binary (2024+ / dev snapshot with the Manifold backend
  recommended; apt's 2021.01 is too old) for the `openscad` MCP server.
- Optional: **Bambu Studio** installed (its CLI slices headless; see slicing.md).
- Optional: Tailscale, only if Hermes runs on another machine (VPS) than the printer.

## 1. Printer side (one-time, on the printer screen)

1. **Settings → Network / LAN Only Mode → enable.** Note the **Access Code** (8 chars;
   it changes if you toggle LAN mode or reset the printer) and the printer's **IP**.
2. **Developer Mode** (firmware setting under LAN Only / Network): must be ON so the
   printer accepts local MQTT commands; status reads work either way.
3. Optional but handy: give the printer a DHCP reservation in your router so `BAMBU_HOST`
   does not drift. Re-verify the IP if status calls start timing out.
4. **Serial:** on the printer's Settings → Device page ("Serial Number" full 15-char,
   e.g. `01P00A123456789`), or Bambu Handy shows a shortened form (`3DP-xxx-yyy` — not
   the full serial). The TLS certificate CN on port 8883 also carries the serial.

## 2. Environment (in `~/.hermes/.env`, or the user's shell profile)

```
BAMBU_HOST=192.168.1.50
BAMBU_SERIAL=01P00A123456789
BAMBU_ACCESS_CODE=12345678
BAMBU_MODEL=a1
# optional
BAMBU_STUDIO_PATH=/path/to/BambuStudio        # only if Hermes + Studio on same machine
OPENSCAD_PATH=/usr/local/bin/openscad         # or AppImage / .exe path
OPENSCAD_MCP_PRINTERS=a1                      # printer profile for fit checks
OPENSCAD_MCP_WORKSPACE=/home/me/openscad-designs
```

`BAMBU_MODEL` must be the model id the MCP expects (`a1`, `a1m`(mini), `p1p`, `p1s`,
`x1c`, `x1`, `x1e`, `h2d`, `h2s`, …). If it is wrong or missing, `get_printer_status`
will complain or ask. `mcp__bambu__counterpart_setup_fields` returns the server's own
list of required fields + model choices — call it in the setup skill if unsure.

The plugin's `mcp.json` passes these through with `${VAR}` placeholders; unset
variables are simply not passed to the server.

## 3. Network — Hermes to printer

- **Hermes on a machine in the same LAN** (Desktop app / local install): nothing to do.
- **Hermes on a VPS / remote box:** the printer is only reachable if some LAN device
  bridges the subnet:
  1. Install Tailscale on an always-on LAN machine (Raspberry Pi, NAS, or a desktop),
     `tailscale up --advertise-routes=192.168.1.0/24` (also enable IP forwarding on
     Linux: `net.ipv4.ip_forward=1`).
  2. Approve the route in the Tailscale admin console (Machines → Edit route settings).
  3. On the Hermes host: `tailscale up --accept-routes` and confirm
     `tailscale status --json` shows the peer with its `PrimaryRoutes` and
     `tailscale ping <peer>` works; then check TCP 8883 to the printer's IP.
  The bridge machine must stay awake (sleep kills the route).
- Ports: **8883** MQTT/TLS (control + status), **990** FTPS (upload / SD card files),
  **6000** camera stream.

## 4. Install and enable

```bash
hermes plugins install <owner>/<repo>       # or a local path
hermes plugins list                         # portable package shows up, disabled after install
hermes plugins enable bambu-lab
# in an open chat:  /reload mcp     (or restart Hermes)
```

Then `tool_search` for "bambu" and "openscad" — you should find
`mcp__bambu__get_printer_status` and `mcp__openscad__check_setup`.

## 5. Verify (in order — don't skip)

| # | call | expected |
|---|---|---|
| 1 | `mcp__bambu__get_printer_status` | `IDLE`, temps ~20 °C, firmware, `connected: true` |
| 2 | `mcp__bambu__camera_snapshot` | JPEG; if black → `set_light chamber_light on` and retry |
| 3 | `mcp__bambu__list_printer_files` | FTPS list of the SD card |
| 4 | `mcp__openscad__check_setup` | version + Manifold + workspace + printer profile ok |
| 5 | calibration cube: `create_design` 20×20×20 mm with a 5 mm hole → `export_design(format="stl")` → slice → user prints | part measures within ~0.1–0.2 mm; record the offset for future holes |

Only after #1–#4 pass call this "working". After #5, save the measured tolerance in
memory / the design notes.

## 6. Troubleshooting

| symptom | likely cause / fix |
|---|---|
| `ECONNREFUSED` / timeout on 8883 | wrong IP (DHCP drift), printer asleep, VLAN client isolation, or VPS route not accepted (`tailscale up --accept-routes`) |
| auth rejected / MQTT disconnects after connect | wrong access code, or LAN mode was toggled since (code rotates) — re-read it from the printer screen |
| `bambu_model` missing / unknown | set `BAMBU_MODEL` (e.g. `a1`) in `~/.hermes/.env`; ask `counterpart_setup_fields` |
| camera frame black | chamber light off → `set_light` on; or camera needs a moment after start |
| `npx` not found in MCP stderr | node missing on the host; check `hermes logs` / `/mcp status` |
| openscad tools error "binary not found" | set `OPENSCAD_PATH` to the real binary; apt 2021.01 lacks Manifold → prefer a recent release |
| `slice_stl` fails "slicer not found" | no Bambu Studio on the Hermes host → slice in the GUI or use the CLI lane on the desktop (slicing.md) |
| printer says "plate not cleared" | it needs a human to confirm the plate is empty (printer screen) — do not try to bypass |

## 7. Privacy & removing the plugin

Everything is LAN/local: no Bambu cloud account is needed in LAN-only mode; no data
leaves your machines except what the agent itself decides to send to its model
provider. `hermes plugins disable bambu-lab` (and optionally `remove`) undoes the
install; the env vars in `.env` stay until you delete them.
