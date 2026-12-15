#!/usr/bin/env fish
# Run preview.py with the project virtualenv (.venv) — never system python,
# which does not have pygame/Pillow installed. No activation needed, so
# there is no activate vs activate.fish mismatch to trip over.
# Usage: ./run_preview.fish samples/vid1.mp4 [--width 80] [--fullscreen] ...
# (./run_preview.sh works from fish too, via its bash shebang.)
cd (dirname (status current-filename))

if not test -x .venv/bin/python
    echo "Creating virtual environment in .venv ..."
    python3 -m venv .venv
end

if not .venv/bin/python -c "import pygame, PIL" 2>/dev/null
    echo "Installing dependencies into .venv ..."
    .venv/bin/python -m pip install -r requirements.txt
end

exec .venv/bin/python preview.py $argv
w i havent given it a thought like adding animations to the site , i guess we can try