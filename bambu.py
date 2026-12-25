"""Bambu Lab printers on the local network (LAN mode) for print3d.

A Bambu profile (~/.config/print3d/profiles/<name>/, made by
`print3d add-bambu`) holds OrcaSlicer settings like a Klipper profile, plus
printer.json:

    {"type": "bambu", "slicer": "orca", "host": "192.168.1.60",
     "serial": "01S00A..."}

The printer's access code (on its screen: Settings > LAN Only / WLAN) goes in
access.code in the same folder (one line), or in the environment variable
PRINT3D_<NAME>_ACCESS_CODE.

The printer takes a sliced project (.gcode.3mf), uploaded over implicit FTPS
(port 990, user bblp, password = access code; done with curl), and is started
and watched over MQTT on TLS port 8883 (same login; topics
device/<serial>/request and device/<serial>/report).  The small MQTT client
here needs only the standard library.  Recent firmware accepts these only
with LAN mode (and on some models Developer Mode) switched on.
"""
import hashlib
import json
import os
import re
import socket
import ssl
import struct
import subprocess
import sys
import time
import zipfile

USER = "bblp"
MQTT_PORT = 8883
FTPS_PORT = 990


def _conf():
    return os.path.expanduser(os.environ.get("PRINT3D_CONFIG", "~/.config/print3d"))


# ---- access code --------------------------------------------------------------
def code_path(profile):
    return os.path.join(_conf(), "profiles", profile, "access.code")


def _find_code(profile):
    code = os.environ.get(f"PRINT3D_{profile.upper()}_ACCESS_CODE")
    if not code and os.path.exists(code_path(profile)):
        with open(code_path(profile)) as f:
            code = f.read().strip()
    return code


def code_status(profile):
    """Whether an access code is set, without showing it."""
    if _find_code(profile):
        return "set"
    return f"missing (put it in {code_path(profile)})"


def access_code(profile):
    code = _find_code(profile)
    if not code:
        sys.exit(f"no access code for '{profile}': put it in {code_path(profile)} "
                 f"(or set PRINT3D_{profile.upper()}_ACCESS_CODE).  It's on the "
                 "printer's screen in the network / LAN mode settings.")
    return code


