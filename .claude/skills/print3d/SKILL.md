---
name: print3d
description: Slice STL files and print them on the user's own 3D printers with the `print3d` command (OrcaSlicer to Klipper/Moonraker printers and Bambu Lab printers in LAN mode, PrusaSlicer to Prusas over PrusaLink). Use when the user asks to print, slice, send to the printer, check a printer, cancel or stop a print, set up a printer, or pick a toolhead/colour for a model.
---

# print3d: slice and print on the user's printers

`print3d` (on PATH via `~/.local/bin/print3d`; source and README in the
printer-tools repo the symlink points to) slices with a slicer's command line
and uploads to the printer. Each printer is a named profile in
`~/.config/print3d/profiles/<name>/`; never assume which printers exist.

## Find the user's printers

```bash
print3d list
```

Each line gives the profile name, kind (Klipper, Bambu (LAN) or Prusa),
address, and for Prusas and Bambus whether the API key / access code is set.
If the user names a printer loosely ("the Prusa", "the U1"), match it to a
listed profile; ask if it's ambiguous. If there are none, help them add one
(below).

## Before printing

1. `print3d status <name>`: the printer must be ready/idle, not printing,
   paused or needing attention. On printers that report it (Snapmaker U1),
   status ends with one line per toolhead: `tool N: TYPE SUBTYPE #RRGGBB`;
   use that to pick the toolhead with the colour the user wants. Bambu
   status lists `AMS slot N: TYPE #RRGGBB` the same way. Tools are
   numbered from 1 as on the printer (tool 2 = `T1`).
2. Starting a print moves real hardware: start one only when the user asked
   to print in this conversation. If they only said "slice" or "upload",
   leave off `--start`. If a previous job finished, the plate may still be
   full: ask whether it's clear before `--start`.

## Looking at a print (camera)

When the user asks how a print is going, whether it's done, or to see the
printer, take a picture and look at it:

```bash
print3d status <name> --snapshot      # status, then "snapshot CAM: /path.jpg" per camera
print3d snapshot <name> [-o file.jpg] # the first camera; prints its path
print3d snapshot <name> --camera CAM  # one camera by name
print3d snapshot <name> --all         # every camera, "CAM: /path.jpg" per line
```

Open each JPEG with the Read tool and describe what you see (progress,
spaghetti, a part off the plate, an empty or full plate), and show it to the
user if they want to see it. Before `--start` after a finished job, a
picture of the plate tells you whether it's clear; still ask the user if it
isn't plainly empty. Some printers have a second camera looking down at the
plate: `--all` shows every camera by name (use the one that shows the bed
from above for "is the plate clear?"). A failed camera prints
`CAM: failed: ...` and the rest still work.

Klipper printers use Moonraker's webcams (an RTSP one gets its login from
`camera-<cam>.auth` in the profile; like access codes, the user puts it
there, not you). Bambu A1/P1 use the port-6000 camera (one viewer at a
time, so it can fail while Bambu Handy or printvoyant is watching); Bambu
X1/H2 use RTSPS via ffmpeg and need "LAN Mode Liveview" on. Prusas over
PrusaLink have no camera.

Any profile can also list cameras of its own in `printer.json`, kept on
this computer, not on the printer: `print3d add-camera <name> <cam> <url>`
(rtsp:// stream or http:// JPEG; login in `camera-<cam>.auth`, never in the
URL) and `print3d remove-camera <name> <cam>`. They show up in
`snapshot --camera` / `--all` like the printer's own. If a camera the user
expects is missing, look in the profile first. Don't add it to the
printer's (Moonraker's) webcam list: the user may have taken it off on
purpose.

## Commands

```bash
print3d slice <name> a.stl b.stl -o plate.gcode      # check time/grams first
print3d print <name> a.stl b.stl --name job          # slice + upload only
print3d print <name> a.stl b.stl --name job --start  # slice + upload + print
print3d send  <name> plate.gcode --start             # existing G-code
print3d cancel <name> --job job                      # stop the current print
```

