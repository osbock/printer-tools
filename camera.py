"""Camera snapshots for print3d: one JPEG from a printer's camera.

- Klipper/Moonraker: every webcam Moonraker lists (`/server/webcams/list`,
  skipping iframe and disabled entries), the first by default.  A snapshot
  URL is usually relative and is served by the printer's web server (port 80,
  or "web_port" in printer.json), not by Moonraker.  A webcam with no
  snapshot URL but an rtsp:// stream URL is read with ffmpeg; its login, if
  it needs one, goes in profiles/<name>/camera-<webcam>.auth as
  user:password, not in Moonraker (which anyone on the network can read).  The webcam's rotation and flips are
  applied (Pillow, or ffmpeg if Pillow is missing).
- Bambu A1 / P1 (serial 030..., 01S..., 01P...): JPEG frames over TLS on
  port 6000.  This camera serves one viewer at a time.
- Bambu X1 / H2 (serial 00M..., 094...): RTSPS on port 322, read with ffmpeg.
  The printer needs "LAN Mode Liveview" switched on.
  "camera": "jpeg6000" or "rtsps" in printer.json overrides the guess.
- PrusaLink printers have no camera.
- Any printer: extra cameras listed under "cameras" in the profile's
  printer.json, each {"name", "stream_url" (rtsp://...) or "snapshot_url"
  (http://..., a JPEG), and optionally "rotation", "flip_horizontal",
  "flip_vertical"}.  They live only on this computer, so the printer never
  has to store them; the login goes in camera-<name>.auth as above.  They
  come after the printer's own cameras, and one with the same name as a
  printer camera replaces it.  `print3d add-camera` / `remove-camera` edit
  the list.
"""
import io
import json
import os
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

import bambu

JPEG_PORT = 6000
RTSPS_PORT = 322
RTSPS_PREFIXES = ("00M", "00W", "03W", "094", "239")   # X1, X1E, H2D...


def _jpeg(data, what):
    if not data.startswith(b"\xff\xd8"):
        sys.exit(f"{what} didn't return a JPEG")
    return data


# ---- Moonraker ----------------------------------------------------------------
def _moonraker_webcams(printer):
    """Moonraker's webcams that can give a picture: enabled, not iframe pages,
    with a snapshot URL or an RTSP stream."""
    base = f"http://{printer['host']}:{printer.get('port', 7125)}"
    try:
        r = json.load(urllib.request.urlopen(f"{base}/server/webcams/list", timeout=10))
    except OSError as e:
        sys.exit(f"can't reach Moonraker at {base} ({e})")
    return [c for c in r.get("result", {}).get("webcams", [])
            if c.get("enabled", True) and c.get("service") != "iframe"
            and (c.get("snapshot_url") or _is_rtsp(c.get("stream_url")))]


def _is_rtsp(url):
    return (url or "").lower().startswith(("rtsp://", "rtsps://"))


def auth_path(profile, name):
    return os.path.join(bambu._conf(), "profiles", profile, f"camera-{name}.auth")


def _camera_auth(profile, name):
    """(user, password) from profiles/<profile>/camera-<name>.auth
    ("user:password", one line), or None."""
    path = auth_path(profile, name)
    if not os.path.exists(path):
        return None
    with open(path) as f:
        line = f.read().strip()
    user, _, pw = line.partition(":")
    return user, pw


def _transform(data, rotation=0, flip_h=False, flip_v=False):
    """Rotate (clockwise degrees, as Moonraker means it) and flip a JPEG."""
    rotation = int(rotation or 0) % 360
    if not (rotation or flip_h or flip_v):
        return data
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        if flip_h:
            im = im.transpose(Image.FLIP_LEFT_RIGHT)
        if flip_v:
            im = im.transpose(Image.FLIP_TOP_BOTTOM)
        if rotation:
            im = im.rotate(-rotation, expand=True)
        out = io.BytesIO()
        im.convert("RGB").save(out, "JPEG", quality=90)
        return out.getvalue()
    except ImportError:
        pass
    ff = _ffmpeg()
    vf = []
    if flip_h:
        vf.append("hflip")
    if flip_v:
        vf.append("vflip")
    vf += {90: ["transpose=1"], 180: ["transpose=1", "transpose=1"],
           270: ["transpose=2"]}.get(rotation, [])
    r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-f", "jpeg_pipe",
                        "-i", "-", "-vf", ",".join(vf), "-f", "image2", "-c:v", "mjpeg",
                        "-q:v", "3", "-"], input=data, capture_output=True)
    if r.returncode != 0:
        print("note: couldn't rotate/flip the picture (no Pillow; ffmpeg failed)",
              file=sys.stderr)
        return data
    return r.stdout


