"""PrusaSlicer slicing and PrusaLink printing for print3d.

A Prusa profile (~/.config/print3d/profiles/<name>/printer.json, made by
`print3d add-prusa`) names presets from your PrusaSlicer settings folder, so
the CLI slices with exactly what the GUI has:

    {"type": "prusalink", "slicer": "prusaslicer", "host": "prusa.local",
     "printer_profile": "Original Prusa MK4S 0.4 nozzle",
     "print_profile": "0.20mm SPEED @MK4S 0.4",
     "filament_profile": "Prusament PLA @PG",
     "bed": [250, 210]}

The PrusaLink API key goes in api.key in the same folder (one line), or in
the environment variable PRINT3D_<NAME>_API_KEY.

PrusaSlicer 2.9's CLI can't merge or arrange several models (--merge crashes),
so the models are laid out here and handed over as one 3MF.  The CLI writes no
preview thumbnails; thumbnails.py adds them.  Colour changes are M600 filament
changes inserted at the requested layer.
"""
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

PRUSASLICER = os.environ.get("PRUSASLICER") or next(
    (p for p in ("/Applications/Original Prusa Drivers/PrusaSlicer.app/Contents/MacOS/PrusaSlicer",
                 "/Applications/PrusaSlicer.app/Contents/MacOS/PrusaSlicer")
     if os.path.exists(p)),
    "prusa-slicer")
DATADIR = os.path.expanduser("~/Library/Application Support/PrusaSlicer")
GAP = 4.0          # mm between parts on the plate
MARGIN = 8.0       # mm kept clear around the bed edge (purge line at the front)


# ---- models -----------------------------------------------------------------
def read_stl(path):
    """-> (vertices [(x, y, z)], triangles [(a, b, c)]) with shared vertices."""
    data = open(path, "rb").read()
    tris = []
    if len(data) >= 84 and 84 + 50 * struct.unpack_from("<I", data, 80)[0] == len(data):
        n = struct.unpack_from("<I", data, 80)[0]
        for i in range(n):
            f = struct.unpack_from("<12f", data, 84 + 50 * i)
            tris.append((f[3:6], f[6:9], f[9:12]))
    else:
        pts = [tuple(map(float, m)) for m in re.findall(
            rb"vertex\s+(\S+)\s+(\S+)\s+(\S+)", data)]
        tris = [tuple(pts[i:i + 3]) for i in range(0, len(pts) - 2, 3)]
    if not tris:
        sys.exit(f"no triangles in {path}")
    index, verts, faces = {}, [], []
    for t in tris:
        face = []
        for v in t:
            if v not in index:
                index[v] = len(verts)
                verts.append(v)
            face.append(index[v])
        faces.append(tuple(face))
    return verts, faces


def arrange(sizes, bed):
    """Shelf-pack (w, h) boxes on the bed, tallest rows first, the whole layout
    centred.  -> [(x, y) lower-left corner per box] in the input order."""
    W, H = bed[0] - 2 * MARGIN, bed[1] - 2 * MARGIN
    order = sorted(range(len(sizes)), key=lambda i: (-sizes[i][1], -sizes[i][0]))
    rows, row, x, row_h = [], [], 0.0, 0.0
    for i in order:
        w, h = sizes[i]
        if w > W or h > H:
            sys.exit(f"a part ({w:.0f} x {h:.0f} mm) is bigger than the bed")
        if row and x + w > W:
            rows.append((row, row_h, x - GAP))
            row, x, row_h = [], 0.0, 0.0
        row.append((i, x))
        x += w + GAP
        row_h = max(row_h, h)
    rows.append((row, row_h, x - GAP))
    total_h = sum(h for _, h, _ in rows) + GAP * (len(rows) - 1)
    if total_h > H:
        sys.exit(f"{len(sizes)} parts don't fit on one {bed[0]} x {bed[1]} mm bed")
    pos = [None] * len(sizes)
    y = MARGIN + (H - total_h) / 2
    for row, row_h, row_w in rows:
        x0 = MARGIN + (W - row_w) / 2
        for i, x in row:
            pos[i] = (x0 + x, y)
        y += row_h + GAP
    return pos


