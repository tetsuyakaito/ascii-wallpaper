"""Persistent video cache tests using generated PyAV video fixtures."""

from __future__ import annotations

from fractions import Fraction
import hashlib
import json
from pathlib import Path
import sys
import weakref
import gc

import pytest
from PIL import Image, ImageDraw

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

av = pytest.importorskip("av")

from cached_video_playback import CachedVideoPlayback
from glyph_matching import GlyphAtlas, GlyphAtlasEntry
from video_cache import (
    PreRenderedVideoCache,
    VideoCacheError,
    build_pre_rendered_video,
    repack_legacy_cache,
    sha256_file,
)
from video_source import VideoFrame, VideoSource


@pytest.fixture
def vfr_video(tmp_path: Path) -> Path:
    path = tmp_path / "variable-rate.mkv"
    container = av.open(str(path), mode="w", format="matroska")
    stream = container.add_stream("ffv1", rate=10)
    stream.codec_context.width = 32
    stream.codec_context.height = 24
    stream.codec_context.pix_fmt = "bgr0"
    stream.time_base = Fraction(1, 1000)
    for index, pts in enumerate((0, 100, 300, 400)):
        image = Image.new("RGB", (32, 24), (index * 50, 80, 180 - index * 30))
        draw = ImageDraw.Draw(image)
        draw.rectangle((index, 2, index + 5, 9), fill=(255, index * 20, 20))
        frame = av.VideoFrame.from_image(image)
        frame.pts = pts
        frame.time_base = Fraction(1, 1000)
        for packet in stream.encode(frame):
            container.mux(packet)
    for packet in stream.encode():
        container.mux(packet)
    container.close()
    return path


def _atlas() -> GlyphAtlas:
    blank = bytes(4)
    diagonal = bytes((255, 0, 0, 255))
    return GlyphAtlas(
        (
            GlyphAtlasEntry(" ", blank, 0.0, 0.0, 0.0, 0.0, (0.0, 0.0), (0.0, 0.0), (2, 2)),
            GlyphAtlasEntry("#", diagonal, 0.5, 0.785, 0.9, 0.5, (0.5, 0.5), (0.5, 0.5), (2, 2)),
        ),
        (2, 2),
        "test-font.ttf",
        12,
        True,
    )


def _settings() -> dict:
    return {
        "algorithm_version": "test-v1",
        "source_dimensions": [32, 24],
        "output_resolution": [32, 24],
        "output_grid": [8, 4],
        "font": {"path": "test-font.ttf", "size": 12},
        "glyphs": {"charset": " #"},
        "color": {
            "mode": "truecolor",
            "background": [0, 0, 0],
            "monochrome_foreground": [230, 230, 230],
            "reconstruction": False,
        },
        "geometry": {"char_aspect_ratio": 0.5, "fit": "centered-contain", "crop": False},
        "direction": {"enabled": True},
        "temporal_stability": {"enabled": True},
        "ai_guidance": False,
        "video": {
            "container": "matroska", "codec": "h264",
            "encoder": "libx264rgb", "pixel_format": "rgb24",
            "encoder_options": {"crf": "0", "preset": "ultrafast"},
        },
    }


class RasterRenderer:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.rasterized = 0
        self.digest = hashlib.sha256()
        self.raster_refs = []

    def rasterize_frame(self, frame, resolution):
        if self.fail:
            raise RuntimeError("simulated interruption")
        self.rasterized += 1
        image = Image.new("RGB", resolution, (0, 0, 0))
        draw = ImageDraw.Draw(image)
        for y, row in enumerate(frame.cells):
            for x, cell in enumerate(row):
                if cell.character != " ":
                    draw.rectangle(
                        (x * 4, y * 4, x * 4 + 2, y * 4 + 2),
                        fill=(cell.red, cell.green, cell.blue),
                    )
        self.digest.update(image.tobytes())
        self.raster_refs.append(weakref.ref(image))
        return image


def test_identity_uses_incremental_source_hash_and_render_settings(
    tmp_path: Path, vfr_video: Path
) -> None:
    cache = PreRenderedVideoCache(tmp_path / "cache")
    first = cache.identify(vfr_video, _settings())
    assert first.source_sha256 == sha256_file(vfr_video)
    assert first.key == cache.identify(vfr_video, _settings()).key
    changed = _settings()
    changed["color"]["mode"] = "256color"
    assert cache.identify(vfr_video, changed).key != first.key

    vfr_video.write_bytes(vfr_video.read_bytes() + b"\x00")
    modified = cache.identify(vfr_video, _settings())
    assert modified.source_sha256 != first.source_sha256
    assert modified.key != first.key


