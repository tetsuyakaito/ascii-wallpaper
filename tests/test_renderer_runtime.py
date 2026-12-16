"""Regression tests that exercise real Pygame initialization and rendering."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import converter
from renderer import PygameRenderer, RendererConfig, rgb_to_xterm256


@pytest.fixture
def runtime_environment(monkeypatch) -> None:
    """Use SDL's dummy video driver for deterministic in-process pixel tests.

    Audio is never initialized by the renderer, so no audio driver fallback is
    installed. The subprocess smoke test below exercises the real display path.
    """
    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    monkeypatch.delenv("SDL_AUDIODRIVER", raising=False)


def _subprocess_environment() -> dict[str, str]:
    environment = os.environ.copy()
    environment.pop("SDL_AUDIODRIVER", None)
    environment.pop("SDL_VIDEODRIVER", None)
    if not (
        environment.get("DISPLAY") or environment.get("WAYLAND_DISPLAY")
    ):
        # Headless CI has no video device; only the video driver falls back to
        # dummy. The audio driver stays unset so the old mixer hang would
        # still reproduce if audio initialization returned.
        environment["SDL_VIDEODRIVER"] = "dummy"
    return environment


def test_real_pygame_initializes_renders_and_closes_without_hang() -> None:
    script = """
from types import SimpleNamespace
import pygame

from renderer import PygameRenderer, RendererConfig

cell = SimpleNamespace(
    character="#", red=201, green=3, blue=9, background=None
)
frame = SimpleNamespace(cells=[[cell, cell], [cell, cell]])
renderer = PygameRenderer(RendererConfig(resolution=(160, 96), font_size=12))
try:
    assert pygame.display.get_init()
    assert pygame.font.get_init()
    assert pygame.mixer.get_init() is None
    renderer.render_frame(frame)
    pixels, width, height = renderer.render_frame_rgb(frame)
    assert (width, height) == renderer.window_size
    assert width > 0 and height > 0
    assert len(pixels) == width * height * 3
finally:
    renderer.close()
assert not pygame.display.get_init()
assert not pygame.font.get_init()
print("RENDERER_OK")
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=PROJECT_ROOT,
        env=_subprocess_environment(),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "RENDERER_OK" in result.stdout


def _image_bytes(pygame, surface, pixel_format: str) -> bytes:
    to_bytes = getattr(pygame.image, "tobytes", None)
    if to_bytes is None:
        to_bytes = pygame.image.tostring
    return to_bytes(surface, pixel_format)


def _composited_rgb(pygame, surface) -> bytes:
    canvas = pygame.Surface((40, 20), depth=32)
    canvas.fill((20, 30, 40))
    canvas.blit(surface, (4, 2))
    return _image_bytes(pygame, canvas, "RGB")


@pytest.mark.parametrize("antialias", [True, False])
def test_tinted_glyph_surfaces_match_direct_font_rendering(
    runtime_environment, antialias: bool
) -> None:
    with PygameRenderer(
        RendererConfig(
            resolution=(80, 40), font_size=16, antialias=antialias
        )
    ) as renderer:
        pygame = renderer._pygame
        cell_size = renderer.cell_metrics
        colors = ((201, 3, 9), (0, 0, 0), (255, 255, 255), (0, 255, 0))
        scales = (1.0, 0.75) if antialias else (1.0,)
        for character in ("A", "@", "-"):
            for color in colors:
                for scale in scales:
                    rendered = renderer._glyph_surface(
                        character, color, cell_size, scale
                    )
                    reference = renderer._font.render(
                        character, antialias, color
                    )
                    if scale < 0.999:
                        width, height = reference.get_size()
                        reference = pygame.transform.smoothscale(
                            reference,
                            (
                                max(1, round(width * scale)),
                                max(1, round(height * scale)),
                            ),
                        )
                    assert rendered.get_size() == reference.get_size()
                    assert _composited_rgb(pygame, rendered) == _composited_rgb(
                        pygame, reference
                    )


def test_real_render_frame_rgb_matches_rasterize_and_restores_on_error(
    runtime_environment,
) -> None:
    frame = SimpleNamespace(
        cells=(
            (
                converter.RenderedCell("#", 250, 10, 10),
                converter.RenderedCell("@", 12, 200, 60),
            ),
            (
                converter.RenderedCell(" ", 12, 34, 56),
                converter.RenderedCell(".", 90, 40, 230),
            ),
        )
    )
    with PygameRenderer(
        RendererConfig(resolution=(80, 40), font_size=16)
    ) as renderer:
        old_screen, old_size = renderer._screen, renderer._window_size
        pixels, width, height = renderer.render_frame_rgb(frame)
        assert (width, height) == (80, 40)
        assert len(pixels) == 80 * 40 * 3

        image = renderer.rasterize_frame(frame, (80, 40))
        assert image.mode == "RGB"
        assert image.size == (80, 40)
        assert image.tobytes() == pixels
        assert renderer._screen is old_screen
        assert renderer._window_size == old_size

        with pytest.raises(ValueError, match="rectangular"):
            renderer.rasterize_frame(
                SimpleNamespace(
                    cells=((converter.RenderedCell("#", 1, 2, 3),), ())
                ),
                (80, 40),
            )
        assert renderer._screen is old_screen
        assert renderer._window_size == old_size


