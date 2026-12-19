# Linux desktop wallpaper mode

Run the dedicated `wallpaper.py` command from the project root:

```sh
source .venv/bin/activate
python wallpaper.py samples/img1.jpg
python wallpaper.py samples/img1.jpg --quality detailed
python wallpaper.py samples/img1.jpg --quality detailed --graphics-glyphs
python wallpaper.py samples/vid1.mp4            # loops by default
python wallpaper.py samples/vid1.mp4 --no-loop   # play once
python wallpaper.py samples/vid1.mp4 --quality balanced
python wallpaper.py samples/vid1.mp4 --width 80
```

Stop the foreground process with **Ctrl+C** in the launching terminal. The
wallpaper surface is input-transparent and does not take keyboard focus, so it
does not consume Escape or normal application input. Existing preview usage
through `preview.py` is unchanged; preview video looping remains opt-in with
`--loop`. Wallpaper video also supports the persistent cache flags
`--rebuild-cache`, `--live`, and `--clear-cache` and `--no-ai-guidance`; see
[`persistent_video_cache.md`](persistent_video_cache.md).

## Display backends

- **Wayland:** uses GTK Layer Shell's bottom layer. This puts the wallpaper
  over the compositor's own background image and below normal application
  windows. The program checks
  `GtkLayerShell.is_supported()` before opening a surface and exits with an
  explanation when the compositor does not expose `wlr-layer-shell`. It never
  substitutes a fullscreen application window. This was exercised in the
  current Niri 26.04 session; `niri msg layers` showed the mapped
  `ascii-wallpaper` bottom-layer surface.
- **X11:** uses a borderless GTK window with the EWMH desktop type hint,
  keep-below, sticky workspace, and an empty input region. This path is for
  window managers that honor the EWMH desktop window type.

Wayland mode requires host GTK 3, PyGObject, and GTK Layer Shell packages.
X11 mode requires GTK 3 and PyGObject. The backend can see distro-installed
PyGObject from a matching Python system installation while running inside
`.venv`; none of these native integration packages were added to core
`requirements.txt`. The existing Pygame renderer is retained for font
calibration and cell drawing on an offscreen surface; GTK presents those pixels
in the compositor-owned wallpaper surface.

Niri, wlroots compositors, and other compositors that expose the layer-shell
protocol can host the Wayland surface. GNOME/Mutter Wayland does not provide
that protocol, so this implementation reports it unsupported there. X11
support depends on the active window manager honoring desktop window hints.
Multi-monitor placement, compositor-specific wallpaper portals, autostart,
and service management are outside this minimal mode.

## Screen size and aspect ratio

Wallpaper uses the primary monitor, or the first monitor if there is no
primary. Its render size is selected at startup, separately from the GTK
window size in desktop coordinates. On Niri, a matching output mode gives
the native pixel size even with fractional scaling. Otherwise GTK monitor
geometry and its integer scale factor supply the target.

A 1920×1200 panel gets a 1920×1200 render with no special flags. The
default `--fit cover` crops the input around its center before converting
to ASCII. For a 1920×1080 source on this panel it removes 96 source pixels
from each side. It scales uniformly, never stretching: circles stay round.
Use `--fit contain` to preserve the whole source and see margins instead.

`--render-size 1920x1080` chooses a fixed raster without actually changing
the desktop resolution. If the aspect differs from the screen, cover may
crop again at playback. `--width 80` chooses 80 ASCII columns, not 80 screen
pixels; cover enlarges the grid to fill the screen even at a lower column
count. If you switch display modes during playback, restart to select the
new native raster and reframe the source.

## Manual check performed

On the current Wayland session (`XDG_SESSION_TYPE=wayland`, Niri 26.04), the
renderer selected `wayland-layer-shell`, mapped to the 1707×1067 logical
monitor, drew through the existing Pygame cell renderer, and shut down cleanly
on Ctrl+C. `niri msg layers` showed namespace `ascii-wallpaper` under Bottom.
A compositor screenshot of the desktop showed the ASCII image. Niri reported
the surface below its normal application windows, and a temporary foreground
Kitty accepted typed input while wallpaper mode was active. The image and
video command-line paths use the same `AnimationEngine` and `VideoPlayback`
pipelines as preview mode respectively.

Wallpaper mode now calculates its default cell grid from the active display,
source aspect ratio, and the selected font's measured cell dimensions. For
DejaVu Sans Mono 16 px (10×19 cells) on 1920×1080, a 16:9 source uses a
190×56 grid. Pass `--width N` to override the automatic column count.
For portraits, use `--fit contain` if keeping the full framing matters
more than filling the display.

Wallpaper and preview default to printable ASCII text for all three presets.
`--quality {fast,balanced,detailed}` controls enhancement. Still images default
to `detailed` and videos to `balanced`. `--graphics-glyphs` enables Unicode
blocks, shades, and line and geometric glyphs for `balanced`; `detailed` also
adds Braille. The atlas skips unsupported or duplicate glyphs and generates
Braille dot masks when the font does not supply them.

The canvas is black by default. `--background R,G,B` changes that one color;
cells matching the canvas can stay blank. `--background-fill` separately opts
into painted per-cell rectangles. Existing `--text-only` and `--glyph-only`
commands remain accepted.

Video benchmark results for the glyph-matching path and its 80-column
trade-offs are documented in
[`wallpaper_1080p_quality.md`](wallpaper_1080p_quality.md). The measured
native Full HD path preserves timestamps and drops obsolete frames, but detailed
matching remains CPU-intensive and the measured historical ASCII-only path did
not sustain real-time 30 FPS on the tested machine. Braille and per-cell
background fitting add further cost. Use `--quality balanced` or `--quality
fast`, `--width` for a smaller grid, or the persistent cache when playback
fluidity matters more than maximum detail. Older video caches aren’t reused by the v4 ink-only matcher and are rebuilt
on first use.

GTK Layer Shell's platform support and API are documented by the
[upstream project](https://github.com/wmww/gtk-layer-shell). Niri documents
its [layer-shell component behavior](https://github.com/niri-wm/niri/wiki/Layer%E2%80%90Shell-Components)
and its [layer rules](https://github.com/niri-wm/niri/wiki/Configuration:-Layer-Rules).