def test_generation_is_lossless_vfr_validated_and_cache_reuses_without_rasterizing(
    tmp_path: Path, vfr_video: Path
) -> None:
    cache = PreRenderedVideoCache(tmp_path / "cache")
    settings = _settings()
    identity = cache.identify(vfr_video, settings)
    renderer = RasterRenderer()
    entry, stats, hit = build_pre_rendered_video(
        cache, identity, settings, renderer, _atlas()
    )

    assert hit is False
    assert stats.frames == 4
    assert renderer.rasterized == 4
    assert entry.video_path.suffix == ".mkv"
    assert entry.metadata["output_codec"] == "h264"
    assert entry.metadata["output_encoder"] == "libx264rgb"
    assert entry.metadata["output_audio"] is False
    assert entry.metadata["timestamp_error_max_seconds"] <= 0.00051
    assert entry.metadata["rendered_rgb_sha256"] == renderer.digest.hexdigest()
    with VideoSource(entry.video_path) as output:
        frames = list(output)
    assert [frame.timestamp for frame in frames] == pytest.approx(
        [0.0, 0.1, 0.3, 0.4], abs=0.00051
    )
    assert all(frame.image.size == (32, 24) for frame in frames)

    no_render = RasterRenderer(fail=True)
    cached, no_work_stats, hit = build_pre_rendered_video(
        cache, identity, settings, no_render, None
    )
    assert hit is True
    assert cached.video_path == entry.video_path
    assert no_render.rasterized == 0
    assert no_work_stats.frames == 0

    gc.collect()
    assert all(reference() is None for reference in renderer.raster_refs)
    entry.video_path.write_bytes(b"corrupt output")
    assert cache.lookup(identity) is None


def test_matching_png_cache_is_repacked_losslessly_without_rasterizing(
    tmp_path: Path, vfr_video: Path
) -> None:
    cache = PreRenderedVideoCache(tmp_path / "cache")
    legacy_settings = _settings()
    legacy_settings["video"] = {
        "container": "avi", "codec": "png", "pixel_format": "rgb24", "audio": False,
    }
    legacy_identity = cache.identify(vfr_video, legacy_settings)
    legacy_path = legacy_identity.source_directory / f"{legacy_identity.key}.avi"
    legacy_path.parent.mkdir(parents=True)
    legacy_metadata_path = legacy_identity.source_directory / f"{legacy_identity.key}.json"

    import av

    output = av.open(str(legacy_path), mode="w", format="avi")
    stream = output.add_stream("png", rate=1000)
    stream.codec_context.width = 32
    stream.codec_context.height = 24
    stream.codec_context.pix_fmt = "rgb24"
    stream.time_base = Fraction(1, 1000)
    first_timestamp = None
    frame_digest = hashlib.sha256()
    with VideoSource(vfr_video) as source:
        for source_frame in source:
            if first_timestamp is None:
                first_timestamp = source_frame.timestamp
            frame_digest.update(source_frame.image.tobytes())
            frame = av.VideoFrame.from_image(source_frame.image)
            frame.pts = round((source_frame.timestamp - first_timestamp) * 1000)
            frame.time_base = Fraction(1, 1000)
            for packet in stream.encode(frame):
                output.mux(packet)
    for packet in stream.encode():
        output.mux(packet)
    output.close()
    legacy_stat = legacy_path.stat()
    legacy_metadata_path.write_text(json.dumps({
        "complete": True,
        "cache_key": legacy_identity.key,
        "source_path": str(vfr_video.resolve()),
        "source_sha256": legacy_identity.source_sha256,
        "settings": legacy_identity.settings,
        "output_resolution": [32, 24],
        "output_container": "avi",
        "output_codec": "png",
        "output_pixel_format": "rgb24",
        "output_bytes": legacy_stat.st_size,
        "output_mtime_ns": legacy_stat.st_mtime_ns,
        "output_frame_count": 4,
        "timestamp_origin": first_timestamp,
        "timestamp_error_max_seconds": 0.0,
        "output_duration": 0.5,
        "rendered_rgb_sha256": frame_digest.hexdigest(),
        "ai_guidance_metrics": {"enabled": False},
    }), encoding="utf-8")

    identity = cache.identify(vfr_video, _settings())
    legacy = cache.find_legacy_lossless_entry(identity)
    assert legacy is not None
    entry, stats, was_hit = repack_legacy_cache(cache, identity, legacy)

    assert was_hit is False
    assert stats.frames == 4
    assert entry.video_path.suffix == ".mkv"
    assert entry.metadata["migrated_from_format"] == "png/avi"
    assert not legacy_path.exists()
    assert not legacy_metadata_path.exists()
    assert cache.lookup(identity) is not None
    with VideoSource(vfr_video) as original, VideoSource(entry.video_path) as repacked:
        original_frames, repacked_frames = list(original), list(repacked)
    assert [frame.timestamp for frame in repacked_frames] == pytest.approx(
        [frame.timestamp for frame in original_frames], abs=0.00051
    )
    assert [frame.image.tobytes() for frame in repacked_frames] == [
        frame.image.tobytes() for frame in original_frames
    ]


