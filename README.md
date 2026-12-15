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

## Linux wallpaper mode

Wallpaper mode chooses a font-calibrated grid that fits the active display by
default. Supply `--width` to override it:

```sh
.venv/bin/python wallpaper.py samples/img2.jpg
.venv/bin/python wallpaper.py samples/vid1.mp4
.venv/bin/python wallpaper.py samples/vid1.mp4 --width 80
```

See [`docs/wallpaper_1080p_quality.md`](docs/wallpaper_1080p_quality.md) for
the glyph matching pipeline, visual comparisons, and Full HD video benchmark.

Video wallpaper loops by default; pass `--no-loop` to play once. Video mode
pre-renders a lossless Full HD raster cache on first use and reuses it on later
launches. Use `--rebuild-cache` to regenerate, `--live` to use the existing
live converter, or `--clear-cache` to remove that video's cached variants. See
[`docs/persistent_video_cache.md`](docs/persistent_video_cache.md) for codec
measurements, timing, cache location, and limitations.
