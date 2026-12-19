"""Measure legacy, enhanced, and automatic native-FHD ASCII video paths.

Example: python benchmarks/benchmark_wallpaper_video_fhd.py samples/vid1.mp4 --frames 30
"""

from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import converter
from render_presets import QUALITY_CHOICES, resolve_quality
from renderer import PygameRenderer, RendererConfig, rgb_to_xterm256
from video_playback import VideoPlayback
from video_source import VideoSource
from video_analysis import VideoFrameAnalyzer
from wallpaper_quality import calculate_wallpaper_grid


RESOLUTION = (1920, 1080)


def _run_mode(
    video: Path,
    mode: str,
    frames: int,
    font_size: int,
    font_path: Path | None,
    quality: str | None,
    glyph_only: bool,
    graphics_glyphs: bool = False,
) -> dict[str, object]:
    os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
    os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
    renderer = PygameRenderer(RendererConfig(
        resolution=RESOLUTION, font_size=font_size, font_path=font_path,
        color_mode="truecolor", background_color=(0, 0, 0),
    ))
    # The renderer uses the same font rasterization and cell loop as wallpaper
    # mode, while a real-size offscreen target avoids dependence on the test host.
    renderer._window_size = RESOLUTION
    renderer._screen = renderer._pygame.Surface(RESOLUTION)
    cell_metrics = renderer.cell_metrics
    aspect = converter.calculate_character_aspect_ratio(*cell_metrics)
    use_atlas = mode == "automatic-fhd-atlas"
    preset = resolve_quality(
        quality, is_video=True, glyph_only=glyph_only, graphics_glyphs=graphics_glyphs,
    )
    # The legacy and enhanced 80-column modes stay on their historical
    # converter/renderer path; presets describe the atlas matcher.
    active_preset = preset if use_atlas else None
    atlas = renderer.calibrate_glyph_atlas(preset.charset) if use_atlas else None
    profiles = renderer.calibrate_video_glyph_profiles() if mode != "legacy-80" else {}
    with VideoSource(video) as metadata_source:
        source_size = (metadata_source.metadata.width, metadata_source.metadata.height)
        width = (
            calculate_wallpaper_grid(source_size, RESOLUTION, cell_metrics)[0]
            if use_atlas else 80
        )
    coverage = atlas.coverage if atlas is not None else renderer.calibrate_glyph_coverage(
        converter.DEFAULT_CHARSET
    )

    # Warm up the decoder, optional flow backend, NumPy kernels, and cached
    # atlas masks before timing repeated playback frames.
    with VideoSource(video) as warmup_source:
        warmup_frame = next(warmup_source, None)
        if warmup_frame is not None:
            warmup = VideoFrameAnalyzer(
                output_width=width,
                char_aspect_ratio=aspect,
                glyph_profiles=profiles,
                glyph_coverage=coverage,
                temporal_stability=mode != "legacy-80",
                directional_rendering=mode != "legacy-80",
                color_reconstruction=mode != "legacy-80",
                glyph_atlas=atlas,
                render_preset=active_preset,
                background_color=(0, 0, 0),
                color_mode="truecolor",
                quantize_rgb=rgb_to_xterm256,
            )
            warmup.convert(warmup_frame.image)

    cpu_start = time.process_time()
    wall_start = time.perf_counter()
    try:
        with VideoSource(video) as source:
            stats = VideoPlayback(
                source,
                renderer,
                output_width=width,
                char_aspect_ratio=aspect,
                glyph_coverage=coverage,
                glyph_profiles=profiles,
                temporal_stability=mode != "legacy-80",
                directional_rendering=mode != "legacy-80",
                color_reconstruction=mode != "legacy-80",
                glyph_atlas=atlas,
                render_preset=active_preset,
                background_color=(0, 0, 0),
                color_mode="truecolor",
                quantize_rgb=rgb_to_xterm256,
            ).run(max_frames=frames)
    finally:
        wall_seconds = time.perf_counter() - wall_start
        cpu_seconds = time.process_time() - cpu_start
        renderer.close()

    rss_bytes = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform != "darwin":
        rss_bytes *= 1024
    return {
        "mode": mode,
        "source_width": source_size[0],
        "source_height": source_size[1],
        "display_width": RESOLUTION[0],
        "display_height": RESOLUTION[1],
        "font_cell_width": cell_metrics[0],
        "font_cell_height": cell_metrics[1],
        "ascii_width": width,
        "ascii_height": converter.calculate_output_dimensions(
            source_size[0], source_size[1], width, aspect
        )[1],
        "frames_rendered": stats.frames_rendered,
        "actual_fps": stats.actual_fps,
        "dropped_frames": stats.dropped_frames,
        "decode_ms_mean": stats.decoding_ms,
        "conversion_ms_mean": stats.conversion_ms,
        "direction_analysis_ms_mean": stats.direction_analysis_ms,
        "optical_flow_ms_mean": stats.optical_flow_ms,
        "glyph_matching_ms_mean": stats.glyph_matching_ms,
        "color_reconstruction_ms_mean": stats.color_reconstruction_ms,
        "render_ms_mean": stats.rendering_ms,
        "end_to_end_processing_ms_mean": stats.processing_ms,
        "playback_latency_ms_mean": stats.playback_latency_ms,
        "wall_seconds": wall_seconds,
        "cpu_percent_of_one_core": 100 * cpu_seconds / max(wall_seconds, 1e-9),
        "peak_rss_mib": rss_bytes / (1024 * 1024),
        "numpy_available": _numpy_available(),
        "render_preset": None if active_preset is None else active_preset.name,
        "glyph_set": None if active_preset is None else active_preset.glyph_set,
        "background_fill": (
            None if active_preset is None else active_preset.background_fill
        ),
        "gpu_metrics": "not sampled; use nvidia-smi concurrently if needed",
    }


