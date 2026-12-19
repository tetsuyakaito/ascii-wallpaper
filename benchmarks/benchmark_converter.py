"""Benchmark the existing ASCII converter without running under pytest.

Input images are generated and saved before any timed operation. The image
loading stage intentionally includes file reading and decoding; resize,
grayscale, and mapping stages use preloaded/prepared data. Full conversion
stages include their normal loading and processing paths.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import statistics
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path
from typing import Callable, Any

from PIL import Image


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import converter  # noqa: E402  (project root is added above)


IMAGE_SIZES = ((320, 240), (1280, 720), (1920, 1080), (2560, 1440), (3840, 2160))
OUTPUT_WIDTHS = (80, 120, 160, 240)
STAGE_NAMES = (
    "Image loading",
    "Image resizing",
    "Grayscale conversion",
    "Character mapping",
    "Color cell conversion",
    "ANSI color rendering",
    "Full monochrome conversion",
    "Full color conversion",
)


def create_benchmark_image(path: Path, size: tuple[int, int]) -> None:
    """Create a deterministic color-gradient image before timing begins."""
    tile_size = 64
    tile = Image.new("RGB", (tile_size, tile_size))
    pixels = tile.load()
    for y in range(tile_size):
        for x in range(tile_size):
            pixels[x, y] = (x * 4, y * 4, (x * 2 + y * 2) % 256)

    image = tile.resize(size, Image.Resampling.NEAREST)
    image.save(path, format="PNG", compress_level=1)


def grayscale_values(image: Image.Image) -> list[list[float]]:
    """Calculate the converter's luminance for every pixel in a resized image."""
    pixels = image.load()
    return [
        [converter.calculate_luminance(pixels[x, y]) for x in range(image.width)]
        for y in range(image.height)
    ]


def map_characters(values: list[list[float]]) -> list[str]:
    """Map a prepared luminance matrix to the default ASCII palette."""
    charset = converter.DEFAULT_CHARSET
    return [
        "".join(converter.map_brightness_to_character(value, charset) for value in row)
        for row in values
    ]


def measure(
    operation: Callable[[], Any],
    iterations: int,
    warmups: int,
    unit_count: int,
    throughput_basis: str,
    profile_memory: bool = False,
) -> dict[str, float | int | str | None]:
    """Warm up an operation and collect repeated perf_counter timings."""
    for _ in range(warmups):
        result = operation()
        del result

    samples: list[float] = []
    for _ in range(iterations):
        start = time.perf_counter()
        result = operation()
        elapsed = time.perf_counter() - start
        del result
        samples.append(elapsed)

    median_seconds = statistics.median(samples)
    peak_python_bytes: int | None = None
    if profile_memory:
        # Run allocation tracing separately so it does not affect timings.
        # Pillow's native C image buffers may not be visible to tracemalloc.
        tracemalloc.start()
        try:
            baseline_bytes, _ = tracemalloc.get_traced_memory()
            tracemalloc.reset_peak()
            result = operation()
            _, peak_bytes = tracemalloc.get_traced_memory()
            del result
            peak_python_bytes = max(0, peak_bytes - baseline_bytes)
        finally:
            tracemalloc.stop()

    return {
        "iterations": iterations,
        "average_seconds": statistics.mean(samples),
        "median_seconds": median_seconds,
        "minimum_seconds": min(samples),
        "maximum_seconds": max(samples),
        "throughput_basis": throughput_basis,
        "throughput_units_per_second": unit_count / median_seconds,
        "peak_python_bytes": peak_python_bytes,
    }


def run_benchmarks(iterations: int = 5, warmups: int = 1) -> list[dict[str, Any]]:
    """Run all required image-size, output-width, and conversion-stage cases."""
    records: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="ascii-wallpaper-benchmark-") as temp_dir:
        temp_path = Path(temp_dir)
        image_paths: dict[tuple[int, int], Path] = {}
        for image_size in IMAGE_SIZES:
            image_path = temp_path / f"gradient-{image_size[0]}x{image_size[1]}.png"
            create_benchmark_image(image_path, image_size)
            image_paths[image_size] = image_path

        for image_width, image_height in IMAGE_SIZES:
            image_size = (image_width, image_height)
            image_path = image_paths[image_size]
            source_pixels = image_width * image_height

            for output_width in OUTPUT_WIDTHS:
                source_image = converter.load_image(image_path)
                resized_image = converter.resize_image(source_image, output_width)
                output_width_actual, output_height_actual = resized_image.size
                output_cells = output_width_actual * output_height_actual
                luminances = grayscale_values(resized_image)
                color_cells = converter.convert_to_cells(
                    image_path, output_width=output_width
                )

                operations: tuple[tuple[str, Callable[[], Any], int, str], ...] = (
                    (
                        "Image loading",
                        lambda path=image_path: converter.load_image(path),
                        source_pixels,
                        "source_pixels",
                    ),
                    (
                        "Image resizing",
                        lambda image=source_image, width=output_width: converter.resize_image(
                            image, width
                        ),
                        source_pixels,
                        "source_pixels",
                    ),
                    (
                        "Grayscale conversion",
                        lambda image=resized_image: grayscale_values(image),
                        output_cells,
                        "output_cells",
                    ),
                    (
                        "Character mapping",
                        lambda matrix=luminances: map_characters(matrix),
                        output_cells,
                        "output_cells",
                    ),
                    (
                        "Color cell conversion",
                        lambda path=image_path, width=output_width: converter.convert_to_cells(
                            path, output_width=width
                        ),
                        source_pixels,
                        "source_pixels",
                    ),
                    (
                        "ANSI color rendering",
                        lambda cells=color_cells: converter.render_cells(
                            cells, color_mode="truecolor"
                        ),
                        output_cells,
                        "output_cells",
                    ),
                    (
                        "Full monochrome conversion",
                        lambda path=image_path, width=output_width: converter.convert_to_ascii(
                            path, output_width=width
                        ),
                        source_pixels,
                        "source_pixels",
                    ),
                    (
                        "Full color conversion",
                        lambda path=image_path, width=output_width: converter.render_cells(
                            converter.convert_to_cells(path, output_width=width),
                            color_mode="truecolor",
                        ),
                        source_pixels,
                        "source_pixels",
                    ),
                )

                for stage, operation, unit_count, basis in operations:
                    timing = measure(
                        operation,
                        iterations,
                        warmups,
                        unit_count,
                        basis,
                        profile_memory=stage in (
                            "Color cell conversion",
                            "ANSI color rendering",
                            "Full monochrome conversion",
                            "Full color conversion",
                        ),
                    )
                    records.append(
                        {
                            "input_width": image_width,
                            "input_height": image_height,
                            "output_width": output_width_actual,
                            "output_height": output_height_actual,
                            "stage": stage,
                            **timing,
                        }
                    )

                # Release per-configuration setup images and arrays promptly.
                del source_image, resized_image, luminances, color_cells

    return records


