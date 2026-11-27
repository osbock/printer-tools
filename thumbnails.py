"""Preview thumbnails for G-code sliced by the OrcaSlicer CLI.

The CLI can't render the 3D view, so it writes no thumbnails, and the printer
screen / Moonraker show a blank preview.  This draws one from the toolpaths
instead: a top view of every extrusion inside the printed objects, coloured by
the filament of the toolhead that printed it (so colour changes show) and
shaded by height, on a transparent background.  It is inserted in the same
`; THUMBNAIL_BLOCK_START` format and place the OrcaSlicer GUI uses.

Needs Pillow; without it the G-code is left alone.
"""
import base64
import io
import math
import re


def _colours(header_cfg):
    m = re.search(r"^; filament_colour = (.*)$", header_cfg, re.M)
    cols = []
    for c in (m[1].replace(";", ",").split(",") if m else []):
        c = c.strip().strip('"').lstrip("#")[:6]
        try:
            cols.append(tuple(int(c[i:i + 2], 16) for i in (0, 2, 4)))
        except ValueError:
            cols.append((200, 200, 200))
    return cols or [(200, 200, 200)]


def _sizes(text):
    m = re.search(r"^; thumbnails = (.*)$", text, re.M)
    sizes = []
    for part in (m[1] if m else "48x48/PNG, 300x300/PNG").split(","):
        mm = re.match(r"\s*(\d+)x(\d+)", part)
        if mm:
            sizes.append((int(mm[1]), int(mm[2])))
    return sizes or [(48, 48), (300, 300)]


def toolpath_segments(lines):
    """[(x0, y0, x1, y1, z, tool), ...] for extrusions inside printed objects."""
    segs = []
    x = y = z = 0.0
    e_rel, e_abs = True, 0.0
    tool, in_obj = 0, False
    num = re.compile(r"([XYZE])(-?\d*\.?\d+)")
    for line in lines:
        if line.startswith("G1 ") or line.startswith("G0 "):
            nx, ny, nz, e = x, y, z, None
            for k, v in num.findall(line.split(";", 1)[0]):
                v = float(v)
                if k == "X": nx = v
                elif k == "Y": ny = v
                elif k == "Z": nz = v
                else: e = v
            if e is not None:
                de = e if e_rel else e - e_abs
                if not e_rel:
                    e_abs = e
                if de > 0 and in_obj and (nx != x or ny != y):
                    segs.append((x, y, nx, ny, nz, tool))
            x, y, z = nx, ny, nz
        elif line.startswith("EXCLUDE_OBJECT_START"):
            in_obj = True
        elif line.startswith("EXCLUDE_OBJECT_END"):
            in_obj = False
        elif re.match(r"^T\d+\s*$", line):
            tool = int(line[1:])
        elif line.startswith("M83"):
            e_rel = True
        elif line.startswith("M82"):
            e_rel = False
        elif line.startswith("G92") and " E" in line:
            m = re.search(r"E(-?\d*\.?\d+)", line)
            e_abs = float(m[1]) if m else 0.0
    return segs


def render(segs, colours, size, line_mm=0.45, supersample=4):
    from PIL import Image, ImageDraw
    xs = [s[0] for s in segs] + [s[2] for s in segs]
    ys = [s[1] for s in segs] + [s[3] for s in segs]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    span = max(x1 - x0, y1 - y0) * 1.08 + 1e-6
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    W = size * supersample
    k = W / span
    zmax = max(s[4] for s in segs) or 1.0
    img = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    lw = max(1, int(round(line_mm * k)))
    for xa, ya, xb, yb, z, t in sorted(segs, key=lambda s: s[4]):  # low layers first
        r, g, b = colours[t] if t < len(colours) else colours[0]
        f = 0.55 + 0.45 * (z / zmax)
        col = (int(r * f), int(g * f), int(b * f), 255)
        p = ((xa - cx) * k + W / 2, W / 2 - (ya - cy) * k)
        q = ((xb - cx) * k + W / 2, W / 2 - (yb - cy) * k)
        d.line([p, q], fill=col, width=lw)
    return img.resize((size, size), Image.LANCZOS)


def block(png, w, h):
    b64 = base64.b64encode(png).decode()
    rows = [b64[i:i + 78] for i in range(0, len(b64), 78)]
    return ("; THUMBNAIL_BLOCK_START\n\n;\n"
            f"; thumbnail begin {w}x{h} {len(b64)}\n"
            + "".join(f"; {r}\n" for r in rows)
            + "; thumbnail end\n; THUMBNAIL_BLOCK_END\n\n")


def add_thumbnails(gcode_path):
    """Insert thumbnails after the header block.  Returns the sizes added."""
    try:
        import PIL  # noqa: F401
    except ImportError:
        return []
    with open(gcode_path, errors="replace") as f:
        text = f.read()
    if "; thumbnail begin" in text:
        return []
    anchor = "; HEADER_BLOCK_END\n"
    i = text.find(anchor)
    if i < 0:
        return []
    segs = toolpath_segments(text.splitlines())
    if not segs:
        return []
    cfg = text[text.rfind("; CONFIG_BLOCK_START"):] if "; CONFIG_BLOCK_START" in text else text
    colours = _colours(cfg)
    sizes = _sizes(cfg)
    blocks = ""
    for w, h in sizes:
        buf = io.BytesIO()
        render(segs, colours, max(w, h)).resize((w, h)).save(buf, "PNG", optimize=True)
        blocks += block(buf.getvalue(), w, h)
    j = i + len(anchor)
    if text[j:j + 1] == "\n":       # keep the header's blank line, then the blocks
        j += 1
    with open(gcode_path, "w") as f:
        f.write(text[:j] + blocks + text[j:])
    return sizes


def extract(gcode_path, size="300x300"):
    """Return the PNG bytes of one embedded thumbnail (for checking)."""
    text = open(gcode_path, errors="replace").read()
    m = re.search(rf"; thumbnail begin {size} \d+\n(.*?); thumbnail end", text, re.S)
    return base64.b64decode("".join(l[2:] for l in m[1].splitlines())) if m else None
