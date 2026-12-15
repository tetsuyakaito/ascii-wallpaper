"""Preview still images with ASCII effects or play video as direct ASCII frames."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Mapping

import converter
from ai_guidance import GuidedImageFrameSource, make_guidance_worker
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
    parser.add_argument("image", type=Path, help="Input image or video")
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
    parser.add_argument("--loop", action="store_true", help="Loop video input")
    parser.add_argument("--speed", type=float, default=1.0, help="Video playback speed")
    parser.add_argument(
        "--no-ai-guidance", action="store_true",
        help="Disable optional Gemini scene analysis even when GEMINI_API_KEY is set",
    )
    return parser


def _animation_engine(
    image_path: Path,
    output_width: int,
    *,
    char_aspect_ratio: float | None = None,
    glyph_coverage: Mapping[str, float] | None = None,
    charset: str = converter.DEFAULT_CHARSET,
    glyph_atlas=None,
    source_image=None,
    background_color: tuple[int, int, int] = (0, 0, 0),
    color_mode: str = "truecolor",
    monochrome_color: tuple[int, int, int] = (230, 230, 230),
    quantize_rgb=None,
) -> AnimationEngine:
    """Convert once and prepare a restrained set of time-based effects."""
    if glyph_atlas is None:
        conversion_options = {"charset": charset}
        if char_aspect_ratio is not None:
            conversion_options["char_aspect_ratio"] = char_aspect_ratio
        if glyph_coverage is not None:
            conversion_options["glyph_coverage"] = glyph_coverage
        cells = converter.convert_to_cells(
            image_path, output_width=output_width, **conversion_options
        )
    else:
        from glyph_matching import match_image_cells

        original = source_image if source_image is not None else converter.load_image(image_path)
        _columns, rows = converter.calculate_output_dimensions(
            original.width,
            original.height,
            output_width,
            converter.DEFAULT_CHAR_ASPECT_RATIO
            if char_aspect_ratio is None else char_aspect_ratio,
        )
        empty_cell = converter.RenderedCell(" ", 0, 0, 0)
        cells = [[empty_cell for _ in range(output_width)] for _ in range(rows)]
        cells, _matching_ms = match_image_cells(
            original,
            cells,
            glyph_atlas,
            background_color=background_color,
            color_mode=color_mode,
            monochrome_color=monochrome_color,
            quantize_rgb=quantize_rgb,
        )
    width, height = len(cells[0]), len(cells)
    config = AnimationConfig(
        strength=0.75,
        wave=GlyphWaveConfig(
            enabled=True, speed=1.7, amplitude=0.9, wavelength=48.0,
            direction="horizontal",
        ),
        shimmer=AmbientShimmerConfig(
            enabled=True,
            count=max(1, width * height // 180),
            amplitude=0.07,
            frequency=0.25,
            seed=17,
        ),
        light_sweep=LightSweepConfig(
            enabled=True, speed=2.4, width=7.0, intensity=0.16
        ),
    )
    return AnimationEngine(cells, config, charset=charset)


def main(argv: list[str] | None = None) -> int:
    parser = make_parser()
    arguments = parser.parse_args(argv)
    if arguments.width < 1:
        parser.error("--width must be a positive integer")
    if arguments.font_size < 1:
        parser.error("--font-size must be a positive integer")
    if arguments.speed <= 0:
        parser.error("--speed must be greater than zero")

    try:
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
        try:
            glyph_coverage = renderer.calibrate_glyph_coverage(converter.DEFAULT_CHARSET)
            guidance_worker = make_guidance_worker(disabled=arguments.no_ai_guidance)
            glyph_profiles = (
                renderer.calibrate_video_glyph_profiles()
                if guidance_worker is not None else None
            )
            char_aspect_ratio = converter.calculate_character_aspect_ratio(
                *renderer.cell_metrics
            )
            if guidance_worker is not None:
                print(
                    "Gemini scene guidance is enabled; sampled image/video frames "
                    "will be sent to Google. Use --no-ai-guidance to disable it.",
                    file=sys.stderr,
                    flush=True,
                )
            if arguments.image.suffix.lower() in {
                ".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".mpeg", ".mpg",
            }:
                from video_playback import VideoPlayback
                from video_source import VideoSource

                with VideoSource(arguments.image) as source:
                    performance = VideoPlayback(
                        source,
                        renderer,
                        output_width=arguments.width,
                        char_aspect_ratio=char_aspect_ratio,
                        glyph_coverage=glyph_coverage,
                        glyph_profiles=glyph_profiles,
                        speed=arguments.speed,
                        loop=arguments.loop,
                        guidance_worker=guidance_worker,
                    ).run()
            else:
                engine = _animation_engine(
                    arguments.image,
                    arguments.width,
                    char_aspect_ratio=char_aspect_ratio,
                    glyph_coverage=glyph_coverage,
                )
                frame_source = engine
                if guidance_worker is not None:
                    source_image = converter.load_image(arguments.image)
                    guidance_worker.submit(source_image, 0)
                    frame_source = GuidedImageFrameSource(
                        source_image,
                        engine,
                        guidance_worker,
                        output_width=arguments.width,
                        char_aspect_ratio=char_aspect_ratio,
                        glyph_coverage=glyph_coverage,
                        glyph_profiles=glyph_profiles or {},
                    )
                performance = RealtimePreview(frame_source, renderer, arguments.fps).run()
                if guidance_worker is not None and frame_source.last_error:
                    print(
                        f"AI scene analysis failed ({frame_source.last_error}); "
                        "continuing with the normal renderer.",
                        file=sys.stderr,
                    )
        finally:
            if "guidance_worker" in locals() and guidance_worker is not None:
                guidance_worker.close()
            renderer.close()
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError, ValueError) as error:
        parser.error(str(error))

    print(
        f"Preview ended after {performance.frames_rendered} frames: "
        f"{performance.actual_fps:.1f} FPS, "
        f"processing {getattr(performance, 'processing_ms', getattr(performance, 'generation_ms', 0)):.2f} ms, "
        f"rendering {performance.rendering_ms:.2f} ms, "
        f"{performance.dropped_frames} dropped frames."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
