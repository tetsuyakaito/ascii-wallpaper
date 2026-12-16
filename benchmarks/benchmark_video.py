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
from ai_guidance import make_guidance_worker
from scene_guidance import parse_guidance
from ai_guidance import LatestGuidanceWorker


class _FixtureGuidanceProvider:
    """Deterministic foreground mask for measuring local guidance overhead."""

    def analyze(self, image):
        return parse_guidance({"regions": [{
            "id": "fixture-subject",
            "category": "foreground test fixture",
            "layer": "foreground",
            "polygon": [[250, 80], [750, 80], [750, 980], [250, 980]],
            "importance": 0.9,
            "detail_priority": 0.95,
            "suggested_scale": 1.0,
            "glyph_family": "directional",
            "confidence": 0.9,
        }]}, image.size)


def benchmark_mode(
    path: Path, width: int, frames: int, font_size: int, *, living: bool,
    ai_guidance: bool = False, fixture_ai_guidance: bool = False,
) -> tuple[object, float, int, float]:
    renderer = PygameRenderer(RendererConfig(
        resolution=(960, 540), font_size=font_size, color_mode="truecolor"
    ))
    coverage = renderer.calibrate_glyph_coverage(converter.DEFAULT_CHARSET)
    profiles = renderer.calibrate_video_glyph_profiles() if living else {}
    aspect = converter.calculate_character_aspect_ratio(*renderer.cell_metrics)
    worker = (
        make_guidance_worker() if ai_guidance
        else LatestGuidanceWorker(_FixtureGuidanceProvider()) if fixture_ai_guidance
        else None
    )
    if ai_guidance and worker is None:
        renderer.close()
        raise ValueError("--ai-guidance requires GEMINI_API_KEY to be set.")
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
                guidance_worker=worker,
            ).run(max_frames=frames)
    finally:
        renderer.close()
    wall_seconds = time.perf_counter() - wall_start
    cpu_percent = 100.0 * (time.process_time() - cpu_start) / max(wall_seconds, 1e-9)
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform != "darwin":
        rss *= 1024
    return stats, cpu_percent, int(rss), wall_seconds


