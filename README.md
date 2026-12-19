# ascii-wallpaper

Render still images and videos as animated ASCII in a pygame window.

## In action

![Procedural landscape alongside its ASCII conversion](docs/assets/procedural-demo.svg)

This 72 × 24 illustration uses a synthetic landscape and the default converter,
not a capture of the desktop. To generate a fresh comparison, run
`.venv/bin/python docs/generate_demo.py`.

The checkout-only GIF demo includes the optional particle effect:
`.venv/bin/python -m examples.gif_showcase samples/img1.jpg`. It is not part
of the installed wallpaper commands.

## Quick start (no activation needed — recommended)

The same wrapper works from Bash, Zsh, and Fish. It creates `.venv` if
needed, installs `requirements.txt`, and runs the preview with `.venv/bin/python`:

```sh
./run_preview.sh samples/vid1.mp4 --width 80 --color-mode truecolor
./run_preview.sh samples/img1.jpg --width 120 --fullscreen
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

## Development, packaging, and tests

Optional project metadata for flat-module installs lives in `pyproject.toml`
(no package layout moves; existing `python preview.py …` and
`python wallpaper.py …` invocations keep working). Core runtime dependencies
remain `requirements.txt`; `requirements-dev.txt` adds only `pytest`, and
`requirements-optical-flow.txt` / the `flow` extra remain optional. The
`pyproject.toml` optional `dev` extra mirrors `requirements-dev.txt`.

```sh
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

Run tests from the repository root. In a headless environment (or for older
checkouts), set `SDL_AUDIODRIVER=dummy SDL_VIDEODRIVER=dummy`; the CI workflow
runs the suite with those dummy SDL drivers on Python 3.14. Do not report a
stale test count—run the command for the current checkout. `pytest` discovers
`tests/` and adds the repository root to `sys.path` via `pyproject.toml`.

## Render quality presets

Both `preview.py` and `wallpaper.py` default to colored printable ASCII
letters, digits, and symbols. `--quality {fast,balanced,detailed}` controls
image processing; still images default to `detailed`, videos to `balanced`.

```sh
.venv/bin/python preview.py samples/img1.jpg --quality detailed
.venv/bin/python preview.py samples/vid1.mp4 --quality balanced
.venv/bin/python wallpaper.py samples/img2.jpg --quality fast
.venv/bin/python wallpaper.py samples/vid1.mp4 --quality detailed --width 80
```

- `fast`: no tone/contrast enhancement.
- `balanced`: automatic levels and moderate sharpening.
- `detailed`: automatic levels and stronger sharpening.

Pass `--graphics-glyphs` if you want Unicode blocks, shades, and box drawing
with `balanced`, or also Braille with `detailed`. Without that flag, both use
the plain text palette. Existing `--text-only` commands still work.
`--background R,G,B` sets one background color (black by default);
`--background-fill` separately opts into filled rectangles for individual cells.

Graphics glyphs are more expensive to match, especially in videos. Matching
video caches are reusable; a different palette or background makes a different
cache entry. See
[`docs/wallpaper_1080p_quality.md`](docs/wallpaper_1080p_quality.md) for preset
details, benchmarks, and limitations.

## Linux wallpaper mode

To prioritize the first video build, add `--quick-build`:

```sh
.venv/bin/python wallpaper.py samples/vid1.mp4 --quick-build
```

Quick builds keep the native resolution, full grid, original frame timing, and
colored printable ASCII. They choose glyphs by brightness instead of matching
stroke direction and fine shapes. Text detail is simpler and can change more
between frames. Use `--sharp-build` instead to keep local stroke direction
and detail with a faster shape matcher. Quick, Sharp, and regular builds
have separate reusable caches.

The first video run does the ASCII conversion on the CPU; later runs reuse
the finished raster rather than converting again. NumPy is now included in the
normal dependencies and speeds up glyph matching. Existing environments
without it will warn before their next cache build; update them once with
`.venv/bin/python -m pip install -r requirements.txt`.

Run the same command on any screen. On a 1920×1200 laptop the wallpaper
uses a 1920×1200 canvas by default, not a stretched 1920×1080 frame.
The default `--fit cover` fills the screen without stretching by cropping
the sides of a wider source, or the top and bottom of a taller source.
Use `--fit contain` to keep the whole frame with margins.
`--width` controls ASCII columns, not screen pixels.

```sh
.venv/bin/python wallpaper.py samples/img2.jpg
.venv/bin/python wallpaper.py samples/vid1.mp4
.venv/bin/python wallpaper.py samples/vid1.mp4 --render-size 1920x1080  # fixed raster instead
.venv/bin/python wallpaper.py samples/vid1.mp4 --width 80
.venv/bin/python wallpaper.py samples/vid1.mp4 --fit contain
.venv/bin/python wallpaper.py samples/img2.jpg --quality detailed
.venv/bin/python wallpaper.py samples/img2.jpg --background-fill
```

See [`docs/wallpaper_1080p_quality.md`](docs/wallpaper_1080p_quality.md) for
the glyph matching pipeline, visual comparisons, and Full HD video benchmark.

Video wallpaper loops by default; pass `--no-loop` to play once. Video mode
pre-renders lossless RGB H.264 once per target size and render settings.
The next launch at the same size reuses the cache. Restart after changing
display modes to select a new native size. Use `--rebuild-cache` to
regenerate, `--live` to bypass the cache, or `--clear-cache` to remove
that video's cached variants. Gemini guidance is off unless requested with `--ai-guidance`
and a configured `GEMINI_API_KEY`. Preview video looping remains opt-in with
`--loop`. See
[`docs/persistent_video_cache.md`](docs/persistent_video_cache.md) for codec
measurements, timing, cache location, and limitations.
