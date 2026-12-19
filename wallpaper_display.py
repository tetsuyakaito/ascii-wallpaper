"""Desktop-background renderer for X11 and Wayland layer-shell compositors."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

from renderer import PygameRenderer, RendererConfig


class WallpaperDisplayError(RuntimeError):
    """The active desktop cannot host this wallpaper surface."""


def select_wallpaper_backend(
    session_type: str | None,
    *,
    layer_shell_supported: bool,
) -> str:
    """Choose a real desktop-background API for the active display session."""
    session = (session_type or "").strip().lower()
    if session == "x11":
        return "x11"
    if session == "wayland":
        if layer_shell_supported:
            return "wayland-layer-shell"
        raise WallpaperDisplayError(
            "The current Wayland compositor does not expose the wlr-layer-shell "
            "protocol required for a desktop wallpaper. Fullscreen preview is "
            "not a wallpaper, so no window was opened."
        )
    raise WallpaperDisplayError(
        "Wallpaper mode supports an X11 desktop or a Wayland compositor with "
        "wlr-layer-shell. Set XDG_SESSION_TYPE to the active session type."
    )


def contain_geometry(
    image_size: tuple[int, int], viewport_size: tuple[int, int]
) -> tuple[float, float, float]:
    """Return centered scale and offsets that show the full frame."""
    return _fit_geometry(image_size, viewport_size, min)


def _fit_geometry(image_size, viewport_size, choose_scale) -> tuple[float, float, float]:
    if any(not isinstance(value, int) or value < 1 for value in (*image_size, *viewport_size)):
        raise ValueError("Image and viewport dimensions must be positive integers.")
    image_width, image_height = image_size
    viewport_width, viewport_height = viewport_size
    scale = choose_scale(viewport_width / image_width, viewport_height / image_height)
    offset_x = (viewport_width - image_width * scale) / 2
    offset_y = (viewport_height - image_height * scale) / 2
    return scale, offset_x, offset_y


def _usable_size(width, height) -> bool:
    # Protect SDL/encoder allocations from broken monitor reports or typos;
    # still allow 8K and long portrait/ultrawide panels.
    return (
        type(width) is int and type(height) is int
        and 0 < width <= 16384 and 0 < height <= 16384
        and width * height <= 64 * 1024 * 1024
    )


def _niri_mode_size(outputs, geometry) -> tuple[int, int] | None:
    """Find the selected GTK monitor; never assume the first output is ours."""
    if not isinstance(outputs, dict):
        return None
    active = []
    for output in outputs.values():
        if not isinstance(output, dict):
            continue
        index, modes, logical = (output.get(k) for k in ("current_mode", "modes", "logical"))
        if (type(index) is not int or not isinstance(modes, list)
                or not 0 <= index < len(modes) or not isinstance(logical, dict)):
            continue
        active.append((logical, modes[index]))
    bounds = (geometry.x, geometry.y, geometry.width, geometry.height)
    matches = [(layout, mode) for layout, mode in active
               if tuple(layout.get(k) for k in ("x", "y", "width", "height")) == bounds]
    # Single-output desktops cannot pick the wrong connector, even if GTK
    # rounds fractional bounds differently from niri.
    candidates = matches or (active if len(active) == 1 else [])
    if len(candidates) != 1:
        return None
    layout, mode = candidates[0]
    if not isinstance(mode, dict):
        return None
    w, h = mode.get("width"), mode.get("height")
    if not _usable_size(w, h):
        return None
    transform = str(layout.get("transform", "")).lower()
    if transform in ("90", "270", "flipped90", "flipped270"):
        return h, w
    if transform in ("normal", "180", "flipped", "flipped180"):
        return w, h
    return None


def _native_target(monitor, geometry, *, niri: bool) -> tuple[tuple[int, int], str]:
    """Resolve pixels for the *same* monitor GTK uses for its desktop surface."""
    if niri:
        try:
            query = subprocess.run(
                ["niri", "msg", "-j", "outputs"], capture_output=True,
                check=True, timeout=1.0,
            )
            size = _niri_mode_size(json.loads(query.stdout), geometry)
            if size is not None:
                return size, "Niri monitor mode"
        except (OSError, subprocess.SubprocessError, ValueError, UnicodeError):
            pass  # Optional probe; GTK can still provide a usable target.
    scale = monitor.get_scale_factor()
    if type(scale) is not int or scale < 1:
        scale = 1
    size = (geometry.width * scale, geometry.height * scale)
    if not _usable_size(*size):
        raise WallpaperDisplayError("GTK reported unusable monitor pixels; pass --render-size WIDTHxHEIGHT.")
    return size, "GTK monitor geometry × scale"


def _add_system_python_packages() -> None:
    """Make distro PyGObject visible when this project runs inside a venv."""
    base = Path(sys.base_prefix)
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    candidates = (
        base / "lib" / version / "site-packages",
        base / "lib64" / version / "site-packages",
    )
    for candidate in candidates:
        if candidate.is_dir() and str(candidate) not in sys.path:
            sys.path.append(str(candidate))


def _load_gtk(*, wayland: bool):
    _add_system_python_packages()
    try:
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        gi.require_version("GdkPixbuf", "2.0")
        if wayland:
            gi.require_version("GtkLayerShell", "0.1")
        from gi.repository import Gdk, GdkPixbuf, GLib, Gtk
        if wayland:
            from gi.repository import GtkLayerShell
        else:
            GtkLayerShell = None
        import cairo
    except (ImportError, ValueError) as error:
        needed = "GTK 3, PyGObject, and gtk-layer-shell" if wayland else "GTK 3 and PyGObject"
        raise WallpaperDisplayError(
            f"Wallpaper mode needs the host system packages for {needed}. "
            "These are optional desktop integration dependencies and are not "
            "part of the project's core requirements."
        ) from error

    initialized, _args = Gtk.init_check([])
    if not initialized:
        raise WallpaperDisplayError(
            "GTK could not connect to the current graphical display session."
        )
    return Gtk, Gdk, GdkPixbuf, GLib, GtkLayerShell, cairo


class WallpaperRenderer:
    """Render the existing cell frames into an X11 desktop or Wayland layer.

    GTK owns the visible desktop surface. The existing Pygame renderer draws
    cells into an SDL dummy-display surface, which is presented by GTK without
    opening a fullscreen application window or capturing user input.
    """

    def __init__(
        self, config: RendererConfig | None = None, *,
        render_size: tuple[int, int] | None = None, fit: str = "contain",
    ) -> None:
        self.config = config or RendererConfig()
        if fit not in ("contain", "cover"):
            raise ValueError("Wallpaper fit must be 'cover' or 'contain'.")
        self._fit = fit
        self._closed = False
        self._running = True
        self._pixbuf = None
        self._window = None
        self._drawing_area = None
        self._renderer = None
        session = os.environ.get("XDG_SESSION_TYPE")
        if not session and os.environ.get("WAYLAND_DISPLAY"):
            session = "wayland"
        elif not session and os.environ.get("DISPLAY"):
            session = "x11"

        wayland = (session or "").lower() == "wayland"
        gtk = _load_gtk(wayland=wayland)
        self._Gtk, self._Gdk, self._GdkPixbuf, self._GLib, layer_shell, self._cairo = gtk
        layer_shell_available = bool(layer_shell and layer_shell.is_supported())
        self.backend = select_wallpaper_backend(
            session,
            layer_shell_supported=layer_shell_available,
        )
        self._GtkLayerShell = layer_shell

        display = self._Gdk.Display.get_default()
        monitor = display.get_primary_monitor() if display is not None else None
        if monitor is None and display is not None and display.get_n_monitors():
            monitor = display.get_monitor(0)
        if monitor is None:
            raise WallpaperDisplayError("GTK did not find an active display monitor.")
        geometry = monitor.get_geometry()
        resolution = (geometry.width, geometry.height)
        if not _usable_size(*resolution):
            raise WallpaperDisplayError("GTK reported unusable monitor geometry; no wallpaper window opened.")
        self._window_size = resolution  # GTK coordinates, not necessarily physical pixels
        if render_size is None:
            self.render_size, self.render_size_source = _native_target(
                monitor, geometry, niri=wayland and bool(os.environ.get("NIRI_SOCKET")),
            )
        else:
            if not _usable_size(*render_size):
                raise WallpaperDisplayError("Unusable --render-size: maximum 16384 per axis and 64 megapixels.")
            self.render_size, self.render_size_source = render_size, "manual override"

        self._window = self._Gtk.Window()
        try:
            self._window.set_title("ASCII Wallpaper")
            self._window.set_decorated(False)
            self._window.set_resizable(False)
            self._window.set_accept_focus(False)
            self._window.set_focus_on_map(False)
            self._window.set_skip_taskbar_hint(True)
            self._window.set_skip_pager_hint(True)
            self._window.connect("destroy", self._on_destroy)

            self._drawing_area = self._Gtk.DrawingArea()
            self._drawing_area.set_size_request(*resolution)
            self._drawing_area.connect("draw", self._draw)
            self._drawing_area.connect("size-allocate", self._on_size_allocate)
            self._window.add(self._drawing_area)

            if self.backend == "wayland-layer-shell":
                shell = self._GtkLayerShell
                shell.init_for_window(self._window)
                shell.set_namespace(self._window, "ascii-wallpaper")
                shell.set_monitor(self._window, monitor)
                # Use the bottom layer so the wallpaper remains above compositor
                # wallpaper/backdrop surfaces while still staying below apps.
                shell.set_layer(self._window, shell.Layer.BOTTOM)
                shell.set_keyboard_interactivity(self._window, shell.KeyboardMode.NONE)
                shell.set_exclusive_zone(self._window, -1)
                for edge in (shell.Edge.TOP, shell.Edge.RIGHT, shell.Edge.BOTTOM, shell.Edge.LEFT):
                    shell.set_anchor(self._window, edge, True)
            else:
                self._window.set_type_hint(self._Gdk.WindowTypeHint.DESKTOP)
                self._window.set_keep_below(True)
                self._window.stick()
                self._window.move(geometry.x, geometry.y)
                self._window.set_default_size(*resolution)

            self._window.show_all()
            self._drain_gtk_events()
            self._make_input_transparent()

            previous_drivers = {
                name: os.environ.get(name)
                for name in ("SDL_VIDEODRIVER", "SDL_AUDIODRIVER")
            }
            os.environ["SDL_VIDEODRIVER"] = "dummy"
            os.environ["SDL_AUDIODRIVER"] = "dummy"
            try:
                self._renderer = PygameRenderer(
                    RendererConfig(
                        resolution=self.render_size,
                        font_size=self.config.font_size,
                        font_path=self.config.font_path,
                        background_color=self.config.background_color,
                        monochrome_color=self.config.monochrome_color,
                        color_mode=self.config.color_mode,
                        antialias=self.config.antialias,
                        show_fps=self.config.show_fps,
                        max_glyph_cache_entries=self.config.max_glyph_cache_entries,
                    )
                )
            finally:
                for name, previous_driver in previous_drivers.items():
                    if previous_driver is None:
                        os.environ.pop(name, None)
                    else:
                        os.environ[name] = previous_driver

        except BaseException:
            try:
                self.close()
            except Exception:
                pass
            raise

    @property
    def window_size(self) -> tuple[int, int]:
        return self._window_size

    @property
    def cell_metrics(self) -> tuple[int, int]:
        return self._renderer.cell_metrics

    @property
    def font_path(self) -> str:
        return self._renderer.font_path

    def calibrate_glyph_coverage(self, charset: str) -> dict[str, float]:
        return self._renderer.calibrate_glyph_coverage(charset)

    def calibrate_glyph_atlas(self, charset: str | None = None):
        return self._renderer.calibrate_glyph_atlas(charset)

    def calibrate_video_glyph_profiles(self) -> dict[str, Any]:
        return self._renderer.calibrate_video_glyph_profiles()

    def resize_window(self, size: tuple[int, int]) -> None:
        """Resize the logical output size, compositor surface, and offscreen renderer."""
        if self._closed:
            return
        if (
            not isinstance(size, tuple)
            or len(size) != 2
            or any(
                not isinstance(value, int) or isinstance(value, bool) or value < 1
                for value in size
            )
        ):
            raise ValueError("Window size must contain two positive dimensions.")
        self._window_size = tuple(size)
        drawing_area = getattr(self, "_drawing_area", None)
        if drawing_area is not None and hasattr(drawing_area, "set_size_request"):
            drawing_area.set_size_request(*self._window_size)
        window = getattr(self, "_window", None)
        if window is not None and hasattr(window, "resize"):
            window.resize(*self._window_size)
        renderer = getattr(self, "_renderer", None)
        resize_renderer = getattr(renderer, "resize_window", None)
        if callable(resize_renderer):
            resize_renderer(self._window_size)

    def process_events(self) -> bool:
        """Dispatch GTK events; the background surface does not take focus."""
        if self._closed or not self._running:
            return False
        self._drain_gtk_events()
        return self._running

    def request_stop(self) -> None:
        """Request a clean stop from the launcher's signal handler."""
        self._running = False

    def consume_control_commands(self) -> list[str]:
        return []

    def _drain_gtk_events(self) -> None:
        while self._Gtk.events_pending():
            self._Gtk.main_iteration_do(False)

    def _on_destroy(self, *_args) -> None:
        self._running = False

    def _on_size_allocate(self, _widget, allocation) -> None:
        if allocation.width > 0 and allocation.height > 0:
            self._window_size = (allocation.width, allocation.height)

    def _make_input_transparent(self) -> None:
        native_window = self._drawing_area.get_window()
        if native_window is not None:
            native_window.input_shape_combine_region(self._cairo.Region(), 0, 0)

    def _draw(self, _widget, context, *_args) -> bool:
        pixbuf = self._pixbuf
        # Always clear the entire logical viewport, including letterbox bars.
        red, green, blue = self.config.background_color
        context.set_source_rgb(red / 255.0, green / 255.0, blue / 255.0)
        context.paint()
        if pixbuf is not None:
            allocation = _widget.get_allocation()
            available_width = max(1, allocation.width)
            available_height = max(1, allocation.height)
            scale, x, y = _fit_geometry(
                (pixbuf.get_width(), pixbuf.get_height()),
                (available_width, available_height),
                max if getattr(self, "_fit", "contain") == "cover" else min,
            )
            context.save()
            context.translate(x, y)
            context.scale(scale, scale)
            self._Gdk.cairo_set_source_pixbuf(context, pixbuf, 0, 0)
            context.paint()
            context.restore()
        return False

    def render_frame(self, frame, performance=None) -> None:
        if self._closed:
            return
        rows = frame.cells
        if rows and rows[0]:
            cell_width, cell_height = self._renderer.cell_metrics
            grid_width = len(rows[0]) * cell_width
            grid_height = len(rows) * cell_height
            scale = min(
                1.0,
                self.render_size[0] / grid_width,
                self.render_size[1] / grid_height,
            )
            content_size = (
                max(1, round(grid_width * scale)),
                max(1, round(grid_height * scale)),
            )
            renderer_size = getattr(self._renderer, "window_size", None)
            if renderer_size is not None and renderer_size != content_size:
                self._renderer.resize_window(content_size)
        pixels, width, height = self._renderer.render_frame_rgb(frame, performance)
        self._set_rgb_pixels(pixels, width, height)

    def rasterize_frame(self, frame, resolution: tuple[int, int]):
        """Use the current Pygame renderer to create an offscreen RGB raster."""
        return self._renderer.rasterize_frame(frame, resolution)

    def render_raster_image(self, image) -> None:
        """Present a decoded pre-rendered frame on the existing GTK surface."""
        if self._closed:
            return
        if getattr(image, "mode", None) != "RGB":
            image = image.convert("RGB")
        width, height = image.size
        if width < 1 or height < 1:
            raise ValueError("Raster image dimensions must be positive.")
        self._set_rgb_pixels(image.tobytes(), width, height)

    def render_rgb_raster(
        self, pixels: bytes, width: int, height: int, row_stride: int
    ) -> None:
        """Present RGB pixels directly, retaining any FFmpeg row padding."""
        if not self._closed:
            self._set_rgb_pixels(pixels, width, height, row_stride=row_stride)

    def _set_rgb_pixels(
        self, pixels: bytes, width: int, height: int, *, row_stride: int | None = None
    ) -> None:
        if (
            not isinstance(width, int)
            or isinstance(width, bool)
            or width < 1
            or not isinstance(height, int)
            or isinstance(height, bool)
            or height < 1
        ):
            raise ValueError("RGB frame dimensions must be positive integers.")
        if not isinstance(pixels, (bytes, bytearray, memoryview)):
            raise TypeError("RGB frame pixels must be a bytes-like object.")
        pixel_bytes = bytes(pixels)
        if row_stride is None:
            row_stride = width * 3
        if (
            not isinstance(row_stride, int)
            or isinstance(row_stride, bool)
            or row_stride < width * 3
            or len(pixel_bytes) != row_stride * height
        ):
            raise ValueError("RGB frame pixel data does not match its dimensions or stride.")
        self._pixbuf = self._GdkPixbuf.Pixbuf.new_from_bytes(
            self._GLib.Bytes.new(pixel_bytes),
            self._GdkPixbuf.Colorspace.RGB,
            False,
            8,
            width,
            height,
            row_stride,
        )
        self._drawing_area.queue_draw()
        self._drain_gtk_events()

    def close(self) -> None:
        if getattr(self, "_closed", False):
            return
        self._closed = True
        self._pixbuf = None
        renderer = getattr(self, "_renderer", None)
        window = getattr(self, "_window", None)
        try:
            if renderer is not None:
                renderer.close()
        finally:
            try:
                if window is not None:
                    window.destroy()
            except Exception:
                pass
            self._pixbuf = None
            drain = getattr(self, "_drain_gtk_events", None)
            if drain is not None:
                try:
                    drain()
                except Exception:
                    pass

    def __enter__(self) -> WallpaperRenderer:
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()

