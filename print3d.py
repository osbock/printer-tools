#!/usr/bin/env python3
"""Slice STLs and print them: OrcaSlicer's CLI to a Klipper printer (Moonraker),
or a Bambu Lab printer in LAN mode (see bambu.py), or PrusaSlicer's CLI to
a Prusa (PrusaLink; see prusa.py).

Each printer is a profile in ~/.config/print3d/profiles/<name>/ (or under
$PRINT3D_CONFIG), never in this repo:

    print3d add-klipper u1 --from-file sliced_in_orca.gcode --host 192.168.1.50
    print3d add-klipper u1 --example snapmaker-u1 --host 192.168.1.50
    print3d add-bambu a1mini --from-file job.gcode --host 192.168.1.60
    print3d add-prusa mk4 --host prusa.local
    print3d list
    print3d status u1
    print3d snapshot u1                                 # save a camera picture
    print3d add-camera u1 plate rtsp://wyze-cam.local:554/ch0   # a camera of your own
    print3d slice u1 a.stl b.stl -o plate.gcode         # arrange + slice
    print3d print u1 a.stl b.stl --name job --start     # slice, upload, print
    print3d send  u1 plate.gcode --start                # upload an existing G-code
    print3d cancel u1                                   # stop the current print

A Klipper profile is a full, flattened copy of the settings OrcaSlicer used
for a real print, taken from the CONFIG_BLOCK at the end of its G-code, so the
CLI slices exactly like the GUI did.  A Prusa profile names presets from your
PrusaSlicer settings folder.  printer.json in the profile holds the printer's
kind and address; a PrusaLink API key goes in api.key next to it.
Only the Python standard library is needed (Pillow for previews); curl uploads;
ffmpeg reads Bambu X1/H2 cameras (print3d snapshot).
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

import bambu
import camera
import prusa
from thumbnails import add_thumbnails

HERE = os.path.dirname(os.path.realpath(__file__))  # follows the ~/.local/bin symlink
EXAMPLES = os.path.join(HERE, "examples")
ORCA = os.environ.get("ORCA", "/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer")
CONFIG_DIR = os.path.expanduser(os.environ.get("PRINT3D_CONFIG", "~/.config/print3d"))
PROFILES = os.path.join(CONFIG_DIR, "profiles")
LEGACY_HOSTS = os.path.join(CONFIG_DIR, "printers.json")   # older layout; still read

# keys that belong to the printer (machine) preset; everything else that is not
# a filament key goes to the process preset.
MACHINE_KEYS = {
    "auxiliary_fan", "bed_custom_model", "bed_custom_texture", "bed_exclude_area",
    "bed_mesh_max", "bed_mesh_min", "bed_mesh_probe_distance", "bbl_use_printhost",
    "before_layer_change_gcode", "best_object_pos", "change_extrusion_role_gcode",
    "change_filament_gcode", "cooling_tube_length", "cooling_tube_retraction",
    "default_bed_type", "default_filament_profile", "default_print_profile",
    "deretraction_speed", "disable_m73", "emit_machine_limits_to_gcode",
    "enable_filament_ramming", "enable_long_retraction_when_cut",
    "extra_loading_move", "extruder_clearance_height_to_lid",
    "extruder_clearance_height_to_rod", "extruder_clearance_radius",
    "extruder_colour", "extruder_offset", "extruder_type", "fan_kickstart",
    "fan_speedup_overhangs", "fan_speedup_time", "gcode_flavor",
    "head_wrap_detect_zone", "high_current_on_filament_swap", "host_type",
    "layer_change_gcode", "long_retractions_when_cut", "manual_filament_change",
    "max_layer_height", "min_layer_height", "nozzle_diameter", "nozzle_height",
    "nozzle_hrc", "nozzle_type", "nozzle_volume", "parking_pos_retraction",
    "pellet_modded_printer", "preferred_orientation", "print_host",
    "printhost_authorization_type", "purge_in_prime_tower", "retract_before_wipe",
    "retract_length_toolchange", "retract_lift_above", "retract_lift_below",
    "retract_lift_enforce", "retract_restart_extra", "retract_restart_extra_toolchange",
    "retract_when_changing_layer", "retraction_distances_when_cut",
    "retraction_length", "retraction_minimum_travel", "retraction_speed",
    "scan_first_layer", "silent_mode", "single_extruder_multi_material",
    "support_air_filtration", "support_chamber_temp_control",
    "support_multi_bed_types", "template_custom_gcode", "thumbnails",
    "thumbnails_format", "time_cost", "time_lapse_gcode", "travel_slope",
    "upward_compatible_machine", "use_firmware_retraction",
    "use_relative_e_distances", "wipe", "wipe_distance", "z_hop", "z_hop_types",
    "z_offset", "wrapping_detection_gcode", "wrapping_detection_layers",
    "wrapping_exclude_area", "enable_wrapping_detection",
}
MACHINE_PREFIXES = ("machine_", "printer_", "printable_", "extruder_", "retract_",
                    "bed_", "printhost_")
# process keys that happen to look like machine keys
PROCESS_EXCEPTIONS = {"bed_temperature_formula"}
FILAMENT_KEYS = {
    "activate_air_filtration", "activate_air_filtration_during_print",
    "activate_air_filtration_on_completion", "activate_chamber_temp_control",
    "additional_cooling_fan_speed", "adaptive_pressure_advance",
    "adaptive_pressure_advance_bridges", "adaptive_pressure_advance_model",
    "adaptive_pressure_advance_overhangs", "chamber_temperature",
    "close_fan_the_first_x_layers", "complete_print_exhaust_fan_speed",
    "cool_plate_temp", "cool_plate_temp_initial_layer", "default_filament_colour",
    "during_print_exhaust_fan_speed", "enable_overhang_bridge_fan",
    "enable_pressure_advance", "eng_plate_temp", "eng_plate_temp_initial_layer",
    "fan_cooling_layer_time", "fan_max_speed", "fan_min_speed",
    "full_fan_speed_layer", "hot_plate_temp", "hot_plate_temp_initial_layer",
    "idle_temperature", "internal_bridge_fan_speed", "ironing_fan_speed",
    "nozzle_temperature", "nozzle_temperature_initial_layer",
    "nozzle_temperature_range_high", "nozzle_temperature_range_low",
    "overhang_fan_speed", "overhang_fan_threshold", "pressure_advance",
    "reduce_fan_stop_start_freq", "required_nozzle_HRC", "slow_down_for_layer_cooling",
    "slow_down_layer_time", "slow_down_min_speed", "supertack_plate_temp",
    "supertack_plate_temp_initial_layer", "temperature_vitrification",
    "textured_cool_plate_temp", "textured_cool_plate_temp_initial_layer",
    "textured_plate_temp", "textured_plate_temp_initial_layer", "compatible_prints",
    "compatible_prints_condition", "dont_slow_down_outer_wall",
}

# ---- profile import --------------------------------------------------------
def config_block(text):
    m = re.search(r"; CONFIG_BLOCK_START\n(.*?); CONFIG_BLOCK_END", text, re.S)
    if not m:
        sys.exit("no CONFIG_BLOCK in that G-code (was it sliced by OrcaSlicer?)")
    cfg = {}
    for line in m[1].splitlines():
        mm = re.match(r"^; (\S+) = ?(.*)$", line)
        if mm:
            cfg[mm[1]] = mm[2]
    return cfg


def split_values(v):
    if v.startswith('"'):
        return [s.replace("\\n", "\n").replace('\\"', '"')
                for s in re.findall(r'"((?:[^"\\]|\\.)*)"', v)]
    if re.fullmatch(r";+", v) or ";" in v and "," not in v:
        return v.split(";")
    return v.split(",")


def preset_of(k):
    if k in FILAMENT_KEYS or k.startswith("filament_"):
        return "filament"
    if k in PROCESS_EXCEPTIONS:
        return "process"
    if k in MACHINE_KEYS or k.startswith(MACHINE_PREFIXES):
        return "machine"
    return "process"


# Which settings OrcaSlicer stores as lists.  Taken from `OrcaSlicer
# --export-settings` (2.5.2); a key it doesn't know falls back to the quoting
# rule (lists of strings are quoted in G-code, plain strings are not).
with open(os.path.join(HERE, "orca_vector_keys.json")) as _f:
    VECTOR_KEYS = set(json.load(_f))


def is_vector(k, v):
    if k in VECTOR_KEYS:
        return True
    return v.startswith('"') or bool(re.fullmatch(r";+", v))


def load_gcode_text(path):
    with open(path, "r", errors="replace") as f:
        return f.read()


def fetch_config_from_printer(host, port, filename):
    base = f"http://{host}:{port}"
    q = urllib.parse.quote(filename)
    meta = json.load(urllib.request.urlopen(f"{base}/server/files/metadata?filename={q}", timeout=10))
    size = meta["result"]["size"]
    start = max(0, meta["result"].get("gcode_end_byte", size - 200_000) - 100_000)
    req = urllib.request.Request(f"{base}/server/files/gcodes/{q}",
                                 headers={"Range": f"bytes={start}-"})
    return urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace")


def orca_values(cfg):
    """CONFIG_BLOCK strings -> {key: str or [str]} as Orca's JSON presets have them."""
    return {k: split_values(v) if is_vector(k, v) else v.replace("\\n", "\n")
            for k, v in cfg.items()}


