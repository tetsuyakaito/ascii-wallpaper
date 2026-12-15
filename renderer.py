"""Pygame preview backend and time-based frame scheduling utilities.

This module consumes frame-like objects that expose rows of cells with
``character``, ``red``, ``green``, and ``blue`` attributes. It does not import
or call the converter or animation engine; a different display backend can
consume the same frame representation.
"""

from __future__ import annotations

import math
import sys
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Hashable, Protocol, Sequence


RGBColor = tuple[int, int, int]
ColorMode = str


class CellLike(Protocol):
    character: str
    red: int
    green: int
    blue: int


class FrameLike(Protocol):
    cells: Sequence[Sequence[CellLike]]


class FrameSource(Protocol):
    def generate_frame(self, timestamp: float) -> FrameLike: ...


class RenderBackend(Protocol):
    def process_events(self) -> bool: ...

    def render_frame(
        self, frame: FrameLike, performance: FramePerformanceSnapshot
    ) -> None: ...

    def close(self) -> None: ...


def _validate_color(color: RGBColor, name: str) -> None:
    if len(color) != 3 or any(
        not isinstance(channel, int)
        or isinstance(channel, bool)
        or not 0 <= channel <= 255
        for channel in color
    ):
        raise ValueError(f"{name} must contain three integer channels from 0 to 255.")


@dataclass(frozen=True, slots=True)
class RendererConfig:
    """Pygame window, font, color, and cache settings."""

    resolution: tuple[int, int] = (1280, 720)
    fullscreen: bool = False
    font_size: int = 16
    font_path: Path | str | None = None
    background_color: RGBColor = (0, 0, 0)
    monochrome_color: RGBColor = (230, 230, 230)
    color_mode: ColorMode = "truecolor"
    antialias: bool = True
    show_fps: bool = False
    max_glyph_cache_entries: int = 8192

    def __post_init__(self) -> None:
        if (
            not isinstance(self.resolution, tuple)
            or len(self.resolution) != 2
            or any(not isinstance(value, int) or isinstance(value, bool) or value < 1
                   for value in self.resolution)
        ):
            raise ValueError("Resolution must be a pair of positive integers.")
        if not isinstance(self.font_size, int) or isinstance(self.font_size, bool) or self.font_size < 1:
            raise ValueError("Font size must be a positive integer.")
        if not isinstance(self.max_glyph_cache_entries, int) or self.max_glyph_cache_entries < 1:
            raise ValueError("Glyph cache size must be a positive integer.")
        _validate_color(self.background_color, "Background color")
        _validate_color(self.monochrome_color, "Monochrome foreground color")
        if self.color_mode not in ("monochrome", "truecolor", "256color"):
            raise ValueError("Color mode must be monochrome, truecolor, or 256color.")
        if self.font_path is not None and not Path(self.font_path).is_file():
            raise FileNotFoundError(f"Font file does not exist: {self.font_path}")


@dataclass(frozen=True, slots=True)
class FramePerformanceSnapshot:
    """Rolling performance measurements for the preview loop."""

    actual_fps: float
    generation_ms: float
    rendering_ms: float
    processing_ms: float
    frames_rendered: int
    dropped_frames: int


class GlyphSurfaceCache:
    """Small LRU cache for rendered glyph surfaces."""

    def __init__(self, max_entries: int = 8192) -> None:
        if not isinstance(max_entries, int) or isinstance(max_entries, bool) or max_entries < 1:
            raise ValueError("Cache size must be a positive integer.")
        self.max_entries = max_entries
        self._items: OrderedDict[Hashable, Any] = OrderedDict()
        self.hits = 0
        self.misses = 0
        self.evictions = 0

    def get_or_create(self, key: Hashable, factory: Callable[[], Any]) -> Any:
        """Return a cached value, creating it once per key and evicting LRU entries."""
        try:
            value = self._items.pop(key)
        except KeyError:
            self.misses += 1
            value = factory()
            self._items[key] = value
            if len(self._items) > self.max_entries:
                self._items.popitem(last=False)
                self.evictions += 1
            return value
        self.hits += 1
        self._items[key] = value
        return value

    def clear(self) -> None:
        self._items.clear()

    def __len__(self) -> int:
        return len(self._items)