def moonraker_snapshot(printer, profile, cam):
    """A picture from a webcam entry (Moonraker's, or one from printer.json)."""
    name = cam.get("name", "webcam")
    if cam.get("snapshot_url"):
        web = f"http://{printer['host']}:{printer.get('web_port', 80)}/"
        url = urllib.parse.urljoin(web, cam["snapshot_url"])
        req = urllib.request.Request(url)
        auth = _camera_auth(profile, name)
        if auth:
            import base64
            req.add_header("Authorization", "Basic " + base64.b64encode(
                ":".join(auth).encode()).decode())
        try:
            data = urllib.request.urlopen(req, timeout=15).read()
        except OSError as e:
            sys.exit(f"couldn't fetch webcam '{name}' from {url} ({e}); if the "
                     "printer's web interface is on another port, set \"web_port\" "
                     "in printer.json")
        data = _jpeg(data, f"webcam '{name}' ({url})")
    else:
        u = urllib.parse.urlsplit(cam["stream_url"])
        auth = _camera_auth(profile, name)
        secrets = []
        if auth:
            cred = ":".join(urllib.parse.quote(x, safe="") for x in auth)
            secrets = [auth[1], urllib.parse.quote(auth[1], safe="")]
            u = u._replace(netloc=f"{cred}@{u.netloc.rpartition('@')[2]}")
        hint = (f"Check the login in {auth_path(profile, name)} (user:password)"
                if auth else f"If the camera needs a login, put user:password in "
                             f"{auth_path(profile, name)}")
        data = _rtsp_frame(urllib.parse.urlunsplit(u), secrets,
                           f"webcam '{name}' ({cam['stream_url']})", hint)
    return _transform(data, cam.get("rotation"), cam.get("flip_horizontal"),
                      cam.get("flip_vertical"))


# ---- Bambu --------------------------------------------------------------------
def bambu_kind(printer):
    kind = printer.get("camera")
    if kind:
        if kind not in ("jpeg6000", "rtsps"):
            sys.exit(f'printer.json "camera" must be "jpeg6000" or "rtsps", not {kind!r}')
        return kind
    return "rtsps" if (printer.get("serial") or "").startswith(RTSPS_PREFIXES) else "jpeg6000"


def bambu_login(code, user=bambu.USER):
    return (struct.pack("<IIII", 0x40, 0x3000, 0, 0)
            + user.encode()[:32].ljust(32, b"\0") + code.encode()[:32].ljust(32, b"\0"))


def bambu_jpeg_snapshot(printer, profile, timeout=15):
    host, serial = printer["host"], printer.get("serial")
    code = bambu.access_code(profile)
    try:
        s = bambu._tls(host, JPEG_PORT, timeout=timeout)
    except OSError as e:
        sys.exit(f"can't reach {profile}'s camera at {host}:{JPEG_PORT} ({e}); is the "
                 "printer on, in LAN mode, and not already streaming to another viewer?")
    with s:
        cn = bambu._cert_cn(s.getpeercert(binary_form=True))
        if serial and cn and cn != serial:
            sys.exit(f"the printer at {host} is {cn}, not {serial}")
        s.sendall(bambu_login(code))
        end = time.time() + timeout
        try:
            while time.time() < end:
                s.settimeout(max(0.5, end - time.time()))
                head = bambu._read_exact(s, 16)
                n = int.from_bytes(head[:3], "little")
                if not 0 < n <= 5 * 1024 * 1024:
                    sys.exit(f"{profile}'s camera sent a frame header I can't read")
                frame = bambu._read_exact(s, n)
                if frame.startswith(b"\xff\xd8") and frame.rstrip(b"\0").endswith(b"\xff\xd9"):
                    return frame
        except (socket.timeout, TimeoutError):
            pass
        except (ConnectionError, ssl.SSLError):
            sys.exit(f"{profile}'s camera closed the connection: check the access "
                     f"code in {bambu.code_path(profile)} (or another viewer, such as "
                     "Bambu Handy or printvoyant, may be holding the camera)")
    sys.exit(f"{profile}'s camera sent no picture within {timeout}s (another viewer, "
             "such as Bambu Handy or printvoyant, may be holding it)")


def _ffmpeg():
    ff = shutil.which("ffmpeg") or next(
        (p for p in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg")
         if os.path.exists(p)), None)
    if not ff:
        sys.exit("this needs ffmpeg (brew install ffmpeg)")
    return ff