def orca_settings_from(path):
    """Full settings from an Orca job: a G-code (its CONFIG_BLOCK) or a .3mf
    project (Metadata/project_settings.config)."""
    if path.lower().endswith(".3mf"):
        return bambu.project_settings(path)
    return orca_values(config_block(load_gcode_text(path)))


def write_orca_profile(profile, values):
    """Split flattened settings into machine/process/filament presets."""
    out = {"machine": {}, "process": {}, "filament": {}}
    for k, v in values.items():
        if k in ("printhost_apikey", "printhost_password", "printhost_user"):
            continue  # never store credentials
        t = preset_of(k)
        if isinstance(v, list) and t == "filament":
            v = v[:1]                    # one filament; the CLI expands it
        out[t][k] = v
    first = lambda v: v[0] if isinstance(v, list) else v
    names = dict(machine=first(values.get("printer_settings_id", profile)),
                 process=first(values.get("print_settings_id", profile)),
                 filament=first(values.get("filament_settings_id", "filament")))
    pdir = profile_dir(profile, must_exist=False)
    os.makedirs(pdir, exist_ok=True)
    for t, d in out.items():
        d.pop("inherits", None)
        d.update({"type": t, "name": names[t], "from": "User"})
        with open(os.path.join(pdir, f"{t}.json"), "w") as f:
            json.dump(d, f, indent=1, sort_keys=True)
    print(f"profile {profile}: printer '{names['machine']}', process "
          f"'{names['process']}', filament '{names['filament']}' "
          f"({sum(len(d) for d in out.values())} settings)")


def cmd_add_klipper(a):
    """Klipper/Moonraker printer sliced with OrcaSlicer."""
    pdir = profile_dir(a.profile, must_exist=False)
    if a.example:
        src = os.path.join(EXAMPLES, a.example)
        if not os.path.isdir(src):
            sys.exit(f"no example '{a.example}'; have: {', '.join(sorted(os.listdir(EXAMPLES)))}")
        os.makedirs(pdir, exist_ok=True)
        for f in os.listdir(src):
            if f.endswith(".json") and f != "printer.json":
                shutil.copy(os.path.join(src, f), pdir)
        printer = save_printer(a.profile, type="moonraker", slicer="orca",
                               host=a.host, port=a.port)
        print(f"profile {a.profile}: copied example '{a.example}'")
        return report_profile(a.profile)
    if a.from_printer:
        host = a.host or load_printer(a.profile, need_host=False, must_exist=False).get("host")
        if not host:
            sys.exit("give --host with --from-printer")
        text = fetch_config_from_printer(host, a.port or 7125, a.from_printer)
    elif a.from_file:
        write_orca_profile(a.profile, orca_settings_from(a.from_file))
        save_printer(a.profile, type="moonraker", slicer="orca", host=a.host, port=a.port)
        return report_profile(a.profile)
    else:
        sys.exit("give --from-file G-CODE (sliced by OrcaSlicer), --from-printer NAME "
                 "or --example NAME")
    write_orca_profile(a.profile, orca_values(config_block(text)))
    save_printer(a.profile, type="moonraker", slicer="orca", host=a.host, port=a.port)
    report_profile(a.profile)


def cmd_add_bambu(a):
    """Bambu Lab printer in LAN mode, sliced with OrcaSlicer."""
    old = load_printer(a.profile, need_host=False, must_exist=False)
    host = a.host or old.get("host")
    if not host:
        sys.exit("give --host with the printer's IP address (on its screen under "
                 "the network settings)")
    if not a.from_file and not os.path.exists(os.path.join(
            profile_dir(a.profile, must_exist=False), "machine.json")):
        sys.exit("give --from-file: a job sliced for this printer in OrcaSlicer, "
                 "exported with File > Export > Export plate sliced file (.gcode.3mf) "
                 "or Export G-code")
    serial = a.serial or bambu.serial_of(host)
    if a.from_file:
        write_orca_profile(a.profile, orca_settings_from(a.from_file))
    save_printer(a.profile, type="bambu", slicer="orca", host=host, serial=serial)
    print(f"  printer serial {serial}")
    report_profile(a.profile)


