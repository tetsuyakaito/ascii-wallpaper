"""Persistent video cache tests using generated PyAV video fixtures."""

from __future__ import annotations

from fractions import Fraction
import hashlib
import json
from pathlib import Path
import sys
import threading
import time
import weakref
import gc

import pytest
from PIL import Image, ImageDraw

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

av = pytest.importorskip("av")

from cached_video_playback import CachedVideoPlayback
from glyph_matching import PRINTABLE_ASCII, GlyphAtlas, GlyphAtlasEntry
from render_presets import PRESETS, resolve_quality
from video_cache import (
    CACHE_ALGORITHM_VERSION,
    GLYPH_MATCHER_VERSION,
    PreRenderedVideoCache,
    VideoCacheError,
    VideoEncoderUnavailableError,
    build_pre_rendered_video,
    ensure_video_encoder_available,
    make_render_settings,
    probe_video_encoder,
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


def _unicode_atlas() -> GlyphAtlas:
    """Atlas whose only ink glyph is the Unicode upper-half block."""
    return GlyphAtlas(
        (
            GlyphAtlasEntry(" ", bytes(4), 0.0, 0.0, 0.0, 0.0, (0.0, 0.0), (0.0, 0.0), (2, 2)),
            GlyphAtlasEntry(
                "▀", bytes((255, 255, 0, 0)), 0.5, 0.0, 0.6, 0.2,
                (0.5, 0.0), (0.5, 0.5), (2, 2),
            ),
        ),
        (2, 2),
        "test-font.ttf",
        12,
        True,
    )


@pytest.fixture
def half_block_video(tmp_path: Path) -> Path:
    """Source frames whose rows alternate light/dark every three pixels."""
    path = tmp_path / "half-block.mkv"
    container = av.open(str(path), mode="w", format="matroska")
    stream = container.add_stream("ffv1", rate=10)
    stream.codec_context.width = 32
    stream.codec_context.height = 24
    stream.codec_context.pix_fmt = "bgr0"
    stream.time_base = Fraction(1, 1000)
    image = Image.new("RGB", (32, 24))
    draw = ImageDraw.Draw(image)
    # 24 source rows resize to 8 matcher rows (four 2-row cells): light top
    # half, dark bottom half in every cell.
    for band in range(8):
        fill = (235, 235, 235) if band % 2 == 0 else (20, 20, 20)
        draw.rectangle((0, band * 3, 31, band * 3 + 2), fill=fill)
    for index, pts in enumerate((0, 100)):
        frame = av.VideoFrame.from_image(image)
        frame.pts = pts
        frame.time_base = Fraction(1, 1000)
        for packet in stream.encode(frame):
            container.mux(packet)
    for packet in stream.encode():
        container.mux(packet)
    container.close()
    return path


def _settings(render_preset=None) -> dict:
    return {
        "algorithm_version": CACHE_ALGORITHM_VERSION,
        "source_dimensions": [32, 24],
        "output_resolution": [32, 24],
        "output_grid": [8, 4],
        "font": {"path": "test-font.ttf", "size": 12},
        "glyphs": {
            "charset": render_preset.charset if render_preset is not None else " #",
            "matcher": GLYPH_MATCHER_VERSION,
        },
        "color": {
            "mode": "truecolor",
            "background": [0, 0, 0],
            "monochrome_foreground": [230, 230, 230],
            "reconstruction": False,
        },
        "geometry": {"char_aspect_ratio": 0.5, "fit": "centered-contain", "crop": False},
        "render": (
            render_preset.as_metadata() if render_preset is not None else None
        ),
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


class CellRecordingRenderer(RasterRenderer):
    """Raster renderer that also retains the cells handed to it."""

    def __init__(self) -> None:
        super().__init__()
        self.cell_frames = []

    def rasterize_frame(self, frame, resolution):
        self.cell_frames.append(
            tuple(tuple(cell for cell in row) for row in frame.cells)
        )
        return super().rasterize_frame(frame, resolution)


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



def _write_legacy_cache(
    tmp_path: Path,
    source_video: Path,
    *,
    corrupt_pixels: bool = False,
    metadata_overrides: dict | None = None,
):
    cache = PreRenderedVideoCache(tmp_path / "cache")
    legacy_settings = _settings()
    legacy_settings["video"] = {
        "container": "avi", "codec": "png", "pixel_format": "rgb24", "audio": False,
    }
    legacy_identity = cache.identify(source_video, legacy_settings)
    legacy_path = legacy_identity.source_directory / f"{legacy_identity.key}.avi"
    legacy_path.parent.mkdir(parents=True)
    legacy_metadata_path = legacy_identity.source_directory / f"{legacy_identity.key}.json"

    output = av.open(str(legacy_path), mode="w", format="avi")
    stream = output.add_stream("png", rate=1000)
    stream.codec_context.width = 32
    stream.codec_context.height = 24
    stream.codec_context.pix_fmt = "rgb24"
    stream.time_base = Fraction(1, 1000)
    first_timestamp = None
    frame_digest = hashlib.sha256()
    timestamp_digest = hashlib.sha256()
    frame_count = 0
    with VideoSource(source_video) as source:
        for source_frame in source:
            if first_timestamp is None:
                first_timestamp = source_frame.timestamp
            relative = source_frame.timestamp - first_timestamp
            timestamp_digest.update(f"{relative:.9f}\n".encode("ascii"))
            image = source_frame.image.convert("RGB")
            frame_digest.update(image.tobytes())
            encoded_image = image
            if corrupt_pixels:
                encoded_image = image.copy()
                encoded_image.putpixel((0, 0), (255, 255, 255))
            frame = av.VideoFrame.from_image(encoded_image)
            frame.pts = round(relative * 1000)
            frame.time_base = Fraction(1, 1000)
            for packet in stream.encode(frame):
                output.mux(packet)
            frame_count += 1
    for packet in stream.encode():
        output.mux(packet)
    output.close()
    legacy_stat = legacy_path.stat()
    metadata = {
        "complete": True,
        "cache_key": legacy_identity.key,
        "source_path": str(source_video.resolve()),
        "source_sha256": legacy_identity.source_sha256,
        "settings": legacy_identity.settings,
        "output_resolution": [32, 24],
        "output_container": "avi",
        "output_codec": "png",
        "output_pixel_format": "rgb24",
        "output_bytes": legacy_stat.st_size,
        "output_mtime_ns": legacy_stat.st_mtime_ns,
        "output_frame_count": frame_count,
        "timestamp_origin": first_timestamp,
        "timestamp_error_max_seconds": 0.0,
        "source_presentation_timestamps_sha256": timestamp_digest.hexdigest(),
        "output_duration": 0.5,
        "rendered_rgb_sha256": frame_digest.hexdigest(),
        "ai_guidance_metrics": {"enabled": False},
    }
    if metadata_overrides:
        metadata.update(metadata_overrides)
    legacy_metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
    identity = cache.identify(source_video, _settings())
    legacy = cache.find_legacy_lossless_entry(identity)
    assert legacy is not None
    return cache, identity, legacy, legacy_path, legacy_metadata_path


def test_legacy_repack_rejects_corrupted_decoded_pixels(
    tmp_path: Path, vfr_video: Path
) -> None:
    cache, identity, legacy, legacy_path, legacy_metadata_path = _write_legacy_cache(
        tmp_path, vfr_video, corrupt_pixels=True
    )
    with pytest.raises(VideoCacheError, match="RGB pixels do not match"):
        repack_legacy_cache(cache, identity, legacy)
    video_path, metadata_path = cache.paths(identity)
    assert not video_path.exists() and not metadata_path.exists()
    assert legacy_path.exists() and legacy_metadata_path.exists()
    leftovers = sorted(
        path.name for path in identity.source_directory.iterdir()
        if path.name != ".cache.lock"
    )
    assert leftovers == sorted([legacy_path.name, legacy_metadata_path.name])


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"rendered_rgb_sha256": "0" * 64}, "RGB pixels do not match"),
        ({"output_frame_count": 5}, "frame count 4 does not match metadata frame count 5"),
        (
            {"source_presentation_timestamps_sha256": "not-a-hex-digest"},
            "timestamp digest metadata is invalid",
        ),
    ],
)
def test_legacy_repack_rejects_mismatched_metadata(
    tmp_path: Path, vfr_video: Path, overrides: dict, message: str
) -> None:
    cache, identity, legacy, legacy_path, legacy_metadata_path = _write_legacy_cache(
        tmp_path, vfr_video, metadata_overrides=overrides
    )
    with pytest.raises(VideoCacheError, match=message):
        repack_legacy_cache(cache, identity, legacy)
    video_path, metadata_path = cache.paths(identity)
    assert not video_path.exists() and not metadata_path.exists()
    assert legacy_path.exists() and legacy_metadata_path.exists()
    assert not [p for p in identity.source_directory.iterdir() if ".tmp-" in p.name]


