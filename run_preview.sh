#!/usr/bin/env bash
# Run preview.py with the project virtualenv (.venv) — never system python,
# which does not have pygame/Pillow/PyAV installed.
# Usage: ./run_preview.sh samples/img1.jpg [--width 120] [--fullscreen] ...
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
    echo "Creating virtual environment in .venv ..."
    python3 -m venv .venv
fi

if ! .venv/bin/python -c "import pygame, PIL, av" 2>/dev/null; then
    echo "Installing dependencies into .venv ..."
    .venv/bin/python -m pip install -r requirements.txt
fi

exec .venv/bin/python preview.py "$@"