def cmd_add_prusa(a):
    """Prusa with PrusaLink, sliced with PrusaSlicer presets."""
    printer = prusa.choose_presets(a.datadir, a.printer, a.print, a.filament)
    save_printer(a.profile, host=a.host, **printer)
    report_profile(a.profile)


def report_profile(name):
    c = load_printer(name, need_host=False)
    where = c.get("host")
    print(f"  saved in {profile_dir(name)}")
    if not where:
        print(f"  no address yet: print3d set-host {name} ADDRESS")
    elif c.get("type") == "prusalink":
        print(f"  PrusaLink API key: {prusa.key_status(name)}")
    elif c.get("type") == "bambu":
        print(f"  access code: {bambu.code_status(name)}")
    if where:
        print(f"  check it: print3d status {name}")


def cmd_list(a):
    names = list_profiles()
    if not names:
        print(f"no printers yet (looked in {PROFILES}); add one with "
              "print3d add-klipper, add-bambu or add-prusa")
        return
    for n in names:
        c = load_printer(n, need_host=False)
        if c.get("slicer") == "prusaslicer":
            what = f"Prusa / PrusaSlicer: {c.get('printer_profile')}"
        else:
            m = os.path.join(profile_dir(n), "machine.json")
            pm = json.load(open(m)).get("name", "?") if os.path.exists(m) else "no settings"
            kind = "Bambu (LAN)" if c.get("type") == "bambu" else "Klipper"
            what = f"{kind} / OrcaSlicer: {pm}"
        where = c.get("host", "no address")
        if c.get("port") and c.get("type") not in ("prusalink", "bambu"):
            where += f":{c['port']}"
        extra = (f", key {prusa.key_status(n)}" if c.get("type") == "prusalink" else
                 f", access code {bambu.code_status(n)}" if c.get("type") == "bambu" else "")
        print(f"{n:10s} {what}  @ {where}{extra}")


# ---- slicing ---------------------------------------------------------------
def profile_dir(name, must_exist=True):
    d = os.path.join(PROFILES, name)
    if must_exist and not os.path.exists(os.path.join(d, "printer.json")):
        have = list_profiles()
        sys.exit(f"no printer '{name}'" + (f" (you have: {', '.join(have)})" if have else "")
                 + "; add it with print3d add-klipper or print3d add-prusa")
    return d


def list_profiles():
    if not os.path.isdir(PROFILES):
        return []
    return sorted(n for n in os.listdir(PROFILES)
                  if os.path.exists(os.path.join(PROFILES, n, "printer.json")))


def profile_paths(name):
    pdir = profile_dir(name)
    return {t: os.path.join(pdir, f"{t}.json") for t in ("machine", "process", "filament")}


def overridden_process(proc_path, overrides):
    """Write a temp copy of the process preset with key=value overrides."""
    if not overrides:
        return proc_path
    d = json.load(open(proc_path))
    for kv in overrides:
        k, _, v = kv.partition("=")
        d[k] = v
    fd, tmp = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(d, f)
    return tmp


def fit_flush_matrix(proc_path, machine_path, n, td):
    """A single-nozzle printer with an AMS (Bambu) keeps an n x n purge matrix
    for its filament slots; Orca refuses one sized for another count, so cut
    (or pad) it to the n slots this job loads."""
    m = json.load(open(machine_path))
    if len(m.get("nozzle_diameter", [0])) != 1:
        return proc_path                 # per-nozzle matrix (e.g. U1): leave it
    d = json.load(open(proc_path))
    flat = d.get("flush_volumes_matrix")
    if not isinstance(flat, list) or len(flat) == n * n:
        return proc_path
    old = int(round(len(flat) ** 0.5))
    if old * old != len(flat):
        return proc_path
    get = lambda i, j: flat[i * old + j] if i < old and j < old else ("0" if i == j else "140")
    d["flush_volumes_matrix"] = [get(i, j) for i in range(n) for j in range(n)]
    vec = d.get("flush_volumes_vector", [])
    d["flush_volumes_vector"] = (vec + ["140"] * 2 * n)[:2 * n]
    path = os.path.join(td, "process_flush.json")
    with open(path, "w") as f:
        json.dump(d, f)
    return path


def loaded_colours(profile):
    """Colours loaded in each toolhead (the U1's print_task_config) or AMS slot."""
    c = load_printer(profile, need_host=False, must_exist=False)
    if "host" not in c:
        return []
    if c.get("type") == "bambu":
        return bambu.loaded_colours(c, profile) if bambu._find_code(profile) else []
    try:
        base = printer_cfg(profile)
        r = json.load(urllib.request.urlopen(
            f"{base}/printer/objects/query?print_task_config", timeout=5))
        return ["#" + c[:6] for c in
                r["result"]["status"]["print_task_config"]["filament_color_rgba"]]
    except Exception:
        return []


def loaded_types(profile):
    """{tool or AMS slot: filament type ('PLA', 'PETG')} for what's loaded; {}
    if the printer can't be asked or doesn't report them."""
    c = load_printer(profile, need_host=False, must_exist=False)
    if "host" not in c:
        return {}
    if c.get("type") == "bambu":
        return bambu.loaded_types(c, profile) if bambu._find_code(profile) else {}
    try:
        r = json.load(urllib.request.urlopen(
            f"{printer_cfg(profile)}/printer/objects/query?print_task_config", timeout=5))
        types = r["result"]["status"]["print_task_config"]["filament_type"]
        return dict(enumerate(types, 1))
    except Exception:
        return {}


def parse_tool_profiles(items):
    """['3:u1', ...] -> {3: 'u1'}"""
    out = {}
    for item in items:
        t, _, name = item.partition(":")
        if not t.isdigit() or int(t) < 1 or not name:
            sys.exit(f"--tool-profile wants TOOL:PROFILE, e.g. 3:u1 (got '{item}')")
        if int(t) in out:
            sys.exit(f"--tool-profile names tool {t} twice")
        out[int(t)] = name
    return out