def test_real_256color_rendering_matches_quantized_truecolor(
    runtime_environment,
) -> None:
    cells = [
        [
            converter.RenderedCell("#", 250, 10, 10),
            converter.RenderedCell("@", 12, 200, 60),
        ],
        [
            converter.RenderedCell(".", 128, 128, 128),
            converter.RenderedCell("X", 3, 7, 251),
        ],
    ]
    quantized_cells = [
        [
            converter.RenderedCell(
                cell.character,
                *rgb_to_xterm256((cell.red, cell.green, cell.blue)),
            )
            for cell in row
        ]
        for row in cells
    ]
    frame = SimpleNamespace(cells=cells)
    quantized_frame = SimpleNamespace(cells=quantized_cells)
    config = dict(resolution=(80, 40), font_size=16)
    with PygameRenderer(RendererConfig(color_mode="256color", **config)) as palette:
        palette_pixels, palette_width, palette_height = palette.render_frame_rgb(
            frame
        )
    with PygameRenderer(
        RendererConfig(color_mode="truecolor", **config)
    ) as truecolor:
        truecolor_pixels, truecolor_width, truecolor_height = (
            truecolor.render_frame_rgb(quantized_frame)
        )
    assert (palette_width, palette_height) == (
        truecolor_width,
        truecolor_height,
    )
    assert palette_pixels == truecolor_pixels


def _pixel(pixels: bytes, width: int, x: int, y: int) -> tuple[int, int, int]:
    start = (y * width + x) * 3
    return tuple(pixels[start:start + 3])


def _cell_contains_color(
    pixels: bytes,
    width: int,
    slot_width: int,
    slot_height: int,
    column: int,
    row: int,
    color: tuple[int, int, int],
) -> bool:
    for y in range(row * slot_height, (row + 1) * slot_height):
        for x in range(column * slot_width, (column + 1) * slot_width):
            if _pixel(pixels, width, x, y) == color:
                return True
    return False


def test_real_braille_and_block_glyphs_render_and_reuse_cached_masks(
    runtime_environment,
) -> None:
    glyphs = ("█", "░", "▀", "─", "╬", "●", "⣿", "⠁")
    frame = SimpleNamespace(
        cells=[[converter.RenderedCell(glyph, 255, 255, 255) for glyph in glyphs]]
    )
    space_frame = SimpleNamespace(
        cells=[[converter.RenderedCell(" ", 255, 255, 255) for _ in glyphs]]
    )

    with PygameRenderer(
        RendererConfig(resolution=(1, 1), font_size=16)
    ) as renderer:
        cell_width, cell_height = renderer.cell_metrics
        renderer.resize_window((cell_width * len(glyphs), cell_height))

        glyph_pixels, width, height = renderer.render_frame_rgb(frame)
        assert (width, height) == (cell_width * len(glyphs), cell_height)
        assert renderer.glyph_cache.misses == len(glyphs)
        hits_after_first = renderer.glyph_cache.hits

        repeated_pixels, _, _ = renderer.render_frame_rgb(frame)
        assert repeated_pixels == glyph_pixels
        assert renderer.glyph_cache.misses == len(glyphs)
        assert renderer.glyph_cache.hits == hits_after_first + len(glyphs)

        space_pixels, _, _ = renderer.render_frame_rgb(space_frame)
        assert space_pixels != glyph_pixels
        assert any(glyph_pixels)

        # The font has no Braille coverage, so distinct patterns must come from
        # synthesized dot geometry rather than a shared missing-glyph box.
        braille_pixels = []
        for braille in ("⠁", "⠂", "⡀", "⣿"):
            braille_frame = SimpleNamespace(
                cells=[[converter.RenderedCell(braille, 255, 255, 255)]]
            )
            braille_pixels.append(renderer.render_frame_rgb(braille_frame)[0])
        assert len(set(braille_pixels)) == len(braille_pixels)
        assert all(any(pixels) for pixels in braille_pixels)

        blank_frame = SimpleNamespace(
            cells=[[converter.RenderedCell("⠀", 255, 255, 255)]]
        )
        blank_pixels, _, _ = renderer.render_frame_rgb(blank_frame)
        assert blank_pixels == space_pixels


