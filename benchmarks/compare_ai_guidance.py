"""Render identical sources with baseline, enhanced, and guidance-directed cells.

By default a deterministic hand-labelled subject mask validates the adaptive
renderer without network access. Pass --live-gemini to request real model
guidance; that uploads one sampled frame to Gemini.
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

from PIL import Image, ImageChops, ImageDraw, ImageStat

import converter
from ai_guidance import GeminiGuidanceProvider
from cli_utils import VIDEO_SUFFIXES
from renderer import PygameRenderer, RendererConfig
from scene_guidance import SceneGuidance, parse_guidance
from video_analysis import VideoFrameAnalyzer
from video_source import VideoSource

DEFAULT_INPUTS = (
    ROOT / "samples/img1.jpg",
    ROOT / "samples/img2.jpg",
    ROOT / "samples/vid1.mp4",
    ROOT / "samples/vid3.mp4",
)


def _source_image(path: Path, frame_index: int) -> tuple[Image.Image, float | None]:
    if path.suffix.lower() not in VIDEO_SUFFIXES:
        return converter.load_image(path), None
    with VideoSource(path) as source:
        for frame in source:
            if frame.index == frame_index:
                return frame.image, frame.timestamp
    raise ValueError(f"Video ended before frame {frame_index}: {path}")


def _fixture_guidance(path: Path, size: tuple[int, int]) -> SceneGuidance:
    """Coarse hand-labelled subject masks; never presented as model output."""
    if path.name.lower() == "img2.jpg":
        polygon = [[60, 300], [980, 300], [990, 995], [100, 995]]
        category = "cat sample fixture"
    elif path.suffix.lower() in VIDEO_SUFFIXES:
        polygon = [[250, 20], [700, 20], [750, 990], [210, 990]]
        category = "video foreground fixture"
    else:
        polygon = [[50, 20], [950, 20], [970, 980], [30, 980]]
        category = "image subject fixture"
    return parse_guidance({"scene_label": "manual comparison fixture", "regions": [{
        "id": "fixture-subject",
        "category": category,
        "layer": "foreground",
        "polygon": polygon,
        "importance": 0.95,
        "detail_priority": 0.95,
        "suggested_scale": 0.8,
        "glyph_family": "directional",
        "confidence": 1.0,
    }]}, size)


def _render(cells, renderer: PygameRenderer) -> Image.Image:
    renderer.render_frame(SimpleNamespace(cells=cells))
    return Image.frombytes(
        "RGB", renderer._screen.get_size(),
        renderer._pygame.image.tobytes(renderer._screen, "RGB"),
    )


def _error(reference: Image.Image, output: Image.Image) -> float:
    return sum(ImageStat.Stat(ImageChops.difference(reference, output)).mean) / 3


def compare_one(
    path: Path,
    *,
    frame_index: int,
    output_root: Path,
    width: int,
    font_size: int,
    background: tuple[int, int, int],
    live_gemini: bool,
    provider: GeminiGuidanceProvider | None,
) -> dict[str, object]:
    image, timestamp = _source_image(path, frame_index)
    renderer = PygameRenderer(RendererConfig(
        resolution=(1280, 720), font_size=font_size, color_mode="truecolor",
        background_color=background,
    ))
    try:
        coverage = renderer.calibrate_glyph_coverage(converter.DEFAULT_CHARSET)
        profiles = renderer.calibrate_video_glyph_profiles()
        aspect = converter.calculate_character_aspect_ratio(*renderer.cell_metrics)
        grid_width, grid_height = converter.calculate_output_dimensions(
            image.width, image.height, width, aspect
        )
        render_size = (
            grid_width * renderer.cell_metrics[0],
            grid_height * renderer.cell_metrics[1],
        )
        renderer.resize_window(render_size)

        baseline_cells = converter.convert_image_to_cells(
            image, output_width=width, char_aspect_ratio=aspect,
            glyph_coverage=coverage,
        )
        enhanced_analyzer = VideoFrameAnalyzer(
            output_width=width, char_aspect_ratio=aspect,
            glyph_profiles=profiles, glyph_coverage=coverage,
            temporal_stability=False, color_reconstruction=True,
        )
        enhanced_cells = enhanced_analyzer.convert(image)
        if live_gemini:
            assert provider is not None
            guidance = provider.analyze(image)
        else:
            guidance = _fixture_guidance(path, image.size)
        guided_analyzer = VideoFrameAnalyzer(
            output_width=width, char_aspect_ratio=aspect,
            glyph_profiles=profiles, glyph_coverage=coverage,
            temporal_stability=False, color_reconstruction=True,
        )
        guided_analyzer.set_guidance(guidance)
        guided_cells = guided_analyzer.convert(image)
        guided_glyph_changes = sum(
            first.character != second.character
            for first_row, second_row in zip(enhanced_cells, guided_cells)
            for first, second in zip(first_row, second_row)
        )

        original = image.resize(render_size, Image.Resampling.LANCZOS)
        baseline = _render(baseline_cells, renderer)
        enhanced = _render(enhanced_cells, renderer)
        guided = _render(guided_cells, renderer)
        label_height = 28
        contact = Image.new("RGB", (render_size[0] * 4, render_size[1] + label_height), (22, 22, 22))
        draw = ImageDraw.Draw(contact)
        for index, (label, panel) in enumerate((
            ("Source", original), ("Existing", baseline),
            ("Enhanced", enhanced), ("Guidance", guided),
        )):
            contact.paste(panel, (index * render_size[0], label_height))
            draw.text((index * render_size[0] + 8, 7), label, fill=(240, 240, 240))

        slug = path.stem + (f"_frame{frame_index:04d}" if timestamp is not None else "")
        destination = output_root / slug
        destination.mkdir(parents=True, exist_ok=True)
        original.save(destination / "source.png")
        baseline.save(destination / "baseline.png")
        enhanced.save(destination / "enhanced.png")
        guided.save(destination / "ai_guided.png")
        contact.save(destination / "comparison.png")
        return {
            "input": str(path),
            "frame": frame_index if timestamp is not None else None,
            "timestamp": timestamp,
            "grid": [grid_width, grid_height],
            "guidance_source": "gemini" if live_gemini else "manual-fixture",
            "regions": len(guidance.regions),
            "guided_glyph_changes_vs_enhanced": guided_glyph_changes,
            "mean_absolute_rgb_error": {
                "existing": round(_error(original, baseline), 3),
                "enhanced": round(_error(original, enhanced), 3),
                "guided": round(_error(original, guided), 3),
            },
            "comparison": str(destination / "comparison.png"),
        }
    finally:
        renderer.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "inputs", nargs="*", type=Path,
        help=(
            "Input images or videos (default: existing files from samples/img1.jpg, "
            "samples/img2.jpg, samples/vid1.mp4, samples/vid3.mp4)"
        ),
    )
    parser.add_argument("--frame", type=int, default=30, help="Decoded video frame index")
    parser.add_argument("--width", type=int, default=80)
    parser.add_argument("--font-size", type=int, default=16)
    parser.add_argument("--background", type=int, nargs=3, default=(0, 0, 0))
    parser.add_argument(
        "--output", type=Path, default=ROOT / "output/ai_assisted_adaptive_run",
        help="Directory for comparison images and metrics (default: output/ai_assisted_adaptive_run)",
    )
    parser.add_argument(
        "--live-gemini", action="store_true",
        help="Send each selected source frame to Gemini for real model guidance",
    )
    args = parser.parse_args(argv)
    if args.frame < 0 or args.width < 1 or args.font_size < 1:
        parser.error("frame must be nonnegative; width and font size must be positive")
    if args.live_gemini and not os.environ.get("GEMINI_API_KEY"):
        parser.error("--live-gemini requires GEMINI_API_KEY")
    inputs = list(args.inputs)
    if not inputs:
        for candidate in DEFAULT_INPUTS:
            if candidate.is_file():
                inputs.append(candidate)
            else:
                print(f"Skipping missing default input: {candidate}", file=sys.stderr)
        if not inputs:
            parser.error("no default sample inputs found; pass input paths explicitly")
    else:
        missing = [path for path in inputs if not path.is_file()]
        if missing:
            parser.error(f"input not found: {missing[0]}")
    provider = GeminiGuidanceProvider(os.environ["GEMINI_API_KEY"]) if args.live_gemini else None
    results = []
    try:
        for path in inputs:
            results.append(compare_one(
                path, frame_index=args.frame, output_root=args.output,
                width=args.width, font_size=args.font_size,
                background=tuple(args.background),
                live_gemini=args.live_gemini, provider=provider,
            ))
    except (OSError, RuntimeError, ValueError) as error:
        parser.error(str(error))
    args.output.mkdir(parents=True, exist_ok=True)
    report_path = args.output / "metrics.json"
    import json
    report_path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(results, indent=2))
    print(f"Saved visual comparisons and metrics to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
