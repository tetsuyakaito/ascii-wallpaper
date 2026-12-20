#!/bin/sh
# Run from an existing checkout. Uses distro GTK bindings with the system Python.
set -eu
cd "$(dirname "$0")"
PYTHON=${PYTHON:-python3}
"$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' || {
  echo "Use Python 3.12 or newer. Set PYTHON to your distribution's Python executable." >&2
  exit 1
}
if [ ! -x .venv/bin/python ]; then
  "$PYTHON" -m venv .venv
fi
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python wallpaper.py --help >/dev/null
echo "CLI ready. In a supported graphical session, run:"
echo "  .venv/bin/python wallpaper.py samples/vid1.mp4"