def test_legacy_repack_accepts_full_precision_source_timestamp_digest(
    tmp_path: Path, vfr_video: Path
) -> None:
    # Legacy AVIs store millisecond-quantized timestamps, while the stored
    # source digest covers full-precision source timestamps (e.g. 30 FPS).
    # Repack must not compare those two different byte streams directly.
    full_precision_digest = hashlib.sha256(b"0.033333333\n0.066666667\n").hexdigest()
    cache, identity, legacy, legacy_path, legacy_metadata_path = _write_legacy_cache(
        tmp_path,
        vfr_video,
        metadata_overrides={
            "source_presentation_timestamps_sha256": full_precision_digest
        },
    )
    entry, stats, was_hit = repack_legacy_cache(cache, identity, legacy)
    assert was_hit is False
    assert stats.frames == 4
    assert cache.lookup(identity) is not None
    assert not legacy_path.exists() and not legacy_metadata_path.exists()
    assert entry.metadata["source_presentation_timestamps_sha256"] == full_precision_digest


def test_failed_force_rebuild_preserves_existing_cache(
    tmp_path: Path, vfr_video: Path, monkeypatch
) -> None:
    import video_cache

    cache = PreRenderedVideoCache(tmp_path / "cache")
    identity = cache.identify(vfr_video, _settings())
    original, _stats, _hit = build_pre_rendered_video(
        cache, identity, _settings(), RasterRenderer(), _atlas()
    )
    original_video_bytes = original.video_path.read_bytes()
    original_metadata = original.metadata_path.read_bytes()

    with pytest.raises(VideoCacheError):
        build_pre_rendered_video(
            cache, identity, _settings(), RasterRenderer(fail=True), _atlas(), force=True
        )
    assert cache.lookup(identity) is not None
    assert original.video_path.read_bytes() == original_video_bytes
    assert original.metadata_path.read_bytes() == original_metadata

    def fail_metadata(*_args, **_kwargs):
        raise OSError("simulated disk full")

    monkeypatch.setattr(video_cache, "_atomic_write_json", fail_metadata)
    with pytest.raises(VideoCacheError, match="Could not build"):
        build_pre_rendered_video(
            cache, identity, _settings(), RasterRenderer(), _atlas(), force=True
        )
    assert cache.lookup(identity) is not None
    assert original.video_path.read_bytes() == original_video_bytes
    assert original.metadata_path.read_bytes() == original_metadata
    assert not [p for p in identity.source_directory.iterdir() if ".bak-" in p.name]


