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

Both `preview.py` and `wallpaper.py` accept `--quality {fast,balanced,detailed}`.
Still images default to `detailed`; videos default to `balanced`, which is
lighter than `detailed` but still slower than the old ASCII path.

```sh
.venv/bin/python preview.py samples/img1.jpg --quality detailed
.venv/bin/python preview.py samples/vid1.mp4 --quality balanced
.venv/bin/python wallpaper.py samples/img2.jpg --quality fast
.venv/bin/python wallpaper.py samples/vid1.mp4 --quality detailed --width 80
```

- `fast`: printable ASCII, no tone/contrast enhancement.
- `balanced`: extended Unicode (blocks, shades, box drawing, geometric
  shapes) with automatic levels for wider dynamic range and moderate unsharp
  masking.
- `detailed`: ASCII plus extended Unicode and all 256 Braille patterns, with
  automatic levels and stronger unsharp masking.

By default only the colored glyphs are drawn; cell backgrounds stay empty and
transparent to the configured background. Cells matching that background can
stay blank; other tones are drawn with glyph ink. Pass `--background-fill` to opt in to painted per-cell background
rectangles (a separate cache identity). Use `--text-only` for printable ASCII
ink without Unicode block glyphs while keeping your selected quality tuning.
Extended Unicode glyphs that
the active font cannot rasterize distinctly are filtered; Braille patterns are
synthesized from dot geometry and work even when the font lacks Braille glyphs.
Detailed/Braille matching is slower than ASCII matching,
especially for video; reduce `--width` or choose a lighter preset for smoother
playback. Persistent video caches are versioned (v4); caches from earlier
versions are rebuilt rather than reused. See
[`docs/wallpaper_1080p_quality.md`](docs/wallpaper_1080p_quality.md) for preset
details, benchmarks, and limitations.

## Linux wallpaper mode

Wallpaper mode chooses a font-calibrated grid that fits the active display by
default. Supply `--width` to override it:

```sh
.venv/bin/python wallpaper.py samples/img2.jpg
.venv/bin/python wallpaper.py samples/vid1.mp4
.venv/bin/python wallpaper.py samples/vid1.mp4 --width 80
.venv/bin/python wallpaper.py samples/img2.jpg --quality detailed
.venv/bin/python wallpaper.py samples/img2.jpg --background-fill
```

See [`docs/wallpaper_1080p_quality.md`](docs/wallpaper_1080p_quality.md) for
the glyph matching pipeline, visual comparisons, and Full HD video benchmark.

Video wallpaper loops by default; pass `--no-loop` to play once. Video mode
pre-renders a lossless Full HD RGB H.264 cache on first use and reuses it on
later launches. Use `--rebuild-cache` to regenerate, `--live` to use the
existing live converter, or `--clear-cache` to remove that video's cached
variants. Gemini guidance is off unless requested with `--ai-guidance`
and a configured `GEMINI_API_KEY`. Preview video looping remains opt-in with
`--loop`. See
[`docs/persistent_video_cache.md`](docs/persistent_video_cache.md) for codec
measurements, timing, cache location, and limitations.
