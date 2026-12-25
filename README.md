# printer-tools

`print3d` slices STL files from the command line and sends them to your 3D printer, so you (or Claude Code) can go from a model to a running print in one command:

```bash
print3d print mk4 star.stl snowflake.stl --name ornaments --start
```

It drives the slicer you already use, with your own settings:

| Printer kind | Slicer | Sent through | Tested on |
|---|---|---|---|
| Klipper with Moonraker | OrcaSlicer | Moonraker's API | Snapmaker U1 (4 toolheads) |
| Prusa with networking | PrusaSlicer | PrusaLink's API | Prusa MK3.9S |
| Bambu Lab in LAN mode | OrcaSlicer | FTPS + MQTT on the LAN | A1 mini |

Other Klipper printers (Voron, Sovol, Creality with Klipper…) and other networked Prusas (MK4/MK4S, Core One, MINI+) should work but are untested. Other Bambu printers (P1, X1, A1) use the same LAN protocol and should work. OctoPrint isn't supported yet (see `TODO.md`). Developed on macOS; on Linux, point it at your slicers with `ORCA=...` / `PRUSASLICER=...`. Windows is untested.

## Quick start

```bash
git clone git@github.com:osbock/printer-tools.git ~/printer-tools
~/printer-tools/install.sh
```

The install script checks for Python 3, Pillow (optional, for previews), curl and the slicers, links `print3d` into `~/.local/bin`, and, if you use Claude Code, links the skill into `~/.claude/skills` so Claude knows how to use it. You only need the slicer for the printers you have.

Then add each printer you own, under a short name of your choosing.

**Klipper/Moonraker printer (OrcaSlicer).** In OrcaSlicer, slice anything for that printer with the settings you want as defaults (printer, process, filament), and export the G-code. Then:

```bash
print3d add-klipper u1 --from-file ~/Downloads/anything.gcode --host 192.168.1.50
```

The OrcaSlicer CLI can't read Orca's packed system presets, so the profile is a full copy of the settings that G-code was sliced with (every Orca G-code ends with them). Run it again with another file to change your defaults; `--from-printer FILE.gcode` reads a file already on the printer instead. For a Snapmaker U1, `--example snapmaker-u1` copies a ready-made profile (0.20 mm Standard, Bambu PLA Basic at 220 °C).

**Bambu Lab printer in LAN mode (OrcaSlicer).** Turn on LAN mode on the printer (recent firmware also needs Developer Mode before other programs may start prints). In OrcaSlicer, slice anything for it with the settings you want as defaults and export it (File > Export > Export G-code, or Export plate sliced file). Then:

```bash
print3d add-bambu a1mini --from-file ~/Downloads/anything.gcode --host 192.168.1.60
```

It reads the printer's serial number from the printer itself. Put the printer's access code (on its screen, in the network / LAN settings) in the file it names: `~/.config/print3d/profiles/a1mini/access.code`, one line.

**Prusa with PrusaLink (PrusaSlicer).**

```bash
print3d add-prusa mk4 --host prusa.local
```

It uses the printer, print and filament presets currently selected in PrusaSlicer (or name others with `--printer`, `--print`, `--filament`), checks PrusaSlicer offers them together, and reads the bed size. Then put the printer's PrusaLink API key (on the printer under Settings > Network > PrusaLink) in the file it names: `~/.config/print3d/profiles/mk4/api.key`, one line.

Check it worked:

```bash
print3d list
print3d status mk4
```

## Everyday use

```bash
print3d status u1                                  # ready? temperatures, progress, time left
print3d status u1 --snapshot                       # ... and save a camera picture
print3d snapshot u1 -o u1.jpg                      # one picture from the printer's camera
print3d add-camera u1 plate rtsp://cam.local/ch0   # a camera kept in the profile, not on the printer
print3d slice u1 a.stl b.stl -o plate.gcode        # lay out on one plate and slice
print3d print u1 a.stl b.stl --name job            # slice and upload, don't start
print3d print u1 a.stl b.stl --name job --start    # slice, upload and print
print3d send  u1 plate.gcode --start               # upload an existing G-code
print3d cancel u1                                  # stop the current print for good
print3d cancel u1 --job job                        # ... only if it's the job called "job"
print3d slice u1 a.stl --set sparse_infill_density=30%   # override a setting for this job
print3d print u1 a.stl --brim --start              # with the profile's brim
```

Repeat a file to print copies. Slicing reports time and filament, and adds preview thumbnails. `--start` refuses if the printer is printing, paused or busy; make sure the plate is clear.

Jobs print without a brim unless you pass `--brim`, which uses the brim the profile sets (OrcaSlicer's `brim_type`, PrusaSlicer's `brim_width`). A `--set brim_type=...` (or `--set brim_width=...` on PrusaSlicer) also takes precedence over the no-brim default.

### Multi-tool printers (OrcaSlicer)

