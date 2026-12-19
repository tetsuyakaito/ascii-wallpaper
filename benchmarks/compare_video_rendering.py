"""Render a decoded source frame with baseline and Living-ASCII modes.

Example: python benchmarks/compare_video_rendering.py samples/vid1.mp4 --frame 30
Outputs source, baseline, enhanced, and contact-sheet PNGs under output/.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import os
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

from PIL import Image, ImageChops, ImageStat

import converter
from renderer import PygameRenderer, RendererConfig
from video_analysis import VideoFrameAnalyzer
from video_source import VideoSource


def _render(image: Image.Image, args, *, enhanced: bool) -> tuple[Image.Image, tuple[int, int], tuple[int, int]]:
    renderer = PygameRenderer(RendererConfig(
        resolution=(1280, 720), font_size=args.font_size,
        font_path=args.font_path, color_mode=args.color_mode,
        background_color=args.background,
    ))
    try:
        coverage = renderer.calibrate_glyph_coverage(converter.DEFAULT_CHARSET)
        aspect = converter.calculate_character_aspect_ratio(*renderer.cell_metrics)
        width, height = converter.calculate_output_dimensions(
            image.width, image.height, args.width, aspect
        )
        cell_resolution = (width * renderer.cell_metrics[0], height * renderer.cell_metrics[1])
        renderer.resize_window(cell_resolution)
        if enhanced:
            cells = VideoFrameAnalyzer(
                output_width=args.width,
                char_aspect_ratio=aspect,
                glyph_profiles=renderer.calibrate_video_glyph_profiles(),
                glyph_coverage=coverage,
                temporal_stability=False,
                color_reconstruction=True,
            ).convert(image)
        else:
            cells = converter.convert_image_to_cells(
                image, output_width=args.width, char_aspect_ratio=aspect,
                glyph_coverage=coverage,
            )
        renderer.render_frame(SimpleNamespace(cells=cells))
        rendered = Image.frombytes(
            "RGB", renderer._screen.get_size(), renderer._pygame.image.tobytes(renderer._screen, "RGB")
        )
        return rendered, cell_resolution, (width, height)
    finally:
        renderer.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--frame", type=int, default=30)
    parser.add_argument("--width", type=int, default=80)
    parser.add_argument("--font-size", type=int, default=16)
    parser.add_argument("--font-path", type=Path)
    parser.add_argument("--color-mode", choices=("truecolor", "256color", "monochrome"), default="truecolor")
    parser.add_argument("--background", type=int, nargs=3, default=(0, 0, 0))
    parser.add_argument(
        "--output", type=Path, default=ROOT / "output/living_ascii_video_run",
        help="Directory for comparison images (default: output/living_ascii_video_run)",
    )
    args = parser.parse_args()
    if args.frame < 0 or args.width < 1 or args.font_size < 1:
        parser.error("frame must be nonnegative; width and font size must be positive")
    if not args.video.is_file():
        parser.error(f"video not found: {args.video}")
    args.output.mkdir(parents=True, exist_ok=True)
    with VideoSource(args.video) as source:
        frame = None
        for decoded in source:
            if decoded.index == args.frame:
                frame = decoded
                break
    if frame is None:
        parser.error(f"video ended before frame {args.frame}")
    baseline, size, grid = _render(frame.image, args, enhanced=False)
    enhanced, _, _ = _render(frame.image, args, enhanced=True)
    source_image = frame.image.resize(size, Image.Resampling.LANCZOS)
    source_image.save(args.output / "source.png")
    baseline.save(args.output / "baseline.png")
    enhanced.save(args.output / "living_ascii.png")
    contact = Image.new("RGB", (size[0] * 3, size[1]), (24, 24, 24))
    contact.paste(source_image, (0, 0))
    contact.paste(baseline, (size[0], 0))
    contact.paste(enhanced, (size[0] * 2, 0))
    contact.save(args.output / "comparison.png")
    baseline_error = sum(ImageStat.Stat(ImageChops.difference(source_image, baseline)).mean) / 3
    enhanced_error = sum(ImageStat.Stat(ImageChops.difference(source_image, enhanced)).mean) / 3
    print(f"Frame {frame.index} at {frame.timestamp:.6f}s, grid {grid[0]}×{grid[1]} rendered to {size[0]}×{size[1]}")
    print(f"Mean absolute RGB error: baseline {baseline_error:.3f}; Living-ASCII {enhanced_error:.3f}")
    print(f"Saved comparison assets to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