def tool_filaments(profile, tool_profiles):
    """{tool: filament preset path} for --tool-profile, after checking that each
    profile is for the same printer model, and warning when the filament loaded
    in the tool isn't the type its settings are for."""
    if not tool_profiles:
        return {}
    def setting(path, key):
        v = json.load(open(path)).get(key, "?")
        return v[0] if isinstance(v, list) else v

    model = lambda p: setting(profile_paths(p)["machine"], "printer_model")
    loaded = loaded_types(profile)
    n_tools = len(json.load(open(profile_paths(profile)["machine"])).get("nozzle_diameter", []))
    out = {}
    for t, name in sorted(tool_profiles.items()):
        if load_printer(name, need_host=False).get("slicer") == "prusaslicer":
            sys.exit(f"--tool-profile: '{name}' is a PrusaSlicer profile")
        if model(name) != model(profile):
            sys.exit(f"--tool-profile: '{name}' is for a {model(name)}, not a {model(profile)}")
        if n_tools > 1 and t > n_tools:
            sys.exit(f"--tool-profile: this printer has {n_tools} toolheads, not {t}")
        out[t] = profile_paths(name)["filament"]
        want = setting(out[t], "filament_type")
        print(f"  tool {t} uses {want} settings from '{name}'")
        if not loaded:
            print(f"  note: couldn't check what tool {t} has loaded")
        elif loaded.get(t, "NONE").upper() != want.upper():
            print(f"  WARNING: tool {t} has {loaded.get(t, 'NONE')} loaded, but its settings are for {want}")
    return out


def filament_slots(profile, fil_path, tool, td, tool_fils=None):
    """One filament preset per toolhead 1..tool, coloured like what's loaded.
    tool_fils: {tool: preset path} for tools that don't use fil_path."""
    colours = loaded_colours(profile)
    paths = []
    for i in range(tool):
        d = json.load(open((tool_fils or {}).get(i + 1, fil_path)))
        if i < len(colours):
            d["filament_colour"] = [colours[i]]
        path = os.path.join(td, f"filament_{i + 1}.json")
        with open(path, "w") as f:
            json.dump(d, f)
        paths.append(path)
    return paths


def threemf_tools(path):
    """Filaments (1-based) a 3MF's objects and parts are set to, from the
    Orca/Bambu Metadata/model_settings.config; {1} if it sets none."""
    try:
        with zipfile.ZipFile(path) as z:
            cfg = z.read("Metadata/model_settings.config").decode("utf-8", "replace")
    except (KeyError, zipfile.BadZipFile):
        return {1}
    tools = {int(t) for t in re.findall(r'key="extruder"\s+value="(\d+)"', cfg)}
    return tools or {1}


def parse_changes(specs):
    """["2.85:2", ...] -> [(2.85, 2), ...] sorted by height."""
    out = []
    for spec in specs:
        z, sep, t = spec.partition(":")
        try:
            out.append((float(z), int(t) if sep else None))
        except ValueError:
            sys.exit(f"--change-at wants Z:TOOL, e.g. 2.85:2 (got {spec!r})")
        if sep and out[-1][1] < 1:
            sys.exit(f"--change-at wants Z:TOOL with TOOL from 1 (got {spec!r})")
    return sorted(out)


def changes_json(changes, colours, td):
    """Per-layer tool changes in the format `OrcaSlicer --load-custom-gcodes`
    reads (Orca 2.5.2: type/mode are enum names; extruder is 1-based)."""
    items = [{"print_z": z, "type": "ToolChange", "extruder": t,
              "color": colours[t - 1] if t - 1 < len(colours) else "",
              "extra": ""} for z, t in changes]
    path = os.path.join(td, "layer_changes.json")
    with open(path, "w") as f:
        json.dump({"mode": "MultiAsSingle", "gcodes": items}, f)
    return path


def purge_at_start(gcode_path, tools):
    """Snapmaker U1: pre-extrude each of `tools` (1-based) during the start
    G-code, right after it pre-extrudes the first tool, so filament loaded
    just before the print reaches the nozzle before that tool's first layer.
    Uses the printer's own SM_PRINT_PREEXTRUDE_FILAMENT macro, as its tool
    changes do.  -> the tools purged."""
    with open(gcode_path, errors="replace") as f:
        lines = f.read().split("\n")
    temps = re.search(r"^; nozzle_temperature = (.*)$", "\n".join(lines[-3000:]), re.M)
    temps = [int(float(t)) for t in temps[1].split(",")] if temps else []
    i = next((k for k, l in enumerate(lines) if l.startswith("SM_PRINT_PREEXTRUDE_FILAMENT")), None)
    if i is None:
        sys.exit("--purge-at-start needs a Snapmaker U1 profile (its start G-code "
                 "pre-extrudes with SM_PRINT_PREEXTRUDE_FILAMENT); nothing changed")
    m = re.search(r"INDEX=(\d+)", lines[i])
    first = int(m[1]) if m else 0
    if i + 1 < len(lines) and re.match(rf"M104 T{first} S\d+", lines[i + 1]):
        i += 1                                   # after its drop to standby
    add, done = ["", "; print3d --purge-at-start"], []
    for t in tools:
        n = t - 1
        if n == first or t in done:
            continue
        temp = temps[n] if n < len(temps) else (temps[0] if temps else 220)
        add += [f"M104 T{n} S{temp}", f"T{n}", f"M109 T{n} S{temp}",
                f"SM_PRINT_PREEXTRUDE_FILAMENT INDEX={n}", f"M104 T{n} S0"]
        done.append(t)
    if not done:
        return []
    lines[i + 1:i + 1] = add + [f"T{first}", ""]
    with open(gcode_path, "w") as f:
        f.write("\n".join(lines))
    return done


def report_changes(gcode_path):
    """Where the tool changes actually landed: [(layer, z, tool), ...]."""
    found, z, layer, current = [], None, 0, None
    with open(gcode_path, errors="replace") as f:
        for line in f:
            if line.startswith(";Z:"):
                z = line[3:].strip()
            elif line.startswith("; Z_HEIGHT:"):                       # Bambu
                z = line.split(":")[1].strip()
            elif line.startswith("SET_PRINT_STATS_INFO") and "CURRENT_LAYER=" in line:
                layer = int(line.split("CURRENT_LAYER=")[1].split()[0])
            elif line.startswith("; layer num/total_layer_count:"):   # Bambu
                layer = int(line.split(":")[1].split("/")[0])
            elif re.match(r"^\s*T\d+\s*(;.*)?$", line) and int(line.split()[0][1:]) < 255:
                t = int(line.split()[0][1:]) + 1         # (Bambu: T255, T1000 are special)
                if z is not None and current is not None and t != current:
                    found.append((layer, z, t))   # a switch once layers have begun
                current = t
    return found


