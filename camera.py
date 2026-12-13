"""Camera snapshots for print3d: one JPEG from a printer's camera.

- Klipper/Moonraker: the first webcam Moonraker lists (`/server/webcams/list`,
  skipping iframe and disabled entries).  Its snapshot URL is relative and is
  served by the printer's web server (port 80, or "web_port" in
  printer.json), not by Moonraker.  The webcam's rotation and flips are
  applied (Pillow, or ffmpeg if Pillow is missing).
- Bambu A1 / P1 (serial 030..., 01S..., 01P...): JPEG frames over TLS on
  port 6000.  This camera serves one viewer at a time.
- Bambu X1 / H2 (serial 00M..., 094...): RTSPS on port 322, read with ffmpeg.
  The printer needs "LAN Mode Liveview" switched on.
  "camera": "jpeg6000" or "rtsps" in printer.json overrides the guess.
- PrusaLink printers have no camera.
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
def _moonraker_webcam(printer):
    base = f"http://{printer['host']}:{printer.get('port', 7125)}"
    try:
        r = json.load(urllib.request.urlopen(f"{base}/server/webcams/list", timeout=10))
    except OSError as e:
        sys.exit(f"can't reach Moonraker at {base} ({e})")
    for cam in r.get("result", {}).get("webcams", []):
        if cam.get("enabled", True) and cam.get("service") != "iframe" \
                and cam.get("snapshot_url"):
            return cam
    sys.exit("Moonraker lists no webcam with a snapshot URL")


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


def moonraker_snapshot(printer):
    cam = _moonraker_webcam(printer)
    web = f"http://{printer['host']}:{printer.get('web_port', 80)}/"
    url = urllib.parse.urljoin(web, cam["snapshot_url"])
    try:
        data = urllib.request.urlopen(url, timeout=15).read()
    except OSError as e:
        sys.exit(f"couldn't fetch the snapshot from {url} ({e}); if the printer's "
                 "web interface is on another port, set \"web_port\" in printer.json")
    data = _jpeg(data, f"webcam '{cam.get('name')}' ({url})")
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


def bambu_rtsps_snapshot(printer, profile, timeout=20):
    ff = _ffmpeg()
    code = bambu.access_code(profile)
    url = (f"rtsps://{bambu.USER}:{urllib.parse.quote(code, safe='')}@"
           f"{printer['host']}:{RTSPS_PORT}/streaming/live/1")
    with tempfile.TemporaryDirectory() as td:
        # The URL (with the access code) goes in a concat list file rather
        # than on ffmpeg's command line, where `ps` would show it.
        lst = os.path.join(td, "in.ffconcat")
        with open(lst, "w") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(f"ffconcat version 1.0\nfile '{url}'\n"
                    "option rtsp_transport tcp\noption tls_verify 0\n")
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
    err = err.replace(code, "***").replace(urllib.parse.quote(code, safe=""), "***").strip()
    sys.exit(f"couldn't read {profile}'s camera over RTSPS (port {RTSPS_PORT}): "
             f"{err.splitlines()[-1] if err else 'ffmpeg failed'}.  Turn on "
             "\"LAN Mode Liveview\" on the printer (Settings > Network / General) "
             "and check the access code.")


# ---- entry point --------------------------------------------------------------
def snapshot(printer, profile):
    """JPEG bytes from the printer's camera."""
    kind = printer.get("type", "moonraker")
    if kind == "prusalink":
        sys.exit(f"'{profile}' (PrusaLink) has no camera print3d can read")
    if kind == "bambu":
        if bambu_kind(printer) == "rtsps":
            return bambu_rtsps_snapshot(printer, profile)
        return bambu_jpeg_snapshot(printer, profile)
    return moonraker_snapshot(printer)


def default_path(profile):
    d = os.path.expanduser("~/.cache/print3d/snapshots")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, f"{profile}-{time.strftime('%Y%m%d-%H%M%S')}.jpg")


def save(printer, profile, path=None):
    data = snapshot(printer, profile)
    path = os.path.abspath(os.path.expanduser(path or default_path(profile)))
    with open(path, "wb") as f:
        f.write(data)
    return path