def test_real_truecolor_cell_background_fill_matches_rasterize(
    runtime_environment,
) -> None:
    cells = (
        (
            converter.RenderedCell(" ", 0, 0, 0, (10, 20, 30)),
            converter.RenderedCell(" ", 0, 0, 0, (40, 50, 60)),
            converter.RenderedCell("░", 255, 255, 255, (90, 80, 70)),
        ),
        (
            converter.RenderedCell(" ", 0, 0, 0, None),
            converter.RenderedCell("─", 255, 255, 255, (5, 6, 7)),
            converter.RenderedCell(" ", 0, 0, 0, (0, 0, 0)),
        ),
    )
    frame = SimpleNamespace(cells=cells)

    with PygameRenderer(
        RendererConfig(
            resolution=(1, 1), font_size=16, background_color=(0, 0, 0)
        )
    ) as renderer:
        cell_width, cell_height = renderer.cell_metrics
        size = (cell_width * 3, cell_height * 2)
        renderer.resize_window(size)

        pixels, width, height = renderer.render_frame_rgb(frame)
        assert (width, height) == size
        assert _pixel(pixels, width, 0, 0) == (10, 20, 30)
        assert _pixel(pixels, width, cell_width, 0) == (40, 50, 60)
        assert _cell_contains_color(
            pixels, width, cell_width, cell_height, 2, 0, (90, 80, 70)
        )
        assert _pixel(pixels, width, 0, cell_height) == (0, 0, 0)
        assert _cell_contains_color(
            pixels, width, cell_width, cell_height, 1, 1, (5, 6, 7)
        )
        assert _pixel(pixels, width, 2 * cell_width, cell_height) == (0, 0, 0)

        image = renderer.rasterize_frame(frame, size)
        assert image.size == size
        assert image.tobytes() == pixels


def test_real_256color_cell_background_matches_quantized_truecolor(
    runtime_environment,
) -> None:
    background = (238, 12, 52)
    foreground = (250, 10, 10)
    quantized_background = rgb_to_xterm256(background)
    quantized_foreground = rgb_to_xterm256(foreground)
    raw_cells = [[
        converter.RenderedCell(" ", 0, 0, 0, background),
        converter.RenderedCell("░", *foreground, background),
        converter.RenderedCell("#", *background, background),
    ]]
    quantized_cells = [[
        converter.RenderedCell(" ", 0, 0, 0, quantized_background),
        converter.RenderedCell("░", *quantized_foreground, quantized_background),
        converter.RenderedCell("#", *quantized_background, quantized_background),
    ]]
    raw_frame = SimpleNamespace(cells=raw_cells)
    quantized_frame = SimpleNamespace(cells=quantized_cells)

    with PygameRenderer(
        RendererConfig(
            resolution=(1, 1), font_size=16, color_mode="256color"
        )
    ) as palette:
        cell_width, cell_height = palette.cell_metrics
        size = (cell_width * 3, cell_height)
        palette.resize_window(size)
        palette_pixels, palette_width, palette_height = (
            palette.render_frame_rgb(raw_frame)
        )
        assert _pixel(palette_pixels, palette_width, 0, 0) == quantized_background

    with PygameRenderer(
        RendererConfig(
            resolution=(1, 1), font_size=16, color_mode="truecolor"
        )
    ) as truecolor:
        truecolor.resize_window(size)
        truecolor_pixels, truecolor_width, truecolor_height = (
            truecolor.render_frame_rgb(quantized_frame)
        )

    assert (palette_width, palette_height) == (
        truecolor_width,
        truecolor_height,
    )
    assert palette_pixels == truecolor_pixels


def test_real_unicode_charset_coverage_and_atlas_accept_blocks_and_braille(
    runtime_environment,
) -> None:
    charset = " ░▒▓█─╬●⣿⡀⠁⠀"
    with PygameRenderer(
        RendererConfig(resolution=(80, 40), font_size=16)
    ) as renderer:
        coverage = renderer.calibrate_glyph_coverage(charset)
        assert set(coverage) == set(charset)
        assert coverage["⣿"] > coverage["⠁"] > coverage["⠀"] == 0.0
        assert coverage["█"] > coverage["⠀"]

        atlas = renderer.calibrate_glyph_atlas(charset)
        assert atlas.entries
        assert set(atlas.charset) <= set(charset)
        assert {"⣿", "⡀", "⠁"} <= set(atlas.charset)
        assert renderer.calibrate_glyph_atlas(charset) is atlas


def test_real_close_clears_glyph_atlas_and_subsystems(
    runtime_environment,
) -> None:
    renderer = PygameRenderer(RendererConfig(resolution=(80, 40), font_size=12))
    atlas = renderer.calibrate_glyph_atlas()
    assert atlas.entries
    assert renderer._glyph_atlas_cache
    renderer.close()
    assert renderer._glyph_atlas_cache == {}
    assert not renderer._glyph_cache
    assert not renderer._scaled_glyph_cache
    assert not renderer._pygame.display.get_init()
    assert not renderer._pygame.font.get_init()