def slice_models(profile, models, out_path, overrides=(), tool=1, changes=(), filament=None,
                 purge=False, tool_profiles=None):
    """Slice with the profile's slicer, add previews and report the result.
    For a Bambu printer out_path is a sliced project (.gcode.3mf)."""
    printer = load_printer(profile, need_host=False)
    if tool_profiles and printer.get("slicer") == "prusaslicer":
        sys.exit("--tool-profile is for OrcaSlicer profiles with several toolheads")
    project = None
    if printer.get("type") == "bambu":
        project = out_path if out_path.endswith(".3mf") else out_path + ".3mf"
        out_path = os.path.join(tempfile.mkdtemp(), "plate_1.gcode")
    if printer.get("slicer") == "prusaslicer":
        if tool != 1:
            sys.exit("this printer has one toolhead; leave out --tool")
        prusa.slice_models(printer, models, out_path, overrides, filament)
    else:
        if filament:
            sys.exit("--filament is for PrusaSlicer profiles; Orca profiles use "
                     "the filament they were imported with")
        if any(t is None for _, t in changes):
            sys.exit("--change-at wants Z:TOOL for a multi-tool printer")
        slice_orca(profile, models, out_path, overrides, tool, changes, project, tool_profiles)
    if purge:
        if printer.get("slicer") == "prusaslicer":
            sys.exit("--purge-at-start is for multi-tool printers")
        if not changes:
            print("note: --purge-at-start does nothing without --change-at")
        purged = purge_at_start(out_path, [t for _, t in changes])
    # the CLIs can't render G-code previews (a Bambu project has its own images)
    added = [] if project else add_thumbnails(out_path)
    info = {}
    with open(out_path, errors="replace") as f:
        for line in f:
            m = re.match(r"^; (estimated printing time \(normal mode\)|total filament used \[g\]) = (.*)", line)
            if m:
                info[m[1]] = m[2]
            m = re.search(r"; total estimated time: (.*)", line)    # Bambu header
            if m:
                info.setdefault("estimated printing time (normal mode)", m[1].strip())
            m = re.match(r"^; filament used \[g\] = (.*)", line)     # Bambu: per slot
            if m:
                info.setdefault("total filament used [g]", f"{sum(map(float, m[1].split(','))):.2f}")
    print(f"sliced {len(models)} model(s) -> {project or out_path}  "
          f"time {info.get('estimated printing time (normal mode)', '?')}, "
          f"{info.get('total filament used [g]', '?')} g")
    if added:
        print("  preview thumbnails: " + ", ".join(f"{w}x{h}" for w, h in added))
    if changes and printer.get("slicer") == "prusaslicer":
        for layer, z in prusa.insert_colour_changes(out_path, [z for z, _ in changes]):
            print(f"  filament change (M600) at layer {layer} (Z {z:g})")
    elif changes:
        if purge and purged:
            print("  pre-extrudes tool " + ", ".join(map(str, purged)) + " at the start")
        landed = report_changes(out_path)
        for layer, z, t in landed:
            print(f"  switches to tool {t} at layer {layer} (Z {z})")
        if len(landed) != len(changes):
            sys.exit(f"expected {len(changes)} tool change(s) but found {len(landed)} "
                     "in the G-code; check the heights against the layer list")
    if project:
        bambu.replace_gcode(project, out_path)    # after the G-code edits above
        return project
    return out_path


def slice_orca(profile, models, out_path, overrides=(), tool=1, changes=(), project=None,
               tool_profiles=None):
    """tool is the printer's 1-based toolhead number (tool 2 = T1).
    changes: [(z, tool), ...] switch toolhead at the layer printed at height z.
    tool_profiles: {tool: profile} gives a toolhead another profile's filament."""
    p = profile_paths(profile)
    tool_fils = tool_filaments(profile, tool_profiles)
    proc = overridden_process(p["process"], overrides)
    # A 3MF keeps the filaments set on its objects and parts (a two-colour
    # model), but Orca's CLI refuses a 3MF together with --load-filament-ids,
    # so with any 3MF in the job nothing is assigned and STLs get filament 1.
    mf3 = [m for m in models if m.lower().endswith(".3mf")]
    mf3_tools = set().union(*(threemf_tools(m) for m in mf3)) if mf3 else set()
    if mf3:
        if tool != 1 and len(mf3) < len(models):
            sys.exit("with a 3MF in the job, STLs print with tool 1: leave out --tool, "
                     "or slice the 3MF on its own")
        if tool != 1:
            print(f"note: a 3MF keeps its own filaments; --tool {tool} is ignored")
        print("  3MF parts use tool " + ", ".join(map(str, sorted(mf3_tools))))
    with tempfile.TemporaryDirectory() as td:
        # one filament slot per toolhead up to the highest one used; every
        # model is assigned to `tool`, later layers switch per `changes`.
        n_slots = max([tool] + [t for _, t in changes] + list(mf3_tools) + list(tool_fils))
        fils = filament_slots(profile, p["filament"], n_slots, td, tool_fils)
        proc = fit_flush_matrix(proc, p["machine"], n_slots, td)
        cmd = [ORCA, "--load-settings", f"{p['machine']};{proc}",
               "--load-filaments", ";".join(fils),
               "--arrange", "1", "--orient", "0", "--slice", "0",
               "--outputdir", td]
        if not mf3:
            cmd += ["--load-filament-ids", ",".join([str(tool)] * len(models))]
        if project:
            cmd += ["--export-3mf", "plate.gcode.3mf"]   # a bare name: it goes in td
        if changes:
            colours = [json.load(open(f))["filament_colour"][0] for f in fils]
            cmd += ["--load-custom-gcodes", changes_json(changes, colours, td)]
        cmd += [os.path.abspath(m) for m in models]
        # cwd=td: the CLI drops a 00000.log in its working directory
        r = subprocess.run(cmd, capture_output=True, text=True, cwd=td)
        produced = [f for f in os.listdir(td) if f.endswith(".gcode")]
        if r.returncode != 0 or not produced:
            msg = "\n".join(l for l in (r.stdout + r.stderr).splitlines()
                            if l.strip() and "[trace]" not in l and "sentry" not in l.lower())
            sys.exit(f"OrcaSlicer failed (exit {r.returncode}):\n{msg[-2000:]}")
        if len(produced) > 1:
            print(f"note: {len(produced)} plates; keeping plate_1 only")
        os.replace(os.path.join(td, sorted(produced)[0]), out_path)
        if tool_fils:
            with open(out_path, errors="replace") as f:
                used = {int(m[1]) + 1 for m in (re.match(r"\s*T(\d+)\b", l) for l in f) if m}
            for t in sorted(set(tool_fils) - used):
                print(f"  note: nothing in this job prints with tool {t}")
        if project:
            if not os.path.exists(os.path.join(td, "plate.gcode.3mf")):
                sys.exit("OrcaSlicer sliced but wrote no .gcode.3mf")
            shutil.move(os.path.join(td, "plate.gcode.3mf"), project)
    return out_path


