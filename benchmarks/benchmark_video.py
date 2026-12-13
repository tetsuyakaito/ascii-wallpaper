"""Measure incremental video decode and ASCII video playback performance.

Example: python benchmarks/benchmark_video.py samples/vid1.mp4 --width 120
The benchmark never writes rendered frames to disk.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path
import statistics
import sys
import time
import tracemalloc

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import converter
from renderer import PygameRenderer, RendererConfig
from video_playback import VideoPlayback
from video_source import VideoSource


def benchmark(path: Path, width: int, frames: int, font_size: int) -> dict[str, object]:
    decode_samples: list[float] = []
    tracemalloc.start()
    with VideoSource(path) as source:
        metadata = source.metadata
        iterator = iter(source)
        images = []
        for _ in range(frames):
            start = time.perf_counter()
            try:
                frame = next(iterator)
            except StopIteration:
                break
            decode_samples.append(time.perf_counter() - start)
            # Bound memory to a tiny sample for conversion-only timing.
            if len(images) < 3:
                images.append(frame.image)
        conversion_samples = []
        for image in images:
            start = time.perf_counter()
            converter.convert_image_to_cells(image, output_width=width)
            conversion_samples.append(time.perf_counter() - start)

    os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
    renderer = PygameRenderer(RendererConfig(
        resolution=(960, 540), font_size=font_size, color_mode="truecolor"
    ))
    coverage = renderer.calibrate_glyph_coverage(converter.DEFAULT_CHARSET)
    aspect = converter.calculate_character_aspect_ratio(*renderer.cell_metrics)
    tracemalloc.reset_peak()
    started = time.perf_counter()
    try:
        with VideoSource(path) as source:
            stats = VideoPlayback(
                source, renderer, output_width=width, char_aspect_ratio=aspect,
                glyph_coverage=coverage, speed=1.0, loop=True,
            ).run(max_frames=frames)
    finally:
        renderer.close()
    total_seconds = time.perf_counter() - started
    _, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return {
        "file": str(path), "input_width": metadata.width, "input_height": metadata.height,
        "frame_rate": metadata.frame_rate, "duration_seconds": metadata.duration,
        "ascii_width": width, "frames": stats.frames_rendered,
        "decode_ms_mean": statistics.mean(decode_samples) * 1000 if decode_samples else 0,
        "conversion_ms_mean": statistics.mean(conversion_samples) * 1000 if conversion_samples else 0,
        "render_ms_mean": stats.rendering_ms,
        "processing_ms_mean": stats.processing_ms,
        "total_seconds": total_seconds,
        "achieved_fps": stats.actual_fps,
        "dropped_frames": stats.dropped_frames,
        "playback_latency_ms_mean": stats.playback_latency_ms,
        "tracemalloc_peak_mib": peak_bytes / (1024 * 1024),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path, nargs="?", default=ROOT / "samples/vid1.mp4")
    parser.add_argument("--width", type=int, default=120)
    parser.add_argument("--frames", type=int, default=120)
    parser.add_argument("--font-size", type=int, default=16)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--csv", type=Path)
    args = parser.parse_args()
    if args.width < 1 or args.frames < 1 or args.font_size < 1:
        parser.error("width, frames, and font size must be positive")
    if not args.video.is_file():
        parser.error(f"video not found: {args.video}")
    result = benchmark(args.video, args.width, args.frames, args.font_size)
    print("ASCII VIDEO BENCHMARK")
    print(f"Input: {result['input_width']} × {result['input_height']} ({result['file']})")
    print(f"Output width: {result['ascii_width']} | Frames: {result['frames']}")
    for key, label in (
        ("decode_ms_mean", "Mean decode"), ("conversion_ms_mean", "Mean conversion"),
        ("render_ms_mean", "Mean rendering"), ("processing_ms_mean", "Mean conversion + rendering"),
        ("playback_latency_ms_mean", "Mean playback latency"),
    ):
        print(f"{label}: {result[key]:.3f} ms")
    print(f"Total: {result['total_seconds']:.3f} s | Achieved: {result['achieved_fps']:.2f} FPS")
    print(f"Dropped: {result['dropped_frames']} | Python traced peak: {result['tracemalloc_peak_mib']:.2f} MiB")
    if args.json:
        args.json.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    if args.csv:
        with args.csv.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=result.keys())
            writer.writeheader()
            writer.writerow(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