def _gpu_metrics() -> tuple[float | None, float | None, float | None]:
    command = shutil.which("nvidia-smi")
    if command is None:
        return None, None, None
    try:
        output = subprocess.check_output(
            [command, "--query-gpu=utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"],
            text=True, timeout=2,
        )
        values = [
            tuple(float(value.strip()) for value in line.split(","))
            for line in output.splitlines() if line.strip()
        ]
        if not values or any(len(row) != 3 for row in values):
            return None, None, None
        return tuple(
            statistics.mean(row[column] for row in values)
            for column in range(3)
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None, None, None


def benchmark(
    path: Path, width: int, frames: int, font_size: int, *, ai_guidance: bool = False,
    fixture_ai_guidance: bool = False,
) -> dict[str, object]:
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
    gpu_before = _gpu_metrics()
    baseline, baseline_cpu, _, baseline_seconds = benchmark_mode(path, width, frames, font_size, living=False)
    enhanced, cpu_percent, rss_bytes, enhanced_seconds = benchmark_mode(path, width, frames, font_size, living=True)
    ai_stats = None
    ai_cpu = None
    ai_rss = None
    ai_seconds = None
    ai_gpu_before = None
    ai_gpu_after = None
    if ai_guidance or fixture_ai_guidance:
        ai_gpu_before = _gpu_metrics()
        ai_stats, ai_cpu, ai_rss, ai_seconds = benchmark_mode(
            path, width, frames, font_size, living=True,
            ai_guidance=ai_guidance, fixture_ai_guidance=fixture_ai_guidance,
        )
        ai_gpu_after = _gpu_metrics()
    gpu_after = _gpu_metrics()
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
        "gpu_utilization_percent": (gpu_before[0] + gpu_after[0]) / 2 if gpu_before[0] is not None and gpu_after[0] is not None else None,
        "gpu_memory_used_mib": (gpu_before[1] + gpu_after[1]) / 2 if gpu_before[1] is not None and gpu_after[1] is not None else None,
        "gpu_memory_total_mib": (gpu_before[2] + gpu_after[2]) / 2 if gpu_before[2] is not None and gpu_after[2] is not None else None,
        "ai_gpu_utilization_percent": (ai_gpu_before[0] + ai_gpu_after[0]) / 2 if ai_gpu_before and ai_gpu_after and ai_gpu_before[0] is not None and ai_gpu_after[0] is not None else None,
        "ai_gpu_memory_used_mib": (ai_gpu_before[1] + ai_gpu_after[1]) / 2 if ai_gpu_before and ai_gpu_after and ai_gpu_before[1] is not None and ai_gpu_after[1] is not None else None,
        "tracemalloc_peak_mib": peak_bytes / (1024 * 1024),
        "memory_sample_frames": memory_stats.frames_rendered,
        "ai_guidance_requested": ai_guidance or fixture_ai_guidance,
        "ai_guidance_source": "gemini" if ai_guidance else "deterministic-fixture" if fixture_ai_guidance else None,
        "ai_guidance_enabled": bool(ai_stats and ai_stats.ai_guidance_enabled),
        "ai_guidance_updates": ai_stats.ai_guidance_updates if ai_stats else 0,
        "ai_inference_ms_mean": ai_stats.ai_inference_ms if ai_stats else None,
        "ai_requests": ai_stats.ai_requests if ai_stats else 0,
        "ai_fps": ai_stats.actual_fps if ai_stats else None,
        "ai_dropped_frames": ai_stats.dropped_frames if ai_stats else None,
        "ai_latency_ms_mean": ai_stats.playback_latency_ms if ai_stats else None,
        "ai_processing_ms_mean": ai_stats.processing_ms if ai_stats else None,
        "ai_cpu_percent": ai_cpu,
        "ai_peak_rss_mib": ai_rss / (1024 * 1024) if ai_rss is not None else None,
        "ai_seconds": ai_seconds,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path, nargs="?", default=ROOT / "samples/vid1.mp4")
    parser.add_argument("--width", type=int, default=120)
    parser.add_argument("--frames", type=int, default=120)
    parser.add_argument("--font-size", type=int, default=16)
    parser.add_argument(
        "--ai-guidance", action="store_true",
        help="Also benchmark Gemini-guided rendering (sends sampled frames; requires GEMINI_API_KEY)",
    )
    parser.add_argument(
        "--fixture-ai-guidance", action="store_true",
        help="Measure guided conversion/flow overhead with a deterministic local mask; no API calls",
    )
    parser.add_argument("--json", type=Path)
    parser.add_argument("--csv", type=Path)
    args = parser.parse_args()
    if args.width < 1 or args.frames < 1 or args.font_size < 1:
        parser.error("width, frames, and font size must be positive")
    if not args.video.is_file():
        parser.error(f"video not found: {args.video}")
    if args.ai_guidance and not os.environ.get("GEMINI_API_KEY"):
        parser.error("--ai-guidance requires GEMINI_API_KEY to be set")
    if args.ai_guidance and args.fixture_ai_guidance:
        parser.error("choose either --ai-guidance or --fixture-ai-guidance")
    result = benchmark(
        args.video, args.width, args.frames, args.font_size,
        ai_guidance=args.ai_guidance,
        fixture_ai_guidance=args.fixture_ai_guidance,
    )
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
    if args.ai_guidance or args.fixture_ai_guidance:
        print(
            f"AI-guided ({result['ai_guidance_source']}): {result['ai_fps']:.2f} FPS, "
            f"{result['ai_dropped_frames']} drops, "
            f"{result['ai_latency_ms_mean']:.1f} ms latency, "
            f"{result['ai_guidance_updates']} guidance updates, "
            f"{result['ai_inference_ms_mean']:.1f} ms mean inference, "
            f"{result['ai_cpu_percent']:.1f}% CPU, {result['ai_peak_rss_mib']:.1f} MiB RSS, "
            f"GPU {result['ai_gpu_utilization_percent']}%, "
            f"VRAM {result['ai_gpu_memory_used_mib']} MiB"
        )
    print(
        f"CPU: {result['cpu_percent']:.1f}% | Peak RSS: {result['peak_rss_mib']:.2f} MiB "
        f"| Python traced: {result['tracemalloc_peak_mib']:.2f} MiB "
        f"| GPU: {result['gpu_utilization_percent']}% "
        f"| VRAM: {result['gpu_memory_used_mib']} / {result['gpu_memory_total_mib']} MiB"
    )
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    if args.csv:
        args.csv.parent.mkdir(parents=True, exist_ok=True)
        with args.csv.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=result.keys())
            writer.writeheader()
            writer.writerow(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