def test_invalid_metadata_and_corrupted_output_are_cache_misses(
    tmp_path: Path, vfr_video: Path
) -> None:
    cache = PreRenderedVideoCache(tmp_path / "cache")
    identity = cache.identify(vfr_video, _settings())
    video, metadata = cache.paths(identity)
    identity.source_directory.mkdir(parents=True)
    video.write_bytes(b"broken")
    metadata.write_text(json.dumps({"complete": False}), encoding="utf-8")
    assert cache.lookup(identity) is None


def test_failed_generation_removes_only_its_temporary_output(
    tmp_path: Path, vfr_video: Path
) -> None:
    cache = PreRenderedVideoCache(tmp_path / "cache")
    identity = cache.identify(vfr_video, _settings())
    renderer = RasterRenderer(fail=True)
    with pytest.raises(VideoCacheError, match="Could not build"):
        build_pre_rendered_video(cache, identity, _settings(), renderer, _atlas())
    video, metadata = cache.paths(identity)
    assert not video.exists()
    assert not metadata.exists()
    leftovers = [path.name for path in identity.source_directory.iterdir() if path.name != ".cache.lock"]
    assert leftovers == []


def test_keyboard_interrupt_cleans_partial_cache_output(tmp_path: Path, vfr_video: Path) -> None:
    cache = PreRenderedVideoCache(tmp_path / "cache")
    identity = cache.identify(vfr_video, _settings())

    def interrupt(_frames, _elapsed, _duration):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        build_pre_rendered_video(
            cache, identity, _settings(), RasterRenderer(), _atlas(), progress=interrupt
        )
    video, metadata = cache.paths(identity)
    assert not video.exists() and not metadata.exists()
    assert [
        item.name for item in identity.source_directory.iterdir()
        if item.name != ".cache.lock"
    ] == []


def test_clear_cache_removes_owned_entries_but_not_unrelated_files(
    tmp_path: Path, vfr_video: Path
) -> None:
    cache = PreRenderedVideoCache(tmp_path / "cache")
    identity = cache.identify(vfr_video, _settings())
    video, metadata = cache.paths(identity)
    identity.source_directory.mkdir(parents=True)
    video.write_bytes(b"generated")
    metadata.write_text("{}", encoding="utf-8")
    unrelated = identity.source_directory / "notes.txt"
    unrelated.write_text("keep", encoding="utf-8")

    removed, size = cache.clear_source(vfr_video)
    assert removed == 2
    assert size == len(b"generated") + 2
    assert not video.exists() and not metadata.exists()
    assert unrelated.read_text(encoding="utf-8") == "keep"


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, duration: float) -> None:
        self.now += duration


class FakeCachedSource:
    def __init__(self) -> None:
        self.path = Path("synthetic-cache")
        self.metadata = type("Metadata", (), {"duration": 0.2, "frame_rate": 10.0})()
        self.frames = [
            VideoFrame(Image.new("RGB", (2, 2), (i, 0, 0)), i / 10, i)
            for i in range(3)
        ]
        self.index = 0
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        if self.index >= len(self.frames):
            raise StopIteration
        frame = self.frames[self.index]
        self.index += 1
        return frame

    def restart(self):
        self.index = 0

    def close(self):
        self.closed = True


class FakeRasterDisplay:
    def __init__(self) -> None:
        self.frames = []
        self.closed = False

    def process_events(self):
        return True

    def render_raster_image(self, image):
        self.frames.append(image.copy())

    def close(self):
        self.closed = True


def test_cached_playback_only_decodes_and_displays_raster_frames(monkeypatch) -> None:
    import converter
    import video_analysis

    def forbidden(*_args, **_kwargs):
        raise AssertionError("cached playback must not perform ASCII analysis")

    monkeypatch.setattr(converter, "convert_image_to_cells", forbidden)
    monkeypatch.setattr(video_analysis, "analyze_directions", forbidden)
    clock = FakeClock()
    source, renderer = FakeCachedSource(), FakeRasterDisplay()
    stats = CachedVideoPlayback(
        source, renderer, clock=clock, sleeper=clock.sleep
    ).run()
    assert stats.frames_rendered == 3
    assert stats.dropped_frames == 0
    assert [frame.getpixel((0, 0))[0] for frame in renderer.frames] == [0, 1, 2]
    assert source.closed and renderer.closed


def test_cached_playback_loops_using_source_duration() -> None:
    clock = FakeClock()
    source, renderer = FakeCachedSource(), FakeRasterDisplay()
    stats = CachedVideoPlayback(
        source, renderer, loop=True, clock=clock, sleeper=clock.sleep,
        duration=0.3, frame_rate=10.0,
    ).run(max_frames=5)
    assert stats.frames_rendered == 5
    assert [frame.getpixel((0, 0))[0] for frame in renderer.frames] == [0, 1, 2, 0, 1]
    assert source.closed and renderer.closed