def _rtsp_frame(url, secrets, what, hint, timeout=20):
    """One frame from an RTSP(S) stream, with ffmpeg.  The URL (which may hold
    a password) goes in a concat list file rather than on ffmpeg's command
    line, where `ps` would show it; `secrets` are blanked out of errors."""
    ff = _ffmpeg()
    with tempfile.TemporaryDirectory() as td:
        lst = os.path.join(td, "in.ffconcat")
        with open(lst, "w") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(f"ffconcat version 1.0\nfile '{url}'\noption rtsp_transport tcp\n"
                    + ("option tls_verify 0\n" if url.lower().startswith("rtsps") else ""))
        out = os.path.join(td, "out.jpg")
        cmd = [ff, "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0",
               "-protocol_whitelist", "file,rtsp,rtsps,tcp,tls,udp,rtp",
               "-i", lst, "-frames:v", "1", "-q:v", "3", "-y", out]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            err = r.stderr
        except subprocess.TimeoutExpired:
            r, err = None, f"no picture within {timeout}s"
        if r is not None and r.returncode == 0 and os.path.exists(out) \
                and os.path.getsize(out) > 0:
            with open(out, "rb") as f:
                return f.read()
    for x in secrets:
        if x:
            err = err.replace(x, "***")
    err = err.strip()
    sys.exit(f"couldn't read {what}: "
             f"{err.splitlines()[-1] if err else 'ffmpeg failed'}.  {hint}")


def bambu_rtsps_snapshot(printer, profile):
    code = bambu.access_code(profile)
    url = (f"rtsps://{bambu.USER}:{urllib.parse.quote(code, safe='')}@"
           f"{printer['host']}:{RTSPS_PORT}/streaming/live/1")
    return _rtsp_frame(url, [code, urllib.parse.quote(code, safe="")],
                       f"{profile}'s camera over RTSPS (port {RTSPS_PORT})",
                       "Turn on \"LAN Mode Liveview\" on the printer (Settings > "
                       "Network / General) and check the access code.")


# ---- entry point --------------------------------------------------------------
def profile_cameras(printer):
    """The "cameras" list in printer.json: extra cameras kept on this computer."""
    cams = printer.get("cameras") or []
    for c in cams:
        if not c.get("name") or not (c.get("snapshot_url") or _is_rtsp(c.get("stream_url"))):
            sys.exit(f"printer.json camera {c!r} needs a name and an rtsp:// stream_url "
                     "or an http:// snapshot_url")
    return cams


def printer_cameras(printer, profile):
    """[(name, grab), ...] for the cameras the printer itself reports."""
    kind = printer.get("type", "moonraker")
    if kind == "prusalink":
        return []
    if kind == "bambu":
        fn = bambu_rtsps_snapshot if bambu_kind(printer) == "rtsps" else bambu_jpeg_snapshot
        return [("camera", lambda: fn(printer, profile))]
    return [(c.get("name", "webcam"), lambda c=c: moonraker_snapshot(printer, profile, c))
            for c in _moonraker_webcams(printer)]


def cameras(printer, profile):
    """[(name, grab), ...]: the printer's cameras, then the profile's own;
    grab() returns JPEG bytes.  If the printer can't be asked for its
    cameras, the profile's still work."""
    extra = profile_cameras(printer)
    try:
        own = printer_cameras(printer, profile)
    except SystemExit as e:
        if not extra:
            raise
        print(f"note: {e}; using the cameras in printer.json only", file=sys.stderr)
        own = []
    names = {c["name"] for c in extra}
    return ([(n, g) for n, g in own if n not in names]
            + [(c["name"], lambda c=c: moonraker_snapshot(printer, profile, c)) for c in extra])


def default_path(profile, name=None):
    d = os.path.expanduser("~/.cache/print3d/snapshots")
    os.makedirs(d, exist_ok=True)
    tag = f"{profile}-{name}" if name else profile
    return os.path.join(d, f"{tag}-{time.strftime('%Y%m%d-%H%M%S')}.jpg")


def save(printer, profile, path=None, camera=None, every=False):
    """Save pictures; [(camera name, path or None, error or None), ...].
    One camera (the first, or `camera`) unless `every`; then a failing
    camera is reported and the rest still taken."""
    cams = cameras(printer, profile)
    if not cams:
        sys.exit(f"'{profile}' has no camera print3d can read")
    if camera:
        pick = [c for c in cams if c[0] == camera]
        if not pick:
            sys.exit(f"'{profile}' has no camera '{camera}' (it has: "
                     f"{', '.join(n for n, _ in cams)})")
        cams = pick
    elif not every:
        cams = cams[:1]
    out = []
    for name, grab in cams:
        if path and len(cams) > 1:
            root, ext = os.path.splitext(os.path.expanduser(path))
            dest = f"{root}-{name}{ext or '.jpg'}"
        else:
            dest = path or default_path(profile, name if every or camera else None)
        try:
            data = grab()
        except SystemExit as e:
            if not every:
                raise
            out.append((name, None, str(e)))
            continue
        dest = os.path.abspath(os.path.expanduser(dest))
        with open(dest, "wb") as f:
            f.write(data)
        out.append((name, dest, None))
    return out