# ---- TLS ---------------------------------------------------------------------
def _tls(host, port, timeout=10):
    """TLS socket to the printer.  Its certificate is signed by Bambu's own CA,
    not one the system trusts, so it isn't verified; serial_of() reads the
    printer's serial from it instead, and connect() checks it."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    raw = socket.create_connection((host, port), timeout=timeout)
    return ctx.wrap_socket(raw, server_hostname=host)


def _cert_cn(der):
    """The last commonName in a DER certificate: the subject's (the issuer's
    comes first)."""
    out = None
    for m in re.finditer(rb"\x06\x03\x55\x04\x03[\x0c\x13]([\x01-\x7f])", der):
        out = der[m.end():m.end() + m[1][0]].decode("ascii", "replace")
    return out


def serial_of(host):
    """The printer's serial number, which Bambu printers use as the common name
    of their TLS certificate.  Needs no login."""
    try:
        with _tls(host, MQTT_PORT, timeout=5) as s:
            return _cert_cn(s.getpeercert(binary_form=True))
    except OSError as e:
        sys.exit(f"can't reach a Bambu printer at {host}:{MQTT_PORT} ({e}); "
                 "is it on and in LAN mode?")


# ---- MQTT (3.1.1, QoS 0; just what's needed) ----------------------------------
def _str(s):
    b = s.encode()
    return struct.pack(">H", len(b)) + b


def _packet(kind, body):
    n, rl = len(body), b""
    while True:
        d, n = n % 128, n // 128
        rl += bytes([d | (0x80 if n else 0)])
        if not n:
            break
    return bytes([kind]) + rl + body


def _read_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("printer closed the connection")
        buf += chunk
    return buf


def _read_packet(sock):
    kind = _read_exact(sock, 1)[0]
    n, mult = 0, 1
    while True:
        d = _read_exact(sock, 1)[0]
        n += (d & 0x7F) * mult
        mult *= 128
        if not d & 0x80:
            break
    return kind, _read_exact(sock, n)


class Printer:
    """MQTT session with one printer: `with Printer(cfg, profile) as p: ...`"""

    def __init__(self, printer, profile):
        self.host, self.serial = printer["host"], printer.get("serial")
        if not self.serial:
            sys.exit(f"no serial for '{profile}'; run print3d add-bambu {profile} "
                     "--host ADDRESS again")
        self.code = access_code(profile)
        self.profile, self.seq = profile, 0

    def __enter__(self):
        try:
            self.sock = _tls(self.host, MQTT_PORT)
        except OSError as e:
            sys.exit(f"can't reach {self.profile} at {self.host}:{MQTT_PORT} ({e})")
        cn = _cert_cn(self.sock.getpeercert(binary_form=True))
        if cn and cn != self.serial:
            sys.exit(f"the printer at {self.host} is {cn}, not {self.serial}; "
                     f"if it moved, print3d add-bambu {self.profile} --host ADDRESS")
        body = (_str("MQTT") + bytes([4, 0xC2]) + struct.pack(">H", 60)
                + _str(f"print3d-{os.getpid()}") + _str(USER) + _str(self.code))
        self.sock.sendall(_packet(0x10, body))
        kind, data = _read_packet(self.sock)
        if kind >> 4 != 2 or len(data) < 2 or data[1] != 0:
            rc = data[1] if len(data) > 1 else "?"
            why = {4: "wrong access code", 5: "not authorised"}.get(rc, f"code {rc}")
            sys.exit(f"{self.profile} refused the connection ({why}).  Check the "
                     f"access code in {code_path(self.profile)} and that LAN mode "
                     "is on.")
        topic = f"device/{self.serial}/report"
        self.sock.sendall(_packet(0x82, struct.pack(">H", 1) + _str(topic) + b"\x00"))
        return self

    def __exit__(self, *exc):
        try:
            self.sock.sendall(b"\xe0\x00")      # DISCONNECT
            self.sock.close()
        except OSError:
            pass

    def publish(self, msg):
        self.seq += 1
        for v in msg.values():
            v.setdefault("sequence_id", str(self.seq))
        topic = f"device/{self.serial}/request"
        self.sock.sendall(_packet(0x30, _str(topic) + json.dumps(msg).encode()))

    def messages(self, timeout=10):
        """Yield report messages (dicts) until `timeout` seconds pass."""
        end = time.time() + timeout
        while time.time() < end:
            self.sock.settimeout(max(0.1, end - time.time()))
            try:
                kind, data = _read_packet(self.sock)
            except (socket.timeout, TimeoutError):
                return
            if kind >> 4 != 3:
                continue
            tlen = struct.unpack(">H", data[:2])[0]
            payload = data[2 + tlen + (2 if kind & 0x06 else 0):]
            try:
                yield json.loads(payload)
            except ValueError:
                continue

    def report(self, timeout=10):
        """The printer's full state (`pushall`)."""
        self.publish({"pushing": {"command": "pushall"}})
        for m in self.messages(timeout):
            p = m.get("print", {})
            if p.get("command") == "push_status" and "gcode_state" in p:
                return p
        sys.exit(f"{self.profile} sent no status within {timeout}s")


# ---- status --------------------------------------------------------------------
STATES = {"IDLE": "idle", "RUNNING": "printing", "PAUSE": "paused",
          "FINISH": "finished (last print done; clear the plate)",
          "FAILED": "failed / stopped (clear the plate)", "PREPARE": "preparing",
          "SLICING": "preparing"}
BUSY = ("RUNNING", "PAUSE", "PREPARE", "SLICING")


