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
import resource
import statistics
import sys
import time
import tracemalloc
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import converter
from renderer import PygameRenderer, RendererConfig
from video_playback import VideoPlayback
from video_source import VideoSource


def benchmark_mode(path: Path, width: int, frames: int, font_size: int, *, living: bool) -> tuple[object, float, int, float]:
    renderer = PygameRenderer(RendererConfig(
        resolution=(960, 540), font_size=font_size, color_mode="truecolor"
    ))
    coverage = renderer.calibrate_glyph_coverage(converter.DEFAULT_CHARSET)
    profiles = renderer.calibrate_video_glyph_profiles() if living else {}
    aspect = converter.calculate_character_aspect_ratio(*renderer.cell_metrics)
    cpu_start = time.process_time()
    wall_start = time.perf_counter()
    try:
        with VideoSource(path) as source:
            stats = VideoPlayback(
                source, renderer, output_width=width, char_aspect_ratio=aspect,
                glyph_coverage=coverage, glyph_profiles=profiles,
                directional_rendering=living, temporal_stability=living,
                color_reconstruction=living,
                loop=True,
            ).run(max_frames=frames)
    finally:
        renderer.close()
    wall_seconds = time.perf_counter() - wall_start
    cpu_percent = 100.0 * (time.process_time() - cpu_start) / max(wall_seconds, 1e-9)
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform != "darwin":
        rss *= 1024
    return stats, cpu_percent, int(rss), wall_seconds


def _gpu_utilization() -> float | None:
    command = shutil.which("nvidia-smi")
    if command is None:
        return None
    try:
        output = subprocess.check_output(
            [command, "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
            text=True, timeout=2,
        )
        values = [float(line) for line in output.splitlines() if line.strip()]
        return statistics.mean(values) if values else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def benchmark(path: Path, width: int, frames: int, font_size: int) -> dict[str, object]:
    decode_samples: list[float] = []
    conversion_samples: list[float] = []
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
    os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
    calibration_renderer = PygameRenderer(RendererConfig(
        resolution=(960, 540), font_size=font_size, color_mode="truecolor"
    ))
    calibration = calibration_renderer.calibrate_glyph_coverage(converter.DEFAULT_CHARSET)
    aspect = converter.calculate_character_aspect_ratio(*calibration_renderer.cell_metrics)
    calibration_renderer.close()
    for image in images:
        start = time.perf_counter()
        converter.convert_image_to_cells(
            image, output_width=width, char_aspect_ratio=aspect,
            glyph_coverage=calibration,
        )
        conversion_samples.append(time.perf_counter() - start)
    gpu_before = _gpu_utilization()
    baseline, baseline_cpu, _, baseline_seconds = benchmark_mode(path, width, frames, font_size, living=False)
    enhanced, cpu_percent, rss_bytes, enhanced_seconds = benchmark_mode(path, width, frames, font_size, living=True)
    gpu_after = _gpu_utilization()
    tracemalloc.start()
    memory_frames = min(frames, 8)
    memory_stats, _, _, _ = benchmark_mode(path, width, memory_frames, font_size, living=True)
    _, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return {
        "file": str(path), "input_width": metadata.width, "input_height": metadata.height,
        "frame_rate": metadata.frame_rate, "duration_seconds": metadata.duration,
        "ascii_width": width, "frames": enhanced.frames_rendered,
        "decode_ms_mean": statistics.mean(decode_samples) * 1000 if decode_samples else 0,
        "conversion_ms_mean": statistics.mean(conversion_samples) * 1000 if conversion_samples else 0,
        "direction_analysis_ms_mean": enhanced.direction_analysis_ms,
        "optical_flow_ms_mean": enhanced.optical_flow_ms,
        "render_ms_mean": enhanced.rendering_ms,
        "processing_ms_mean": enhanced.processing_ms,
        "baseline_fps": baseline.actual_fps,
        "baseline_dropped_frames": baseline.dropped_frames,
        "baseline_latency_ms_mean": baseline.playback_latency_ms,
        "baseline_cpu_percent": baseline_cpu,
        "baseline_seconds": baseline_seconds,
        "enhanced_seconds": enhanced_seconds,
        "achieved_fps": enhanced.actual_fps,
        "dropped_frames": enhanced.dropped_frames,
        "playback_latency_ms_mean": enhanced.playback_latency_ms,
        "cpu_percent": cpu_percent,
        "peak_rss_mib": rss_bytes / (1024 * 1024),
        "gpu_utilization_percent": (gpu_before + gpu_after) / 2 if gpu_before is not None and gpu_after is not None else None,
        "tracemalloc_peak_mib": peak_bytes / (1024 * 1024),
        "memory_sample_frames": memory_stats.frames_rendered,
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
        ("decode_ms_mean", "Mean decode"), ("conversion_ms_mean", "Isolated conversion"),
        ("direction_analysis_ms_mean", "Direction analysis"),
        ("optical_flow_ms_mean", "Optical flow"),
        ("render_ms_mean", "Mean rendering"), ("processing_ms_mean", "Mean conversion + rendering"),
        ("playback_latency_ms_mean", "Mean playback latency"),
    ):
        print(f"{label}: {result[key]:.3f} ms")
    print(f"Baseline: {result['baseline_fps']:.2f} FPS, {result['baseline_dropped_frames']} drops, {result['baseline_latency_ms_mean']:.1f} ms latency, {result['baseline_seconds']:.2f}s")
    print(f"Living ASCII: {result['achieved_fps']:.2f} FPS, {result['dropped_frames']} drops, {result['playback_latency_ms_mean']:.1f} ms latency, {result['enhanced_seconds']:.2f}s")
    print(f"CPU: {result['cpu_percent']:.1f}% | Peak RSS: {result['peak_rss_mib']:.2f} MiB | Python traced: {result['tracemalloc_peak_mib']:.2f} MiB | GPU: {result['gpu_utilization_percent']}")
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
