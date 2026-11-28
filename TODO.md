# Future work

## Bambu Lab X1C support (waiting on LAN-only mode)

Status (2026-11-27): not started. The owner is considering switching the X1C to
LAN-only mode; nothing should be built until he says it is set up.

The X1C does not run Moonraker, so `print3d` can slice for it but not send.

### Slicing (works with the OrcaSlicer CLI)
- Import a profile the same way as the U1, from a job sliced in the Orca GUI
  with his "Bambu Lab X1 Carbon 0.4 nozzle - lower-on-pause" preset.
- Orca saves Bambu jobs as `.gcode.3mf` (a zip). The full settings are in
  `Metadata/project_settings.config` (JSON) rather than a G-code CONFIG_BLOCK,
  so `import --from-file` needs to accept a `.3mf` too. A plain `.gcode`
  export should still carry the CONFIG_BLOCK.
- The printer wants a sliced `.gcode.3mf`, not bare G-code. Try
  `--slice 0 --export-3mf out.gcode.3mf` (untested).
- `printer.json` now has a `type` (`prusalink`, otherwise Moonraker) and a
  `slicer`; add `bambu` alongside, as `prusa.py` does for PrusaLink.

### Sending (Bambu LAN protocol)
- Upload the `.gcode.3mf` over implicit FTPS, port 990, user `bblp`,
  password = the printer's access code (shown on its screen).
- Start it with an MQTT `project_file` command over TLS, port 8883, same
  credentials, topic `device/<serial>/request`; read status from
  `device/<serial>/report`. Python options: `bambulabs_api`, or `paho-mqtt` +
  `ftplib` directly.
- Bambu's 2025 firmware only allows third-party control in **LAN-only mode with
  Developer Mode on** (otherwise Bambu Connect/cloud is required). That gives up
  cloud features such as Bambu Handy remote viewing.
- The access code is a credential: keep it in a git-ignored local file
  (in `~/.config/print3d/`, like the PrusaLink key), entered by the user, never committed.
- Toolhead equivalent is AMS slot selection (the `ams_mapping` field in the
  `project_file` command); map `--tool N` to an AMS slot.

### Fallback that needs no firmware change
`print3d slice x1c ...` writes the `.gcode.3mf`; the user sends it from Bambu
Studio/Orca or copies it to the SD card.
