"""Measure animation-frame generation on a deterministic synthetic ASCII grid."""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from animation import (
    AmbientShimmerConfig,
    AnimationConfig,
    AnimationEngine,
    GlyphWaveConfig,
    LightSweepConfig,
    ParticleConfig,
)
from converter import DEFAULT_CHARSET


def make_base(width: int, height: int) -> str:
    """Create a repeatable density pattern without image conversion or disk I/O."""
    return "\n".join(
        "".join(DEFAULT_CHARSET[(x + 2 * y) % len(DEFAULT_CHARSET)] for x in range(width))
        for y in range(height)
    )


def benchmark(width: int, height: int, iterations: int, warmups: int) -> list[float]:
    """Return repeated frame-generation times with engine setup excluded."""
    config = AnimationConfig(
        wave=GlyphWaveConfig(enabled=True, speed=5, amplitude=0.8, wavelength=24),
        shimmer=AmbientShimmerConfig(enabled=True, count=width * height // 40, seed=42),
        particles=ParticleConfig(enabled=True, count=30, speed=6, lifetime=5, seed=17),
        light_sweep=LightSweepConfig(enabled=True, speed=10, width=14, intensity=0.3),
    )
    engine = AnimationEngine(make_base(width, height), config)
    for index in range(warmups):
        engine.generate_frame(index / 60)

    samples: list[float] = []
    for index in range(iterations):
        timestamp = (warmups + index) / 60
        start = time.perf_counter()
        engine.generate_frame(timestamp)
        samples.append(time.perf_counter() - start)
    return samples


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--width", type=int, default=120, help="Synthetic grid columns")
    parser.add_argument("--height", type=int, default=60, help="Synthetic grid rows")
    parser.add_argument("--iterations", type=int, default=100, help="Timed frames")
    parser.add_argument("--warmups", type=int, default=10, help="Warm-up frames")
    arguments = parser.parse_args()
    if arguments.width < 1 or arguments.height < 1 or arguments.iterations < 1:
        parser.error("width, height, and iterations must be positive")
    if arguments.warmups < 0:
        parser.error("warmups cannot be negative")

    samples = benchmark(
        arguments.width, arguments.height, arguments.iterations, arguments.warmups
    )
    median_seconds = statistics.median(samples)
    print("ASCII ANIMATION FRAME BENCHMARK")
    print(f"Grid: {arguments.width} × {arguments.height}")
    print(f"Effects: wave, shimmer, particles, and light sweep")
    print(f"Iterations: {arguments.iterations}; warm-ups: {arguments.warmups}")
    print(f"Average frame generation: {statistics.mean(samples):.6f} s")
    print(f"Median frame generation:  {median_seconds:.6f} s")
    print(f"Minimum frame generation: {min(samples):.6f} s")
    print(f"Maximum frame generation: {max(samples):.6f} s")
    print(f"Median observed rate: {1 / median_seconds:.2f} frames/s")
    print(
        f"Median cell throughput: "
        f"{arguments.width * arguments.height / median_seconds:,.0f} cells/s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