def write_3mf(models, bed, path):
    """One object per distinct file, placed as build items on the bed."""
    meshes = {}
    for m in models:
        if m not in meshes:
            if not m.lower().endswith(".stl"):
                sys.exit(f"PrusaSlicer profiles take STL files ({m})")
            meshes[m] = read_stl(m)
    ids, objects, sizes = {}, [], []
    for k, (m, (verts, faces)) in enumerate(meshes.items(), 1):
        lo = [min(v[i] for v in verts) for i in range(3)]
        hi = [max(v[i] for v in verts) for i in range(3)]
        ids[m] = (k, hi[0] - lo[0], hi[1] - lo[1])
        vx = "".join(f'<vertex x="{x - lo[0]:.5f}" y="{y - lo[1]:.5f}" z="{z - lo[2]:.5f}"/>'
                     for x, y, z in verts)
        tx = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in faces)
        name = os.path.splitext(os.path.basename(m))[0]
        objects.append(f'<object id="{k}" type="model" name="{name}"><mesh>'
                       f"<vertices>{vx}</vertices><triangles>{tx}</triangles></mesh></object>")
    for m in models:
        sizes.append(ids[m][1:])
    pos = arrange(sizes, bed)
    items = "".join(f'<item objectid="{ids[m][0]}" transform="1 0 0 0 1 0 0 0 1 '
                    f'{x:.3f} {y:.3f} 0"/>' for m, (x, y) in zip(models, pos))
    model = ('<?xml version="1.0" encoding="UTF-8"?>\n'
             '<model unit="millimeter" xml:lang="en-US" '
             'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
             f"<resources>{''.join(objects)}</resources><build>{items}</build></model>")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8"?>\n<Types xmlns="http://schemas.'
                   'openxmlformats.org/package/2006/content-types"><Default Extension="rels" '
                   'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="model" ContentType="application/vnd.ms-package.'
                   '3dmanufacturing-3dmodel+xml"/></Types>')
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="http://'
                   'schemas.openxmlformats.org/package/2006/relationships"><Relationship '
                   'Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/'
                   '3dmanufacturing/2013/01/3dmodel"/></Relationships>')
        z.writestr("3D/3dmodel.model", model)


# ---- slicing ----------------------------------------------------------------
def insert_colour_changes(gcode_path, heights):
    """Insert an M600 filament change at the start of each layer printed at one
    of `heights` (mm).  -> [(layer, z), ...] where they went."""
    lines = open(gcode_path, errors="replace").read().split("\n")
    want = sorted(heights)
    out, done, layer, z = [], [], 0, None
    for line in lines:
        if line.startswith(";LAYER_CHANGE"):
            layer += 1
        elif line.startswith(";Z:"):
            z = float(line[3:])
        elif line.startswith(";AFTER_LAYER_CHANGE") and z is not None:
            for h in want:
                if abs(h - z) < 0.005 and h not in [d[2] for d in done]:
                    out += [f";COLOR_CHANGE,T0,#FFFFFF", "M600"]
                    done.append((layer, z, h))
        out.append(line)
    missing = [h for h in want if h not in [d[2] for d in done]]
    if missing:
        zs = sorted({float(l[3:]) for l in lines if l.startswith(";Z:")})
        near = [min(zs, key=lambda v: abs(v - h)) for h in missing]
        sys.exit(f"no layer printed at Z {', '.join(map(str, missing))}; "
                 f"nearest: {', '.join(f'{v:g}' for v in near)}")
    with open(gcode_path, "w") as f:
        f.write("\n".join(out))
    return [(l, z) for l, z, _ in done]