def test_failed_repack_after_video_replace_cleans_up_new_entry(
    tmp_path: Path, vfr_video: Path, monkeypatch
) -> None:
    import video_cache

    cache, identity, legacy, legacy_path, legacy_metadata_path = _write_legacy_cache(
        tmp_path, vfr_video
    )

    def fail_metadata(*_args, **_kwargs):
        raise OSError("simulated disk full")

    monkeypatch.setattr(video_cache, "_atomic_write_json", fail_metadata)
    with pytest.raises(VideoCacheError, match="Could not repack"):
        repack_legacy_cache(cache, identity, legacy)

    video_path, metadata_path = cache.paths(identity)
    assert not video_path.exists() and not metadata_path.exists()
    assert legacy_path.exists() and legacy_metadata_path.exists()
    assert not [p for p in identity.source_directory.iterdir() if ".tmp-" in p.name]


def test_repack_removes_stale_temporary_files(
    tmp_path: Path, vfr_video: Path
) -> None:
    cache, identity, legacy, _legacy_path, _legacy_metadata_path = _write_legacy_cache(
        tmp_path, vfr_video
    )
    stale_video = identity.source_directory / f"{identity.key}.tmp-999-dead.mkv"
    stale_json = identity.source_directory / f"{identity.key}.tmp-999-dead.json"
    stale_video.write_bytes(b"partial")
    stale_json.write_text("{}", encoding="utf-8")

    entry, stats, was_hit = repack_legacy_cache(cache, identity, legacy)

    assert was_hit is False
    assert stats.frames == 4
    assert not stale_video.exists() and not stale_json.exists()
    assert cache.lookup(identity) is not None


