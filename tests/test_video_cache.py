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
    old_video = identity.source_directory / f"{'a' * 64}.avi"
    old_metadata = old_video.with_suffix(".json")
    old_video.write_bytes(b"old cache")
    old_metadata.write_text("{}", encoding="utf-8")
    unrelated_avi = identity.source_directory / "unrelated.avi"
    unrelated_avi.write_bytes(b"not a generated cache")
    unrelated = identity.source_directory / "notes.txt"
    unrelated.write_text("keep", encoding="utf-8")

    removed, size = cache.clear_source(vfr_video)
    assert removed == 4
    assert size == len(b"generated") + len(b"old cache") + 4
    assert not video.exists() and not metadata.exists()
    assert not old_video.exists() and not old_metadata.exists()
    assert unrelated.read_text(encoding="utf-8") == "keep"
    assert unrelated_avi.read_bytes() == b"not a generated cache"
    assert (identity.source_directory / ".cache.lock").is_file()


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


def test_default_text_reuses_prior_text_cache_but_not_graphics(tmp_path, vfr_video) -> None:
    cache = PreRenderedVideoCache(tmp_path / "cache")
    default = resolve_quality("balanced", is_video=True)
    previous_text = resolve_quality("balanced", is_video=True, text_only=True)
    graphics = resolve_quality("balanced", is_video=True, graphics_glyphs=True)
    assert graphics.as_metadata() == {**PRESETS["balanced"].as_metadata(), "background_fill": False}
    keys = [cache.identify(vfr_video, _settings(preset)).key for preset in (default, previous_text, graphics)]
    assert keys[0] == keys[1] != keys[2]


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


def test_quick_build_keeps_frame_count_timing_and_standard_cache_identity(
    tmp_path, vfr_video, monkeypatch,
):
    import builtins
    import video_analysis
    from video_cache import QUICK_GLYPH_MATCHER_VERSION

    def forbid_directions(*args, **kwargs):
        pytest.fail("quick build must not do temporal, spatial, or shape scoring")

    monkeypatch.setattr(video_analysis, "VideoFrameAnalyzer", forbid_directions)
    cache = PreRenderedVideoCache(tmp_path / "cache")
    atlas = _atlas()
    font = tmp_path / "font.ttf"
    font.write_bytes(b"test")
    args = dict(
        source_size=(32, 24), grid_size=(16, 12), output_resolution=(32, 24),
        font_path=font, font_size=12, antialias=True, cell_size=(2, 2),
        charset=atlas.charset, color_mode="truecolor", background_color=(0, 0, 0),
        monochrome_color=(230, 230, 230), char_aspect_ratio=1, width_override=None,
    )
    standard = make_render_settings(**args)
    assert standard == make_render_settings(**args, quick_build=False)
    original_import = builtins.__import__

    def without_acceleration(name, *args, **kwargs):
        if name in ("numpy", "cv2"):
            pytest.fail("the quick render path must not require NumPy or OpenCV")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_acceleration)
    quick = make_render_settings(**args, quick_build=True)
    assert quick["glyphs"]["matcher"] == QUICK_GLYPH_MATCHER_VERSION
    assert not quick["temporal_stability"]["enabled"] and not quick["direction"]["enabled"]
    identity = cache.identify(vfr_video, quick)
    assert identity.key != cache.identify(vfr_video, standard).key

    renderer = CellRecordingRenderer()
    entry, stats, hit = build_pre_rendered_video(cache, identity, quick, renderer, atlas)
    assert hit is False and stats.frames == 4
    assert stats.direction_seconds == stats.glyph_matching_seconds == 0
    assert len(renderer.cell_frames) == 4
    assert all(
        32 <= ord(cell.character) <= 126 and cell.background is None
        for frame in renderer.cell_frames for row in frame for cell in row
    )
    assert entry.metadata["rendered_rgb_sha256"] == renderer.digest.hexdigest()
    with VideoSource(entry.video_path) as output:
        frames = list(output)
    assert [f.timestamp for f in frames] == pytest.approx([0, 0.1, 0.3, 0.4], abs=0.00051)
    assert [f.image.size for f in frames] == [(32, 24)] * 4
    cached, _, hit = build_pre_rendered_video(
        cache, identity, quick, RasterRenderer(fail=True), None,
    )
    assert hit and cached.video_path == entry.video_path