def slice_models(printer, models, out_path, overrides=(), filament=None):
    """Slice with PrusaSlicer presets.  overrides: ["key=value", ...] passed as
    CLI options (--key value)."""
    datadir = os.path.expanduser(printer.get("datadir", DATADIR))
    with tempfile.TemporaryDirectory() as td:
        plate = os.path.join(td, "plate.3mf")
        write_3mf([os.path.abspath(m) for m in models], printer.get("bed", (250, 210)), plate)
        cmd = [PRUSASLICER, "--datadir", datadir,
               "--printer-profile", printer["printer_profile"],
               "--print-profile", printer["print_profile"],
               "--material-profile", filament or printer["filament_profile"],
               "--binary-gcode=0"]
        for kv in overrides:
            k, _, v = kv.partition("=")
            cmd += [f"--{k.replace('_', '-')}", v]
        tmp_out = os.path.join(td, "plate.gcode")
        cmd += ["--export-gcode", "--output", tmp_out, plate]
        r = subprocess.run(cmd, capture_output=True, text=True, cwd=td)
        if r.returncode != 0 or not os.path.exists(tmp_out):
            msg = "\n".join(l for l in (r.stdout + r.stderr).splitlines() if l.strip())
            sys.exit(f"PrusaSlicer failed (exit {r.returncode}):\n{msg[-2000:]}")
        os.replace(tmp_out, out_path)
    return out_path


# ---- setting up a printer ----------------------------------------------------
def _selected_presets(datadir):
    """The presets selected in the PrusaSlicer GUI, from PrusaSlicer.ini."""
    sel, section = {}, None
    ini = os.path.join(datadir, "PrusaSlicer.ini")
    if os.path.exists(ini):
        for line in open(ini, errors="replace"):
            line = line.strip()
            if line.startswith("["):
                section = line
            elif section == "[presets]" and " = " in line:
                k, v = line.split(" = ", 1)
                sel[k] = v
    return sel


def _compatible(datadir, printer_profile):
    """{print preset: [filament presets]} PrusaSlicer offers for a printer."""
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "q.json")
        subprocess.run([PRUSASLICER, "--datadir", datadir, "--query-print-filament-profiles",
                        "--printer-profile", printer_profile, "--output", out],
                       capture_output=True, text=True, cwd=td)
        if not os.path.exists(out):
            return None
        d = json.load(open(out))
    return {p["name"]: [f["name"] if isinstance(f, dict) else f
                        for f in p.get("filament_profiles") or []]
            for p in d.get("print_profiles", [])}


def _bed_size(datadir, printer_profile, print_profile, filament_profile):
    """Slice a 5 mm cube once and read bed_shape from the G-code."""
    with tempfile.TemporaryDirectory() as td:
        stl, out = os.path.join(td, "cube.stl"), os.path.join(td, "cube.gcode")
        v = [(x, y, z) for x in (0, 5) for y in (0, 5) for z in (0, 5)]
        faces = [(0, 2, 3), (0, 3, 1), (4, 5, 7), (4, 7, 6), (0, 1, 5), (0, 5, 4),
                 (2, 6, 7), (2, 7, 3), (0, 4, 6), (0, 6, 2), (1, 3, 7), (1, 7, 5)]
        with open(stl, "wb") as f:
            f.write(b"\0" * 80 + struct.pack("<I", len(faces)))
            for a, b, c in faces:
                f.write(struct.pack("<12fH", 0, 0, 0, *v[a], *v[b], *v[c], 0))
        subprocess.run([PRUSASLICER, "--datadir", datadir, "--printer-profile", printer_profile,
                        "--print-profile", print_profile, "--material-profile", filament_profile,
                        "--binary-gcode=0", "--export-gcode", "--output", out, stl],
                       capture_output=True, text=True, cwd=td)
        if not os.path.exists(out):
            return None
        m = re.search(r"^; bed_shape = (.*)$", open(out, errors="replace").read(), re.M)
    if not m:
        return None
    pts = [tuple(map(float, p.split("x"))) for p in m[1].split(",")]
    return [max(x for x, _ in pts), max(y for _, y in pts)]


