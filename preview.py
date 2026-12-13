"""Show a still image as continuously animated ASCII in a Pygame window."""

from __future__ import annotations

import argparse
from pathlib import Path

import converter
from animation import (
    AmbientShimmerConfig,
    AnimationConfig,
    AnimationEngine,
    GlyphWaveConfig,
    LightSweepConfig,
)
from renderer import PygameRenderer, RealtimePreview, RendererConfig


def _resolution(value: str) -> tuple[int, int]:
    try:
        width_text, height_text = value.lower().split("x", maxsplit=1)
        width, height = int(width_text), int(height_text)
    except (ValueError, AttributeError):
        raise argparse.ArgumentTypeError("resolution must be written WIDTHxHEIGHT") from None
    if width < 1 or height < 1:
        raise argparse.ArgumentTypeError("resolution dimensions must be positive")
    return width, height


def _rgb(value: str) -> tuple[int, int, int]:
    try:
        parts = tuple(int(channel.strip()) for channel in value.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError("background must be three comma-separated integers") from None
    if len(parts) != 3 or any(channel < 0 or channel > 255 for channel in parts):
        raise argparse.ArgumentTypeError("background channels must be between 0 and 255")
    return parts  # type: ignore[return-value]


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path, help="Input still image")
    parser.add_argument("--width", type=int, default=120, help="ASCII output columns")
    parser.add_argument("--fps", type=int, choices=(30, 60), default=60, help="Target preview frame rate")
    parser.add_argument("--fullscreen", action="store_true", help="Open fullscreen")
    parser.add_argument("--font-size", type=int, default=16, help="Monospace font size")
    parser.add_argument(
        "--font-path", type=Path, help="Optional TrueType monospace font file"
    )
    parser.add_argument(
        "--color-mode",
        choices=("monochrome", "truecolor", "256color"),
        default="truecolor",
        help="Foreground color handling (default: truecolor)",
    )
    parser.add_argument(
        "--resolution", type=_resolution, default=(1280, 720),
        help="Window resolution WIDTHxHEIGHT (default: 1280x720)",
    )
    parser.add_argument(
        "--background", type=_rgb, default=(0, 0, 0),
        help="Background RGB value, for example 0,0,0",
    )
    parser.add_argument("--show-fps", action="store_true", help="Show live timing overlay")
    return parser


def _animation_engine(image_path: Path, output_width: int) -> AnimationEngine:
    """Convert once and prepare a restrained set of time-based effects."""
    cells = converter.convert_to_cells(image_path, output_width=output_width)
    width, height = len(cells[0]), len(cells)
    config = AnimationConfig(
        strength=0.55,
        wave=GlyphWaveConfig(
            enabled=True, speed=2.2, amplitude=0.45, wavelength=36.0,
            direction="diagonal",
        ),
        shimmer=AmbientShimmerConfig(
            enabled=True,
            count=max(1, width * height // 160),
            amplitude=0.06,
            frequency=0.28,
            seed=17,
        ),
        light_sweep=LightSweepConfig(
            enabled=True, speed=5.0, width=max(8.0, width / 12), intensity=0.12
        ),
    )
    return AnimationEngine(cells, config)


def main(argv: list[str] | None = None) -> int:
    parser = make_parser()
    arguments = parser.parse_args(argv)
    if arguments.width < 1:
        parser.error("--width must be a positive integer")
    if arguments.font_size < 1:
        parser.error("--font-size must be a positive integer")

    try:
        engine = _animation_engine(arguments.image, arguments.width)
        renderer = PygameRenderer(
            RendererConfig(
                resolution=arguments.resolution,
                fullscreen=arguments.fullscreen,
                font_size=arguments.font_size,
                font_path=arguments.font_path,
                background_color=arguments.background,
                color_mode=arguments.color_mode,
                show_fps=arguments.show_fps,
            )
        )
        performance = RealtimePreview(engine, renderer, arguments.fps).run()
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError, ValueError) as error:
        parser.error(str(error))

    print(
        f"Preview ended after {performance.frames_rendered} frames: "
        f"{performance.actual_fps:.1f} FPS, "
        f"generation {performance.generation_ms:.2f} ms, "
        f"rendering {performance.rendering_ms:.2f} ms, "
        f"{performance.dropped_frames} dropped frames."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