def test_generation_removes_stale_temporary_files(
    tmp_path: Path, vfr_video: Path
) -> None:
    cache = PreRenderedVideoCache(tmp_path / "cache")
    identity = cache.identify(vfr_video, _settings())
    identity.source_directory.mkdir(parents=True)
    stale_video = identity.source_directory / f"{identity.key}.tmp-999-dead.mkv"
    stale_video.write_bytes(b"partial")

    entry, stats, was_hit = build_pre_rendered_video(
        cache, identity, _settings(), RasterRenderer(), _atlas()
    )

    assert was_hit is False and stats.frames == 4
    assert not stale_video.exists()
    assert entry.video_path.exists()


def test_cache_build_with_preset_uses_background_fill_and_unicode_glyphs(
    tmp_path: Path, half_block_video: Path
) -> None:
    preset = PRESETS["balanced"]
    settings = _settings(preset)
    cache = PreRenderedVideoCache(tmp_path / "cache")
    identity = cache.identify(half_block_video, settings)
    renderer = CellRecordingRenderer()

    entry, stats, hit = build_pre_rendered_video(
        cache,
        identity,
        settings,
        renderer,
        _unicode_atlas(),
        render_preset=preset,
    )

    assert hit is False
    assert stats.frames == 2
    cells = [
        cell for frame in renderer.cell_frames for row in frame for cell in row
    ]
    assert cells
    assert {cell.character for cell in cells} == {"▀"}
    assert all(cell.background is not None for cell in cells)
    assert entry.metadata["settings"]["render"] == preset.as_metadata()
    assert entry.metadata["settings"]["render"]["background_fill"] is True
    assert entry.metadata["settings"]["glyphs"]["charset"] == preset.charset


def test_cache_build_derives_render_preset_from_settings(
    tmp_path: Path, half_block_video: Path, monkeypatch
) -> None:
    import video_analysis

    preset = PRESETS["balanced"]
    settings = _settings(preset)
    cache = PreRenderedVideoCache(tmp_path / "cache")
    identity = cache.identify(half_block_video, settings)
    seen = {}
    real_analyzer = video_analysis.VideoFrameAnalyzer

    class SpyAnalyzer(real_analyzer):
        def __init__(self, **kwargs) -> None:
            seen["preset"] = kwargs.get("render_preset")
            super().__init__(**kwargs)

    monkeypatch.setattr(video_analysis, "VideoFrameAnalyzer", SpyAnalyzer)
    entry, stats, hit = build_pre_rendered_video(
        cache, identity, settings, RasterRenderer(), _unicode_atlas()
    )

    assert hit is False and stats.frames == 2
    assert seen["preset"] == preset


