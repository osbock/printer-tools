# printer-tools

Local 3D-printing tools. `print3d.py` slices STLs and sends the G-code to a printer. Two printers are set up:

| Profile | Printer | Slicer | Sends through |
|---|---|---|---|
| `u1` | Snapmaker U1 (4 toolheads) | OrcaSlicer CLI | Moonraker |
| `markey` | Prusa MK3.9S | PrusaSlicer CLI | PrusaLink |

The commands are the same for both; see [Prusa (PrusaSlicer + PrusaLink)](#prusa-prusaslicer--prusalink) for what differs.

## Your printers' addresses and keys (kept outside the repo)

The repo holds only shareable slicer settings. Where each printer is on your network, and any API key, live in `~/.config/print3d/` (or the folder in `PRINT3D_CONFIG`):

```bash
./print3d.py set-host u1 192.168.1.50            # Moonraker; --port if not 7125
./print3d.py set-host markey prusa.local         # PrusaLink
```

That writes `~/.config/print3d/printers.json`:

```json
{"u1": {"host": "192.168.1.50", "port": 7125}, "markey": {"host": "prusa.local"}}
```

A PrusaLink API key goes in `~/.config/print3d/<profile>.key` (one line), or in `PRINT3D_<PROFILE>_API_KEY`. Slicing works without any of this; `status` and `send` say what's missing.

To use these tools with your own printers, clone the repo, make a profile for each printer (below), and set its address.

```bash
./print3d.py status u1                                   # idle? temps, progress, time left
./print3d.py slice u1 a.stl b.stl -o plate.gcode         # arrange on one plate, slice
./print3d.py print u1 a.stl b.stl --name snowflakes      # slice + upload, don't start
./print3d.py print u1 a.stl b.stl --name snowflakes --start   # slice + upload + print
./print3d.py print u1 a.stl --tool 2 --start               # print with toolhead 2 (T1)
./print3d.py print u1 cap.stl --tool 3 --change-at 2.85:2 --start   # red, white from Z 2.85
./print3d.py send  u1 plate.gcode --start                # upload an existing G-code
./print3d.py slice u1 a.stl --set sparse_infill_density=30% --set wall_loops=3
```

## Install (global command + Claude skill)

```bash
ln -s ~/github/printer-tools/print3d.py ~/.local/bin/print3d
ln -s ~/github/printer-tools/.claude/skills/print3d ~/.claude/skills/print3d
```

After that, `print3d status u1` works from any folder, and every Claude Code session knows how to use it (the skill is in `.claude/skills/print3d/SKILL.md`). The script finds its profiles next to its real location, so the symlink is enough. Examples below use `./print3d.py`; `print3d` is the same thing.

Models live elsewhere (e.g. `~/github/3DModels`); point the command at their STL files.

`--start` refuses to upload if the printer is printing or paused. Only the Python standard library is needed, plus `curl` and `/Applications/OrcaSlicer.app` (override with `ORCA=...`).

## Profiles

The OrcaSlicer CLI can't read Orca's packed system presets, so each profile is a full copy of the settings Orca used for a real print. Every G-code Orca writes ends with a `CONFIG_BLOCK` holding every setting. `import` turns that into `profiles/<name>/{machine,process,filament}.json`:

```bash
./print3d.py import u1 --from-printer "Some_print.gcode" --host 192.168.1.50
./print3d.py import u1 --from-file ~/Downloads/some_print.gcode
```

To change the default settings (layer height, filament, temps), slice anything in the OrcaSlicer GUI with the settings you want, send it to the printer, and re-import from that file. Credentials (`printhost_apikey` etc.) are never stored.

`u1` was imported from a GUI print: OrcaSlicer 2.5.2, "Snapmaker U1" printer, "0.20 Standard @Snapmaker U1 (0.4 nozzle)" process, "Bambu PLA Basic" filament (220 °C, bed 55 °C). A CLI slice reproduces that file's settings exactly, including the start and end G-code. Prime tower is turned off automatically for single-colour plates.

`orca_vector_keys.json` lists which settings OrcaSlicer stores as lists (from `OrcaSlicer --export-settings`). Regenerate it if a future Orca version complains about a setting's format.

## Colour change by layer

`--change-at Z:TOOL` switches toolhead at the layer printed at height Z (repeatable, e.g. `--change-at 2.85:2 --change-at 4.05:4`). The model starts on `--tool`. A height between layers snaps up to the next layer, and the tool prints where each switch really landed:

```
sliced 1 model(s) -> santa.gcode  time 4m 41s, 1.49 g
  switches to tool 2 at layer 14 (Z 2.85)
```

This uses OrcaSlicer's `--load-custom-gcodes` (a ToolChange per layer, the same as adding a filament change on the GUI's layer slider). The switch goes through the U1's normal tool-change sequence and prime tower, so it adds about 1½ minutes and 0.6 g for one change. Add `--no-tower` to skip it: the Santa cap goes from 4m41s and 1.49 g to 3m09s and 0.88 g. The U1 still heats the new nozzle and runs its own purge macro (`SM_PRINT_PREEXTRUDE_FILAMENT`) at the switch; you lose only the wipe across the tower, so watch for a string or thin first line of the new colour. Not yet test-printed.

