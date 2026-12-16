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
