"""Measure lossless cache formats and optionally a real wallpaper cache build.

Codec-only run (synthetic raster frames are generated before timing):
    .venv/bin/python benchmarks/benchmark_video_cache.py

Full decode/conversion/raster cache benchmark:
    .venv/bin/python benchmarks/benchmark_video_cache.py --source samples/vid1.mp4
    .venv/bin/python benchmarks/benchmark_video_cache.py --source samples/vid1.mp4 \
        --quality detailed --graphics-glyphs

The real-source mode writes only under a temporary cache directory. It does
not replace or clear a user's normal cache entries.
"""

from __future__ import annotations

import argparse
import csv
from dataclasses import asdict
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import resource
import tempfile
from threading import Event, Thread
import time
from typing import Any

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

import av
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
import sys

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from render_presets import QUALITY_CHOICES, resolve_quality


def _current_rss_bytes() -> int:
    try:
        resident_pages = int(Path("/proc/self/statm").read_text().split()[1])
        return resident_pages * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024)


class ProcessRSSMonitor:
    """Sample Linux process RSS without retaining any video frames."""

    def __init__(self) -> None:
        self.baseline_bytes = _current_rss_bytes()
        self.peak_bytes = self.baseline_bytes
        self._stop = Event()
        self._thread = Thread(target=self._sample, daemon=True)

    def _sample(self) -> None:
        while not self._stop.is_set():
            self.peak_bytes = max(self.peak_bytes, _current_rss_bytes())
            self._stop.wait(0.025)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> dict[str, int]:
        self._stop.set()
        self._thread.join(timeout=1)
        self.peak_bytes = max(self.peak_bytes, _current_rss_bytes())
        return {
            "baseline_rss_bytes": self.baseline_bytes,
            "peak_rss_bytes": self.peak_bytes,
            "peak_increase_bytes": max(0, self.peak_bytes - self.baseline_bytes),
        }


def _font() -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        "/usr/share/fonts/TTF/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationMono-Regular.ttf",
    )
    for candidate in candidates:
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, 14)
    return ImageFont.load_default()