def choose_presets(datadir=None, printer_profile=None, print_profile=None,
                   filament_profile=None):
    """Settings for a new Prusa profile.  Anything not given comes from what is
    selected in PrusaSlicer; the choice is checked against what PrusaSlicer
    offers for that printer."""
    if not (os.path.exists(PRUSASLICER) or shutil.which(PRUSASLICER)):
        sys.exit("PrusaSlicer not found; install it, or set PRUSASLICER to its program")
    dd = os.path.expanduser(datadir or DATADIR)
    if not os.path.isdir(dd):
        sys.exit(f"no PrusaSlicer settings folder at {dd}; run PrusaSlicer once, "
                 "or give --datadir")
    sel = _selected_presets(dd)
    printer_profile = printer_profile or sel.get("printer")
    if not printer_profile:
        sys.exit("give --printer \"<PrusaSlicer printer preset>\" (none is selected in PrusaSlicer)")
    options = _compatible(dd, printer_profile)
    if not options:
        sys.exit(f"PrusaSlicer doesn't know a printer preset '{printer_profile}' "
                 "(use the name shown in PrusaSlicer's printer list)")
    print_profile = print_profile or (sel.get("print") if sel.get("print") in options
                                      else next(iter(options)))
    if print_profile not in options:
        sys.exit(f"'{print_profile}' isn't offered for {printer_profile}; choose from:\n  "
                 + "\n  ".join(options))
    fils = options[print_profile]
    filament_profile = filament_profile or (sel.get("filament") if sel.get("filament") in fils
                                            else (fils[0] if fils else None))
    if filament_profile not in fils:
        sys.exit(f"'{filament_profile}' isn't offered for {print_profile}; choose from:\n  "
                 + "\n  ".join(fils) + "\n(PrusaSlicer lists only filaments you've enabled)")
    bed = _bed_size(dd, printer_profile, print_profile, filament_profile)
    if not bed:
        sys.exit("PrusaSlicer couldn't slice a test cube with those presets")
    c = {"type": "prusalink", "slicer": "prusaslicer", "printer_profile": printer_profile,
         "print_profile": print_profile, "filament_profile": filament_profile, "bed": bed}
    if datadir:
        c["datadir"] = datadir
    print(f"printer {printer_profile}\nprint   {print_profile}\nfilament {filament_profile}"
          f"\nbed     {bed[0]:g} x {bed[1]:g} mm")
    return c


# ---- PrusaLink --------------------------------------------------------------
def _conf():
    return os.path.expanduser(os.environ.get("PRINT3D_CONFIG", "~/.config/print3d"))


def key_path(profile):
    return os.path.join(_conf(), "profiles", profile, "api.key")


def _find_key(profile):
    key = os.environ.get(f"PRINT3D_{profile.upper()}_API_KEY")
    for path in (key_path(profile), os.path.join(_conf(), f"{profile}.key")):  # 2nd: old place
        if not key and os.path.exists(path):
            with open(path) as f:
                key = f.read().strip()
    return key


def key_status(profile):
    """Whether a key is set, without showing it."""
    if _find_key(profile):
        return "set"
    return f"missing (put it in {key_path(profile)})"


def api_key(profile):
    key = _find_key(profile)
    if not key:
        sys.exit(f"no PrusaLink API key for '{profile}': put it in {key_path(profile)} "
                 f"(or set PRINT3D_{profile.upper()}_API_KEY).  It's on the printer "
                 "under Settings > Network > PrusaLink, or in PrusaLink's web page.")
    return key


def _request(printer, profile, path, method="GET", data=None, headers=None):
    url = f"http://{printer['host']}{path}"
    h = {"X-Api-Key": api_key(profile)}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        r = urllib.request.urlopen(req, timeout=300 if data else 10)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            sys.exit(f"PrusaLink at {printer['host']} rejected the API key")
        sys.exit(f"PrusaLink {method} {path}: HTTP {e.code} {e.read().decode(errors='replace')[:300]}")
    body = r.read()
    return json.loads(body) if body.strip() else {}