```bash
print3d print u1 a.stl --tool 2 --start                          # print with toolhead 2 (T1)
print3d print u1 cap.stl --tool 3 --change-at 2.85:2 --start     # switch to tool 2 at Z 2.85
print3d print u1 cap.stl --tool 3 --change-at 2.85:2 --no-tower --start
print3d print u1 cap.stl --tool 3 --change-at 2.85:2 --no-tower --purge-at-start --start
```

Tools are numbered from 1 as on the printer. `--change-at Z:TOOL` (repeatable) switches toolhead at the layer printed at height Z, the same as a filament change on the GUI's layer slider; a height between layers snaps to the next layer, and it prints where each switch landed. The switch uses the printer's tool-change sequence and a prime tower; `--no-tower` skips the tower (faster, less filament, but no wipe before the new colour's first layer). Without the tower, a filament loaded just before the print may not have reached the nozzle by the switch: on a small plate of menorahs with two-layer flames, the whole first yellow layer failed. Keep the tower for small plates or thin colour bands, or add `--purge-at-start` (Snapmaker U1): during the start G-code, right after the first tool's pre-extrude, it heats each tool `--change-at` switches to, runs the U1's own `SM_PRINT_PREEXTRUDE_FILAMENT` for it, and turns it off again until its switch.

To mix materials in one job, `--tool-profile TOOL:PROFILE` (repeatable) gives a toolhead the filament settings of another profile for the same printer model; everything else comes from the job's own profile. For example, a PETG part whose supports touch it only through PLA, which peels off cleanly at zero gap:

```bash
print3d slice u1-petg part.stl --tool 4 --tool-profile 3:u1 --brim \
  --set enable_support=1 --set support_interface_filament=3 \
  --set support_top_z_distance=0 --set support_bottom_z_distance=0 \
  --set support_interface_top_layers=3 --set support_interface_spacing=0 -o part.gcode
```

It names the material each such tool is set up for, and warns if the printer reports a different one loaded there or if nothing in the job uses that tool. Every layer with both materials costs two tool changes and some prime tower, so check the time and grams.

A model can also be a 3MF whose parts are already set to filaments, such as a two-colour model with its red and white parts side by side (`print3d print u1 cap.3mf cap.3mf --start`). Each part prints with the toolhead its filament number names, so leave out `--tool`. OrcaSlicer's CLI won't take a 3MF together with a filament per object, so with a 3MF in the job any STLs print with tool 1, and `--tool` is refused unless the job is all 3MFs, where it is ignored. Slicing names the tools the 3MF parts use.

On a Snapmaker U1, `status` also lists what each toolhead has loaded (`tool 2: PLA SnapSpeed #E2DEDB`), and the slice colours each filament slot to match, so previews show real colours. On the U1 a tool change adds about 1½ minutes and 0.6 g with the tower; without it the U1 still heats and purges the new nozzle with its own macro.

On a Bambu printer, `--tool N` and `--change-at Z:TOOL` mean AMS slot N; the job's filament slots 1..n go to AMS slots 1..n, and `status` lists what each slot holds. The printer does the filament change and purge itself (`--purge-at-start` is U1 only). Jobs are sliced to a `.gcode.3mf` project, which is what Bambu printers print; `print3d slice` writes one too.

### Camera snapshots

`print3d snapshot NAME` saves one JPEG from the printer's camera and prints its path (default `~/.cache/print3d/snapshots/NAME-TIME.jpg`, or `-o FILE.jpg`). With more than one camera, `--camera CAM` picks one and `--all` takes a picture from each (`CAM: path` per line). `status --snapshot` takes one from every camera after the status. Claude Code uses it to look at a print, or at the plate to see whether it's clear.

- **Klipper/Moonraker:** the webcams Moonraker lists (iframe entries skipped), the first by default, fetched from the printer's web server on port 80, with each webcam's rotation and flips applied. If the web interface is on another port, add `"web_port": 8080` to `printer.json`.
- **A camera of your own, on any printer** (a Wyze with Thingino firmware looking down at the plate, say): add it to the profile, so it lives only on this computer and the printer never has to store it:

  ```bash
  print3d add-camera u1 plate rtsp://wyze-cam.local:554/ch0   # a stream, read with ffmpeg
  print3d add-camera mk4 top http://cam.local/snapshot.jpg     # or a JPEG snapshot URL
  print3d remove-camera u1 plate
  ```

  It goes in the `"cameras"` list in `printer.json` (`--rotation 90|180|270`, `--flip-horizontal` and `--flip-vertical` turn the picture). Leave the login out of the URL: put it in `~/.config/print3d/profiles/NAME/camera-plate.auth` as one `user:password` line. These cameras come after the printer's own, a name the printer also uses replaces the printer's camera, and they still work when the printer can't be reached.
- **Or as a Moonraker webcam:** an RTSP camera can also go in Moonraker's webcam list (an `rtsp://` stream URL, no snapshot URL), where print3d picks it up too, with the login still in `camera-NAME.auth`. Moonraker shows that list, URL included, to anyone on your network, and Fluidd and Mainsail can't play RTSP in a browser, so the profile is usually the better place.
- **Bambu A1 / P1:** the JPEG camera on TLS port 6000. It serves **one viewer at a time**, so it can fail while printvoyant or Bambu's app is watching.
- **Bambu X1 / H2:** the RTSPS stream on port 322, read with `ffmpeg` (`brew install ffmpeg`). Turn on **LAN Mode Liveview** on the printer. The access code reaches ffmpeg in a temporary file, not on its command line.
- The kind is guessed from the serial number; `"camera": "jpeg6000"` or `"camera": "rtsps"` in `printer.json` overrides it.
- **PrusaLink** printers have no camera.

### Single-tool printers (PrusaSlicer)

```bash
print3d print mk4 menorah.stl --change-at 2.8 --start             # M600 filament change at Z 2.8
print3d print mk4 star.stl --filament "Generic PLA Silk @MK4S" --start
print3d slice mk4 a.stl --set fill_density=30%
```

`--change-at Z` inserts an `M600` at the start of the layer printed at Z; the printer stops and asks for the new filament. Z must be a layer's exact height (it names the nearest otherwise). `--filament` picks another PrusaSlicer filament preset for one job, and `--set key=value` passes a PrusaSlicer option (`--fill-density 30%`).

## Where things live

Everything about your printers is in `~/.config/print3d/profiles/<name>/` (or under `$PRINT3D_CONFIG`), never in this repo:

| File | What |
|---|---|
| `printer.json` | kind, slicer, address (`host`, `port`); for Prusas, the preset names and bed size |
| `machine.json`, `process.json`, `filament.json` | Klipper/Orca profiles: the copied OrcaSlicer settings |
| `api.key` | Prusa: the PrusaLink API key (or set `PRINT3D_<NAME>_API_KEY`) |
| `access.code` | Bambu: the printer's LAN access code (or set `PRINT3D_<NAME>_ACCESS_CODE`) |

`print3d set-host <name> <address>` changes an address. Edit `printer.json` to change a Prusa's default presets, or re-run `add-prusa`. Credentials found in an Orca G-code (`printhost_apikey` etc.) are never copied.

Slicers are found at `/Applications/OrcaSlicer.app` and `/Applications/Original Prusa Drivers/PrusaSlicer.app` or `/Applications/PrusaSlicer.app`; set `ORCA=` or `PRUSASLICER=` to the program if yours is elsewhere. PrusaSlicer's settings folder is the macOS default; give `add-prusa --datadir` otherwise.

## How it works

- **OrcaSlicer** (`print3d.py`): the CLI loads the copied settings, arranges the models and slices; each STL gets `--tool`'s filament through `--load-filament-ids`, left out when a 3MF is in the job (the CLI refuses the two together), where the 3MF's `Metadata/model_settings.config` gives the filaments instead; per-layer tool changes go in through `--load-custom-gcodes`. `orca_vector_keys.json` lists which settings Orca stores as lists (from `OrcaSlicer --export-settings`, 2.5.2); regenerate it if a future Orca complains about a setting's format.
- **PrusaSlicer** (`prusa.py`): the CLI slices with the named presets from your PrusaSlicer folder. PrusaSlicer 2.9's CLI crashes on `--merge` and doesn't arrange, so `print3d` lays the parts out itself (rows by bounding box, 4 mm apart, 8 mm from the edges, centred) and hands over one 3MF. Output is plain-text G-code, which Prusa firmware prints as well as `.bgcode`.
- **Previews** (`thumbnails.py`): neither CLI renders thumbnails, so `print3d` draws a top view of the toolpaths, coloured by filament and shaded by height, in the sizes and format the printer profile asks for (PNG blocks for Orca/Klipper; QOI and PNG for Prusa).
- **Bambu** (`bambu.py`): Orca's CLI slices with the copied settings and writes a sliced project (`--export-3mf`); edited G-code (tool changes) goes back into it with a new checksum. On a single-nozzle printer with an AMS, the purge matrix is cut to the slots the job uses. The project is uploaded over implicit FTPS (port 990, user `bblp`, the access code as password, done with curl, which gets the login on stdin) and started with an MQTT `project_file` command over TLS port 8883; status is the printer's MQTT `pushall` report. The MQTT client is a few dozen lines of standard library. The printer's certificate is signed by Bambu's own CA, so it isn't verified, but its common name (the serial) is checked.
- **Sending**: Moonraker's file upload (with `print=true` to start). PrusaLink: `PUT /api/v1/files/<storage>/<name>` to upload, then `POST` on the file to start; a file of the same name is deleted first, since the MK3.9S refuses to overwrite.

Only the Python standard library is needed, plus Pillow for previews and `curl` for Moonraker uploads.