def process_overrides(a):
    """--set values plus the shortcut flags."""
    sets = list(a.set)
    prusa = load_printer(a.profile, need_host=False).get("slicer") == "prusaslicer"
    if a.no_tower and not prusa:
        sets.append("enable_prime_tower=0")
    # No brim unless --brim (which keeps the profile's brim) or a --set names one.
    brim_key, no_brim = ("brim_width", "brim_width=0") if prusa else ("brim_type", "brim_type=no_brim")
    if not a.brim and not any(s.partition("=")[0] == brim_key for s in sets):
        sets.append(no_brim)
    return sets


def cmd_slice(a):
    ext = ".gcode.3mf" if is_bambu(a.profile) else ".gcode"
    out = a.output or os.path.join(os.getcwd(), (a.name or "plate") + ext)
    slice_models(a.profile, a.models, out, process_overrides(a), a.tool,
                 parse_changes(a.change_at), a.filament, a.purge_at_start,
                 parse_tool_profiles(a.tool_profile))


# ---- printer ---------------------------------------------------------------
def load_printer(profile, need_host=True, must_exist=True):
    """profiles/<name>/printer.json: the printer's kind, slicer and address."""
    pfile = os.path.join(profile_dir(profile, must_exist), "printer.json")
    c = {}
    if os.path.exists(pfile):
        with open(pfile) as f:
            c = json.load(f)
    if os.path.exists(LEGACY_HOSTS) and "host" not in c:
        with open(LEGACY_HOSTS) as f:
            c.update(json.load(f).get(profile, {}))
    if need_host and "host" not in c:
        sys.exit(f"don't know where '{profile}' is on your network: "
                 f"print3d set-host {profile} ADDRESS")
    return c


def save_printer(profile, **values):
    pdir = profile_dir(profile, must_exist=False)
    os.makedirs(pdir, exist_ok=True)
    pfile = os.path.join(pdir, "printer.json")
    c = load_printer(profile, need_host=False, must_exist=False)
    c.update({k: v for k, v in values.items() if v is not None})
    with open(pfile, "w") as f:
        json.dump(c, f, indent=1)
        f.write("\n")
    return c


def is_prusalink(profile):
    return load_printer(profile, need_host=False).get("type") == "prusalink"


def is_bambu(profile):
    return load_printer(profile, need_host=False).get("type") == "bambu"


def printer_cfg(profile):
    c = load_printer(profile)
    return f"http://{c['host']}:{c.get('port', 7125)}"


def get_state(base):
    q = ("print_stats&webhooks&heater_bed&virtual_sdcard"
         "&extruder&extruder1&extruder2&extruder3")
    r = json.load(urllib.request.urlopen(f"{base}/printer/objects/query?{q}", timeout=10))
    return r["result"]["status"]