class FrameScheduler:
    """Pace frame starts against monotonic deadlines and count missed slots."""

    def __init__(
        self,
        target_fps: int = 60,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if not isinstance(target_fps, int) or isinstance(target_fps, bool) or target_fps < 1:
            raise ValueError("Target FPS must be a positive integer.")
        self.target_fps = target_fps
        self.frame_interval = 1.0 / target_fps
        self._clock = clock
        self._sleeper = sleeper

    def pace(self, frame_started_at: float) -> int:
        """Wait for the next frame slot and return the number of missed slots."""
        if (
            not isinstance(frame_started_at, (int, float))
            or isinstance(frame_started_at, bool)
            or not math.isfinite(frame_started_at)
        ):
            raise ValueError("Frame start time must be finite.")
        next_deadline = frame_started_at + self.frame_interval
        now = self._clock()
        dropped = 0
        # A frame completing exactly on its deadline can still begin in that
        # slot, so only count deadlines that have actually passed.
        if now > next_deadline:
            late_slots = (now - next_deadline) / self.frame_interval
            # Subtract a tiny tolerance so decimal representations of an exact
            # boundary (for example 0.3 / 0.1) do not count the next slot too.
            dropped = max(1, math.ceil(late_slots - 1e-12))
            next_deadline += dropped * self.frame_interval
        delay = next_deadline - self._clock()
        if delay > 0:
            self._sleeper(delay)
        return dropped


class FramePerformanceMonitor:
    """Track rolling processing times, measured FPS, and total dropped frames."""

    def __init__(self, window_size: int = 60) -> None:
        if not isinstance(window_size, int) or isinstance(window_size, bool) or window_size < 2:
            raise ValueError("Performance window must contain at least two frames.")
        self._timestamps: deque[float] = deque(maxlen=window_size)
        self._generation: deque[float] = deque(maxlen=window_size)
        self._rendering: deque[float] = deque(maxlen=window_size)
        self._processing: deque[float] = deque(maxlen=window_size)
        self.frames_rendered = 0
        self.dropped_frames = 0

    def record(
        self,
        generation_seconds: float,
        rendering_seconds: float,
        completed_at: float,
        dropped_frames: int = 0,
    ) -> FramePerformanceSnapshot:
        """Record one completed frame and return the latest rolling snapshot."""
        values = (generation_seconds, rendering_seconds, completed_at)
        if any(
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(value)
            or value < 0
            for value in values
        ):
            raise ValueError("Frame timings and timestamps must be finite and nonnegative.")
        if (
            not isinstance(dropped_frames, int)
            or isinstance(dropped_frames, bool)
            or dropped_frames < 0
        ):
            raise ValueError("Dropped-frame count must be a nonnegative integer.")

        self._timestamps.append(completed_at)
        self._generation.append(generation_seconds)
        self._rendering.append(rendering_seconds)
        self._processing.append(generation_seconds + rendering_seconds)
        self.frames_rendered += 1
        self.dropped_frames += dropped_frames
        return self.snapshot()

    def snapshot(self) -> FramePerformanceSnapshot:
        """Return current rolling averages and wall-clock FPS."""
        actual_fps = 0.0
        if len(self._timestamps) > 1:
            elapsed = self._timestamps[-1] - self._timestamps[0]
            if elapsed > 0:
                actual_fps = (len(self._timestamps) - 1) / elapsed
        mean = lambda values: sum(values) / len(values) if values else 0.0
        return FramePerformanceSnapshot(
            actual_fps=actual_fps,
            generation_ms=mean(self._generation) * 1000,
            rendering_ms=mean(self._rendering) * 1000,
            processing_ms=mean(self._processing) * 1000,
            frames_rendered=self.frames_rendered,
            dropped_frames=self.dropped_frames,
        )


def rgb_to_xterm256(rgb: RGBColor) -> RGBColor:
    """Quantize RGB to the nearest xterm 256-color cube or gray-ramp color."""
    _validate_color(rgb, "RGB color")
    levels = (0, 95, 135, 175, 215, 255)
    positions = tuple(
        min(range(6), key=lambda i: abs(channel - levels[i])) for channel in rgb
    )
    cube_color = tuple(levels[index] for index in positions)
    average = sum(rgb) / 3
    gray_step = min(23, max(0, round((average - 8) / 10)))
    gray_value = 8 + 10 * gray_step
    gray_color = (gray_value, gray_value, gray_value)
    cube_distance = sum((a - b) ** 2 for a, b in zip(rgb, cube_color))
    gray_distance = sum((a - b) ** 2 for a, b in zip(rgb, gray_color))
    return gray_color if gray_distance < cube_distance else cube_color


def xterm256_color_index(rgb: RGBColor) -> int:
    """Return the xterm 256-color index corresponding to a quantized RGB value."""
    quantized = rgb_to_xterm256(rgb)
    cube_levels = (0, 95, 135, 175, 215, 255)
    if quantized[0] == quantized[1] == quantized[2] and 8 <= quantized[0] <= 238:
        step = (quantized[0] - 8) // 10
        if quantized[0] == 8 + 10 * step:
            return 232 + step
    positions = tuple(cube_levels.index(channel) for channel in quantized)
    return 16 + 36 * positions[0] + 6 * positions[1] + positions[2]


def _find_monospace_font(pygame: Any) -> str:
    for family in ("dejavusansmono", "liberationmono", "monospace", "consolas"):
        path = pygame.font.match_font(family)
        if path:
            return str(path)
    raise FileNotFoundError(
        "No monospace font was found. Pass a TrueType monospace font with --font-path."
    )


class PygameRenderer:
    """Pygame display backend with fixed-cell placement and bounded glyph caching."""

    def __init__(
        self,
        config: RendererConfig | None = None,
        *,
        pygame_module: Any | None = None,
    ) -> None:
        self.config = config or RendererConfig()
        if pygame_module is None:
            try:
                import pygame as pygame_module
            except ImportError as error:
                raise RuntimeError(
                    "Pygame is required for preview rendering, but it is not "
                    f"installed for this interpreter ({sys.executable}). The "
                    ".venv virtualenv was probably not activated. Activate "
                    "it with `source .venv/bin/activate` (bash/zsh) or "
                    "`source .venv/bin/activate.fish` (fish — the plain "
                    "`activate` script is bash/zsh syntax and fails in "
                    "fish), install dependencies with "
                    f"`{sys.executable} -m pip install -r requirements.txt`, "
                    "or skip activation entirely with "
                    "`./run_preview.sh <args>` (bash/zsh/fish) or "
                    "`./run_preview.fish <args>` (fish)."
                ) from error
        self._pygame = pygame_module
        self._closed = False
        self._fullscreen = self.config.fullscreen
        self._font_cache: dict[tuple[str, int], Any] = {}
        self._glyph_coverage_cache: dict[tuple[Any, ...], dict[str, float]] = {}
        self._glyph_profile_cache: dict[tuple[Any, ...], dict[str, Any]] = {}
        self._glyph_atlas_cache: dict[tuple[Any, ...], Any] = {}
        self._glyph_cache = GlyphSurfaceCache(self.config.max_glyph_cache_entries)
        self._control_commands: deque[str] = deque()

        self._pygame.init()
        try:
            self._pygame.font.init()
            self._font_path = (
                str(self.config.font_path)
                if self.config.font_path is not None
                else _find_monospace_font(self._pygame)
            )
            self._screen = self._set_display_mode()
            self._window_size = tuple(self._screen.get_size())
            self._font = self._get_font(self.config.font_size)
        except Exception:
            self._pygame.quit()
            raise

    @property
    def window_size(self) -> tuple[int, int]:
        """Current output surface dimensions."""
        return self._window_size

    @property
    def glyph_cache(self) -> GlyphSurfaceCache:
        """Expose cache counters for diagnostics and benchmarking."""
        return self._glyph_cache

    @property
    def cell_metrics(self) -> tuple[int, int]:
        """Monospace cell width and line height used for frame layout."""
        width, _ = self._font.size("M")
        return width, self._font.get_linesize()

    @property
    def font_path(self) -> str:
        """Resolved font file used for rendering and persistent cache identity."""
        return self._font_path

    def calibrate_glyph_coverage(self, charset: str) -> dict[str, float]:
        """Measure per-cell ink coverage using the active Pygame font settings."""
        if not isinstance(charset, str) or not charset:
            raise ValueError("Charset must be a nonempty string.")
        metrics = self.cell_metrics
        key = (
            self._font_path,
            self.config.font_size,
            charset,
            self.config.antialias,
            metrics,
        )
        cached = self._glyph_coverage_cache.get(key)
        if cached is None:
            cell_width, cell_height = metrics
            area_alpha = cell_width * cell_height * 255
            coverage: dict[str, float] = {}
            for character in charset:
                glyph = self._font.render(
                    character, self.config.antialias, (255, 255, 255)
                )
                glyph_width, glyph_height = glyph.get_size()
                offset_x = (cell_width - glyph_width) // 2
                offset_y = (cell_height - glyph_height) // 2
                ink_alpha = 0
                for y in range(glyph_height):
                    target_y = y + offset_y
                    if not 0 <= target_y < cell_height:
                        continue
                    for x in range(glyph_width):
                        target_x = x + offset_x
                        if 0 <= target_x < cell_width:
                            ink_alpha += glyph.get_at((x, y)).a
                coverage[character] = ink_alpha / area_alpha
            self._glyph_coverage_cache[key] = coverage
            cached = coverage
        return dict(cached)

    def calibrate_glyph_atlas(self, charset: str | None = None):
        """Return cached, font-rasterized printable glyph masks for matching."""
        from glyph_matching import PRINTABLE_ASCII, calibrate_glyph_atlas

        candidates = PRINTABLE_ASCII if charset is None else charset
        key = (
            self._font_path, self.config.font_size, candidates,
            self.config.antialias, self.cell_metrics,
        )
        atlas = self._glyph_atlas_cache.get(key)
        if atlas is None:
            atlas = calibrate_glyph_atlas(
                self._font,
                cell_size=self.cell_metrics,
                font_path=self._font_path,
                font_size=self.config.font_size,
                antialias=self.config.antialias,
                charset=candidates,
                smoothscale=self._pygame.transform.smoothscale,
            )
            self._glyph_atlas_cache[key] = atlas
        return atlas

    def calibrate_video_glyph_profiles(self) -> dict[str, Any]:
        """Measure coverage and stroke direction for video-mode glyphs."""
        import converter
        from video_analysis import VIDEO_DIRECTION_GLYPHS, calibrate_glyph_profiles

        charset = "".join(dict.fromkeys(converter.DEFAULT_CHARSET + VIDEO_DIRECTION_GLYPHS))
        key = (self._font_path, self.config.font_size, charset, self.config.antialias, self.cell_metrics)
        profiles = self._glyph_profile_cache.get(key)
        if profiles is None:
            profiles = calibrate_glyph_profiles(
                self._font, charset, cell_size=self.cell_metrics,
                antialias=self.config.antialias,
            )
            self._glyph_profile_cache[key] = profiles
        return dict(profiles)

    def _set_display_mode(self, size: tuple[int, int] | None = None) -> Any:
        if self._fullscreen:
            flags = self._pygame.FULLSCREEN
            requested_size = (0, 0)
        else:
            flags = self._pygame.RESIZABLE
            requested_size = size or self.config.resolution
        return self._pygame.display.set_mode(requested_size, flags)

    def _get_font(self, size: int) -> Any:
        key = (self._font_path, size)
        if key not in self._font_cache:
            self._font_cache[key] = self._pygame.font.Font(self._font_path, size)
        return self._font_cache[key]

    def resize_window(self, size: tuple[int, int]) -> None:
        """Resize the window and refresh dimensions used for cell layout."""
        if self._fullscreen:
            return
        if (
            not isinstance(size, tuple)
            or len(size) != 2
            or any(
                not isinstance(value, int)
                or isinstance(value, bool)
                or value < 1
                for value in size
            )
        ):
            raise ValueError("Window size must contain two positive dimensions.")
        self._screen = self._set_display_mode(size)
        self._window_size = tuple(self._screen.get_size())

    def set_fullscreen(self, enabled: bool) -> None:
        """Switch between resizable windowed mode and fullscreen preview."""
        if self._fullscreen == enabled:
            return
        self._fullscreen = enabled
        self._screen = self._set_display_mode(self._window_size)
        self._window_size = tuple(self._screen.get_size())

    def process_events(self) -> bool:
        """Handle close, Escape, resize, and video playback key commands."""
        pygame = self._pygame
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                return False
            if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                return False
            if event.type == pygame.KEYDOWN:
                if event.key in (getattr(pygame, "K_SPACE", None), getattr(pygame, "K_p", None)):
                    self._control_commands.append("toggle_pause")
                elif event.key == getattr(pygame, "K_r", None):
                    self._control_commands.append("restart")
            if event.type == pygame.VIDEORESIZE and not self._fullscreen:
                self.resize_window(event.size)
        return True

    def consume_control_commands(self) -> list[str]:
        """Return and clear queued playback controls (Space/P, R)."""
        commands = list(self._control_commands)
        self._control_commands.clear()
        return commands

    def _foreground(self, cell: CellLike) -> RGBColor:
        if self.config.color_mode == "monochrome":
            return self.config.monochrome_color
        rgb = (cell.red, cell.green, cell.blue)
        if self.config.color_mode == "256color":
            return rgb_to_xterm256(rgb)
        return rgb

    def _glyph_surface(
        self,
        character: str,
        color: RGBColor,
        font_size: tuple[int, int],
        scale: float,
    ) -> Any:
        font = self._font

        def create_surface() -> Any:
            surface = font.render(character, self.config.antialias, color)
            if scale < 0.999:
                width, height = surface.get_size()
                target = (max(1, round(width * scale)), max(1, round(height * scale)))
                surface = self._pygame.transform.smoothscale(surface, target)
            return surface

        key = (
            character,
            color,
            self._font_path,
            self.config.font_size,
            font_size,
            round(scale, 4),
        )
        return self._glyph_cache.get_or_create(key, create_surface)

    def render_frame(
        self,
        frame: FrameLike,
        performance: FramePerformanceSnapshot | None = None,
    ) -> None:
        """Draw a cell frame and present it, reusing cached glyph surfaces."""
        rows = frame.cells
        if rows and any(len(row) != len(rows[0]) for row in rows):
            raise ValueError("Frame cell rows must be rectangular.")
        self._screen.fill(self.config.background_color)
        if not rows or not rows[0]:
            self._pygame.display.flip()
            return

        font_cell_width, _ = self._font.size("M")
        font_cell_height = self._font.get_linesize()
        output_width, output_height = self._window_size
        scale = min(
            1.0,
            output_width / (len(rows[0]) * font_cell_width),
            output_height / (len(rows) * font_cell_height),
        )
        slot_width = max(1, round(font_cell_width * scale))
        slot_height = max(1, round(font_cell_height * scale))
        grid_width = slot_width * len(rows[0])
        grid_height = slot_height * len(rows)
        origin_x = max(0, (output_width - grid_width) // 2)
        origin_y = max(0, (output_height - grid_height) // 2)

        for y, row in enumerate(rows):
            for x, cell in enumerate(row):
                position_x = origin_x + x * slot_width
                position_y = origin_y + y * slot_height
                cell_background = getattr(cell, "background", None)
                render_background = tuple(self.config.background_color)
                if cell_background is not None and self.config.color_mode != "monochrome":
                    render_background = (
                        rgb_to_xterm256(cell_background)
                        if self.config.color_mode == "256color"
                        else cell_background
                    )
                    if render_background != tuple(self.config.background_color):
                        self._screen.fill(
                            render_background,
                            (position_x, position_y, slot_width, slot_height),
                        )
                if cell.character == " ":
                    continue
                color = self._foreground(cell)
                if color == render_background:
                    continue
                glyph = self._glyph_surface(
                    cell.character,
                    color,
                    (font_cell_width, font_cell_height),
                    scale,
                )
                glyph_width, glyph_height = glyph.get_size()
                position = (
                    position_x + (slot_width - glyph_width) // 2,
                    position_y + (slot_height - glyph_height) // 2,
                )
                self._screen.blit(glyph, position)

        if self.config.show_fps and performance is not None:
            label = (
                f"{performance.actual_fps:.1f} FPS  "
                f"gen {performance.generation_ms:.1f} ms  "
                f"draw {performance.rendering_ms:.1f} ms  "
                f"drop {performance.dropped_frames}"
            )
            overlay = self._font.render(label, True, self.config.monochrome_color)
            self._screen.blit(overlay, (8, 8))
        self._pygame.display.flip()

    def rasterize_frame(
        self, frame: FrameLike, resolution: tuple[int, int]
    ):
        """Render one cell frame to an RGB Pillow image without presenting it.

        This uses the same font, glyph surfaces, color handling, and cell
        placement as normal playback. The active display surface and size are
        restored even if rasterization fails.
        """
        from PIL import Image

        if (
            not isinstance(resolution, tuple)
            or len(resolution) != 2
            or any(
                not isinstance(value, int)
                or isinstance(value, bool)
                or value < 1
                for value in resolution
            )
        ):
            raise ValueError("Raster resolution must contain two positive integers.")
        old_screen, old_size = self._screen, self._window_size
        target = self._pygame.Surface(resolution, depth=32)
        try:
            self._screen = target
            self._window_size = resolution
            self.render_frame(frame, None)
            rgb = self._pygame.image.tostring(target, "RGB")
            return Image.frombytes("RGB", resolution, rgb)
        finally:
            self._screen, self._window_size = old_screen, old_size

    def close(self) -> None:
        """Release display and font resources; safe to call more than once."""
        if self._closed:
            return
        self._closed = True
        self._glyph_cache.clear()
        self._font_cache.clear()
        self._glyph_coverage_cache.clear()
        self._glyph_profile_cache.clear()
        self._pygame.display.quit()
        self._pygame.font.quit()
        self._pygame.quit()

    def __enter__(self) -> PygameRenderer:
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()


class RealtimePreview:
    """Acquire animation frames, schedule them, render them, and track performance."""

    def __init__(
        self,
        frame_source: FrameSource,
        renderer: RenderBackend,
        target_fps: int = 60,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.frame_source = frame_source
        self.renderer = renderer
        self._clock = clock
        self.scheduler = FrameScheduler(target_fps, clock=clock, sleeper=sleeper)
        self.performance = FramePerformanceMonitor()

    def run(self, max_frames: int | None = None) -> FramePerformanceSnapshot:
        """Run until the window closes or an optional frame limit is reached."""
        if max_frames is not None and (
            not isinstance(max_frames, int)
            or isinstance(max_frames, bool)
            or max_frames < 1
        ):
            raise ValueError("Maximum frame count must be positive or None.")
        animation_origin = self._clock()
        completed_frames = 0
        try:
            while max_frames is None or completed_frames < max_frames:
                if not self.renderer.process_events():
                    break
                # PygameRenderer also queues video-only pause/restart keys.
                # Drain them here so the still-image route remains unchanged.
                consume_commands = getattr(self.renderer, "consume_control_commands", None)
                if consume_commands is not None:
                    consume_commands()
                frame_started = self._clock()
                generation_started = self._clock()
                frame = self.frame_source.generate_frame(frame_started - animation_origin)
                generation_seconds = self._clock() - generation_started
                rendering_started = self._clock()
                self.renderer.render_frame(frame, self.performance.snapshot())
                rendering_seconds = self._clock() - rendering_started
                dropped = self.scheduler.pace(frame_started)
                self.performance.record(
                    generation_seconds,
                    rendering_seconds,
                    self._clock(),
                    dropped,
                )
                completed_frames += 1
        finally:
            self.renderer.close()
        return self.performance.snapshot()
