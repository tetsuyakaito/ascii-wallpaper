# ascii-wallpaper

Render still images and videos as animated ASCII in a pygame window.

## Quick start (no activation needed — recommended)

The wrapper scripts create `.venv` if needed, install `requirements.txt`
into it, and run `preview.py` with `.venv/bin/python` (never the system
python, which does not have pygame installed):

```sh
./run_preview.sh  samples/vid1.mp4 --width 80 --color-mode truecolor   # bash/zsh/fish
./run_preview.fish samples/vid1.mp4 --width 80 --color-mode truecolor  # fish
./run_preview.sh  samples/img1.jpg --width 120 --fullscreen
```

## Manual setup with a virtualenv

Create the environment and install dependencies once:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

Then either call the venv interpreter directly (works in every shell,
no activation):

```sh
.venv/bin/python preview.py samples/vid1.mp4 --width 80 --color-mode truecolor
```

…or activate the venv first. **The activation script differs per shell** —
sourcing the bash/zsh one (`activate`) in fish fails with
`'case' builtin not inside of switch block` and silently leaves you on the
system python (which then reports `Pygame is required …`):

| Shell      | Activation command                              |
| ---------- | ----------------------------------------------- |
| bash / zsh | `source .venv/bin/activate`                     |
| fish       | `source .venv/bin/activate.fish`                |
| PowerShell | `.venv/bin/Activate.ps1`                        |

After activation, `python preview.py samples/vid1.mp4 --width 80
--color-mode truecolor` works as shown in the docs under `docs/`.