def terminal_report(
    records: list[dict[str, Any]], iterations: int, warmups: int
) -> str:
    """Format grouped timing results for a readable terminal report."""
    lines = [
        "ASCII CONVERTER BENCHMARK",
        f"Iterations per stage: {iterations} (warm-up iterations: {warmups})",
        "Throughput uses the source image pixels for loading/resizing/full runs,",
        "and output cells for grayscale conversion and character mapping.",
        "Python peak allocation is approximate and excludes untracked native buffers.",
        "",
    ]
    groups: dict[tuple[int, int, int, int], list[dict[str, Any]]] = {}
    for record in records:
        key = (
            record["input_width"],
            record["input_height"],
            record["output_width"],
            record["output_height"],
        )
        groups.setdefault(key, []).append(record)

    for (input_width, input_height, output_width, output_height), group in groups.items():
        lines.extend(
            [
                f"Input: {input_width} × {input_height}",
                f"Output: {output_width} × {output_height} ASCII cells",
                f"{'Stage':<30} {'Average':>10} {'Median':>10} {'Minimum':>10} {'Maximum':>10} {'Throughput':>16} {'Py peak':>12}",
            ]
        )
        for record in group:
            throughput_mpix = record["throughput_units_per_second"] / 1_000_000
            unit_label = "MPix/s" if record["throughput_basis"].endswith("pixels") else "Mcells/s"
            peak_bytes = record["peak_python_bytes"]
            peak_label = "-" if peak_bytes is None else f"{peak_bytes / 1_048_576:.2f} MiB"
            lines.append(
                f"{record['stage']:<30} "
                f"{record['average_seconds']:>10.4f} "
                f"{record['median_seconds']:>10.4f} "
                f"{record['minimum_seconds']:>10.4f} "
                f"{record['maximum_seconds']:>10.4f} "
                f"{throughput_mpix:>10.3f} {unit_label} "
                f"{peak_label:>12}"
            )
        lines.append("")
    return "\n".join(lines)


def serialize_report(
    report_format: str,
    records: list[dict[str, Any]],
    iterations: int,
    warmups: int,
) -> str:
    """Serialize all benchmark records as terminal text, JSON, or CSV."""
    if report_format == "terminal":
        return terminal_report(records, iterations, warmups)
    if report_format == "json":
        return json.dumps(
            {
                "iterations": iterations,
                "warmups": warmups,
                "results": records,
            },
            indent=2,
        )
    if report_format == "csv":
        output = io.StringIO(newline="")
        fieldnames = list(records[0]) if records else []
        writer = csv.DictWriter(output, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(records)
        return output.getvalue()
    raise ValueError(f"Unsupported report format: {report_format}")


def main(argv: list[str] | None = None) -> int:
    """Run the benchmark suite and print or save the selected report format."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--iterations", type=int, default=5,
        help="Timed iterations for each stage (default: 5)",
    )
    parser.add_argument(
        "--warmups", type=int, default=1,
        help="Warm-up iterations before timing (default: 1)",
    )
    parser.add_argument(
        "--format", choices=("terminal", "json", "csv"), default="terminal",
        help="Report format (default: terminal)",
    )
    parser.add_argument(
        "--output", type=Path,
        help="Optional report file path; JSON and CSV are convenient for analysis",
    )
    arguments = parser.parse_args(argv)
    if arguments.iterations < 1:
        parser.error("--iterations must be at least 1")
    if arguments.warmups < 0:
        parser.error("--warmups cannot be negative")

    records = run_benchmarks(arguments.iterations, arguments.warmups)
    report = serialize_report(
        arguments.format, records, arguments.iterations, arguments.warmups
    )
    if arguments.output is None:
        sys.stdout.write(report)
        if not report.endswith("\n"):
            sys.stdout.write("\n")
    else:
        arguments.output.parent.mkdir(parents=True, exist_ok=True)
        arguments.output.write_text(report, encoding="utf-8")
        print(f"Saved benchmark report to {arguments.output}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
