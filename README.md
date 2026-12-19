<div align="center">
  <h1>ASCII Wallpaper Engine</h1>
  <p><i>Pixels are overrated.</i></p>
  <p>Turn images and videos into colored text. Preview the result or put it on your Linux desktop.</p>
  <p>
    <a href="#in-action">Demo</a> ·
    <a href="#quick-start">Quick start</a> ·
    <a href="#linux-wallpaper-mode">Wallpaper</a> ·
    <a href="#how-it-works">Architecture</a>
  </p>
</div>

## In action

![Procedural mountain landscape and its colored ASCII conversion](docs/assets/procedural-demo.svg)

This 72 × 24 illustration shows the converter's output for an original
mathematical landscape, not a captured wallpaper session. Recreate it with
`.venv/bin/python docs/generate_demo.py`. See the
[generator](docs/generate_demo.py) and [visual quality audit](docs/visual_quality_audit.md).

## Quick start

Clone the repository and launch a preview. The wrapper creates the virtual
environment and installs the [runtime dependencies](requirements.txt)
when needed. It works from Bash, Zsh, and Fish without activation.

```sh
git clone https://github.com/tetsuyakaito/ascii-wallpaper.git
cd ascii-wallpaper
./run_preview.sh samples/img1.jpg --width 120
./run_preview.sh samples/vid1.mp4 --width 80 --loop
```

Or set up the environment manually. Using the venv interpreter directly works
in Bash, Zsh, and Fish:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python preview.py samples/vid1.mp4 --width 80
```

If you prefer activation, use `source .venv/bin/activate` in Bash/Zsh or
`source .venv/bin/activate.fish` in Fish.

## Linux wallpaper mode

Wallpaper mode runs in the foreground and leaves your normal windows and
input alone. It needs GTK 3 and PyGObject. Wayland also needs GTK Layer Shell
and a compatible compositor such as Niri; X11 needs a window manager that
honors the desktop window hint. See [Linux setup and backend limits](docs/linux_wallpaper_mode.md).

```sh
.venv/bin/python wallpaper.py samples/img2.jpg
.venv/bin/python wallpaper.py samples/vid1.mp4
.venv/bin/python wallpaper.py samples/vid1.mp4 --sharp-build
.venv/bin/python wallpaper.py samples/vid1.mp4 --quick-build
.venv/bin/python wallpaper.py samples/vid1.mp4 --fit contain
```

Stop it with **Ctrl+C** in the launching terminal. Videos loop by default;
use `--no-loop` to play once.

- **Screen fit:** The default `--fit cover` uses the selected monitor's size
  and center-crops without stretching. A 1920×1200 panel renders to 1920×1200.
  Use `--fit contain` to see the whole source with margins. Set
  `--render-size 1920x1080` to choose a fixed raster; `--width 80` controls
  ASCII columns, not display pixels.
- **Video builds:** Regular builds use the full matcher. `--sharp-build` keeps
  more stroke detail than `--quick-build`, which chooses glyphs by cell
  brightness. Both are opt-in printable-ASCII builds that keep the original
  frame timing and target resolution.
- **Caching:** The first run renders the video to lossless RGB H.264/MKV on the
  CPU. Later launches with the same settings reuse that raster, avoiding
  per-frame glyph conversion. Build modes and fit settings have separate caches.
  Use `--rebuild-cache` to regenerate, `--live` to bypass the cache, or
  `--clear-cache` to remove cached variants for that source.

See [cache behavior, requirements and benchmarks](docs/persistent_video_cache.md)
for codec details and what affects performance. Optional Gemini guidance is
off unless you pass `--ai-guidance` and configure it; see the
[scene guidance guide](docs/ai_assisted_adaptive_rendering.md) before enabling it.

## Render quality

Preview and wallpaper default to colored printable letters, digits, and
symbols on a black canvas. Use `--quality fast` for no tone enhancement,
`--quality balanced` for moderate sharpening, or `--quality detailed` for
stronger sharpening. Stills default to `detailed`; videos default to `balanced`.

Use `--graphics-glyphs` to opt into Unicode blocks and shades with `balanced`,
or also Braille with `detailed`. `--background R,G,B` sets the overall canvas
color; `--background-fill` separately paints each cell's fitted background.
Matching caches are reusable. See the
[quality presets and benchmarks](docs/wallpaper_1080p_quality.md).

## More ways to use it

```sh
# Print a still image as colored ASCII in the terminal.
.venv/bin/python converter.py samples/img1.jpg --width 100 --color-mode truecolor

# Preview a video in a regular window. Space pauses, R restarts, Esc exits.
.venv/bin/python preview.py samples/vid1.mp4 --loop --show-fps

# Export a still-image animation to a GIF from the checkout.
.venv/bin/python -m examples.gif_showcase samples/img1.jpg --output /tmp/ascii-demo.gif
```

Run any command with `--help` for its options. Preview video looping is opt-in;
`--fps` controls still animation, not video timestamps.

## How it works

Still images become RGB glyph grids, which a time-based animation engine
animates with waves, shimmer and light sweeps. Video takes a separate path:
PyAV decodes source timestamps; each frame becomes its own ASCII grid.
Playback follows those timestamps without adding artificial motion.

```mermaid
flowchart LR
    I[Still image] --> G[RGB glyph grid] --> A[Animation engine] --> R[Pygame rendering]
    A --> F[GIF export]
    V[Video file] --> P[Timestamped PyAV frames] --> M[Glyph matching] --> R
    R --> W[Preview window or GTK wallpaper]
    R --> C[Optional lossless video cache] --> W
```

Under the hood: [video support](docs/video_support.md),
[direction-aware video rendering](docs/living_ascii_video_rendering.md), and
[the engine handover](ASCII_Wallpaper_Engine_Handover.md).

## Development and limitations

```sh
.venv/bin/python -m pip install -r requirements-dev.txt
SDL_AUDIODRIVER=dummy SDL_VIDEODRIVER=dummy .venv/bin/python -m pytest -q
```

[Packaging metadata](pyproject.toml) supports the installed `ascii-preview`
and `ascii-wallpaper` commands. Optical flow is optional. There is no audio,
desktop autostart service, or wallpaper management across multiple monitors.
First builds can be CPU-intensive, and playback performance depends on the
source, font, grid size, and desktop.

Feedback and bug reports are welcome. Include the source format, command,
Python version and desktop environment when you [open an issue](https://github.com/tetsuyakaito/ascii-wallpaper/issues).
See [third-party notices](THIRD_PARTY_NOTICES.md). The project has no license
file; check with the owner before assuming permission to reuse it.