- `cancel` can't be undone: use it only when the user asks to cancel or stop
  a print. Give `--job` with the name you expect (from `status`), so another
  job is never stopped by mistake; it refuses if the names differ. It says
  "cancelled NAME" once the printer confirms. The plate may hold a partial
  print afterwards.

- All models go on one plate, laid out automatically (repeat a file for copies).
- Check the "sliced N model(s) ... time, grams" line is plausible.
- `--start` refuses if the printer is busy.

### Multi-tool printers (Klipper/OrcaSlicer, e.g. Snapmaker U1)

- `--tool N` prints everything with toolhead N.
- `--change-at Z:TOOL` (repeatable) switches toolhead at the layer printed at
  height Z; designs that need it say which Z. Check the "switches to tool N
  at layer L" lines it prints, and `grep -nE '^T[0-9]' plate.gcode`.
- `--tool-profile TOOL:PROFILE` (repeatable) gives a toolhead another
  profile's filament settings (same printer model), to mix materials: e.g.
  PETG from tool 4 with a PLA support interface from tool 3 is
  `slice u1-petg part.stl --tool 4 --tool-profile 3:u1 --set enable_support=1
  --set support_interface_filament=3 --set support_top_z_distance=0`. Don't
  print past a "WARNING: tool N has X loaded" line without asking the user.
- `--no-tower` drops the prime tower for colour changes (faster, less
  filament). The default keeps it; keep it for small plates or thin colour
  bands, and when a filament was loaded just before the print (a no-tower
  change to freshly loaded filament has failed on the U1).
- `--purge-at-start` (Snapmaker U1) pre-extrudes every tool the job switches
  to during the start G-code, so freshly loaded filament reaches the nozzle;
  use it with `--no-tower`. Check the "pre-extrudes tool N at the start" line.
- A `.3mf` model with parts already set to filaments (a two-colour model
  with the colours side by side) prints each part with the toolhead its
  filament number names: leave out `--tool` and check the "3MF parts use
  tool N" line. With a 3MF in the job, STLs print with tool 1.
- `--set key=value` overrides an OrcaSlicer process setting
  (e.g. `sparse_infill_density=30%`).

### Bambu Lab (LAN mode)

- `--tool N` / `--change-at Z:TOOL` pick AMS slots (numbered from 1); without
  an AMS only tool 1 works. The printer purges itself; no `--purge-at-start`.
- Jobs are `.gcode.3mf` projects (`slice` writes one; `send` wants one).
- Layer heights follow the imported profile (A1 mini 0.20 mm Standard: first
  layer 0.2 mm, so a change meant for the U1's Z 2.85 is Z 2.8 here).

### Single-tool printers (Prusa/PrusaSlicer)

- No `--tool` or `--no-tower`. `--change-at Z` (no `:TOOL`) inserts an M600
  filament change; the printer pauses for the user to swap filament, so tell
  them. Z must be an exact layer height (it names the nearest if not).
- `--filament "<PrusaSlicer filament preset>"` for another filament;
  `--set` takes PrusaSlicer setting names (`fill_density=30%`).

## Setting up a printer

- Klipper/Moonraker: the user slices anything for that printer in the
  OrcaSlicer GUI with the settings they want as defaults and exports the
  G-code; then
  `print3d add-klipper <name> --from-file <that.gcode> --host <address>`.
  Re-run it the same way to change defaults. `--example snapmaker-u1` copies
  the bundled Snapmaker U1 profile instead.
- Bambu Lab in LAN mode: export any job for it from OrcaSlicer (.gcode or
  .gcode.3mf), then
  `print3d add-bambu <name> --from-file <job> --host <address>`; the serial
  is read from the printer. The access code goes in `access.code`, which the
  command names; like API keys, the user puts it there, not you.
- Prusa with PrusaLink:
  `print3d add-prusa <name> --host <address>` uses the presets selected in
  PrusaSlicer, or `--printer/--print/--filament "<preset>"`.
- `print3d set-host <name> <address>` changes an address.
- A Prusa's PrusaLink API key goes in the `api.key` file the command names.
  Don't read, copy or type the key yourself (not from PrusaSlicer's settings
  either); ask the user to put it there.
