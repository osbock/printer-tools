#!/bin/sh
# Install print3d: link the command into ~/.local/bin and (if Claude Code is
# installed) the skill into ~/.claude/skills.  Checks for Python and the
# slicers; changes nothing else.  Safe to run again.
set -e
HERE=$(cd "$(dirname "$0")" && pwd)
BIN="$HOME/.local/bin"

ok()   { printf '  ok    %s\n' "$1"; }
warn() { printf '  note  %s\n' "$1"; }

echo "Checking what print3d needs:"
if command -v python3 >/dev/null 2>&1 &&
   python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))'; then
    ok "python3 ($(python3 -c 'import sys; print(sys.version.split()[0])'))"
else
    echo "  print3d needs Python 3.8 or newer as python3"; exit 1
fi
if python3 -c 'import PIL' 2>/dev/null; then
    ok "Pillow (preview thumbnails)"
else
    warn "no Pillow: slicing works, but without previews (python3 -m pip install pillow)"
fi
command -v curl >/dev/null 2>&1 && ok "curl" || warn "no curl: needed to send to Klipper printers"

found=0
ORCA_BIN=${ORCA:-/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer}
if [ -x "$ORCA_BIN" ]; then
    ok "OrcaSlicer, for Klipper/Moonraker printers"; found=1
else
    warn "no OrcaSlicer at $ORCA_BIN (needed only for Klipper printers; set ORCA=... if it's elsewhere)"
fi
PS_BIN=${PRUSASLICER:-}
for p in "/Applications/Original Prusa Drivers/PrusaSlicer.app/Contents/MacOS/PrusaSlicer" \
         "/Applications/PrusaSlicer.app/Contents/MacOS/PrusaSlicer"; do
    [ -z "$PS_BIN" ] && [ -x "$p" ] && PS_BIN=$p
done
[ -z "$PS_BIN" ] && PS_BIN=$(command -v prusa-slicer 2>/dev/null || true)
if [ -n "$PS_BIN" ] && [ -x "$PS_BIN" ]; then
    ok "PrusaSlicer, for Prusa printers"; found=1
else
    warn "no PrusaSlicer found (needed only for Prusa printers; set PRUSASLICER=... if it's elsewhere)"
fi
[ $found = 1 ] || warn "install OrcaSlicer or PrusaSlicer before slicing"

echo "Installing:"
mkdir -p "$BIN"
chmod +x "$HERE/print3d.py"
ln -sfn "$HERE/print3d.py" "$BIN/print3d"
ok "$BIN/print3d -> $HERE/print3d.py"
case ":$PATH:" in
    *":$BIN:"*) ;;
    *) warn "$BIN isn't on your PATH; add it in your shell profile" ;;
esac
if [ -d "$HOME/.claude" ]; then
    mkdir -p "$HOME/.claude/skills"
    ln -sfn "$HERE/.claude/skills/print3d" "$HOME/.claude/skills/print3d"
    ok "Claude Code skill in ~/.claude/skills/print3d"
fi

cat <<EOF

Next, add each printer you have (profiles go in ~/.config/print3d/profiles):

  Klipper/Moonraker, sliced with OrcaSlicer: slice anything in OrcaSlicer for
  that printer with the settings you want as defaults, export the G-code, then
    print3d add-klipper NAME --from-file that.gcode --host PRINTER_ADDRESS

  Prusa with PrusaLink, sliced with PrusaSlicer (uses the presets selected
  in PrusaSlicer unless you name others):
    print3d add-prusa NAME --host PRINTER_ADDRESS
  and put its PrusaLink API key in the file it tells you.

Then: print3d list, print3d status NAME
EOF
