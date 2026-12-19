"""Headless tests for renderer behavior using a minimal fake Pygame module."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image
import converter

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import renderer as renderer_module
from renderer import (
    FramePerformanceSnapshot,
    FramePerformanceMonitor,
    FrameScheduler,
    PygameRenderer,
    RealtimePreview,
    RendererConfig,
    rgb_to_xterm256,
    xterm256_color_index,
)
from preview import _animation_engine


class FakeSurface:
    def __init__(
        self, size: tuple[int, int], ink_pixels: int = 0, *, depth: int = 32
    ) -> None:
        self._size = size
        self._ink_pixels = ink_pixels
        self.depth = depth
        self.fills: list[tuple[int, int, int]] = []
        self.fill_rects: list[tuple[int, int, int, int] | None] = []
        self.blits: list[tuple[Any, tuple[int, int]]] = []
        self.tint_color: tuple[int, int, int] | None = None
        self.pixels: dict[tuple[int, int], tuple[int, ...]] = {}
        self.buffer: tuple[bytes, tuple[int, int], str] | None = None

    def get_size(self) -> tuple[int, int]:
        return self._size

    def get_at(self, position: tuple[int, int]) -> Any:
        if position in self.pixels:
            return SimpleNamespace(a=self.pixels[position][3])
        index = position[1] * self._size[0] + position[0]
        return SimpleNamespace(a=255 if index < self._ink_pixels else 0)

    def set_at(self, position: tuple[int, int], color: tuple[int, ...]) -> None:
        self.pixels[position] = tuple(color)

    def copy(self) -> FakeSurface:
        copied = FakeSurface(self._size, self._ink_pixels, depth=self.depth)
        copied.tint_color = self.tint_color
        copied.pixels = dict(self.pixels)
        copied.buffer = self.buffer
        return copied

    def convert_alpha(self) -> FakeSurface:
        return self.copy()

    def fill(
        self,
        color: tuple[int, int, int],
        rect=None,
        special_flags: int = 0,
    ) -> None:
        if special_flags:
            self.tint_color = tuple(color)
            return
        self.fills.append(color)
        self.fill_rects.append(rect)

    def blit(self, surface: Any, position: tuple[int, int]) -> None:
        self.blits.append((surface, position))


class FakeFont:
    def __init__(
        self,
        size: int,
        calls: list[tuple[str, tuple[int, int, int]]],
        coverage: dict[str, float],
    ) -> None:
        self._size = size
        self.calls = calls
        self.coverage = coverage

    def size(self, text: str) -> tuple[int, int]:
        return (max(1, self._size // 2) * len(text), self._size)

    def get_linesize(self) -> int:
        return self._size

    def render(self, text: str, antialias: bool, color: tuple[int, int, int]) -> FakeSurface:
        self.calls.append((text, color))
        size = (max(1, self._size // 2), self._size)
        ink_pixels = round(size[0] * size[1] * self.coverage.get(text, 0.1))
        return FakeSurface(size, ink_pixels)


class FakePygame:
    RESIZABLE = 1
    FULLSCREEN = 2
    QUIT = 3
    KEYDOWN = 4
    K_ESCAPE = 5
    VIDEORESIZE = 6
    BLEND_RGBA_MULT = 16
    SRCALPHA = 32

    def __init__(self, coverage: dict[str, float] | None = None) -> None:
        self.font_calls: list[tuple[str, tuple[int, int, int]]] = []
        self.coverage = coverage or {}
        self.events: list[Any] = []
        self.quit_calls = 0
        self.flip_calls = 0
        self.mode_calls: list[tuple[tuple[int, int], int]] = []
        self.init_calls = 0
        self.display_init_calls = 0
        self.display_quit_calls = 0
        self.font_init_calls = 0
        self.font_quit_calls = 0
        self.mixer = SimpleNamespace(
            init=lambda: (_ for _ in ()).throw(
                AssertionError("audio/mixer must not be initialized")
            )
        )

        def set_mode(size: tuple[int, int], flags: int) -> FakeSurface:
            self.mode_calls.append((size, flags))
            return FakeSurface((800, 600) if size == (0, 0) else size)

        self.display = SimpleNamespace(
            init=self._display_init,
            set_mode=set_mode,
            flip=self._flip,
            quit=self._display_quit,
        )
        self.font = SimpleNamespace(
            init=self._font_init,
            quit=self._font_quit,
            match_font=lambda family: "/fake/Mono.ttf",
            Font=self._font,
        )
        self.event = SimpleNamespace(get=self._get_events)
        self.transform = SimpleNamespace(
            smoothscale=lambda surface, size: FakeSurface(size)
        )
        self.image = SimpleNamespace(
            tostring=self._tostring,
            tobytes=self._tostring,
            frombuffer=self._frombuffer,
        )
        self.Surface = self._surface

    def _surface(self, size: tuple[int, int], flags: int = 0, depth: int = 0) -> FakeSurface:
        return FakeSurface(size, depth=depth)

    def _tostring(self, surface: FakeSurface, pixel_format: str) -> bytes:
        width, height = surface.get_size()
        return bytes(width * height * 3)

    def _frombuffer(
        self, data: bytes, size: tuple[int, int], pixel_format: str
    ) -> FakeSurface:
        surface = FakeSurface(size)
        surface.buffer = (bytes(data), size, pixel_format)
        if pixel_format == "RGBA":
            # calibrate_glyph_coverage sums the alpha channel, so expose the
            # number of nonempty Braille pixels as fake ink coverage.
            surface._ink_pixels = sum(1 for alpha in data[3::4] if alpha)
        return surface

    def _font(self, path: str, size: int) -> FakeFont:
        return FakeFont(size, self.font_calls, self.coverage)

    def _flip(self) -> None:
        self.flip_calls += 1

    def _get_events(self) -> list[Any]:
        events, self.events = self.events, []
        return events

    def _display_init(self) -> None:
        self.display_init_calls += 1

    def _display_quit(self) -> None:
        self.display_quit_calls += 1

    def _font_init(self) -> None:
        self.font_init_calls += 1

    def _font_quit(self) -> None:
        self.font_quit_calls += 1

    def init(self) -> None:
        self.init_calls += 1

    def quit(self) -> None:
        self.quit_calls += 1


@dataclass(frozen=True)
class FakeCell:
    character: str
    red: int
    green: int
    blue: int


@dataclass(frozen=True)
class FakeFrame:
    cells: tuple[tuple[FakeCell, ...], ...]


def frame(*rows: tuple[FakeCell, ...]) -> FakeFrame:
    return FakeFrame(tuple(rows))


def test_renderer_initializes_and_renders_rgb_cells() -> None:
    pygame = FakePygame()
    renderer = PygameRenderer(
        RendererConfig(resolution=(80, 40), font_size=16), pygame_module=pygame
    )
    renderer.render_frame(frame((FakeCell("#", 201, 3, 9),)))

    assert renderer.window_size == (80, 40)
    assert pygame.font_calls == [("#", (255, 255, 255))]
    assert pygame.flip_calls == 1
    assert renderer._screen.fills == [(0, 0, 0)]
    assert renderer._screen.blits[0][0].tint_color == (201, 3, 9)
    assert pygame.init_calls == 0
    assert pygame.display_init_calls == 1
    assert pygame.font_init_calls == 1
    renderer.close()
    assert pygame.display_quit_calls == 1
    assert pygame.font_quit_calls == 1
    assert pygame.quit_calls == 0


def test_glyph_cache_reuses_same_character_color_and_font() -> None:
    pygame = FakePygame()
    renderer = PygameRenderer(RendererConfig(resolution=(80, 40)), pygame_module=pygame)
    same = FakeCell("@", 12, 34, 56)
    repeated = frame((same, same))

    renderer.render_frame(repeated)
    renderer.render_frame(repeated)

    assert pygame.font_calls == [("@", (255, 255, 255))]
    assert renderer.glyph_cache.misses == 1
    assert renderer.glyph_cache.hits == 3
    assert [blit[0].tint_color for blit in renderer._screen.blits] == [
        (12, 34, 56)
    ] * 4
    renderer.close()
    assert len(renderer.glyph_cache) == 0


def test_glyph_cache_is_keyed_by_glyph_not_color_and_is_bounded() -> None:
    pygame = FakePygame()
    renderer = PygameRenderer(
        RendererConfig(resolution=(100, 40), max_glyph_cache_entries=1),
        pygame_module=pygame,
    )
    renderer.render_frame(
        frame((FakeCell("x", 1, 2, 3), FakeCell("y", 4, 5, 6)))
    )
    assert pygame.font_calls == [("x", (255, 255, 255)), ("y", (255, 255, 255))]
    assert renderer.glyph_cache.misses == 2
    assert renderer.glyph_cache.evictions == 1
    assert len(renderer.glyph_cache) == 1
    renderer.close()


def test_truecolor_glyph_cache_reuses_surfaces_across_many_unique_colors() -> None:
    pygame = FakePygame()
    renderer = PygameRenderer(
        RendererConfig(resolution=(800, 1600), font_size=16),
        pygame_module=pygame,
    )
    columns = 100
    rows = 100
    characters = "ABC"
    cells = tuple(
        tuple(
            FakeCell(
                characters[index % len(characters)],
                (index % 255) + 1,
                (index // 255) % 256,
                (index // 65536) % 256,
            )
            for index in range(row * columns, (row + 1) * columns)
        )
        for row in range(rows)
    )
    grid = FakeFrame(cells)
    renderer.render_frame(grid)
    renderer.render_frame(grid)

    assert len(pygame.font_calls) == len(characters)
    assert all(color == (255, 255, 255) for _, color in pygame.font_calls)
    assert len(renderer.glyph_cache) == len(characters)
    assert renderer.glyph_cache.misses == len(characters)
    assert renderer.glyph_cache.hits == 2 * columns * rows - len(characters)
    assert renderer.glyph_cache.evictions == 0
    assert len(renderer._screen.blits) == 2 * columns * rows
    renderer.close()


def test_extended_unicode_glyphs_render_and_cache_by_character() -> None:
    pygame = FakePygame()
    renderer = PygameRenderer(
        RendererConfig(resolution=(80, 40)), pygame_module=pygame
    )
    glyphs = ("█", "░", "▀", "─", "╬", "●", "⣿", "⠁")
    cells = tuple(converter.RenderedCell(glyph, 10, 20, 30) for glyph in glyphs)
    grid = FakeFrame((cells,))

    renderer.render_frame(grid)
    renderer.render_frame(grid)

    font_glyphs = [
        glyph for glyph in glyphs if not 0x2800 <= ord(glyph) <= 0x28FF
    ]
    assert pygame.font_calls == [
        (glyph, (255, 255, 255)) for glyph in font_glyphs
    ]
    assert renderer.glyph_cache.misses == len(glyphs)
    assert renderer.glyph_cache.hits == len(glyphs)
    assert len(renderer._screen.blits) == 2 * len(glyphs)
    assert {blit[0].tint_color for blit in renderer._screen.blits} == {(10, 20, 30)}
    renderer.close()


def test_braille_glyphs_are_synthesized_without_font_fallback() -> None:
    from render_presets import braille_alpha_mask

    pygame = FakePygame()
    renderer = PygameRenderer(
        RendererConfig(resolution=(80, 40)), pygame_module=pygame
    )
    glyphs = ("⠁", "⠂", "⡀", "⣿")
    cell_size = renderer.cell_metrics

    surfaces = {
        glyph: renderer._create_base_glyph_surface(glyph, cell_size)
        for glyph in glyphs
    }
    buffers = [surface.buffer[0] for surface in surfaces.values()]
    assert pygame.font_calls == []
    assert len(set(buffers)) == len(glyphs)
    assert all(surface.buffer[1] == cell_size for surface in surfaces.values())
    assert all(len(buffer) == cell_size[0] * cell_size[1] * 4 for buffer in buffers)
    # Renderer pixels use exactly the matcher's shared dot geometry.
    for glyph, surface in surfaces.items():
        assert surface.buffer[0][3::4] == braille_alpha_mask(glyph, *cell_size)
    # U+2800 is a blank Braille cell and contains no ink.
    blank = renderer._create_base_glyph_surface("⠀", cell_size)
    assert not any(blank.buffer[0][3::4])

    renderer.render_frame(
        FakeFrame(([converter.RenderedCell(glyph, 10, 20, 30) for glyph in glyphs],))
    )
    assert pygame.font_calls == []
    assert renderer.glyph_cache.misses == len(glyphs)
    renderer.close()


def test_unicode_glyph_coverage_calibration_accepts_blocks_and_braille() -> None:
    pygame = FakePygame({"█": 0.9, "⣿": 0.6, "░": 0.3, " ": 0.0})
    renderer = PygameRenderer(RendererConfig(), pygame_module=pygame)
    charset = " █░⣿"
    measured = renderer.calibrate_glyph_coverage(charset)

    assert set(measured) == set(charset)
    assert measured["█"] > measured["⣿"] > measured["░"] > measured[" "]
    calls_after_first = len(pygame.font_calls)
    renderer.calibrate_glyph_coverage(charset)
    assert len(pygame.font_calls) == calls_after_first
    renderer.close()


def test_glyph_coverage_calibration_orders_density_and_caches_results() -> None:
    pygame = FakePygame({"a": 0.8, "b": 0.3, "c": 0.0})
    renderer = PygameRenderer(RendererConfig(), pygame_module=pygame)
    measured = renderer.calibrate_glyph_coverage("abc")
    assert measured["a"] > measured["b"] > measured["c"]
    calls_after_first = len(pygame.font_calls)
    measured["a"] = 0.0  # returned data cannot alter the cached calibration
    second = renderer.calibrate_glyph_coverage("abc")
    assert len(pygame.font_calls) == calls_after_first
    assert second["a"] > second["b"] > second["c"]
    renderer.close()


def test_video_glyph_profile_calibration_uses_font_and_caches_results() -> None:
    pygame = FakePygame({"-": 0.2, "|": 0.4, "/": 0.3, "\\": 0.3})
    renderer = PygameRenderer(RendererConfig(font_size=16), pygame_module=pygame)
    first = renderer.calibrate_video_glyph_profiles()
    second = renderer.calibrate_video_glyph_profiles()
    assert first == second
    assert {"-", "|", "/", "\\"} <= first.keys()
    assert len(renderer._glyph_profile_cache) == 1
    renderer.close()


def test_renderer_exposes_actual_font_cell_metrics() -> None:
    renderer = PygameRenderer(RendererConfig(font_size=20), pygame_module=FakePygame())
    assert renderer.cell_metrics == (10, 20)
    renderer.close()


def test_color_modes_quantize_rgb_and_keep_monochrome_constant() -> None:
    assert rgb_to_xterm256((255, 0, 0)) == (255, 0, 0)
    assert xterm256_color_index((255, 0, 0)) == 196

    pygame = FakePygame()
    mono = PygameRenderer(
        RendererConfig(color_mode="monochrome"), pygame_module=pygame
    )
    assert mono._foreground(FakeCell("x", 0, 255, 0)) == (230, 230, 230)
    mono.close()

    palette = PygameRenderer(
        RendererConfig(color_mode="256color"), pygame_module=FakePygame()
    )
    assert palette._foreground(FakeCell("x", 255, 0, 0)) == (255, 0, 0)
    palette.close()


def test_spaces_keep_cell_layout_and_frame_rows_must_be_rectangular() -> None:
    pygame = FakePygame()
    renderer = PygameRenderer(RendererConfig(resolution=(80, 40)), pygame_module=pygame)
    renderer.render_frame(frame((FakeCell(" ", 1, 2, 3), FakeCell("A", 4, 5, 6))))
    assert pygame.font_calls == [("A", (255, 255, 255))]
    assert len(renderer._screen.blits) == 1
    assert renderer._screen.blits[0][1] == (40, 12)
    assert renderer._screen.blits[0][0].tint_color == (4, 5, 6)

    with pytest.raises(ValueError, match="rectangular"):
        renderer.render_frame(frame((FakeCell("a", 0, 0, 0),), ()))
    renderer.close()


def test_black_on_black_glyphs_are_skipped_without_changing_frame_data() -> None:
    pygame = FakePygame()
    renderer = PygameRenderer(
        RendererConfig(background_color=(0, 0, 0)), pygame_module=pygame
    )
    black = FakeCell("@", 0, 0, 0)
    rendered_frame = frame((black,))
    renderer.render_frame(rendered_frame)
    assert pygame.font_calls == []
    assert renderer._screen.blits == []
    assert rendered_frame.cells[0][0] is black
    renderer.close()


def test_matching_nonblack_rgb_foreground_is_skipped() -> None:
    pygame = FakePygame()
    renderer = PygameRenderer(
        RendererConfig(background_color=(12, 34, 56)), pygame_module=pygame
    )
    renderer.render_frame(
        frame((FakeCell("x", 12, 34, 56), FakeCell("y", 0, 0, 0)))
    )
    assert pygame.font_calls == [("y", (255, 255, 255))]
    assert len(renderer._screen.blits) == 1
    assert renderer._screen.blits[0][0].tint_color == (0, 0, 0)
    renderer.close()


def test_256color_skip_uses_quantized_foreground_color() -> None:
    pygame = FakePygame()
    renderer = PygameRenderer(
        RendererConfig(color_mode="256color", background_color=(255, 0, 0)),
        pygame_module=pygame,
    )
    renderer.render_frame(
        frame((FakeCell("r", 250, 10, 10), FakeCell("g", 0, 255, 0)))
    )
    assert pygame.font_calls == [("g", (255, 255, 255))]
    assert len(renderer._screen.blits) == 1
    assert renderer._screen.blits[0][0].tint_color == (0, 255, 0)
    renderer.close()


def test_window_resize_and_escape_event() -> None:
    pygame = FakePygame()
    renderer = PygameRenderer(RendererConfig(resolution=(320, 200)), pygame_module=pygame)
    pygame.events.append(SimpleNamespace(type=pygame.VIDEORESIZE, size=(640, 480)))
    assert renderer.process_events()
    assert renderer.window_size == (640, 480)
    pygame.events.append(SimpleNamespace(type=pygame.KEYDOWN, key=pygame.K_ESCAPE))
    assert not renderer.process_events()
    renderer.close()


def test_video_playback_controls_queue_pause_and_restart_commands() -> None:
    pygame = FakePygame()
    pygame.K_SPACE, pygame.K_p, pygame.K_r = 7, 8, 9
    renderer = PygameRenderer(RendererConfig(), pygame_module=pygame)
    pygame.events.extend((
        SimpleNamespace(type=pygame.KEYDOWN, key=pygame.K_SPACE),
        SimpleNamespace(type=pygame.KEYDOWN, key=pygame.K_r),
    ))
    assert renderer.process_events()
    assert renderer.consume_control_commands() == ["toggle_pause", "restart"]
    assert renderer.consume_control_commands() == []
    renderer.close()


def test_video_cell_background_reconstruction_renders_under_glyph() -> None:
    pygame = FakePygame()
    renderer = PygameRenderer(
        RendererConfig(resolution=(80, 40), color_mode="truecolor"), pygame_module=pygame
    )
    cell = converter.RenderedCell("#", 200, 100, 50, (20, 30, 40))
    renderer.render_frame(FakeFrame([[cell]]))
    assert renderer._screen.fills[-1] == (20, 30, 40)
    assert renderer._screen.fill_rects[-1] == (36, 12, 8, 16)
    assert len(renderer._screen.blits) == 1
    assert renderer._screen.blits[0][0].tint_color == (200, 100, 50)
    renderer.close()


def test_256color_video_background_is_quantized_to_palette() -> None:
    pygame = FakePygame()
    renderer = PygameRenderer(
        RendererConfig(resolution=(80, 40), color_mode="256color"), pygame_module=pygame
    )
    cell = converter.RenderedCell("#", 200, 100, 50, (238, 12, 52))
    renderer.render_frame(FakeFrame([[cell]]))
    assert renderer._screen.fills[-1] == rgb_to_xterm256((238, 12, 52))
    renderer.close()


def test_cell_background_fill_applies_to_offscreen_and_rasterized_frames() -> None:
    pygame = FakePygame()
    renderer = PygameRenderer(
        RendererConfig(
            resolution=(80, 40),
            color_mode="truecolor",
            background_color=(0, 0, 0),
        ),
        pygame_module=pygame,
    )
    grid = FakeFrame(
        [[converter.RenderedCell("█", 200, 100, 50, (20, 30, 40))]]
    )

    pixels, width, height = renderer.render_frame_rgb(grid)
    offscreen = renderer._offscreen_surface
    assert (width, height) == (80, 40)
    assert len(pixels) == 80 * 40 * 3
    assert offscreen.fills[0] == (0, 0, 0)
    background_index = offscreen.fills.index((20, 30, 40))
    assert offscreen.fill_rects[background_index] == (36, 12, 8, 16)

    image = renderer.rasterize_frame(grid, (80, 40))
    assert image.mode == "RGB"
    assert image.size == (80, 40)
    assert (20, 30, 40) in renderer._offscreen_surface.fills
    assert pygame.flip_calls == 0
    renderer.close()


def test_256color_cell_background_is_quantized_and_skips_matching_foreground() -> None:
    pygame = FakePygame()
    renderer = PygameRenderer(
        RendererConfig(
            resolution=(80, 40), color_mode="256color", background_color=(0, 0, 0)
        ),
        pygame_module=pygame,
    )
    background = (238, 12, 52)
    quantized_background = renderer_module.rgb_to_xterm256(background)
    matching = converter.RenderedCell("#", *background, background)
    contrasting = converter.RenderedCell("@", 0, 255, 0, background)

    renderer.render_frame(FakeFrame([[matching, contrasting]]))

    assert renderer._screen.fills == [
        (0, 0, 0),
        quantized_background,
        quantized_background,
    ]
    assert len(renderer._screen.blits) == 1
    assert renderer._screen.blits[0][0].tint_color == (0, 255, 0)
    renderer.close()


def test_256color_background_equal_to_configured_color_needs_no_fill_rect() -> None:
    pygame = FakePygame()
    renderer = PygameRenderer(
        RendererConfig(
            resolution=(80, 40), color_mode="256color", background_color=(0, 0, 0)
        ),
        pygame_module=pygame,
    )
    cell = converter.RenderedCell("#", 255, 255, 255, (0, 0, 0))

    renderer.render_frame(FakeFrame([[cell]]))

    assert renderer._screen.fills == [(0, 0, 0)]
    assert len(renderer._screen.blits) == 1
    renderer.close()


def test_fullscreen_switch_and_close_are_safe_to_repeat() -> None:
    pygame = FakePygame()
    renderer = PygameRenderer(
        RendererConfig(resolution=(320, 200), fullscreen=True), pygame_module=pygame
    )
    assert pygame.mode_calls[0] == ((0, 0), pygame.FULLSCREEN)
    renderer.resize_window((640, 480))  # ignored while fullscreen
    assert renderer.window_size == (800, 600)
    renderer.set_fullscreen(False)
    assert pygame.mode_calls[-1] == ((800, 600), pygame.RESIZABLE)
    renderer.close()
    renderer.close()
    assert pygame.display_quit_calls == 1
    assert pygame.font_quit_calls == 1
    assert pygame.quit_calls == 0


def test_fps_overlay_displays_supplied_performance_snapshot() -> None:
    pygame = FakePygame()
    renderer = PygameRenderer(
        RendererConfig(show_fps=True), pygame_module=pygame
    )
    snapshot = FramePerformanceSnapshot(59.5, 2.0, 3.0, 5.0, 20, 1)
    renderer.render_frame(frame((FakeCell("#", 10, 20, 30),)), snapshot)
    assert pygame.font_calls[-1] == (
        "59.5 FPS  gen 2.0 ms  draw 3.0 ms  drop 1", (230, 230, 230)
    )
    renderer.close()


def test_renderer_uses_explicit_subsystem_init_and_never_audio() -> None:
    pygame = FakePygame()
    renderer = PygameRenderer(RendererConfig(), pygame_module=pygame)
    assert pygame.init_calls == 0
    assert pygame.display_init_calls == 1
    assert pygame.font_init_calls == 1
    renderer.close()
    assert pygame.display_quit_calls == 1
    assert pygame.font_quit_calls == 1
    assert pygame.quit_calls == 0


def test_renderer_quits_only_subsystems_initialized_before_failure() -> None:
    class FontInitFailure(FakePygame):
        def _font_init(self) -> None:
            self.font_init_calls += 1
            raise RuntimeError("font init failed")

    class DisplayInitFailure(FakePygame):
        def _display_init(self) -> None:
            self.display_init_calls += 1
            raise RuntimeError("display init failed")

    failing_font = FontInitFailure()
    with pytest.raises(RuntimeError, match="font init failed"):
        PygameRenderer(RendererConfig(), pygame_module=failing_font)
    assert failing_font.display_init_calls == 1
    assert failing_font.display_quit_calls == 1
    assert failing_font.font_quit_calls == 0
    assert failing_font.quit_calls == 0

    failing_display = DisplayInitFailure()
    with pytest.raises(RuntimeError, match="display init failed"):
        PygameRenderer(RendererConfig(), pygame_module=failing_display)
    assert failing_display.display_init_calls == 1
    assert failing_display.display_quit_calls == 0
    assert failing_display.font_quit_calls == 0
    assert failing_display.quit_calls == 0


def test_close_clears_all_caches_and_queued_commands() -> None:
    pygame = FakePygame()
    renderer = PygameRenderer(
        RendererConfig(color_mode="256color"), pygame_module=pygame
    )
    renderer.render_frame(frame((FakeCell("#", 10, 20, 30),)))
    renderer._glyph_surface("A", (1, 2, 3), (8, 16), 0.5)
    renderer._glyph_atlas_cache[("atlas",)] = object()
    renderer._glyph_coverage_cache[("coverage",)] = {"a": 1.0}
    renderer._glyph_profile_cache[("profile",)] = {"a": 1.0}
    renderer._control_commands.append("toggle_pause")
    assert renderer._quantized_color_cache
    assert renderer._scaled_glyph_cache

    renderer.close()

    assert len(renderer._glyph_cache) == 0
    assert len(renderer._scaled_glyph_cache) == 0
    assert renderer._font_cache == {}
    assert renderer._glyph_coverage_cache == {}
    assert renderer._glyph_profile_cache == {}
    assert renderer._glyph_atlas_cache == {}
    assert renderer._quantized_color_cache == {}
    assert len(renderer._control_commands) == 0
    assert renderer._offscreen_surface is None
    assert renderer._offscreen_size is None


def test_256color_quantization_is_cached_across_cells_and_frames(
    monkeypatch,
) -> None:
    calls: list[tuple[int, int, int]] = []
    original = renderer_module.rgb_to_xterm256

    def counting_quantize(rgb):
        calls.append(tuple(rgb))
        return original(rgb)

    monkeypatch.setattr(renderer_module, "rgb_to_xterm256", counting_quantize)
    pygame = FakePygame()
    renderer = PygameRenderer(
        RendererConfig(resolution=(80, 40), color_mode="256color"),
        pygame_module=pygame,
    )
    cell = converter.RenderedCell("#", 250, 10, 10, (12, 34, 56))
    repeated = FakeFrame([[cell, cell], [cell, cell]])
    renderer.render_frame(repeated)
    renderer.render_frame(repeated)

    assert sorted(calls) == [(12, 34, 56), (250, 10, 10)]
    assert len(renderer._quantized_color_cache) == 2
    renderer.close()
    assert renderer._quantized_color_cache == {}


def test_render_frame_rgb_returns_bytes_without_flip_and_reuses_offscreen() -> None:
    pygame = FakePygame()
    renderer = PygameRenderer(
        RendererConfig(resolution=(80, 40)), pygame_module=pygame
    )
    rendered = frame((FakeCell("#", 1, 2, 3),))

    pixels, width, height = renderer.render_frame_rgb(rendered)

    assert (width, height) == (80, 40)
    assert isinstance(pixels, bytes)
    assert len(pixels) == 80 * 40 * 3
    assert pygame.flip_calls == 0
    offscreen = renderer._offscreen_surface
    assert offscreen is not None and offscreen.get_size() == (80, 40)
    assert len(offscreen.blits) == 1
    assert renderer._screen.blits == []

    second_pixels, _, _ = renderer.render_frame_rgb(rendered)
    assert len(second_pixels) == 80 * 40 * 3
    assert renderer._offscreen_surface is offscreen
    assert pygame.flip_calls == 0

    renderer.resize_window((40, 20))
    _, resized_width, resized_height = renderer.render_frame_rgb(rendered)
    assert (resized_width, resized_height) == (40, 20)
    assert renderer._offscreen_surface is not offscreen
    assert renderer._offscreen_surface.get_size() == (40, 20)
    assert pygame.flip_calls == 0
    renderer.close()


def test_rasterize_frame_uses_offscreen_and_restores_screen_on_error() -> None:
    pygame = FakePygame()
    renderer = PygameRenderer(
        RendererConfig(resolution=(80, 40)), pygame_module=pygame
    )
    old_screen, old_size = renderer._screen, renderer._window_size

    image = renderer.rasterize_frame(
        frame((FakeCell("#", 1, 2, 3),)), (16, 16)
    )
    assert image.mode == "RGB"
    assert image.size == (16, 16)
    assert renderer._screen is old_screen
    assert renderer._window_size == old_size
    assert pygame.flip_calls == 0

    with pytest.raises(ValueError, match="rectangular"):
        renderer.rasterize_frame(
            frame((FakeCell("#", 1, 2, 3),), ()), (16, 16)
        )
    assert renderer._screen is old_screen
    assert renderer._window_size == old_size
    renderer.close()


def test_renderer_and_converter_256color_quantization_parity() -> None:
    samples = (
        (0, 0, 0),
        (255, 255, 255),
        (255, 0, 0),
        (128, 128, 128),
        (95, 95, 95),
        (8, 8, 8),
        (238, 12, 52),
    )
    for rgb in samples:
        assert rgb_to_xterm256(rgb) == renderer_module.rgb_to_xterm256(rgb)
        assert xterm256_color_index(rgb) == converter.rgb_to_256_color_index(rgb)


def test_invalid_font_path_fails_before_pygame_initialization(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="Font file does not exist"):
        RendererConfig(font_path=tmp_path / "missing.ttf")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"resolution": (0, 200)},
        {"resolution": [200, 100]},
        {"font_size": 0},
        {"max_glyph_cache_entries": 0},
        {"max_glyph_cache_entries": True},
        {"background_color": (0, 0, 256)},
        {"color_mode": "ansi"},
    ],
)
def test_invalid_renderer_configuration_is_rejected(kwargs: dict[str, Any]) -> None:
    with pytest.raises((ValueError, TypeError)):
        RendererConfig(**kwargs)


class MutableClock:
    def __init__(self, now: float = 0.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def test_scheduler_paces_at_deadline_without_counting_a_drop() -> None:
    clock = MutableClock(0.1)
    scheduler = FrameScheduler(10, clock=clock, sleeper=clock.sleep)
    assert scheduler.pace(0.0) == 0
    assert clock.now == pytest.approx(0.1)


def test_scheduler_counts_missed_slots_and_waits_for_next_slot() -> None:
    clock = MutableClock(0.25)
    scheduler = FrameScheduler(10, clock=clock, sleeper=clock.sleep)
    assert scheduler.pace(0.0) == 2
    assert clock.now == pytest.approx(0.3)


def test_scheduler_does_not_count_the_current_slot_at_exact_late_boundary() -> None:
    clock = MutableClock(0.2)
    scheduler = FrameScheduler(10, clock=clock, sleeper=clock.sleep)
    assert scheduler.pace(0.0) == 1
    assert clock.now == pytest.approx(0.2)


@pytest.mark.parametrize("timestamp", [True, float("nan"), float("inf")])
def test_scheduler_rejects_invalid_frame_timestamps(timestamp: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        FrameScheduler(30).pace(timestamp)


def test_performance_monitor_calculates_fps_and_running_averages() -> None:
    monitor = FramePerformanceMonitor(window_size=3)
    monitor.record(0.01, 0.02, 1.0)
    snapshot = monitor.record(0.03, 0.01, 1.5, dropped_frames=2)
    assert snapshot.actual_fps == pytest.approx(2.0)
    assert snapshot.generation_ms == pytest.approx(20)
    assert snapshot.rendering_ms == pytest.approx(15)
    assert snapshot.processing_ms == pytest.approx(35)
    assert snapshot.dropped_frames == 2


def test_performance_monitor_rejects_invalid_measurements() -> None:
    with pytest.raises(ValueError, match="finite and nonnegative"):
        FramePerformanceMonitor().record(float("nan"), 0.0, 1.0)


class StaticFrameSource:
    def __init__(self) -> None:
        self.timestamps: list[float] = []

    def generate_frame(self, timestamp: float) -> FakeFrame:
        self.timestamps.append(timestamp)
        return frame((FakeCell("*", 255, 255, 255),))


class RecordingBackend:
    def __init__(self) -> None:
        self.frames: list[FakeFrame] = []
        self.closed = False

    def process_events(self) -> bool:
        return True

    def render_frame(self, rendered_frame: FakeFrame, performance: Any) -> None:
        self.frames.append(rendered_frame)

    def close(self) -> None:
        self.closed = True


def test_realtime_preview_generates_then_renders_and_closes() -> None:
    clock = MutableClock()
    source = StaticFrameSource()
    backend = RecordingBackend()
    preview = RealtimePreview(source, backend, 60, clock=clock, sleeper=clock.sleep)

    performance = preview.run(max_frames=2)

    assert len(source.timestamps) == 2
    assert len(backend.frames) == 2
    assert source.timestamps == pytest.approx([0.0, 1 / 60])
    assert performance.actual_fps == pytest.approx(60)
    assert backend.closed


def test_realtime_preview_closes_backend_when_frame_generation_fails() -> None:
    class BrokenSource:
        def generate_frame(self, timestamp: float) -> FakeFrame:
            raise RuntimeError("broken source")

    backend = RecordingBackend()
    with pytest.raises(RuntimeError, match="broken source"):
        RealtimePreview(BrokenSource(), backend).run(max_frames=1)
    assert backend.closed


def test_preview_effects_change_glyphs_over_time(tmp_path: Path) -> None:
    image_path = tmp_path / "gray-ramp.png"
    image = Image.new("RGB", (32, 24))
    pixels = image.load()
    for y in range(image.height):
        for x in range(image.width):
            value = x * 255 // (image.width - 1)
            pixels[x, y] = (value, value, value)
    image.save(image_path)

    engine = _animation_engine(image_path, output_width=32)
    first = engine.generate_frame(0.0)
    later = engine.generate_frame(0.5)
    changed_glyphs = sum(
        first_cell.character != later_cell.character
        for first_row, later_row in zip(first.cells, later.cells)
        for first_cell, later_cell in zip(first_row, later_row)
    )
    assert changed_glyphs > 0
    assert changed_glyphs < first.width * first.height // 8