def _numpy_available() -> bool:
    try:
        import numpy  # noqa: F401
        return True
    except ImportError:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path, nargs="?", default=ROOT / "samples/vid1.mp4")
    parser.add_argument("--frames", type=int, default=30)
    parser.add_argument("--font-size", type=int, default=16)
    parser.add_argument("--font-path", type=Path)
    parser.add_argument(
        "--quality", choices=QUALITY_CHOICES, default=None,
        help=(
            "Render preset for the automatic atlas mode (default: balanced "
            "for video); legacy/enhanced 80-column modes are unchanged"
        ),
    )
    parser.add_argument(
        "--graphics-glyphs", action="store_true",
        help="Use the opt-in Unicode block/Braille palette in automatic atlas mode.",
    )
    parser.add_argument(
        "--glyph-only", action="store_true",
        help="Disable per-cell background fill in the automatic atlas mode",
    )
    parser.add_argument("--json", type=Path)
    parser.add_argument("--csv", type=Path)
    parser.add_argument("--_internal-mode", choices=(
        "legacy-80", "living-enhanced-80", "automatic-fhd-atlas",
    ), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.frames < 1 or args.font_size < 1:
        parser.error("--frames and --font-size must be positive")
    if not args.video.is_file():
        parser.error(f"video not found: {args.video}")

    if args._internal_mode:
        result = _run_mode(
            args.video, args._internal_mode, args.frames, args.font_size,
            args.font_path, args.quality, args.glyph_only, args.graphics_glyphs,
        )
        print(json.dumps(result))
        return 0

    results = []
    for mode in ("legacy-80", "living-enhanced-80", "automatic-fhd-atlas"):
        command = [
            sys.executable, str(Path(__file__).resolve()), str(args.video),
            "--frames", str(args.frames), "--font-size", str(args.font_size),
            "--_internal-mode", mode,
        ]
        if args.font_path is not None:
            command.extend(("--font-path", str(args.font_path)))
        if args.quality is not None:
            command.extend(("--quality", args.quality))
        if args.glyph_only:
            command.append("--glyph-only")
        if args.graphics_glyphs:
            command.append("--graphics-glyphs")
        completed = subprocess.run(command, check=True, text=True, capture_output=True)
        for warning in completed.stderr.splitlines():
            print(warning, file=sys.stderr)
        last_line = next(line for line in reversed(completed.stdout.splitlines()) if line.strip())
        results.append(json.loads(last_line))
    print("ASCII WALLPAPER VIDEO BENCHMARK — 1920×1080")
    print(f"Video: {args.video}; frames requested per mode: {args.frames}")
    for result in results:
        preset_note = (
            f" | preset: {result['render_preset']} ({result['glyph_set']}), "
            f"background fill: {result['background_fill']}"
            if result["render_preset"] is not None else ""
        )
        print(
            f"\nMode: {result['mode']} | grid: "
            f"{result['ascii_width']}×{result['ascii_height']}{preset_note}"
        )
        for key, label in (
            ("actual_fps", "Actual FPS"), ("dropped_frames", "Dropped frames"),
            ("decode_ms_mean", "Decode (ms)"),
            ("conversion_ms_mean", "Conversion incl. glyph matching (ms)"),
            ("direction_analysis_ms_mean", "Direction analysis (ms)"),
            ("optical_flow_ms_mean", "Optical flow (ms)"),
            ("glyph_matching_ms_mean", "Glyph matching (ms)"),
            ("color_reconstruction_ms_mean", "Color reconstruction (ms)"),
            ("render_ms_mean", "Rendering (ms)"),
            ("end_to_end_processing_ms_mean", "End-to-end processing (ms)"),
            ("playback_latency_ms_mean", "Playback latency (ms)"),
            ("cpu_percent_of_one_core", "CPU use (% of one core)"),
            ("peak_rss_mib", "Peak RSS (MiB)"),
        ):
            print(f"{label}: {result[key]}")
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(results, indent=2), encoding="utf-8")
    if args.csv:
        args.csv.parent.mkdir(parents=True, exist_ok=True)
        with args.csv.open("w", newline="", encoding="utf-8") as output:
            writer = csv.DictWriter(output, fieldnames=list(results[0]))
            writer.writeheader()
            writer.writerows(results)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
