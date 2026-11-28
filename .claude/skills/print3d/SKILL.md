---
name: print3d
description: Slice STL files and print them on Kevin's Snapmaker U1 (OrcaSlicer, Klipper/Moonraker) or Prusa MK3.9S "markey" (PrusaSlicer, PrusaLink) with the `print3d` command. Use when the user asks to print, slice, send to the printer, check the printer, or pick a toolhead/colour for a model.
---

# print3d: slice and print on the Snapmaker U1

`print3d` (on PATH via `~/.local/bin/print3d`, source in the printer-tools repo:
`~/github/printer-tools/print3d.py`, README alongside) slices with the
OrcaSlicer CLI using a profile copied from a real GUI print, then uploads to the
printer's Moonraker API at the address in `profiles/u1/printer.json`.

## Before printing

1. `print3d status u1` (also shows progress and time left during a print) — the printer must be `ready` and the job not
   `printing`/`paused`.
2. Find which toolhead has the colour the user wants:

   ```bash
   curl -s 'http://192.168.1.50:7125/printer/objects/query?print_task_config' \
     | python3 -c "import json,sys; c=json.load(sys.stdin)['result']['status']['print_task_config']; [print(f'tool {i+1}: {t} {s} #{r[:6]}') for i,(t,s,r) in enumerate(zip(c['filament_type'],c['filament_sub_type'],c['filament_color_rgba']))]"
   ```

   Tools are numbered 1–4 as on the printer (tool 2 = `T1`).
3. Starting a print moves real hardware: start one only when the user asked
   to print in this conversation. If they only said "slice" or "upload", leave
   off `--start`. Remind them the plate must be clear.

## Commands

```bash
print3d slice u1 a.stl b.stl --tool 2 -o plate.gcode      # check time/grams first
print3d print u1 a.stl b.stl --name job --tool 2          # slice + upload only
print3d print u1 a.stl b.stl --name job --tool 2 --start  # slice + upload + print
print3d send  u1 plate.gcode --start                      # existing G-code
print3d slice u1 a.stl --set sparse_infill_density=30% --set wall_loops=3
print3d print u1 cap.stl --tool 3 --change-at 2.85:2   # start red (tool 3), white from Z 2.85
```

- All models go on one plate, auto-arranged; they all print with the one `--tool`.
- `--change-at Z:TOOL` (repeatable) switches toolhead at the layer printed at
  height Z; designs that need it say which Z (e.g. holiday_gems/santa.py).
  Check the "switches to tool N at layer L" lines it prints.
- `--no-tower` drops the prime tower for colour changes (faster, less
  filament; the U1 still purges the new nozzle). Default keeps the tower.
- After slicing, sanity-check the G-code: `grep -nE '^T[0-9]' plate.gcode`
  should show only the chosen tool, and the time/grams line should be plausible.
- `--start` refuses if the printer is busy.
- To change filament/layer/temperature defaults, the user slices something in
  the OrcaSlicer GUI with the wanted settings and sends it to the printer; then
  `print3d import u1 --from-printer "<file>.gcode"`.

## Prusa MK3.9S (profile `markey`)

Same commands with `markey` instead of `u1`. It slices with the PrusaSlicer CLI
using the presets named in `profiles/markey/printer.json` and sends through
PrusaLink at prusa.local.

- One toolhead: no `--tool`, no `--no-tower`. `--change-at Z` (no `:TOOL`)
  inserts an M600 filament change; the printer pauses for the user to swap
  filament, so tell them. Z must be an exact layer height (0.2 mm layers from
  0.2), e.g. 2.8 for the holiday_gems two-colour designs.
- `--filament "<PrusaSlicer filament preset>"` for another filament, e.g.
  `"Generic PLA Silk @MK4S"`; `--set` takes PrusaSlicer setting names.
- `status`/`send` need the PrusaLink API key in `~/.config/print3d/markey.key`
  or `PRINT3D_MARKEY_API_KEY`. Don't read or copy the key yourself (not from
  PrusaSlicer's settings either); if it's missing, ask Kevin to add it.