def test_quality_presets_and_glyph_only_have_distinct_cache_keys(
    tmp_path: Path, vfr_video: Path
) -> None:
    font = tmp_path / "test.ttf"
    font.write_bytes(b"font bytes")
    common = dict(
        source_size=(32, 24),
        grid_size=(8, 4),
        output_resolution=(32, 24),
        font_path=font,
        font_size=12,
        antialias=True,
        cell_size=(2, 2),
        color_mode="truecolor",
        background_color=(0, 0, 0),
        monochrome_color=(230, 230, 230),
        char_aspect_ratio=0.5,
        width_override=None,
    )
    balanced = PRESETS["balanced"]
    detailed = PRESETS["detailed"]
    glyph_only = resolve_quality("balanced", is_video=True, glyph_only=True)
    settings_balanced = make_render_settings(
        **common, charset=balanced.charset, render_preset=balanced
    )
    settings_detailed = make_render_settings(
        **common, charset=detailed.charset, render_preset=detailed
    )
    settings_glyph_only = make_render_settings(
        **common, charset=glyph_only.charset, render_preset=glyph_only
    )

    assert settings_balanced["render"] == balanced.as_metadata()
    assert settings_glyph_only["render"]["background_fill"] is False
    assert settings_balanced["glyphs"]["charset"] == balanced.charset

    cache = PreRenderedVideoCache(tmp_path / "cache")
    keys = {
        cache.identify(vfr_video, settings_balanced).key,
        cache.identify(vfr_video, settings_detailed).key,
        cache.identify(vfr_video, settings_glyph_only).key,
    }
    assert len(keys) == 3

    # Old ink-only rasters must not alias the same preset with corrected pixels.
    new_key = cache.identify(vfr_video, settings_glyph_only).key
    for version in (2, 3):
        old = json.loads(json.dumps(settings_glyph_only))
        old["algorithm_version"] = f"wallpaper-ascii-raster-v{version}"
        old["glyphs"]["matcher"] = f"font-atlas-pixel-and-direction-v{version}"
        assert cache.identify(vfr_video, old).key != new_key


def test_probe_encoder_available_in_test_environment() -> None:
    available, reason = probe_video_encoder()
    assert available is True, reason
    assert ensure_video_encoder_available() is None


def test_unavailable_encoder_reports_clear_error_and_fails_before_writing(
    tmp_path: Path, vfr_video: Path, monkeypatch
) -> None:
    import video_cache

    monkeypatch.setattr(
        video_cache, "probe_video_encoder", lambda: (False, "missing libx264rgb")
    )
    cache = PreRenderedVideoCache(tmp_path / "cache")
    identity = cache.identify(vfr_video, _settings())
    with pytest.raises(VideoEncoderUnavailableError, match="missing libx264rgb"):
        build_pre_rendered_video(cache, identity, _settings(), RasterRenderer(), _atlas())
    assert not identity.source_directory.exists()

    cache2, identity2, legacy, _legacy_path, _legacy_metadata_path = _write_legacy_cache(
        tmp_path / "legacy", vfr_video
    )
    with pytest.raises(VideoEncoderUnavailableError, match="missing libx264rgb"):
        repack_legacy_cache(cache2, identity2, legacy)


def test_lookup_waits_for_exclusive_cache_lock(
    tmp_path: Path, vfr_video: Path
) -> None:
    cache = PreRenderedVideoCache(tmp_path / "cache")
    identity = cache.identify(vfr_video, _settings())
    identity.source_directory.mkdir(parents=True)
    started = threading.Event()
    finished = threading.Event()

    def peek():
        started.set()
        result = cache.lookup(identity)
        finished.set()
        return result

    with cache.locked(identity):
        thread = threading.Thread(target=peek)
        thread.start()
        assert started.wait(1.0)
        assert not finished.wait(0.05)
    assert finished.wait(1.0)
    thread.join(1.0)
    assert not thread.is_alive()


@pytest.mark.parametrize("action", ("lookup", "clear"))
def test_cache_contention_reports_and_times_out_without_unlocking_writer(
    tmp_path: Path, vfr_video: Path, monkeypatch, capsys, action: str
) -> None:
    import video_cache

    monkeypatch.setattr(video_cache, "_CACHE_LOCK_TIMEOUT_SECONDS", 0.03)
    monkeypatch.setattr(video_cache, "_CACHE_LOCK_POLL_SECONDS", 0.005)
    cache = PreRenderedVideoCache(tmp_path / "cache")
    first = cache.identify(vfr_video, {"width": 80})
    second = cache.identify(vfr_video, {"width": 120})
    assert first.key != second.key
    assert first.source_directory == second.source_directory

    with cache.locked(first):
        temporary = first.source_directory / f"{first.key}.tmp-test.mkv"
        temporary.write_bytes(b"writer owns this file")
        operation = (lambda: cache.lookup(second)) if action == "lookup" else (
            lambda: cache.clear_source(vfr_video)
        )
        started = time.monotonic()
        with pytest.raises(VideoCacheError, match=r"still locked after 0\.03s"):
            operation()
        assert time.monotonic() - started >= 0.03
        assert capsys.readouterr().err.count("Waiting for the video cache lock") == 1
        assert temporary.is_file()

    assert cache.lookup(second) is None
    assert cache.clear_source(vfr_video) == (1, len(b"writer owns this file"))
    assert (first.source_directory / ".cache.lock").is_file()