def fmt_dur(sec):
    sec = int(round(sec or 0))
    h, m = divmod(sec // 60, 60)
    return f"{h}h{m:02d}m" if h else f"{m}m{sec % 60:02d}s"


BUSY = {"PRINTING", "PAUSED", "BUSY", "ATTENTION", "ERROR"}


def status(printer, profile):
    import datetime
    s = _request(printer, profile, "/api/v1/status")
    p, j = s.get("printer", {}), s.get("job") or {}
    print(f"prusalink: {p.get('state', '?')}")
    if j:
        job = _request(printer, profile, "/api/v1/job")
        f = job.get("file") or {}
        print(f"job: {job.get('state', p.get('state', '')).lower()}  "
              f"{f.get('display_name') or f.get('name', '')}")
        left = j.get("time_remaining")
        line = f"{j.get('progress', 0):.0f}%  printing {fmt_dur(j.get('time_printing'))}"
        if left:
            eta = datetime.datetime.now() + datetime.timedelta(seconds=left)
            line += f"  ~{fmt_dur(left)} left, done ~{eta:%H:%M}"
        print(line)
    else:
        print("job: " + ("finished (last print done; clear the plate)"
                         if p.get("state") == "FINISHED" else "none"))
    print(f"nozzle {p.get('temp_nozzle', 0):.0f}/{p.get('target_nozzle', 0):.0f}C  "
          f"bed {p.get('temp_bed', 0):.0f}/{p.get('target_bed', 0):.0f}C")


def storage_path(printer, profile):
    st = _request(printer, profile, "/api/v1/storage")
    for s in st.get("storage_list", []):
        if s.get("available") and not s.get("read_only"):
            return s.get("path", "/usb").strip("/")
    sys.exit("no writable storage on the printer (is the USB stick in?)")


def send(printer, profile, gcode, start):
    if start:
        state = _request(printer, profile, "/api/v1/status").get("printer", {}).get("state", "")
        if state in BUSY:
            sys.exit(f"printer is busy ({state}); uploaded nothing")
    name = os.path.basename(gcode)
    where = storage_path(printer, profile)
    path = f"/api/v1/files/{where}/{urllib.parse.quote(name)}"
    # The MK3.9S (firmware 6.5) answers 500 to an upload over an existing file,
    # even with Overwrite, so replace it by deleting first.
    if exists(printer, profile, path):
        if _current_file(printer, profile) == name:
            sys.exit(f"{name} is the file being printed; send it under another name")
        _request(printer, profile, path, "DELETE")
    data = open(gcode, "rb").read()
    _request(printer, profile, path, "PUT", data,
             {"Content-Type": "text/x.gcode", "Print-After-Upload": "?0"})
    print(f"uploaded {where}/{name}", end="")
    if start:   # start separately: POST on a file prints it
        _request(printer, profile, path, "POST", b"")
        print("  -> print started", end="")
    print()


def cancel(printer, profile, check):
    """Stop the current job; check(name) exits if it's the wrong one."""
    s = _request(printer, profile, "/api/v1/status")
    state, job = s.get("printer", {}).get("state", "?"), s.get("job") or {}
    if state not in BUSY or "id" not in job:
        sys.exit(f"nothing to cancel on {profile} ({state})")
    name = _current_file(printer, profile) or ""
    check(name)
    _request(printer, profile, f"/api/v1/job/{job['id']}", "DELETE")
    for _ in range(30):
        s = _request(printer, profile, "/api/v1/status")
        state = s.get("printer", {}).get("state", "?")
        if state not in BUSY or (s.get("job") or {}).get("id") != job["id"]:
            print(f"cancelled {name}")
            return
        time.sleep(1)
    sys.exit(f"sent the cancel, but {profile} still says {state} "
             f"(check print3d status {profile})")


def exists(printer, profile, path):
    req = urllib.request.Request(f"http://{printer['host']}{path}", method="GET",
                                 headers={"X-Api-Key": api_key(profile)})
    try:
        urllib.request.urlopen(req, timeout=10).read()
        return True
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False
        raise


def _current_file(printer, profile):
    job = _request(printer, profile, "/api/v1/job")
    return (job.get("file") or {}).get("display_name")