def trays(r):
    """[(slot, type, '#RRGGBB'), ...]: AMS slots numbered from 1, then the
    external spool as slot 'ext'."""
    out = []
    for unit in (r.get("ams") or {}).get("ams", []):
        for t in unit.get("tray", []):
            if t.get("tray_type"):
                slot = int(unit.get("id", 0)) * 4 + int(t.get("id", 0)) + 1
                out.append((slot, t["tray_type"], "#" + t.get("tray_color", "")[:6]))
    vt = r.get("vt_tray") or {}
    if vt.get("tray_type"):
        out.append(("ext", vt["tray_type"], "#" + vt.get("tray_color", "")[:6]))
    return out


def has_ams(r):
    return bool((r.get("ams") or {}).get("ams"))


def status(printer, profile):
    with Printer(printer, profile) as p:
        r = p.report()
    state = r.get("gcode_state", "?")
    print(f"bambu: {STATES.get(state, state.lower())}"
          + (f"  {r.get('subtask_name')}" if r.get("subtask_name") and state != "IDLE" else ""))
    if state in BUSY:
        left = r.get("mc_remaining_time")
        line = f"{r.get('mc_percent', 0)}%  layer {r.get('layer_num', '?')}/{r.get('total_layer_num', '?')}"
        if left:
            import datetime
            eta = datetime.datetime.now() + datetime.timedelta(minutes=left)
            h, m = divmod(int(left), 60)
            line += f"  ~{f'{h}h{m:02d}m' if h else f'{m}m'} left, done ~{eta:%H:%M}"
        print(line)
    if r.get("print_error"):
        print(f"error code {r['print_error']:#x} (see the printer's screen)")
    print(f"nozzle {r.get('nozzle_temper', 0):.0f}/{r.get('nozzle_target_temper', 0):.0f}C  "
          f"bed {r.get('bed_temper', 0):.0f}/{r.get('bed_target_temper', 0):.0f}C")
    for slot, kind, colour in trays(r):
        name = f"AMS slot {slot}" if slot != "ext" else "external spool"
        print(f"{name}: {kind} {colour}")
    return r


def loaded_colours(printer, profile):
    """Colours in AMS slots 1..n (or the external spool), for previews."""
    try:
        with Printer(printer, profile) as p:
            r = p.report(timeout=5)
    except SystemExit:
        return []
    t = trays(r)
    ams = [c for s, _, c in t if s != "ext"]
    return ams or [c for _, _, c in t]


def loaded_types(printer, profile):
    """{slot: filament type} for the AMS slots (or the external spool as 1)."""
    try:
        with Printer(printer, profile) as p:
            t = trays(p.report(timeout=5))
    except SystemExit:
        return {}
    return {s: k for s, k, _ in t if s != "ext"} or {1: k for _, k, _ in t}


# ---- sliced project --------------------------------------------------------------
def replace_gcode(project, gcode_path):
    """Put an edited plate G-code back into a sliced .gcode.3mf (and its md5)."""
    data = open(gcode_path, "rb").read()
    tmp = project + ".tmp"
    with zipfile.ZipFile(project) as zin, \
            zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            if item.filename == "Metadata/plate_1.gcode":
                zout.writestr(item, data)
            elif item.filename == "Metadata/plate_1.gcode.md5":
                zout.writestr(item, hashlib.md5(data).hexdigest().upper())
            else:
                zout.writestr(item, zin.read(item.filename))
    os.replace(tmp, project)


def project_settings(path):
    """Orca's full settings from a .3mf project (Metadata/project_settings.config)."""
    with zipfile.ZipFile(path) as z:
        try:
            return json.loads(z.read("Metadata/project_settings.config"))
        except KeyError:
            sys.exit(f"{path} has no Metadata/project_settings.config; export it "
                     "from OrcaSlicer (File > Export > Export plate sliced file)")