def test_open_cached_source_revalidates_and_opens_entry(
    tmp_path: Path, vfr_video: Path
) -> None:
    cache = PreRenderedVideoCache(tmp_path / "cache")
    identity = cache.identify(vfr_video, _settings())
    with pytest.raises(VideoCacheError, match="disappeared"):
        cache.open_cached_source(identity)

    entry, _stats, _hit = build_pre_rendered_video(
        cache, identity, _settings(), RasterRenderer(), _atlas()
    )
    source = cache.open_cached_source(identity, entry)
    try:
        frames = list(source)
    finally:
        source.close()
    assert len(frames) == 4


def test_cache_identity_tracks_guidance_and_version_identity(
    tmp_path: Path, vfr_video: Path
) -> None:
    font = tmp_path / "test.ttf"
    font.write_bytes(b"font bytes")
    common = dict(
        source_size=(32, 24),
        grid_size=(8, 4),
        output_resolution=(32, 24),
        font_path=font,
        font_size=12,
        antialias=True,
        cell_size=(2, 2),
        charset=PRINTABLE_ASCII,
        color_mode="truecolor",
        background_color=(0, 0, 0),
        monochrome_color=(230, 230, 230),
        char_aspect_ratio=0.5,
        width_override=None,
    )
    settings_off = make_render_settings(**common, ai_guidance_enabled=False)
    settings_on = make_render_settings(
        **common, ai_guidance_enabled=True, ai_model="gemini-test-a"
    )
    settings_model = make_render_settings(
        **common, ai_guidance_enabled=True, ai_model="gemini-test-b"
    )
    assert settings_off["algorithm_version"] == CACHE_ALGORITHM_VERSION
    assert settings_off["glyphs"]["matcher"] == GLYPH_MATCHER_VERSION
    assert settings_off["ai_guidance"] is False
    assert settings_on["ai_guidance"]["model"] == "gemini-test-a"
    cache = PreRenderedVideoCache(tmp_path / "cache")
    key_off = cache.identify(vfr_video, settings_off).key
    key_on = cache.identify(vfr_video, settings_on).key
    key_model = cache.identify(vfr_video, settings_model).key
    assert len({key_off, key_on, key_model}) == 3


@pytest.mark.parametrize(
    "kwargs",
    [
        {"duration": 0},
        {"duration": -0.5},
        {"duration": float("nan")},
        {"duration": float("inf")},
        {"frame_rate": 0},
        {"frame_rate": -10},
        {"frame_rate": float("nan")},
        {"frame_rate": float("inf")},
        {"speed": 0},
        {"speed": float("nan")},
    ],
)
def test_cached_playback_rejects_invalid_timing_inputs(kwargs) -> None:
    source, display = FakeCachedSource(), FakeRasterDisplay()
    with pytest.raises(ValueError):
        CachedVideoPlayback(source, display, clock=FakeClock(), sleeper=lambda _s: None, **kwargs)


def test_cached_playback_ignores_invalid_source_timing_metadata() -> None:
    class InvalidMetadataSource(FakeCachedSource):
        def __init__(self) -> None:
            super().__init__()
            self.metadata = type(
                "Metadata", (), {"duration": float("nan"), "frame_rate": float("inf")}
            )()

    clock = FakeClock()
    source, renderer = InvalidMetadataSource(), FakeRasterDisplay()
    stats = CachedVideoPlayback(
        source, renderer, loop=True, clock=clock, sleeper=clock.sleep
    ).run(max_frames=4)
    assert stats.frames_rendered == 4
    assert [frame.getpixel((0, 0))[0] for frame in renderer.frames] == [0, 1, 2, 0]
