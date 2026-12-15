# Linux desktop wallpaper mode

Run the dedicated `wallpaper.py` command from the project root:

```sh
source .venv/bin/activate
python wallpaper.py samples/img1.jpg
python wallpaper.py samples/vid1.mp4 --width 80 --loop
```

Stop the foreground process with **Ctrl+C** in the launching terminal. The
wallpaper surface is input-transparent and does not take keyboard focus, so it
does not consume Escape or normal application input. Existing preview usage
through `preview.py` is unchanged.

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

Wallpaper frames are automatically enlarged with centered, aspect-preserving
cover scaling so the monitor is filled. If the rendered frame's aspect ratio
differs from the screen, excess sides or top/bottom are cropped; the ASCII
image is not distorted.

Wallpaper video mode colors glyph ink only. Per-cell background reconstruction
is disabled, so unpainted parts of each character cell show the configured
desktop background. The existing video preview path keeps its current color
reconstruction behavior.

After adding full-screen cover scaling, a live run of `samples/vid1.mp4` at
width 80 rendered 142 frames at 5.3 FPS and dropped 670 overdue frames over
about 27 seconds. The increased full-screen scaling cost makes video playback
slow on this large logical output; the visual fills the screen, but playback
does not reach real-time frame rates.

GTK Layer Shell's platform support and API are documented by the
[upstream project](https://github.com/wmww/gtk-layer-shell). Niri documents
its [layer-shell component behavior](https://github.com/niri-wm/niri/wiki/Layer%E2%80%90Shell-Components)
and its [layer rules](https://github.com/niri-wm/niri/wiki/Configuration:-Layer-Rules).