def fmt_dur(sec):
    sec = int(round(sec))
    h, m = divmod(sec // 60, 60)
    return f"{h}h{m:02d}m" if h else f"{m}m{sec % 60:02d}s"


def job_progress(base, s):
    """One line: percent, layer, elapsed, remaining and finish time.

    Remaining time uses the slicer's estimate minus time spent printing (it
    tracks well on the U1), falling back to extrapolating file progress.
    Heat-up/levelling before the first layer isn't in either.
    """
    import datetime
    ps = s["print_stats"]
    done = ps["print_duration"]
    pct = s.get("virtual_sdcard", {}).get("progress", 0.0)
    info = ps.get("info") or {}
    layer = (f"layer {info.get('current_layer')}/{info.get('total_layer')}"
             if info.get("total_layer") else "")
    if ps["state"] == "complete":
        return (f"finished: printed {fmt_dur(done)}, "
                f"{fmt_dur(ps['total_duration'])} including warm-up")
    est = None
    try:
        q = urllib.parse.quote(ps["filename"])
        meta = json.load(urllib.request.urlopen(
            f"{base}/server/files/metadata?filename={q}", timeout=5))["result"]
        est = meta.get("estimated_time")
    except Exception:
        pass
    if est and done < est:
        left = est - done
    elif pct > 0.02:
        left = done / pct - done
    else:
        left = None
    line = f"{pct * 100:.0f}%  {layer}  printing {fmt_dur(done)}"
    if done == 0:
        line += " (still warming up / levelling)"
    if left is not None:
        eta = datetime.datetime.now() + datetime.timedelta(seconds=left)
        line += f"  ~{fmt_dur(left)} left, done ~{eta:%H:%M}"
    return line


def cmd_status(a):
    _status(a)
    if a.snapshot:
        for name, path, err in camera.save(load_printer(a.profile), a.profile, every=True):
            print(f"snapshot {name}: {path}" if path else f"snapshot {name}: failed: {err}")


def cmd_snapshot(a):
    shots = camera.save(load_printer(a.profile), a.profile, a.output, a.camera, a.all)
    for name, path, err in shots:
        if len(shots) == 1 and path:
            print(path)
        else:
            print(f"{name}: {path}" if path else f"{name}: failed: {err}")
    if not any(p for _, p, _ in shots):
        sys.exit(1)


def _printer_json(profile):
    path = os.path.join(bambu._conf(), "profiles", profile, "printer.json")
    if not os.path.exists(path):
        sys.exit(f"no profile '{profile}' (see print3d list)")
    return path


def cmd_add_camera(a):
    path = _printer_json(a.profile)
    with open(path) as f:
        cfg = json.load(f)
    u = urllib.parse.urlsplit(a.url)
    if u.scheme not in ("rtsp", "rtsps", "http", "https"):
        sys.exit("the URL must be rtsp://, rtsps:// (a stream) or http(s):// (a JPEG snapshot)")
    if u.username or u.password:
        sys.exit("leave the login out of the URL: put user:password in "
                 f"{camera.auth_path(a.profile, a.name)} instead")
    cam = {"name": a.name}
    cam["stream_url" if u.scheme.startswith("rtsp") else "snapshot_url"] = a.url
    if a.rotation:
        cam["rotation"] = a.rotation
    if a.flip_horizontal:
        cam["flip_horizontal"] = True
    if a.flip_vertical:
        cam["flip_vertical"] = True
    cams = [c for c in cfg.get("cameras", []) if c.get("name") != a.name]
    replaced = len(cams) != len(cfg.get("cameras", []))
    cfg["cameras"] = cams + [cam]
    with open(path, "w") as f:
        json.dump(cfg, f, indent=1)
        f.write("\n")
    print(f"{'updated' if replaced else 'added'} camera '{a.name}' for {a.profile}: {a.url}")
    auth = camera.auth_path(a.profile, a.name)
    print(f"login: {auth}" if os.path.exists(auth) else
          f"if it needs a login, put user:password in {auth}")


def cmd_remove_camera(a):
    path = _printer_json(a.profile)
    with open(path) as f:
        cfg = json.load(f)
    cams = [c for c in cfg.get("cameras", []) if c.get("name") != a.name]
    if len(cams) == len(cfg.get("cameras", [])):
        sys.exit(f"{a.profile} has no camera '{a.name}' in printer.json")
    if cams:
        cfg["cameras"] = cams
    else:
        cfg.pop("cameras")
    with open(path, "w") as f:
        json.dump(cfg, f, indent=1)
        f.write("\n")
    print(f"removed camera '{a.name}' from {a.profile} (its .auth file, if any, is left)")


def _status(a):
    if is_prusalink(a.profile):
        return prusa.status(load_printer(a.profile), a.profile)
    if is_bambu(a.profile):
        return bambu.status(load_printer(a.profile), a.profile)
    base = printer_cfg(a.profile)
    s = get_state(base)
    ps = s["print_stats"]
    print(f"klipper: {s['webhooks']['state']} ({s['webhooks'].get('state_message', '')})")
    print(f"job: {ps['state']}  {ps.get('filename', '')}")
    if ps["state"] in ("printing", "paused", "complete"):
        print(job_progress(base, s))
    tools = [k for k in ("extruder", "extruder1", "extruder2", "extruder3") if k in s]
    temps = "  ".join(f"tool {i + 1} {s[k]['temperature']:.0f}/{s[k]['target']:.0f}C"
                      for i, k in enumerate(tools))
    print(f"{temps}  bed {s['heater_bed']['temperature']:.0f}/{s['heater_bed']['target']:.0f}C")
    for line in loaded_filaments(base):
        print(line)


def loaded_filaments(base):
    """'tool N: TYPE SUBTYPE #RRGGBB' per toolhead, where the printer reports
    it (the Snapmaker U1's print_task_config); nothing on other printers."""
    try:
        r = json.load(urllib.request.urlopen(
            f"{base}/printer/objects/query?print_task_config", timeout=5))
        c = r["result"]["status"]["print_task_config"]
        return [f"tool {i + 1}: {t} {st} #{rgba[:6]}".replace("  ", " ")
                for i, (t, st, rgba) in enumerate(zip(c["filament_type"],
                                                      c["filament_sub_type"],
                                                      c["filament_color_rgba"]))]
    except Exception:
        return []


def send(profile, gcode, start):
    if is_prusalink(profile):
        return prusa.send(load_printer(profile), profile, gcode, start)
    if is_bambu(profile):
        return bambu.send(load_printer(profile), profile, gcode, start)
    base = printer_cfg(profile)
    if start:
        st = get_state(base)
        if st["webhooks"]["state"] != "ready":
            sys.exit(f"printer not ready: {st['webhooks']['state']}")
        if st["print_stats"]["state"] in ("printing", "paused"):
            sys.exit(f"printer is busy ({st['print_stats']['state']}: "
                     f"{st['print_stats']['filename']}); uploaded nothing")
    cmd = ["curl", "-sS", "--fail-with-body", "-m", "300",
           "-F", f"file=@{os.path.abspath(gcode)}", "-F", "root=gcodes",
           "-F", f"print={'true' if start else 'false'}",
           f"{base}/server/files/upload"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"upload failed: {r.stdout}{r.stderr}")
    res = json.loads(r.stdout)
    path = res.get("item", {}).get("path", os.path.basename(gcode))
    print(f"uploaded {path}" + ("  -> print started" if res.get("print_started") else ""))


def job_name(name):
    """A job's name without folder or G-code extension, for comparing."""
    return re.sub(r"(\.gcode)?\.3mf$|\.b?gcode$", "", os.path.basename(name or ""), flags=re.I)


def cancel(profile, only=None):
    """Stop the current print for good.  `only`: refuse if it's another job."""
    def check(name):
        if only and job_name(only) != job_name(name):
            sys.exit(f"{profile} is printing {name or 'an unnamed job'}, not {only}; "
                     "cancelled nothing")
    if is_prusalink(profile):
        return prusa.cancel(load_printer(profile), profile, check)
    if is_bambu(profile):
        return bambu.cancel(load_printer(profile), profile, check)
    base = printer_cfg(profile)
    ps = get_state(base)["print_stats"]
    if ps["state"] not in ("printing", "paused"):
        sys.exit(f"nothing to cancel on {profile} (job: {ps['state']})")
    check(ps["filename"])
    req = urllib.request.Request(f"{base}/printer/print/cancel", data=b"", method="POST")
    try:
        urllib.request.urlopen(req, timeout=60).read()
    except urllib.error.HTTPError as e:
        sys.exit(f"{profile} refused to cancel: HTTP {e.code} "
                 f"{e.read().decode(errors='replace')[:300]}")
    except TimeoutError:
        pass          # it answers only when its cancel macro is done; ask it below
    for _ in range(15):
        state = get_state(base)["print_stats"]["state"]
        if state not in ("printing", "paused"):
            print(f"cancelled {ps['filename']}")
            return
        time.sleep(1)
    sys.exit(f"sent the cancel, but {profile} still says {state} "
             f"(check print3d status {profile})")


def cmd_cancel(a):
    cancel(a.profile, a.job)


def cmd_set_host(a):
    profile_dir(a.profile)
    c = save_printer(a.profile, host=a.host, port=a.port)
    print(f"{a.profile}: {c['host']}" + (f":{c['port']}" if c.get("port") else ""))


def cmd_send(a):
    send(a.profile, a.gcode, a.start)


def cmd_print(a):
    name = a.name or os.path.splitext(os.path.basename(a.models[0]))[0]
    ext = ".gcode.3mf" if is_bambu(a.profile) else ".gcode"
    out = os.path.join(tempfile.gettempdir(), name + ext)
    out = slice_models(a.profile, a.models, out, process_overrides(a), a.tool,
                       parse_changes(a.change_at), a.filament, a.purge_at_start,
                 parse_tool_profiles(a.tool_profile))
    send(a.profile, out, a.start)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("add-klipper", aliases=["import"],
                       help="add (or update) a Klipper/Moonraker printer sliced with OrcaSlicer")
    s.add_argument("profile", help="a short name for the printer, e.g. u1")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--from-file", metavar="GCODE",
                   help="any G-code your OrcaSlicer sliced for this printer, "
                        "with the settings you want by default")
    g.add_argument("--from-printer", metavar="GCODE_NAME",
                   help="the same, read from a file on the printer")
    g.add_argument("--example", help="copy a bundled profile (see examples/)")
    s.add_argument("--host", help="printer IP address or hostname")
    s.add_argument("--port", type=int, help="Moonraker port (default 7125)")
    s.set_defaults(fn=cmd_add_klipper)

    s = sub.add_parser("add-bambu",
                       help="add (or update) a Bambu Lab printer in LAN mode, sliced with OrcaSlicer")
    s.add_argument("profile", help="a short name for the printer, e.g. a1mini")
    s.add_argument("--from-file", metavar="JOB",
                   help="a job your OrcaSlicer sliced for this printer with the settings "
                        "you want by default: a .gcode.3mf (Export plate sliced file) or .gcode")
    s.add_argument("--host", help="printer IP address")
    s.add_argument("--serial", help="printer serial (default: read from the printer)")
    s.set_defaults(fn=cmd_add_bambu)

    s = sub.add_parser("add-prusa",
                       help="add (or update) a Prusa with PrusaLink, sliced with PrusaSlicer")
    s.add_argument("profile", help="a short name for the printer, e.g. mk4")
    s.add_argument("--host", help="printer IP address or hostname")
    s.add_argument("--printer", help="PrusaSlicer printer preset (default: the one "
                                     "selected in PrusaSlicer)")
    s.add_argument("--print", help="print settings preset (default: selected)")
    s.add_argument("--filament", help="filament preset (default: selected)")
    s.add_argument("--datadir", help="PrusaSlicer settings folder, if not the usual one")
    s.set_defaults(fn=cmd_add_prusa)

    s = sub.add_parser("list", help="list your printers")
    s.set_defaults(fn=cmd_list)

    s = sub.add_parser("set-host", help="change where a printer is on your network")
    s.add_argument("profile")
    s.add_argument("host", help="IP address or hostname")
    s.add_argument("--port", type=int, help="Moonraker port (default 7125)")
    s.set_defaults(fn=cmd_set_host)

    s = sub.add_parser("status", help="show printer state")
    s.add_argument("profile")
    s.add_argument("--snapshot", action="store_true",
                   help="also save a picture from each camera and print their paths")
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("snapshot", help="save one picture from the printer's camera "
                                        "and print its path")
    s.add_argument("profile")
    s.add_argument("-o", "--output", metavar="FILE.jpg",
                   help="where to save it (default ~/.cache/print3d/snapshots/"
                        "<profile>-<time>.jpg; with several cameras the camera's "
                        "name goes before .jpg)")
    s.add_argument("--camera", metavar="NAME",
                   help="which camera (default: the first; a Moonraker webcam name "
                        "or one from add-camera)")
    s.add_argument("--all", action="store_true", help="a picture from every camera")
    s.set_defaults(fn=cmd_snapshot)

    s = sub.add_parser("add-camera",
                       help="add (or replace) a camera of your own, kept in the profile on "
                            "this computer rather than on the printer")
    s.add_argument("profile")
    s.add_argument("name", help="a name for it, e.g. plate")
    s.add_argument("url", help="rtsp://host:554/path (stream) or http://host/snap.jpg; "
                               "no login in it (that goes in camera-NAME.auth)")
    s.add_argument("--rotation", type=int, choices=(0, 90, 180, 270), default=0,
                   help="turn the picture clockwise")
    s.add_argument("--flip-horizontal", action="store_true")
    s.add_argument("--flip-vertical", action="store_true")
    s.set_defaults(fn=cmd_add_camera)

    s = sub.add_parser("remove-camera", help="remove a camera added with add-camera")
    s.add_argument("profile")
    s.add_argument("name")
    s.set_defaults(fn=cmd_remove_camera)

    for nm, fn, hlp in (("slice", cmd_slice, "slice models to a G-code file"),
                        ("print", cmd_print, "slice and upload (add --start to print)")):
        s = sub.add_parser(nm, help=hlp)
        s.add_argument("profile")
        s.add_argument("models", nargs="+")
        s.add_argument("--name", help="job / file name (no extension)")
        s.add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                       help="override a process setting, e.g. --set sparse_infill_density=20%% "
                            "(PrusaSlicer: --set fill_density=20%%)")
        s.add_argument("--tool", type=int, default=1,
                       help="toolhead to print with, numbered from 1 like the printer (default 1 = T0)")
        s.add_argument("--tool-profile", action="append", default=[], metavar="TOOL:PROFILE",
                       help="use another profile's filament settings for TOOL, to mix "
                            "materials in one job, e.g. --tool-profile 3:u1; repeatable")
        s.add_argument("--brim", action="store_true",
                       help="print a brim as the profile sets it (default: no brim)")
        s.add_argument("--no-tower", action="store_true",
                       help="no prime tower for colour changes (faster, less filament; "
                            "the U1 still purges the new nozzle with its own macro)")
        s.add_argument("--change-at", action="append", default=[], metavar="Z:TOOL",
                       help="switch to TOOL at the layer printed at height Z (mm), "
                            "e.g. --change-at 2.85:2; repeatable.  On a single-tool "
                            "printer give just Z for an M600 filament change")
        s.add_argument("--purge-at-start", action="store_true",
                       help="Snapmaker U1: pre-extrude every tool --change-at switches to "
                            "during the start G-code (for filament loaded just before "
                            "the print; pairs well with --no-tower)")
        s.add_argument("--filament", metavar="PRESET",
                       help="PrusaSlicer profiles: filament preset to use instead of "
                            "the profile's, e.g. 'Generic PLA Silk @MK4S'")
        if nm == "slice":
            s.add_argument("-o", "--output")
        else:
            s.add_argument("--start", action="store_true", help="start printing after upload")
        s.set_defaults(fn=fn)

    s = sub.add_parser("send", help="upload a G-code, or a .gcode.3mf for Bambu "
                                    "(add --start to print)")
    s.add_argument("profile")
    s.add_argument("gcode")
    s.add_argument("--start", action="store_true")
    s.set_defaults(fn=cmd_send)

    s = sub.add_parser("cancel", help="stop the current print (it can't be resumed)")
    s.add_argument("profile")
    s.add_argument("--job", metavar="NAME",
                   help="cancel only if this is the job that's printing (the --name it was "
                        "sent with; the extension doesn't matter)")
    s.set_defaults(fn=cmd_cancel)

    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
