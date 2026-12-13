"""Benchmark animation generation and, when installed, Pygame cell rendering.

Run this script directly; it is intentionally outside the pytest test paths.
Pygame rendering uses SDL's dummy video driver so it can run without a display.
Its achieved rate measures the dummy backend and should not be read as desktop
presentation performance.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import statistics
import sys
import time
from pathlib import Path
from typing import Any, Callable

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from animation import (  # noqa: E402
    AmbientShimmerConfig,
    AnimationConfig,
    AnimationEngine,
    GlyphWaveConfig,
    LightSweepConfig,
)
from converter import DEFAULT_CHARSET, RenderedCell  # noqa: E402
from renderer import PygameRenderer, RealtimePreview, RendererConfig  # noqa: E402


GRID_SIZES = ((120, 60), (160, 90), (240, 135))
TARGET_FPS = (30, 60)


def make_engine(width: int, height: int) -> AnimationEngine:
    """Build a deterministic colored cell grid and animation engine."""
    colors = (
        (230, 230, 230), (230, 70, 70), (75, 205, 100), (70, 120, 235),
        (240, 190, 75), (165, 95, 220), (65, 195, 200), (190, 190, 190),
    )
    cells = [
        [
            RenderedCell(
                DEFAULT_CHARSET[(x + 2 * y) % len(DEFAULT_CHARSET)],
                *colors[(x // 3 + y // 2) % len(colors)],
            )
            for x in range(width)
        ]
        for y in range(height)
    ]
    config = AnimationConfig(
        strength=0.55,
        wave=GlyphWaveConfig(enabled=True, amplitude=0.45, wavelength=36),
        shimmer=AmbientShimmerConfig(
            enabled=True, count=width * height // 160, amplitude=0.06, seed=17
        ),
        light_sweep=LightSweepConfig(enabled=True, width=12, intensity=0.12),
    )
    return AnimationEngine(cells, config)


def measure(
    operation: Callable[[], Any], iterations: int, warmups: int
) -> list[float]:
    for _ in range(warmups):
        operation()
    samples = []
    for _ in range(iterations):
        started = time.perf_counter()
        operation()
        samples.append(time.perf_counter() - started)
    return samples


def statistics_for(samples: list[float]) -> dict[str, float]:
    return {
        "average_seconds": statistics.mean(samples),
        "median_seconds": statistics.median(samples),
        "minimum_seconds": min(samples),
        "maximum_seconds": max(samples),
    }


def run_case(
    width: int,
    height: int,
    target_fps: int,
    iterations: int,
    warmups: int,
    pygame_available: bool,
) -> dict[str, Any]:
    engine = make_engine(width, height)
    cell_count = width * height
    generation = measure(
        lambda: engine.generate_frame(time.perf_counter()), iterations, warmups
    )
    result: dict[str, Any] = {
        "grid_width": width,
        "grid_height": height,
        "target_fps": target_fps,
        "output_dimensions": f"{width}x{height}",
        "cell_count": cell_count,
        "frame_generation": statistics_for(generation),
        "generation_cells_per_second": cell_count / statistics.median(generation),
        "renderer_initialization_seconds": None,
        "glyph_cache_warmup_seconds": None,
        "rendering_only": None,
        "total_pipeline_seconds": None,
        "actual_fps": None,
        "dropped_frames": None,
        "render_backend": "not available (Pygame is not installed)" if not pygame_available else "SDL dummy",
    }
    if not pygame_available:
        return result

    # Keep the test surface moderate while letting every grid fit at its native
    # font size when possible. The dummy SDL driver does not present to a screen.
    resolution = (max(800, min(width * 8, 1600)), max(600, min(height * 16, 1000)))
    started = time.perf_counter()
    renderer = PygameRenderer(
        RendererConfig(resolution=resolution, font_size=16, color_mode="truecolor")
    )
    result["renderer_initialization_seconds"] = time.perf_counter() - started

    try:
        first_frame = engine.generate_frame(0.0)
        started = time.perf_counter()
        renderer.render_frame(first_frame)
        result["glyph_cache_warmup_seconds"] = time.perf_counter() - started

        render_samples = measure(
            lambda: renderer.render_frame(first_frame), iterations, warmups
        )
        result["rendering_only"] = statistics_for(render_samples)
        result["rendering_cells_per_second"] = cell_count / statistics.median(render_samples)

        preview = RealtimePreview(engine, renderer, target_fps)
        started = time.perf_counter()
        performance = preview.run(max_frames=iterations)
        elapsed = time.perf_counter() - started
        result["total_pipeline_seconds"] = elapsed
        result["actual_fps"] = performance.actual_fps
        result["dropped_frames"] = performance.dropped_frames
        result["generation_ms"] = performance.generation_ms
        result["rendering_ms"] = performance.rendering_ms
        result["processing_ms"] = performance.processing_ms
        result["total_cells_per_second"] = (
            cell_count * performance.actual_fps if performance.actual_fps else 0.0
        )
    finally:
        # close() is idempotent and covers failures before the preview starts.
        renderer.close()
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iterations", type=int, default=10, help="Timed samples/frames")
    parser.add_argument("--warmups", type=int, default=2, help="Warm-up samples")
    parser.add_argument("--json", type=Path, help="Write results to this JSON file")
    parser.add_argument("--csv", type=Path, help="Write results to this CSV file")
    arguments = parser.parse_args(argv)
    if arguments.iterations < 1 or arguments.warmups < 0:
        parser.error("iterations must be positive and warmups cannot be negative")

    # Set before Pygame's first import/initialization. The renderer imports it
    # lazily, so this does not affect generation-only runs.
    os.environ["SDL_VIDEODRIVER"] = "dummy"
    os.environ["SDL_AUDIODRIVER"] = "dummy"
    try:
        import pygame  # noqa: F401
        pygame_available = True
    except ImportError:
        pygame_available = False

    results = [
        run_case(width, height, fps, arguments.iterations, arguments.warmups, pygame_available)
        for width, height in GRID_SIZES
        for fps in TARGET_FPS
    ]

    print("ASCII RENDERER BENCHMARK")
    print(f"Iterations: {arguments.iterations}; warm-ups: {arguments.warmups}")
    if pygame_available:
        print("Pygame rendering uses SDL dummy video; rates exclude physical display presentation.")
    else:
        print("Pygame is not installed: only animation frame generation was measured.")
    print()
    header = (
        "Grid       Target  Gen avg/med ms  Draw avg/med ms  "
        "Actual FPS  Drops  Total processing ms"
    )
    print(header)
    print("-" * len(header))
    for row in results:
        gen = row["frame_generation"]
        draw = row["rendering_only"]
        draw_summary = (
            f"{draw['average_seconds'] * 1000:7.2f}/{draw['median_seconds'] * 1000:7.2f}"
            if draw else "        unavailable"
        )
        actual = f"{row['actual_fps']:9.2f}" if row["actual_fps"] is not None else "unavailable"
        drops = str(row["dropped_frames"]) if row["dropped_frames"] is not None else "-"
        processing = f"{row['processing_ms']:9.2f}" if row.get("processing_ms") is not None else "-"
        print(
            f"{row['output_dimensions']:10} {row['target_fps']:>3} FPS  "
            f"{gen['average_seconds'] * 1000:7.2f}/{gen['median_seconds'] * 1000:7.2f}  "
            f"{draw_summary:>24}  {actual:>11}  {drops:>5}  {processing:>20}"
        )

    if arguments.json:
        arguments.json.parent.mkdir(parents=True, exist_ok=True)
        arguments.json.write_text(json.dumps(results, indent=2), encoding="utf-8")
        print(f"\nSaved JSON results to {arguments.json}")
    if arguments.csv:
        arguments.csv.parent.mkdir(parents=True, exist_ok=True)
        with arguments.csv.open("w", newline="", encoding="utf-8") as output:
            writer = csv.DictWriter(output, fieldnames=list(results[0]))
            writer.writeheader()
            for row in results:
                flattened = {
                    key: json.dumps(value) if isinstance(value, dict) else value
                    for key, value in row.items()
                }
                writer.writerow(flattened)
        print(f"Saved CSV results to {arguments.csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