# ---- sending ---------------------------------------------------------------------
def _curl_upload(printer, profile, local, remote):
    # the login goes to curl on stdin, not on its command line
    conf = f'user = "{USER}:{access_code(profile)}"\n'
    cmd = ["curl", "-sS", "-K", "-", "--insecure", "--ssl-reqd", "-m", "600",
           "-T", local, f"ftps://{printer['host']}:{FTPS_PORT}/{remote}"]
    r = subprocess.run(cmd, input=conf, capture_output=True, text=True)
    if r.returncode != 0:
        hint = " (wrong access code?)" if "530" in r.stderr or "Login" in r.stderr else ""
        sys.exit(f"upload to {profile} failed{hint}: {r.stderr.strip()}")


def cancel(printer, profile, check):
    """Stop the current job; check(name) exits if it's the wrong one."""
    with Printer(printer, profile) as p:
        r = p.report()
        state, name = r.get("gcode_state"), r.get("subtask_name", "")
        if state not in BUSY:
            sys.exit(f"nothing to cancel on {profile} ({STATES.get(state, state)})")
        check(name)
        p.publish({"print": {"command": "stop", "param": ""}})
        for m in p.messages(30):
            pr = m.get("print", {})
            if pr.get("command") == "stop" and pr.get("result", "success").lower() != "success":
                sys.exit(f"{profile} refused to cancel: {pr.get('reason') or pr['result']}")
            if pr.get("gcode_state", state) not in BUSY:
                print(f"cancelled {name}")
                return
    sys.exit(f"sent the cancel, but {profile} didn't confirm within 30 s "
             f"(check print3d status {profile})")


def send(printer, profile, project, start):
    """Upload a .gcode.3mf and optionally start it.  The project's filament
    slots 1..n go to AMS slots 1..n."""
    if not project.endswith(".3mf"):
        sys.exit("Bambu printers print sliced projects (.gcode.3mf); "
                 "slice with print3d slice/print for this printer")
    with zipfile.ZipFile(project) as z:
        if "Metadata/plate_1.gcode" not in z.namelist():
            sys.exit(f"{project} isn't sliced (no Metadata/plate_1.gcode)")
    tools = len(project_settings(project).get("filament_colour", [""]))
    name = os.path.basename(project)
    r = None
    if start:
        with Printer(printer, profile) as p:
            r = p.report()
        if r.get("gcode_state") in BUSY:
            sys.exit(f"printer is busy ({STATES.get(r['gcode_state'])}: "
                     f"{r.get('subtask_name', '')}); uploaded nothing")
    _curl_upload(printer, profile, project, name)
    print(f"uploaded {name}")
    if not start:
        return
    ams = has_ams(r)
    if tools > 1 and not ams:
        sys.exit("this job uses more than one filament but the printer has no AMS")
    md5 = hashlib.md5(open(project, "rb").read()).hexdigest()
    job = os.path.splitext(os.path.splitext(name)[0])[0]
    cmd = {"print": {
        "command": "project_file", "param": "Metadata/plate_1.gcode",
        "url": f"file:///sdcard/{name}", "file": name, "md5": md5,
        "subtask_name": job, "project_id": "0", "profile_id": "0",
        "task_id": "0", "subtask_id": "0",
        "bed_type": "auto", "bed_leveling": True, "flow_cali": False,
        "vibration_cali": True, "layer_inspect": False, "timelapse": False,
        "use_ams": ams, "ams_mapping": list(range(tools)) if ams else [],
    }}
    with Printer(printer, profile) as p:
        p.publish(cmd)
        for m in p.messages(15):
            pr = m.get("print", {})
            if pr.get("command") == "project_file" and pr.get("result"):
                if pr["result"].lower() != "success":
                    sys.exit(f"{profile} refused the job: {pr.get('reason') or pr['result']}")
                print("  -> print started")
                return
            if pr.get("gcode_state") in ("PREPARE", "RUNNING"):
                print("  -> print started")
                return
    print("  sent the start command; the printer didn't confirm within 15 s "
          f"(check print3d status {profile})")
