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
    density_order_from_coverage,
)
from cli_utils import VIDEO_SUFFIXES, parse_resolution as _resolution, parse_rgb as _rgb
from renderer import PygameRenderer, RealtimePreview, RendererConfig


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
    density_order = None
    if glyph_coverage is not None and isinstance(glyph_coverage, Mapping):
        try:
            density_order = density_order_from_coverage(charset, glyph_coverage)
        except (TypeError, ValueError):
            # Mismatched calibration data should not break legacy previews;
            # the converter validates coverage itself when it applies it.
            density_order = None
    return AnimationEngine(
        cells, config, charset=charset, density_order=density_order
    )


build_animation_engine = _animation_engine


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
            if arguments.image.suffix.lower() in VIDEO_SUFFIXES:
                from video_playback import VideoPlayback
                from video_source import VideoSource

                with VideoSource(arguments.image) as source:
                    performance = VideoPlayback(
                        source,
                        renderer,
                        output_width=arguments.width,
                        char_aspect_ratio=char_aspect_ratio,
                        glyph_coverage=glyph_coverage,
                        glyph_profiles=None,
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
                        glyph_profiles={},
                    )
                    del source_image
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
