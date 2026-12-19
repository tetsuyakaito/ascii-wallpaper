"""Create a small animated GIF preview from an image and the ASCII engine."""

from __future__ import annotations

import argparse
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

import converter
from animation import (
    AmbientShimmerConfig,
    AnimationConfig,
    AnimationEngine,
    GlyphWaveConfig,
    LightSweepConfig,
    ParticleConfig,
    RectRegion,
)


def frame_to_image(
    frame,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    cell_width: int,
    cell_height: int,
    vertical_offset: int,
) -> Image.Image:
    """Rasterize an animation frame for a GIF preview using Pillow text drawing."""
    image = Image.new(
        "RGB", (frame.width * cell_width, frame.height * cell_height), (0, 0, 0)
    )
    draw = ImageDraw.Draw(image)
    for y, row in enumerate(frame.cells):
        for x, cell in enumerate(row):
            if cell.character != " ":
                draw.text(
                    (x * cell_width, y * cell_height + vertical_offset),
                    cell.character,
                    font=font,
                    fill=(cell.red, cell.green, cell.blue),
                )
    return image


def make_preview(
    image_path: Path,
    output_path: Path,
    output_width: int = 80,
    frame_count: int = 24,
    fps: int = 12,
) -> None:
    """Convert once, generate time-sampled frames, and write an animated GIF."""
    cells = converter.convert_to_cells(image_path, output_width=output_width)
    height = len(cells)
    width = len(cells[0])
    config = AnimationConfig(
        strength=0.7,
        wave=GlyphWaveConfig(
            enabled=True, speed=3.0, amplitude=0.8, wavelength=24.0, direction="diagonal"
        ),
        shimmer=AmbientShimmerConfig(
            enabled=True,
            count=max(1, width * height // 80),
            amplitude=0.12,
            frequency=0.35,
            seed=17,
        ),
        particles=ParticleConfig(
            enabled=True,
            count=6,
            speed=4.0,
            lifetime=3.0,
            seed=8,
            region=RectRegion(0, 0, width, height),
        ),
        light_sweep=LightSweepConfig(
            enabled=True, speed=7.0, width=10.0, intensity=0.25
        ),
        protected_regions=(RectRegion(0, 0, min(4, width), min(2, height)),),
    )
    engine = AnimationEngine(cells, config)

    font = ImageFont.load_default(size=14)
    text_width = max(font.getlength(character) for character in converter.DEFAULT_CHARSET)
    bounds = font.getbbox("Mg")
    cell_width = max(1, math.ceil(text_width))
    cell_height = max(1, bounds[3] - bounds[1])
    vertical_offset = -bounds[1]

    frames = [
        frame_to_image(
            engine.generate_frame(index / fps),
            font,
            cell_width,
            cell_height,
            vertical_offset,
        )
        for index in range(frame_count)
    ]
    if not frames:
        raise ValueError("At least one GIF frame is required.")
    duration_ms = max(1, round(1000 / fps))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    frames[0].save(
        output_path,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=duration_ms,
        loop=0,
        optimize=False,
    )
    print(f"Saved {frame_count} preview frames to {output_path}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "image", nargs="?", type=Path, default=Path("samples/img1.jpg"),
        help="Input still image (default: samples/img1.jpg)",
    )
    parser.add_argument(
        "--output", type=Path, default=Path("output/animation_preview.gif"),
        help="GIF destination (default: output/animation_preview.gif)",
    )
    parser.add_argument("--width", type=int, default=80, help="ASCII output width")
    parser.add_argument("--frames", type=int, default=24, help="Number of preview frames")
    parser.add_argument("--fps", type=int, default=12, help="GIF playback frame rate")
    arguments = parser.parse_args()
    if arguments.width < 1 or arguments.frames < 1 or arguments.fps < 1:
        parser.error("width, frames, and fps must be positive integers")
    try:
        make_preview(
            arguments.image,
            arguments.output,
            arguments.width,
            arguments.frames,
            arguments.fps,
        )
    except (OSError, ValueError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
