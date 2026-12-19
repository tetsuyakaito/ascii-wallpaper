"""Render a reproducible 80-column vs automatic-FHD image comparison.

Examples:
    python benchmarks/compare_wallpaper_quality.py samples/img2.jpg
    python benchmarks/compare_wallpaper_quality.py samples/img2.jpg --quality detailed
    python benchmarks/compare_wallpaper_quality.py samples/img2.jpg --quality balanced --glyph-only
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from PIL import Image, ImageChops, ImageDraw, ImageStat

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import converter
from preview import build_animation_engine
from render_presets import QUALITY_CHOICES, resolve_quality
from renderer import PygameRenderer, RendererConfig, rgb_to_xterm256
from wallpaper_quality import calculate_wallpaper_grid


def _contained(image: Image.Image, size: tuple[int, int]) -> Image.Image:
    output = Image.new("RGB", size, (0, 0, 0))
    fitted = image.convert("RGB")
    fitted.thumbnail(size, Image.Resampling.LANCZOS)
    output.paste(fitted, ((size[0] - fitted.width) // 2, (size[1] - fitted.height) // 2))
    return output


def _render(renderer: PygameRenderer, engine, size: tuple[int, int]) -> Image.Image:
    renderer.resize_window(size)
    raw, width, height = renderer.render_frame_rgb(engine.generate_frame(0.0))
    return Image.frombytes("RGB", (width, height), raw)


def _mae(first: Image.Image, second: Image.Image) -> float:
    return sum(ImageStat.Stat(ImageChops.difference(first, second)).mean) / 3


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path, nargs="?", default=ROOT / "samples/img2.jpg")
    parser.add_argument("--resolution", default="1920x1080")
    parser.add_argument("--font-size", type=int, default=16)
    parser.add_argument("--font-path", type=Path)
    parser.add_argument(
        "--quality", choices=QUALITY_CHOICES, default=None,
        help="Render preset for the automatic render (default: detailed for stills)",
    )
    parser.add_argument(
        "--graphics-glyphs", action="store_true",
        help="Use the opt-in Unicode block/Braille palette for the automatic render.",
    )
    parser.add_argument(
        "--glyph-only", action="store_true",
        help="Disable per-cell background fill in the automatic render",
    )
    parser.add_argument(
        "--output", type=Path, default=ROOT / "output/wallpaper_1080p_quality_run",
        help="Directory for comparison outputs (default: output/wallpaper_1080p_quality_run)",
    )
    args = parser.parse_args()
    try:
        width, height = (int(value) for value in args.resolution.lower().split("x", 1))
    except (ValueError, TypeError):
        parser.error("--resolution must use WIDTHxHEIGHT")
    if width < 1 or height < 1 or args.font_size < 1:
        parser.error("resolution and font size must be positive")
    if not args.image.is_file():
        parser.error(f"image not found: {args.image}")
    preset = resolve_quality(
        args.quality, is_video=False, glyph_only=args.glyph_only,
        graphics_glyphs=args.graphics_glyphs,
    )
    source = converter.load_image(args.image)
    output = args.output.resolve()
    original_name = f"original_image{args.image.suffix.lower() or '.img'}"
    names = (
        original_name, "original_fhd_panel.png", "previous_80_ascii.png",
        "updated_auto_fhd_ascii.png", "side_by_side.png", "comparison_metrics.txt",
    )
    existing = [output / name for name in names if (output / name).exists()]
    if existing:
        parser.error(f"refusing to overwrite existing comparison file: {existing[0]}")
    output.mkdir(parents=True, exist_ok=True)

    renderer = PygameRenderer(RendererConfig(
        resolution=(width, height), font_size=args.font_size,
        font_path=args.font_path, color_mode="truecolor", background_color=(0, 0, 0),
    ))
    try:
        atlas = renderer.calibrate_glyph_atlas(preset.charset)
        aspect = converter.calculate_character_aspect_ratio(*renderer.cell_metrics)
        automatic_width, automatic_rows = calculate_wallpaper_grid(
            source.size, (width, height), renderer.cell_metrics
        )
        previous = build_animation_engine(
            args.image, 80, char_aspect_ratio=aspect,
            glyph_coverage=renderer.calibrate_glyph_coverage(converter.DEFAULT_CHARSET),
        )
        updated = build_animation_engine(
            args.image, automatic_width, char_aspect_ratio=aspect,
            glyph_coverage=atlas.coverage, charset=atlas.charset,
            glyph_atlas=atlas, source_image=source,
            background_color=(0, 0, 0), color_mode="truecolor",
            quantize_rgb=rgb_to_xterm256, render_preset=preset,
        )
        original_panel = _contained(source, (width, height))
        previous_panel = _render(renderer, previous, (width, height))
        updated_panel = _render(renderer, updated, (width, height))

        import shutil

        shutil.copyfile(args.image, output / original_name)
        original_panel.save(output / "original_fhd_panel.png")
        previous_panel.save(output / "previous_80_ascii.png")
        updated_panel.save(output / "updated_auto_fhd_ascii.png")

        background = "background fill on" if preset.background_fill else "glyph-only"
        labels = (
            "Original source",
            "Previous: 80 columns (legacy ASCII)",
            f"Updated: {automatic_width}×{automatic_rows} cells, "
            f"{preset.name} ({preset.glyph_set}, {background})",
        )
        panels = (original_panel, previous_panel, updated_panel)
        comparison = Image.new("RGB", (width * len(panels), height + 40), (24, 24, 24))
        draw = ImageDraw.Draw(comparison)
        for index, (panel, label) in enumerate(zip(panels, labels)):
            x = index * width
            draw.text((x + 12, 12), label, fill=(240, 240, 240))
            comparison.paste(panel, (x, 40))
        comparison.save(output / "side_by_side.png")

        reference = _contained(source, (width, height))
        previous_mae = _mae(reference, previous_panel)
        updated_mae = _mae(reference, updated_panel)
        report = (
            f"Input: {args.image}\nSource dimensions: {source.width}×{source.height}\n"
            f"Display: {width}×{height}\nFont: {renderer.font_path} at {args.font_size}px; "
            f"cell {renderer.cell_metrics[0]}×{renderer.cell_metrics[1]}px\n"
            f"Render quality: {preset.name} ({preset.glyph_set}); "
            f"background fill: {'on' if preset.background_fill else 'off'}\n"
            f"Atlas candidates: {len(atlas.entries)}\nPrevious grid: 80×{previous.height}\n"
            f"Updated grid: {automatic_width}×{automatic_rows}\n"
            f"Mean absolute RGB error vs contained source: previous={previous_mae:.2f}, "
            f"updated={updated_mae:.2f}\n"
        )
        (output / "comparison_metrics.txt").write_text(report, encoding="utf-8")
        print(report, end="")
        print(f"Saved visual comparison to {output}")
    finally:
        renderer.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