## Preview thumbnails

The OrcaSlicer CLI can't render its 3D view, so its G-code has no preview images. `print3d` adds them itself (`thumbnails.py`): a top view of the toolpaths inside the printed objects, coloured by each toolhead's filament (colour changes show) and shaded by height. It writes the sizes the profile asks for (`thumbnails = 48x48/PNG, 300x300/PNG` on the U1), in the same `THUMBNAIL_BLOCK` format and place as the GUI, so Moonraker and the printer screen pick them up. It needs Pillow; without it slicing still works, just without previews.

## Prusa (PrusaSlicer + PrusaLink)

`profiles/markey/printer.json` has no copied settings. It names presets from your PrusaSlicer settings folder (`~/Library/Application Support/PrusaSlicer`), so the CLI slices with exactly what the GUI has, user presets included:

```json
{"type": "prusalink", "slicer": "prusaslicer",
 "printer_profile": "Original Prusa MK3.9S 0.4 nozzle",
 "print_profile": "0.20mm SPEED @MK4S 0.4",
 "filament_profile": "Prusament PLA Blend @MK4S",
 "bed": [250, 210]}
```

Edit the preset names to change the defaults. For one job, `--filament "Generic PLA Silk @MK4S"` picks another filament preset, and `--set key=value` becomes a PrusaSlicer CLI option (`--set fill_density=30%` → `--fill-density 30%`; PrusaSlicer's setting names, not Orca's). PrusaSlicer is found in `/Applications/Original Prusa Drivers/` or `/Applications/`; override with `PRUSASLICER=...`.

```bash
./print3d.py status markey
./print3d.py slice markey a.stl b.stl -o plate.gcode
./print3d.py print markey menorah.stl --change-at 2.8 --start   # M600 filament change at Z 2.8
./print3d.py print markey star.stl --filament "Generic PLA Silk @MK4S" --start
```

What differs from the U1:

- **Layout.** PrusaSlicer 2.9.6's CLI crashes on `--merge` and doesn't arrange. `prusa.py` lays the parts out itself (rows by bounding box, 4 mm apart, 8 mm clear of the bed edge, centred) and hands PrusaSlicer one 3MF. Fine for flat parts; less tight than Orca's arrange.
- **Colour change.** One toolhead, so `--change-at Z` (no `:TOOL`) inserts an `M600` filament change at the start of the layer printed at Z. The printer stops and asks for the new filament. The height must be a layer's exact Z (layers are 0.2 mm from 0.2 on the default profile); otherwise it names the nearest.
- **G-code.** Plain text `.gcode` (`--binary-gcode=0`), which Prusa firmware prints as well as `.bgcode`.
- **Previews.** Added like on the U1, in Prusa's format: `16x16`, `313x173` and `480x240` as QOI, `380x285` as PNG (the sizes the printer profile asks for).
- **Sending.** PrusaLink's API (`/api/v1/status`, `/api/v1/job`, `PUT /api/v1/files/<storage>/<name>` to upload, then `POST` on the file to start it; the MK3.9S answers 500 to an upload over an existing file, so a file of the same name is deleted first, unless it is the one printing). It needs the printer's API key, kept outside the repo: put it in `~/.config/print3d/markey.key` (one line), or set `PRINT3D_MARKEY_API_KEY`; the address comes from `print3d set-host markey <address>`. The key is on the printer under Settings > Network > PrusaLink. `--start` refuses if the printer is printing, paused, busy or needs attention.