def make_ascii_rasters(width: int, height: int, count: int) -> tuple[list[Image.Image], list[int]]:
    """Build colorful, glyph-like frames before any format timing begins."""
    font = _font()
    glyphs = " .,:;+=xX#%@"
    frames: list[Image.Image] = []
    timestamps: list[int] = []
    columns = max(1, width // 8)
    line_height = max(12, font.getbbox("M")[3] + 2)
    for index in range(count):
        image = Image.new("RGB", (width, height), (5, 8, 12))
        draw = ImageDraw.Draw(image)
        color = ((index * 3) % 256, (index * 2) % 220, 120 + index % 80)
        for y in range(0, height, line_height):
            text = "".join(
                glyphs[(x * 7 + y * 3 + index // 2) % len(glyphs)]
                for x in range(columns)
            )
            draw.text((0, y), text, font=font, fill=color)
        draw.text((index % max(1, width - 120), height // 2), "ASCII", font=font,
                  fill=(250, 70 + index % 100, 190))
        frames.append(image)
        # A small periodic timing variation verifies VFR timestamp retention.
        timestamps.append(round(index * 1000 / 30 + (index // 15) * 2))
    return frames, timestamps


def _open_video_output(
    path: Path,
    *,
    codec: str,
    container_format: str,
    width: int,
    height: int,
    pixel_format: str,
    codec_options: dict[str, str] | None = None,
):
    """Open an output container and configure a millisecond-timebase stream."""
    output = av.open(str(path), mode="w", format=container_format)
    # AVI time base is millisecond-granular for VFR; avoid rounding 33/67 ms
    # frame timestamps onto a nominal 30 FPS grid.
    stream = output.add_stream(codec, rate=1000)
    stream.codec_context.width = width
    stream.codec_context.height = height
    stream.codec_context.pix_fmt = pixel_format
    if codec_options is not None:
        stream.codec_context.options = codec_options
    stream.time_base = Fraction(1, 1000)
    return output, stream


def make_source_excerpt(source_path: Path, frame_limit: int) -> tuple[tempfile.TemporaryDirectory, Path]:
    """Stream a lossless short input excerpt for isolated memory measurements."""
    from video_source import VideoSource

    temporary = tempfile.TemporaryDirectory(prefix="ascii-wallpaper-source-excerpt-")
    output_path = Path(temporary.name) / "excerpt.avi"
    with VideoSource(source_path) as source:
        output, stream = _open_video_output(
            output_path, codec="png", container_format="avi",
            width=source.metadata.width, height=source.metadata.height,
            pixel_format="rgb24",
        )
        first_timestamp = None
        for frame in source:
            if first_timestamp is None:
                first_timestamp = frame.timestamp
            encoded = av.VideoFrame.from_image(frame.image)
            encoded.pts = round((frame.timestamp - first_timestamp) * 1000)
            encoded.time_base = Fraction(1, 1000)
            for packet in stream.encode(encoded):
                output.mux(packet)
            if frame.index + 1 >= frame_limit:
                break
        for packet in stream.encode():
            output.mux(packet)
        output.close()
    return temporary, output_path


def _encode_video(
    path: Path,
    frames: list[Image.Image],
    timestamps: list[int],
    *,
    codec: str,
    container_format: str,
    pixel_format: str,
    codec_options: dict[str, str] | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    cpu_started = time.process_time()
    width, height = frames[0].size
    output, stream = _open_video_output(
        path, codec=codec, container_format=container_format,
        width=width, height=height, pixel_format=pixel_format,
        codec_options=codec_options,
    )
    for image, pts in zip(frames, timestamps):
        frame = av.VideoFrame.from_image(image)
        frame.pts = pts
        frame.time_base = Fraction(1, 1000)
        for packet in stream.encode(frame):
            output.mux(packet)
    for packet in stream.encode():
        output.mux(packet)
    output.close()
    return {
        "encode_seconds": time.perf_counter() - started,
        "encode_cpu_seconds": time.process_time() - cpu_started,
        "bytes": path.stat().st_size,
    }


def benchmark_video_format(
    name: str,
    frames: list[Image.Image],
    timestamps: list[int],
    temporary: Path,
    *,
    codec: str,
    container_format: str,
    pixel_format: str,
    suffix: str,
    codec_options: dict[str, str] | None = None,
) -> dict[str, Any]:
    path = temporary / f"{name}{suffix}"
    values = _encode_video(
        path, frames, timestamps, codec=codec,
        container_format=container_format, pixel_format=pixel_format,
        codec_options=codec_options,
    )
    decode_started = time.perf_counter()
    cpu_started = time.process_time()
    digest = hashlib.sha256()
    exact = True
    max_timestamp_error = 0.0
    count = 0
    container = av.open(str(path), mode="r")
    try:
        stream = container.streams.video[0]
        for index, decoded in enumerate(container.decode(stream)):
            image = decoded.to_image().convert("RGB")
            pixels = image.tobytes()
            digest.update(pixels)
            exact &= pixels == frames[index].tobytes()
            actual = decoded.time
            max_timestamp_error = max(
                max_timestamp_error,
                abs(float(actual) - timestamps[index] / 1000) if actual is not None else 99.0,
            )
            count += 1
    finally:
        container.close()
    values.update({
        "format": name,
        "decode_seconds": time.perf_counter() - decode_started,
        "decode_cpu_seconds": time.process_time() - cpu_started,
        "decode_fps": count / max(1e-12, time.perf_counter() - decode_started),
        "encode_fps": count / max(1e-12, values["encode_seconds"]),
        "frame_count": count,
        "pixel_exact": bool(exact and count == len(frames)),
        "max_timestamp_error_ms": max_timestamp_error * 1000,
        "pixel_sha256": digest.hexdigest(),
    })
    return values


def benchmark_png_sequence(
    frames: list[Image.Image], timestamps: list[int], temporary: Path
) -> dict[str, Any]:
    directory = temporary / "png-sequence"
    directory.mkdir()
    started, cpu_started = time.perf_counter(), time.process_time()
    for index, image in enumerate(frames):
        image.save(directory / f"{index:08d}.png", format="PNG", compress_level=1)
    with (directory / "timestamps.jsonl").open("w", encoding="utf-8") as manifest:
        for pts in timestamps:
            manifest.write(json.dumps({"timestamp": pts / 1000}, separators=(",", ":")) + "\n")
    encode_wall = time.perf_counter() - started
    encode_cpu = time.process_time() - cpu_started
    started, cpu_started = time.perf_counter(), time.process_time()
    exact = True
    digest = hashlib.sha256()
    with (directory / "timestamps.jsonl").open(encoding="utf-8") as manifest:
        for index, line in enumerate(manifest):
            timestamp = json.loads(line)["timestamp"]
            exact &= abs(timestamp - timestamps[index] / 1000) < 1e-12
            with Image.open(directory / f"{index:08d}.png") as decoded:
                pixels = decoded.convert("RGB").tobytes()
            digest.update(pixels)
            exact &= pixels == frames[index].tobytes()
    decode_wall = time.perf_counter() - started
    decode_cpu = time.process_time() - cpu_started
    count = len(frames)
    size = sum(path.stat().st_size for path in directory.iterdir())
    return {
        "format": "png_sequence",
        "encode_seconds": encode_wall,
        "encode_cpu_seconds": encode_cpu,
        "encode_fps": count / encode_wall,
        "decode_seconds": decode_wall,
        "decode_cpu_seconds": decode_cpu,
        "decode_fps": count / decode_wall,
        "bytes": size,
        "frame_count": count,
        "pixel_exact": exact,
        "max_timestamp_error_ms": 0.0,
        "pixel_sha256": digest.hexdigest(),
    }


def compare_actual_cache_formats(cache_video: Path, frame_limit: int) -> dict[str, Any]:
    """Compare lossless H.264 RGB, FFV1, PNG/AVI, and PNG sequences on real pixels."""
    from video_source import VideoSource

    with VideoSource(cache_video) as source:
        source_metadata = source.metadata
        resolution = (source_metadata.width, source_metadata.height)

    def encode_video(
        name: str, codec: str, container_format: str, pixel_format: str,
        suffix: str, codec_options: dict[str, str] | None = None,
    ):
        temporary = tempfile.TemporaryDirectory(prefix=f"ascii-cache-{name}-")
        output_path = Path(temporary.name) / f"sample{suffix}"
        started, cpu_started = time.perf_counter(), time.process_time()
        output, stream = _open_video_output(
            output_path, codec=codec, container_format=container_format,
            width=resolution[0], height=resolution[1],
            pixel_format=pixel_format, codec_options=codec_options,
        )
        count = 0
        first_timestamp = None
        with VideoSource(cache_video) as source:
            for source_frame in source:
                if first_timestamp is None:
                    first_timestamp = source_frame.timestamp
                frame_pts = round((source_frame.timestamp - first_timestamp) * 1000)
                frame = av.VideoFrame.from_image(source_frame.image)
                frame.pts = frame_pts
                frame.time_base = Fraction(1, 1000)
                for packet in stream.encode(frame):
                    output.mux(packet)
                count += 1
                if count >= frame_limit:
                    break
        for packet in stream.encode():
            output.mux(packet)
        output.close()
        encode_wall = time.perf_counter() - started
        encode_cpu = time.process_time() - cpu_started
        decode_started, decode_cpu_started = time.perf_counter(), time.process_time()
        exact = True
        max_error = 0.0
        decoded_count = 0
        with VideoSource(cache_video) as source_again, VideoSource(output_path) as encoded_again:
            source_origin = None
            output_origin = None
            while True:
                try:
                    expected = next(source_again)
                except StopIteration:
                    expected = None
                try:
                    actual = next(encoded_again)
                except StopIteration:
                    actual = None
                if expected is None or actual is None:
                    break
                if source_origin is None:
                    source_origin = expected.timestamp
                    output_origin = actual.timestamp
                exact &= expected.image.tobytes() == actual.image.tobytes()
                max_error = max(max_error, abs(
                    (actual.timestamp - output_origin)
                    - (expected.timestamp - source_origin)
                ))
                decoded_count += 1
        round_trip_wall = time.perf_counter() - decode_started
        round_trip_cpu = time.process_time() - decode_cpu_started
        output_decode_started, output_decode_cpu_started = time.perf_counter(), time.process_time()
        output_count = 0
        with VideoSource(output_path) as encoded_only:
            for encoded_frame in encoded_only:
                encoded_frame.image.load()
                output_count += 1
        output_decode_wall = time.perf_counter() - output_decode_started
        output_decode_cpu = time.process_time() - output_decode_cpu_started
        result = {
            "format": name,
            "frames": count,
            "resolution": list(resolution),
            "encode_seconds_including_source_decode": encode_wall,
            "encode_cpu_seconds": encode_cpu,
            "encode_fps": count / max(encode_wall, 1e-12),
            "round_trip_decode_seconds": round_trip_wall,
            "round_trip_decode_cpu_seconds": round_trip_cpu,
            "round_trip_decode_fps": decoded_count / max(round_trip_wall, 1e-12),
            "decode_seconds": output_decode_wall,
            "decode_cpu_seconds": output_decode_cpu,
            "decode_fps": output_count / max(output_decode_wall, 1e-12),
            "bytes": output_path.stat().st_size,
            "pixel_exact": exact and decoded_count == count,
            "max_timestamp_error_ms": max_error * 1000,
        }
        temporary.cleanup()
        return result

    h264rgb = encode_video(
        "h264rgb_lossless", "libx264rgb", "matroska", "rgb24", ".mkv",
        {"crf": "0", "preset": "ultrafast"},
    )
    ffv1 = encode_video("ffv1_mkv", "ffv1", "matroska", "bgr0", ".mkv")
    png_avi = encode_video("png_avi", "png", "avi", "rgb24", ".avi")

    png_temp = tempfile.TemporaryDirectory(prefix="ascii-cache-png-sequence-")
    png_directory = Path(png_temp.name)
    started, cpu_started = time.perf_counter(), time.process_time()
    frame_count = 0
    first_timestamp = None
    with VideoSource(cache_video) as source, (png_directory / "timestamps.jsonl").open(
        "w", encoding="utf-8"
    ) as manifest:
        for frame in source:
            if first_timestamp is None:
                first_timestamp = frame.timestamp
            frame.image.save(
                png_directory / f"{frame_count:08d}.png", format="PNG", compress_level=1
            )
            manifest.write(json.dumps({
                "timestamp": frame.timestamp - first_timestamp
            }, separators=(",", ":")) + "\n")
            frame_count += 1
            if frame_count >= frame_limit:
                break
    png_encode_wall = time.perf_counter() - started
    png_encode_cpu = time.process_time() - cpu_started
    started, cpu_started = time.perf_counter(), time.process_time()
    exact = True
    max_error = 0.0
    decoded_count = 0
    with VideoSource(cache_video) as source, (png_directory / "timestamps.jsonl").open(
        encoding="utf-8"
    ) as manifest:
        for index, line in enumerate(manifest):
            expected = next(source)
            record = json.loads(line)
            max_error = max(max_error, abs(
                record["timestamp"] - (expected.timestamp - first_timestamp)
            ))
            with Image.open(png_directory / f"{index:08d}.png") as decoded:
                exact &= decoded.convert("RGB").tobytes() == expected.image.tobytes()
            decoded_count += 1
    round_trip_png_wall = time.perf_counter() - started
    round_trip_png_cpu = time.process_time() - cpu_started
    started, cpu_started = time.perf_counter(), time.process_time()
    output_png_count = 0
    for index in range(frame_count):
        with Image.open(png_directory / f"{index:08d}.png") as decoded:
            decoded.load()
        output_png_count += 1
    png_decode_wall = time.perf_counter() - started
    png_decode_cpu = time.process_time() - cpu_started
    png_sequence = {
        "format": "png_sequence",
        "frames": frame_count,
        "resolution": list(resolution),
        "encode_seconds": png_encode_wall,
        "encode_cpu_seconds": png_encode_cpu,
        "encode_fps": frame_count / max(png_encode_wall, 1e-12),
        "decode_seconds": png_decode_wall,
        "decode_cpu_seconds": png_decode_cpu,
        "decode_fps": output_png_count / max(png_decode_wall, 1e-12),
        "round_trip_decode_seconds": round_trip_png_wall,
        "round_trip_decode_cpu_seconds": round_trip_png_cpu,
        "bytes": sum(path.stat().st_size for path in png_directory.iterdir()),
        "pixel_exact": exact and decoded_count == frame_count,
        "max_timestamp_error_ms": max_error * 1000,
    }
    png_temp.cleanup()

    return {
        "source_cache_video": str(cache_video.resolve()),
        "source_codec": source_metadata.codec,
        "source_container_size_bytes": cache_video.stat().st_size,
        "sample_frame_count": ffv1["frames"],
        "method": "first N actual raster frames streamed without frame accumulation; encoding includes cache-source decode",
        "results": [h264rgb, ffv1, png_avi, png_sequence],
    }


def benchmark_codecs(frame_count: int) -> dict[str, Any]:
    width, height = 640, 360
    memory = ProcessRSSMonitor()
    memory.start()
    frames, timestamps = make_ascii_rasters(width, height, frame_count)
    results = []
    with tempfile.TemporaryDirectory(prefix="ascii-cache-codec-") as directory:
        temporary = Path(directory)
        results.append(benchmark_video_format(
            "h264rgb_lossless_mkv", frames, timestamps, temporary,
            codec="libx264rgb", container_format="matroska", pixel_format="rgb24",
            suffix=".mkv", codec_options={"crf": "0", "preset": "ultrafast"},
        ))
        results.append(benchmark_video_format(
            "ffv1_mkv", frames, timestamps, temporary,
            codec="ffv1", container_format="matroska", pixel_format="bgr0", suffix=".mkv",
        ))
        results.append(benchmark_video_format(
            "png_avi", frames, timestamps, temporary,
            codec="png", container_format="avi", pixel_format="rgb24", suffix=".avi",
        ))
        results.append(benchmark_png_sequence(frames, timestamps, temporary))
    report = {
        "input": {"width": width, "height": height, "frames": frame_count,
                  "content": "synthetic colored glyph raster", "generation_timed": False},
        "results": results,
    }
    report["process_memory"] = memory.close()
    return report


def benchmark_real_cache(
    source_path: Path,
    font_size: int,
    *,
    persist_cache: bool,
    quality: str | None = None,
    glyph_only: bool = False,
    graphics_glyphs: bool = False,
) -> dict[str, Any]:
    from converter import calculate_character_aspect_ratio
    from renderer import PygameRenderer, RendererConfig
    from video_cache import (
        PRE_RENDER_RESOLUTION,
        PreRenderedVideoCache,
        build_pre_rendered_video,
        make_render_settings,
    )
    from video_source import VideoSource
    from wallpaper_quality import calculate_wallpaper_grid

    preset = resolve_quality(
        quality, is_video=True, glyph_only=glyph_only, graphics_glyphs=graphics_glyphs,
    )
    memory = ProcessRSSMonitor()
    memory.start()
    renderer = PygameRenderer(RendererConfig(
        resolution=PRE_RENDER_RESOLUTION,
        font_size=font_size,
        color_mode="truecolor",
        background_color=(0, 0, 0),
    ))
    temporary = None
    cache = PreRenderedVideoCache()
    if not persist_cache:
        temporary = tempfile.TemporaryDirectory(prefix="ascii-wallpaper-cache-")
        cache = PreRenderedVideoCache(Path(temporary.name) / "cache")
    try:
        with VideoSource(source_path) as source:
            source_size = (source.metadata.width, source.metadata.height)
            source_rate = source.metadata.frame_rate
            source_duration = source.metadata.duration
            grid = calculate_wallpaper_grid(
                source_size, PRE_RENDER_RESOLUTION, renderer.cell_metrics
            )
            aspect = calculate_character_aspect_ratio(*renderer.cell_metrics)
            settings = make_render_settings(
                source_size=source_size,
                grid_size=grid,
                output_resolution=PRE_RENDER_RESOLUTION,
                font_path=renderer.font_path,
                font_size=font_size,
                antialias=renderer.config.antialias,
                cell_size=renderer.cell_metrics,
                charset=preset.charset,
                color_mode="truecolor",
                background_color=(0, 0, 0),
                monochrome_color=renderer.config.monochrome_color,
                char_aspect_ratio=aspect,
                width_override=None,
                render_preset=preset,
            )
        identity = cache.identify(source_path, settings)
        entry = cache.lookup(identity)
        cache_hit = entry is not None
        calibration_seconds = total_build_wall = build_cpu = 0.0
        build = None
        if entry is None:
            calibration_started = time.perf_counter()
            atlas = renderer.calibrate_glyph_atlas(preset.charset)
            calibration_seconds = time.perf_counter() - calibration_started
            build_started, cpu_started = time.perf_counter(), time.process_time()

            def progress(frames: int, elapsed: float, _duration: float | None) -> None:
                if frames == 1 or frames % 30 == 0:
                    print(
                        f"Building sample cache: {frames} frames, {elapsed:.1f}s",
                        file=sys.stderr,
                        flush=True,
                    )

            entry, build, cache_hit = build_pre_rendered_video(
                cache, identity, settings, renderer, atlas,
                render_preset=preset, progress=progress,
            )
            total_build_wall = time.perf_counter() - build_started
            build_cpu = time.process_time() - cpu_started

        assert entry is not None
        decode_started, decode_cpu_started = time.perf_counter(), time.process_time()
        frames = 0
        pixel_digest = hashlib.sha256()
        with VideoSource(entry.video_path) as cached:
            for frame in cached:
                pixel_digest.update(frame.image.tobytes())
                frames += 1
        decode_wall = time.perf_counter() - decode_started
        decode_cpu = time.process_time() - decode_cpu_started

        result = {
            "source": str(source_path.resolve()),
            "source_dimensions": list(source_size),
            "source_fps": source_rate,
            "source_duration_seconds": source_duration,
            "output_dimensions": list(PRE_RENDER_RESOLUTION),
            "ascii_grid": list(grid),
            "font": renderer.font_path,
            "render_quality": preset.name,
            "glyph_set": preset.glyph_set,
            "background_fill": preset.background_fill,
            "frames": frames,
            "cache_hit": cache_hit,
            "persistent_cache": persist_cache,
            "glyph_calibration_seconds": calibration_seconds,
            "first_generation": None if build is None else {
                **asdict(build),
                "wall_seconds_including_calibration": total_build_wall + calibration_seconds,
                "cpu_seconds": build_cpu,
                "cpu_percent_one_core": 100 * build_cpu / max(total_build_wall, 1e-12),
            },
            "cache_file_bytes": entry.video_path.stat().st_size,
            "cache_file": str(entry.video_path),
            "cache_decode": {
                "seconds": decode_wall,
                "cpu_seconds": decode_cpu,
                "cpu_percent_one_core": 100 * decode_cpu / max(decode_wall, 1e-12),
                "frames": frames,
                "throughput_fps": frames / max(decode_wall, 1e-12),
                "pixel_sha256": pixel_digest.hexdigest(),
                "display_backend": "not included; decoder-only run",
            }
        }
        result["process_memory"] = memory.close()
        return result
    finally:
        memory.close()
        renderer.close()
        if temporary is not None:
            temporary.cleanup()


def save_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="Also build and decode one complete source cache")
    parser.add_argument(
        "--source-frames", type=int,
        help="Use the first N losslessly copied source frames for a short, isolated build/memory sample",
    )
    parser.add_argument(
        "--compare-cache", type=Path,
        help="Compare lossless H.264 RGB, FFV1, PNG/AVI, and PNG-sequence storage using actual cached ASCII frames",
    )
    parser.add_argument("--frames", type=int, default=90, help="Synthetic codec benchmark frame count")
    parser.add_argument("--font-size", type=int, default=16)
    parser.add_argument(
        "--quality", choices=QUALITY_CHOICES, default=None,
        help=(
            "Render preset for --source cache generation (default: balanced "
            "for video)"
        ),
    )
    parser.add_argument(
        "--graphics-glyphs", action="store_true",
        help="Use the opt-in Unicode block/Braille palette for --source.",
    )
    parser.add_argument(
        "--glyph-only", action="store_true",
        help="Disable per-cell background fill for --source cache generation",
    )
    parser.add_argument(
        "--source-only", action="store_true",
        help="Skip synthetic codec generation and measure only --source cache work",
    )
    parser.add_argument(
        "--persist-cache", action="store_true",
        help="Keep the real-source cache in the normal XDG cache instead of a temporary directory",
    )
    parser.add_argument("--json", type=Path, help="Write a JSON report")
    parser.add_argument("--csv", type=Path, help="Write the codec comparison as CSV")
    args = parser.parse_args(argv)
    if args.frames < 2:
        parser.error("--frames must be at least 2")
    if args.source_frames is not None and args.source_frames < 2:
        parser.error("--source-frames must be at least 2")
    if args.source_frames is not None and not args.source:
        parser.error("--source-frames requires --source")
    if args.source_frames is not None and args.persist_cache:
        parser.error("--source-frames cannot be combined with --persist-cache")
    if args.source_only and not args.source:
        parser.error("--source-only requires --source")
    if args.source is not None and not args.source.is_file():
        parser.error(f"source video not found: {args.source}")
    if args.compare_cache is not None and not args.compare_cache.is_file():
        parser.error(f"cache video not found: {args.compare_cache}")
    if args.csv and args.source_only:
        parser.error("--csv needs the codec comparison; omit --source-only")
    report: dict[str, Any] = {}
    if not args.source_only:
        report["codec_comparison"] = benchmark_codecs(args.frames)
    if args.source:
        if args.source_frames is None:
            report["real_source_cache"] = benchmark_real_cache(
                args.source, args.font_size,
                persist_cache=args.persist_cache,
                quality=args.quality,
                glyph_only=args.glyph_only,
                graphics_glyphs=args.graphics_glyphs,
            )
        else:
            temporary, excerpt = make_source_excerpt(args.source, args.source_frames)
            try:
                report["source_frame_sample"] = {
                    "original_source": str(args.source.resolve()),
                    "copied_frames": args.source_frames,
                    "copy_format": "lossless PNG/AVI",
                    "cache_measurement": benchmark_real_cache(
                        excerpt, args.font_size, persist_cache=False,
                        quality=args.quality, glyph_only=args.glyph_only,
                        graphics_glyphs=args.graphics_glyphs,
                    ),
                }
            finally:
                temporary.cleanup()
    if args.compare_cache:
        report["actual_cache_codec_comparison"] = compare_actual_cache_formats(
            args.compare_cache, args.frames
        )
    print(json.dumps(report, indent=2, sort_keys=True))
    if args.json:
        save_report(args.json, report)
    if args.csv:
        args.csv.parent.mkdir(parents=True, exist_ok=True)
        with args.csv.open("w", newline="", encoding="utf-8") as output:
            rows = report["codec_comparison"]["results"]
            writer = csv.DictWriter(output, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
