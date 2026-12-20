# ASCII Wallpaper

Turn photos and videos into animated ASCII wallpapers on Linux.

![Sunset over water rendered in moving, colored ASCII characters](docs/sunset.webp)

*The water, birds and sky fit into 119 columns and 33 rows. This loop is a downsampled preview of the engine’s Sharp cache output from an original animation.*

[Install and run](#install-and-run) · [Tune the look](#fit-and-appearance) · [Cache benchmark](#cache-build-benchmark) · [Report a bug](https://github.com/tetsuyakaito/ascii-wallpaper/issues/new)

## Requirements

- Git and Python **3.12 or newer**, with `venv` and `pip`.
- GTK 3 and your distribution’s Python bindings for PyGObject and Cairo. Use the distribution’s Python to create the virtual environment so the GTK bindings match.
- **Wayland:** GTK Layer Shell and a compatible compositor, such as Niri. GNOME on Wayland does not support the required protocol.
- **X11:** a window manager that honors desktop-window hints. GTK Layer Shell is not needed.

On Arch with Niri, install the desktop dependencies:

```sh
sudo pacman -S --needed gtk3 python-gobject python-cairo gtk-layer-shell
```

## Install and run

```sh
git clone https://github.com/tetsuyakaito/ascii-wallpaper.git
cd ascii-wallpaper
sh setup.sh
.venv/bin/python wallpaper.py samples/vid1.mp4
```

The [setup script](setup.sh) creates a local virtual environment if needed, installs Python dependencies and checks the CLI. Install your distro’s desktop dependencies separately. For manual setup, run `python3 -m venv .venv` and `.venv/bin/python -m pip install -r requirements.txt` instead of the script.

Run it from a terminal in your graphical session. The first video run builds a cache before playback. Leave the terminal open; **Ctrl+C** stops the wallpaper. Videos loop by default and play without audio. Add `--no-loop` to play once.

For an animated still image instead:

```sh
.venv/bin/python wallpaper.py samples/img1.jpg
```

Swap in your own file, with quotes around paths containing spaces.

## Fit and appearance

| To change… | Use |
| --- | --- |
| How the image fills the screen | The default `--fit cover` center-crops without stretching. `--fit contain` keeps the whole image with margins. |
| How many characters you see | `--width 120` sets 120 ASCII columns, not 120 pixels. Fewer columns give larger characters and less work per frame. |
| The render size | It’s detected from the monitor at launch. Use `--render-size 1920x1200` to override it without changing the desktop resolution. Restart after changing display modes. |
| Sharpening | `--quality fast` skips tone enhancement; `balanced` applies moderate sharpening (video default); `detailed` sharpens more (still-image default). |
| Characters and color | The default is printable colored text on black. `--graphics-glyphs` adds blocks and shades at `balanced`, plus Braille at `detailed`. Use `--color-mode monochrome` or `--color-mode 256color` instead of the default truecolor. |
| Background | `--background 12,18,24` sets the canvas color. `--background-fill` is separate: it paints each character cell. Leave it off if you want just colored text. |

## Video speed and cache

Normal mode builds a lossless video of the rendered text on the CPU, then plays that result. Run the same source with the same render settings next time to reuse it. A different size, fit, or build mode can create a new cache.

- **A faster first build:** add `--sharp-build` to retain edge detail, or `--quick-build` if you’re okay with simpler character shapes. These are separate build modes, not the same output accelerated. Neither works with `--live`, graphics glyphs, per-cell background fill, or AI guidance.
- **Refresh or bypass:** `--rebuild-cache` regenerates the selected version; `--live` skips the saved video and converts frames during playback.
- **Free disk space:** `.venv/bin/python wallpaper.py samples/vid1.mp4 --clear-cache` removes all saved versions of that video, not the original. Caches normally live in `~/.cache/ascii-wallpaper/pre-rendered/`.

No API key is needed. Optional `--ai-guidance` is off by default. If you enable it and set `GEMINI_API_KEY`, sampled frames are sent to Google; read the [guidance notes](docs/ai_assisted_adaptive_rendering.md) first.

## Cache build benchmark

One headless Linux run of the sunset above at commit `3355d18`, using the project’s Pygame rasterizer and cache builder on a virtual AMD EPYC 7763 host. Input and output were 960 × 540, with 100 frames at 20 fps, DejaVu Sans Mono 13 px and `--sharp-build`. AI guidance was off.

| First build | Measured |
| --- | ---: |
| Cache generation including validation | 117.6 s |
| CPU time across threads during the cache call | 396.3 s |
| Peak resident memory of the process | 138.7 MiB |
| Encoded cache | 13.4 MiB |

These numbers cover conversion on one shared host. Desktop playback, compositor load and GPU usage were outside the test. For a cheaper first experiment, try a short source with `--quick-build`.

## If something goes wrong

- **GTK or display error:** check that you’re in a graphical session, installed the desktop dependencies, and built `.venv` with the matching system Python.
- **Unsupported Wayland compositor:** wallpaper mode needs layer-shell. Installing its library doesn’t add that protocol to GNOME Wayland.
- **Slow on the first run:** start with the short sample video. For your own video, try fewer columns or `--sharp-build`. Watch for the cache message when you run it again.
- **Multiple monitors:** wallpaper mode selects one display. It doesn’t manage different wallpapers per monitor or start automatically on login.

Run `.venv/bin/python wallpaper.py --help` for all flags. For a bug report, include the command, Python version, desktop/compositor, and terminal error.

[Linux setup and display limits](docs/linux_wallpaper_mode.md) · [Cache format](docs/persistent_video_cache.md) · [Quality and benchmarks](docs/wallpaper_1080p_quality.md) · [Video rendering](docs/video_support.md)

## Development

```sh
.venv/bin/python -m pip install -r requirements-dev.txt
env SDL_AUDIODRIVER=dummy SDL_VIDEODRIVER=dummy .venv/bin/python -m pytest -q
```

Tests that cover optional optical flow also use [requirements-optical-flow.txt](requirements-optical-flow.txt). See [third-party notices](THIRD_PARTY_NOTICES.md); the repository does not currently have a project license file.

## Ideas for later

- Check desktop support and report missing dependencies before a user starts.
- Show the disk usage of cached videos before asking users to clear them.

These are ideas, not shipped features.
