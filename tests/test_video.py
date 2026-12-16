"""Video decoding and timestamp playback tests with generated fixtures."""

from __future__ import annotations

from fractions import Fraction
import math
from pathlib import Path
import sys

import pytest
from PIL import Image
from PIL import ImageDraw
from PIL import ImageChops

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

av = pytest.importorskip("av")
from video_playback import VideoPlayback
from video_source import VideoFrame, VideoSource, VideoSourceError
from video_analysis import DirectionCell, GlyphProfile, VideoFrameAnalyzer, analyze_directions
import converter
from render_presets import PRESETS, resolve_quality
from scene_guidance import GuidanceGrid, guidance_to_grid, parse_guidance
from glyph_matching import GlyphAtlas, GlyphAtlasEntry


@pytest.fixture
def generated_video(tmp_path: Path) -> Path:
    path = tmp_path / "tiny.mp4"
    container = av.open(str(path), mode="w")
    stream = container.add_stream("mpeg4", rate=5)
    stream.codec_context.width = 32
    stream.codec_context.height = 24
    stream.codec_context.pix_fmt = "yuv420p"
    for index, color in enumerate(((255, 0, 0), (0, 255, 0), (0, 0, 255))):
        image = Image.new("RGB", (32, 24), color)
        frame = av.VideoFrame.from_image(image)
        frame.pts = index
        frame.time_base = Fraction(1, 5)
        for packet in stream.encode(frame):
            container.mux(packet)
    for packet in stream.encode():
        container.mux(packet)
    container.close()
    return path


def test_video_metadata_incremental_frames_and_cleanup(generated_video: Path) -> None:
    source = VideoSource(generated_video)
    assert source.metadata.width == 32
    assert source.metadata.height == 24
    assert source.metadata.frame_rate == pytest.approx(5)
    assert source.metadata.duration and source.metadata.duration > 0
    first = next(source)
    second = next(source)
    assert first.index == 0 and second.index == 1
    assert first.image.mode == "RGB"
    assert second.timestamp > first.timestamp
    source.close()
    with pytest.raises(StopIteration):
        next(source)


def test_video_source_restart_and_corrupted_input(tmp_path: Path, generated_video: Path) -> None:
    source = VideoSource(generated_video)
    first = next(source)
    source.restart()
    assert next(source).timestamp == pytest.approx(first.timestamp)
    source.close()
    bad = tmp_path / "broken.mp4"
    bad.write_bytes(b"not a video")
    with pytest.raises(VideoSourceError):
        VideoSource(bad)


def test_video_source_failed_restart_closes_partially_opened_resources(
    generated_video: Path,
) -> None:
    class FailingStream:
        def __init__(self) -> None:
            self.closed = False
            self.codec_context = type(
                "Context", (), {"width": 32, "height": 24, "name": "mpeg4"}
            )()
            self.time_base = Fraction(1, 5)
            self.average_rate = 5
            self.base_rate = None
            self.guessed_rate = None
            self.duration = 1
            self.start_time = 0

        def close(self) -> None:
            self.closed = True

    class FailingContainer:
        def __init__(self, stream: FailingStream) -> None:
            self.closed = False
            self.streams = type("Streams", (), {"video": [stream]})()

        def decode(self, _stream):
            raise RuntimeError("decode setup exploded")

        def close(self) -> None:
            self.closed = True

    source = VideoSource(generated_video)
    next(source)
    stream = FailingStream()
    container = FailingContainer(stream)

    class FailingAv:
        time_base = av.time_base

        @staticmethod
        def open(*_args, **_kwargs):
            return container

    source._av = FailingAv()
    with pytest.raises(VideoSourceError, match="Could not restart video"):
        source.restart()
    assert container.closed
    assert stream.closed
    assert source._container is None
    assert source._stream is None
    with pytest.raises(StopIteration):
        next(source)
    source.close()


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, duration: float) -> None:
        self.now += duration


class FakeSource:
    def __init__(self, timestamps: list[float], *, duration: float | None = None) -> None:
        self.path = Path("generated-fake-video")
        self.metadata = type("Metadata", (), {"duration": duration, "frame_rate": 10.0})()
        self.frames = [
            VideoFrame(Image.new("RGB", (2, 2), (i, 0, 0)), pts, i)
            for i, pts in enumerate(timestamps)
        ]
        self._index = 0
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        if self._index >= len(self.frames):
            raise StopIteration
        frame = self.frames[self._index]
        self._index += 1
        return frame

    def restart(self) -> None:
        self._index = 0

    def close(self) -> None:
        self.closed = True


class FakeRenderer:
    def __init__(self) -> None:
        self.frames = []
        self.closed = False

    def process_events(self) -> bool:
        return True

    def render_frame(self, frame, performance=None) -> None:
        self.frames.append(frame)

    def close(self) -> None:
        self.closed = True


def _cell_frame(image, **kwargs):
    return [[converter.RenderedCell(".", 128, 128, 128)]]


def test_playback_uses_variable_timestamps_directly_and_closes_resources() -> None:
    clock, source, renderer = FakeClock(), FakeSource([5.0, 5.04, 5.3]), FakeRenderer()
    playback = VideoPlayback(
        source, renderer, output_width=4, clock=clock, sleeper=clock.sleep,
        convert_frame=_cell_frame,
    )
    stats = playback.run()
    assert [frame.timestamp for frame in renderer.frames] == [5.0, 5.04, 5.3]
    assert stats.frames_rendered == 3
    assert renderer.frames[1].width == 1
    assert source.closed and renderer.closed


def test_playback_drops_due_frames_when_conversion_falls_behind() -> None:
    clock, source, renderer = FakeClock(), FakeSource([0, .05, .1, .15, .2]), FakeRenderer()

    def slow_convert(image, **kwargs):
        clock.now += .12
        return _cell_frame(image)

    stats = VideoPlayback(
        source, renderer, output_width=4, clock=clock, sleeper=clock.sleep,
        convert_frame=slow_convert,
    ).run()
    assert stats.dropped_frames > 0
    assert len(renderer.frames) < 5


def test_pause_resume_restart_and_looping() -> None:
    clock, source, renderer = FakeClock(), FakeSource([2.0, 2.1], duration=.2), FakeRenderer()
    playback = VideoPlayback(
        source, renderer, output_width=4, clock=clock, sleeper=clock.sleep,
        loop=True, convert_frame=_cell_frame,
    )
    playback.pause()
    clock.sleep(.5)
    playback.resume()
    assert not playback.paused
    playback.restart()
    assert source._index == 0
    stats = playback.run(max_frames=3)
    assert stats.frames_rendered == 3
    assert renderer.frames[-1].timestamp == pytest.approx(2.0)


def _stripe_image(angle: float, size=(256, 128)) -> Image.Image:
    image = Image.new("RGB", size, (20, 20, 20))
    draw = ImageDraw.Draw(image)
    ux, uy = math.cos(angle), math.sin(angle)
    nx, ny = -uy, ux
    for offset in range(-300, 301, 9):
        cx, cy = size[0] / 2 + nx * offset, size[1] / 2 + ny * offset
        draw.line(
            (cx - 180 * ux, cy - 180 * uy, cx + 180 * ux, cy + 180 * uy),
            fill=(240, 240, 240), width=2,
        )
    return image


@pytest.mark.parametrize("angle", [0.0, .35, .78, 1.2, 1.55])
def test_structure_tensor_tracks_synthetic_texture_direction(angle: float) -> None:
    directions, _ = analyze_directions(_stripe_image(angle), 8, 4)
    cell = directions[2][4]
    distance = abs((cell.angle - angle + math.pi / 2) % math.pi - math.pi / 2)
    assert distance < .13
    assert cell.coherence > .75


def test_opposite_texture_orientations_combine_with_doubled_angles() -> None:
    import math

    first, _ = analyze_directions(_stripe_image(.47), 8, 4)
    opposite, _ = analyze_directions(_stripe_image(.47 + math.pi), 8, 4)
    assert first[2][4].angle == pytest.approx(opposite[2][4].angle, abs=.02)
    assert first[2][4].coherence == pytest.approx(opposite[2][4].coherence, abs=.03)


def test_flat_region_has_zero_confidence_and_uses_brightness_fallback() -> None:
    flat = Image.new("RGB", (80, 40), (127, 127, 127))
    directions, _ = analyze_directions(flat, 8, 4)
    assert all(cell.coherence == 0 for row in directions for cell in row)
    analyzer = VideoFrameAnalyzer(output_width=8, char_aspect_ratio=.5)
    cell = converter.RenderedCell(".", 120, 120, 120)
    assert analyzer._choose_character(cell, DirectionCell(1.0, .05, 0.1), None) == "."


def test_directional_glyph_selection_uses_density_and_orientation() -> None:
    profiles = {
        " ": GlyphProfile(" ", 0.0, 0.0, 0.0),
        ".": GlyphProfile(".", .08, 0.0, .0),
        "@": GlyphProfile("@", .8, 0.0, .05),
        "-": GlyphProfile("-", .35, 0.0, .95),
        "_": GlyphProfile("_", .34, 0.0, .95),
        "|": GlyphProfile("|", .35, 1.5708, .95),
        "/": GlyphProfile("/", .35, .7854, .95),
        "\\": GlyphProfile("\\", .35, 2.3562, .95),
        "=": GlyphProfile("=", .30, 0.0, .9),
    }
    analyzer = VideoFrameAnalyzer(
        output_width=8, char_aspect_ratio=.5, glyph_profiles=profiles,
        temporal_stability=False,
    )
    source_cell = converter.RenderedCell(".", 128, 128, 128)
    assert analyzer._choose_character(source_cell, DirectionCell(0, .95, .1), None) in ("-", "_")
    assert analyzer._choose_character(source_cell, DirectionCell(1.57, .95, .1), None) == "|"
    assert analyzer._choose_character(source_cell, DirectionCell(3.14, .95, .1), None) in ("-", "_")


def test_colour_solve_preserves_the_cell_average() -> None:
    profiles = {".": GlyphProfile(".", .25, 0, 0)}
    analyzer = VideoFrameAnalyzer(
        output_width=8, char_aspect_ratio=.5, glyph_profiles=profiles,
        temporal_stability=False,
    )
    source = converter.RenderedCell(".", 100, 150, 210)
    foreground, background = analyzer._solve_colors(source, ".")
    coverage = profiles["."].coverage
    reconstructed = tuple(
        round(coverage * ink + (1 - coverage) * backdrop)
        for ink, backdrop in zip(foreground, background)
    )
    assert reconstructed == (100, 150, 210)


def test_video_text_only_color_mode_leaves_cell_backgrounds_empty() -> None:
    analyzer = VideoFrameAnalyzer(
        output_width=8,
        char_aspect_ratio=.5,
        glyph_profiles={".": GlyphProfile(".", .2, 0, 0)},
        temporal_stability=False,
        color_reconstruction=False,
    )
    cells = analyzer.convert(Image.new("RGB", (64, 32), (80, 120, 160)))
    assert cells
    assert all(cell.background is None for row in cells for cell in row)
    assert all((cell.red, cell.green, cell.blue) == (80, 120, 160) for row in cells for cell in row)


def _guidance_atlas_fixture():
    atlas = GlyphAtlas((
        GlyphAtlasEntry(
            "L", bytes((255, 0, 255, 0)), 0.5, 0.0, 0.2, 0.2,
            (0.0, 0.0), (0.0, 0.0), (2, 2),
        ),
        GlyphAtlasEntry(
            "R", bytes((0, 255, 0, 255)), 0.5, 0.0, 0.9, 0.9,
            (0.0, 0.0), (0.0, 0.0), (2, 2),
        ),
    ), (2, 2), "font", 12, True)
    image = Image.new("RGB", (2, 2), (0, 0, 0))
    image.putdata([(255, 0, 0), (0, 255, 0), (255, 0, 0), (0, 255, 0)])
    return atlas, image


def _half_block_atlas() -> GlyphAtlas:
    return GlyphAtlas((
        GlyphAtlasEntry(
            " ", bytes(4), 0.0, 0.0, 0.0, 0.0,
            (0.0, 0.0), (0.0, 0.0), (2, 2),
        ),
        GlyphAtlasEntry(
            "▀", bytes((255, 255, 0, 0)), 0.5, 0.0, 0.6, 0.2,
            (0.5, 0.0), (0.5, 0.5), (2, 2),
        ),
    ), (2, 2), "test-font", 12, True)


def _half_block_image() -> Image.Image:
    image = Image.new("RGB", (4, 4), (20, 20, 20))
    draw = ImageDraw.Draw(image)
    for row in range(0, 4, 2):
        draw.line((0, row, 3, row), fill=(235, 235, 235), width=1)
    return image


def _blank_cell_frame(_image, **_kwargs):
    return [[converter.RenderedCell(" ", 0, 0, 0) for _ in range(2)] for _ in range(2)]


def test_analyzer_passes_render_preset_and_background_fill_to_matcher(monkeypatch) -> None:
    atlas, image = _guidance_atlas_fixture()
    preset = PRESETS["balanced"]
    seen = {}

    def spy(_image, cells, _atlas, **kwargs):
        seen.update(kwargs)
        return [list(row) for row in cells], 0.0

    monkeypatch.setattr("glyph_matching.match_image_cells", spy)
    analyzer = VideoFrameAnalyzer(
        output_width=1,
        char_aspect_ratio=.5,
        temporal_stability=False,
        directional_rendering=False,
        glyph_atlas=atlas,
        render_preset=preset,
        convert_frame=lambda *_args, **_kwargs: [
            [converter.RenderedCell(" ", 0, 0, 0)]
        ],
    )
    analyzer.convert(image)
    assert seen["preset"] is preset
    assert seen["background_fill"] is True


def test_playback_with_render_preset_fills_backgrounds_and_keeps_unicode_glyphs() -> None:
    preset = PRESETS["balanced"]
    atlas = _half_block_atlas()
    image = _half_block_image()
    source = FakeSource([0.0])
    source.frames = [VideoFrame(image, 0.0, 0)]
    renderer = FakeRenderer()
    clock = FakeClock()
    playback = VideoPlayback(
        source,
        renderer,
        output_width=2,
        char_aspect_ratio=.5,
        clock=clock,
        sleeper=clock.sleep,
        convert_frame=_blank_cell_frame,
        temporal_stability=False,
        glyph_profiles={"L": GlyphProfile("L", .5, 0.0, .2)},
        glyph_atlas=atlas,
        render_preset=preset,
    )
    # The calibrated atlas owns selection; profiles must remain uncalibrated.
    assert playback.analyzer.glyph_profiles == {}
    assert playback.analyzer.render_preset is preset
    assert playback.analyzer.background_fill is True

    stats = playback.run()
    assert stats.frames_rendered == 1
    cells = renderer.frames[0].cells
    assert all(cell.character == "▀" for row in cells for cell in row)
    assert all(cell.background is not None for row in cells for cell in row)


def test_render_preset_keeps_guidance_glyph_family_selection() -> None:
    atlas, image = _guidance_atlas_fixture()
    preset = PRESETS["balanced"]
    analyzer = VideoFrameAnalyzer(
        output_width=1,
        char_aspect_ratio=.5,
        temporal_stability=False,
        directional_rendering=False,
        glyph_atlas=atlas,
        render_preset=preset,
        convert_frame=lambda *_args, **_kwargs: [
            [converter.RenderedCell(" ", 0, 0, 0)]
        ],
    )
    unguided = analyzer.convert(image)
    assert unguided[0][0].character == "L"
    analyzer.set_guidance_grid(GuidanceGrid(
        importance=((1.0,),),
        detail=((1.0,),),
        glyph_family=(("texture",),),
    ))
    guided = analyzer.convert(image)
    assert guided[0][0].character == "R"
    assert guided[0][0].background is not None


@pytest.mark.parametrize("directional_rendering", [False, True])
def test_video_frame_analyzer_passes_guidance_to_atlas_matcher(
    directional_rendering: bool,
) -> None:
    atlas, image = _guidance_atlas_fixture()
    convert_frame = lambda _image, **_kwargs: [
        [converter.RenderedCell(" ", 0, 0, 0)]
    ]
    analyzer = VideoFrameAnalyzer(
        output_width=1,
        char_aspect_ratio=.5,
        temporal_stability=False,
        directional_rendering=directional_rendering,
        glyph_atlas=atlas,
        convert_frame=convert_frame,
    )
    unguided = analyzer.convert(image)
    assert unguided[0][0].character == "L"
    assert (unguided[0][0].red, unguided[0][0].green) == (255, 0)
    analyzer.set_guidance_grid(GuidanceGrid(
        importance=((1.0,),),
        detail=((1.0,),),
        glyph_family=(("texture",),),
    ))
    guided = analyzer.convert(image)
    assert guided[0][0].character == "R"
    assert (guided[0][0].red, guided[0][0].green) == (0, 255)


def test_playback_with_glyph_atlas_skips_profiles_and_legacy_cell_pass(monkeypatch) -> None:
    atlas, image = _guidance_atlas_fixture()

    class AtlasRenderer(FakeRenderer):
        def __init__(self) -> None:
            super().__init__()
            self.profile_calibrations = 0

        def calibrate_video_glyph_profiles(self):
            self.profile_calibrations += 1
            raise AssertionError("atlas playback must not calibrate glyph profiles")

    def fail_legacy(*_args, **_kwargs):
        raise AssertionError("legacy per-cell choice/color pass must be skipped")

    monkeypatch.setattr(VideoFrameAnalyzer, "_choose_character", fail_legacy)
    monkeypatch.setattr(VideoFrameAnalyzer, "_solve_colors", fail_legacy)
    source = FakeSource([0.0])
    source.frames = [VideoFrame(image, 0.0, 0)]
    renderer = AtlasRenderer()
    clock = FakeClock()
    playback = VideoPlayback(
        source,
        renderer,
        output_width=1,
        char_aspect_ratio=.5,
        glyph_profiles={"L": GlyphProfile("L", .5, 0.0, .2)},
        glyph_atlas=atlas,
        clock=clock,
        sleeper=clock.sleep,
        convert_frame=lambda _image, **_kwargs: [
            [converter.RenderedCell(" ", 0, 0, 0)]
        ],
        temporal_stability=False,
        directional_rendering=True,
    )
    assert playback.analyzer.glyph_profiles == {}
    assert playback.analyzer._directional_profiles == ()
    stats = playback.run()
    assert stats.frames_rendered == 1
    assert renderer.profile_calibrations == 0
    assert renderer.frames[0].cells[0][0].character == "L"


def test_playback_without_glyph_atlas_keeps_calibrated_profile_path(monkeypatch) -> None:
    profiles = {".": GlyphProfile(".", .2, 0.0, 0.0)}
    calls = {"choose": 0, "color": 0}

    class LegacyRenderer(FakeRenderer):
        def __init__(self) -> None:
            super().__init__()
            self.profile_calibrations = 0

        def calibrate_video_glyph_profiles(self):
            self.profile_calibrations += 1
            return profiles

    original_choose = VideoFrameAnalyzer._choose_character
    original_colors = VideoFrameAnalyzer._solve_colors

    def spy_choose(self, *args, **kwargs):
        calls["choose"] += 1
        return original_choose(self, *args, **kwargs)

    def spy_colors(self, *args, **kwargs):
        calls["color"] += 1
        return original_colors(self, *args, **kwargs)

    monkeypatch.setattr(VideoFrameAnalyzer, "_choose_character", spy_choose)
    monkeypatch.setattr(VideoFrameAnalyzer, "_solve_colors", spy_colors)
    clock, source, renderer = FakeClock(), FakeSource([0.0]), LegacyRenderer()
    playback = VideoPlayback(
        source,
        renderer,
        output_width=1,
        char_aspect_ratio=.5,
        clock=clock,
        sleeper=clock.sleep,
        convert_frame=_cell_frame,
        temporal_stability=False,
        directional_rendering=True,
    )
    assert playback.analyzer.glyph_profiles == profiles
    stats = playback.run()
    assert stats.frames_rendered == 1
    assert renderer.profile_calibrations == 1
    assert calls == {"choose": 1, "color": 1}


def test_restart_clears_ai_signature_stale_and_guidance_state() -> None:
    clock, source, renderer = FakeClock(), FakeSource([0.0, 0.1]), FakeRenderer()
    playback = VideoPlayback(
        source, renderer, output_width=4, clock=clock, sleeper=clock.sleep,
        convert_frame=_cell_frame, temporal_stability=False,
    )
    playback.analyzer.set_guidance_grid(GuidanceGrid(
        importance=((1.0,) * 4,),
        detail=((1.0,) * 4,),
        glyph_family=(("texture",) * 4,),
    ))
    playback._ai_signatures = {1: b"old-signature"}
    playback._ai_last_signature = b"old-signature"
    playback._ai_last_submit = 12.5
    playback._ai_result_stale = True
    next(playback.source)
    playback.restart()
    assert playback.source._index == 0
    assert playback.analyzer._guidance_grid is None
    assert playback._ai_signatures == {}
    assert playback._ai_last_signature is None
    assert playback._ai_last_submit == -float("inf")
    assert playback._ai_result_stale is False


def test_wallpaper_glyph_atlas_is_used_by_video_analyzer_without_animation() -> None:
    atlas = GlyphAtlas((
        GlyphAtlasEntry("|", bytes((0, 255, 0, 255)), .5, 0, 1, 0, (0, 0), (0, 0), (2, 2)),
        GlyphAtlasEntry(" ", bytes(4), 0, 0, 0, 0, (0, 0), (0, 0), (2, 2)),
    ), (2, 2), "test-font", 12, True)
    convert_frame = lambda _image, **_kwargs: [[converter.RenderedCell(" ", 0, 0, 0)]]
    analyzer = VideoFrameAnalyzer(
        output_width=1,
        char_aspect_ratio=.5,
        temporal_stability=False,
        directional_rendering=False,
        glyph_atlas=atlas,
        convert_frame=convert_frame,
    )
    frame = Image.new("RGB", (2, 2), (0, 0, 0))
    frame.putdata([(0, 0, 0), (255, 255, 255), (0, 0, 0), (255, 255, 255)])
    first = analyzer.convert(frame)
    second = analyzer.convert(frame)
    assert first[0][0].character == "|"
    assert second[0][0].character == first[0][0].character
    assert first[0][0].background is None
    assert analyzer.glyph_matching_ms >= 0


def test_optional_flow_absence_and_state_reset(monkeypatch) -> None:
    monkeypatch.setattr("video_analysis._load_flow_backend", lambda: None)
    analyzer = VideoFrameAnalyzer(output_width=8, char_aspect_ratio=.5)
    analyzer._previous_gray = Image.new("L", (8, 8), 10)
    analyzer._previous_characters = (("x",),)
    analyzer.reset()
    assert analyzer.flow_backend is None
    assert analyzer._previous_gray is None
    assert analyzer._previous_characters is None
    fallback_map, _ = analyze_directions(_stripe_image(.6), 8, 4)
    assert fallback_map[2][4].coherence > .7


def test_optical_flow_follows_known_translation_and_rejects_scene_cut() -> None:
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    import numpy as np

    random = np.random.default_rng(123)
    previous = Image.fromarray(np.uint8(random.integers(0, 256, (80, 160))))
    current = ImageChops.offset(previous, 8, 0)
    analyzer = VideoFrameAnalyzer(
        output_width=16, char_aspect_ratio=.5,
        flow_backend=(cv2, np), temporal_stability=True,
    )
    analyzer._previous_gray = previous
    analyzer._previous_characters = tuple(tuple(str(x) for x in range(16)) for _ in range(8))
    warped = analyzer._flow_warp(current, 16, 8)
    assert warped is not None
    # An 8 px translation over a 160 px analysis map is about one cell.
    assert warped[4][8] in ("7", "8")
    assert analyzer.optical_flow_ms >= 0
    cut = Image.new("L", (160, 80), 255)
    assert analyzer._flow_warp(cut, 16, 8) is None
    assert analyzer.last_scene_cut


def test_temporal_state_is_isolated_between_analyzers() -> None:
    first = VideoFrameAnalyzer(output_width=8, char_aspect_ratio=.5)
    second = VideoFrameAnalyzer(output_width=8, char_aspect_ratio=.5)
    first._previous_characters = (("x",),)
    assert second._previous_characters is None


def test_static_video_frames_keep_identical_glyphs() -> None:
    profiles = {
        " ": GlyphProfile(" ", 0, 0, 0),
        ".": GlyphProfile(".", .1, 0, 0),
        "@": GlyphProfile("@", .8, 0, .1),
        "-": GlyphProfile("-", .4, 0, .9),
        "|": GlyphProfile("|", .4, 1.57, .9),
        "/": GlyphProfile("/", .4, .78, .9),
        "\\": GlyphProfile("\\", .4, 2.35, .9),
        "_": GlyphProfile("_", .4, 0, .9),
        "=": GlyphProfile("=", .4, 0, .9),
    }
    image = _stripe_image(.4)
    analyzer = VideoFrameAnalyzer(
        output_width=16, char_aspect_ratio=.5, glyph_profiles=profiles,
        temporal_stability=True,
    )
    first = analyzer.convert(image)
    second = analyzer.convert(image.copy())
    assert [[cell.character for cell in row] for row in first] == [
        [cell.character for cell in row] for row in second
    ]


def test_unreliable_nan_flow_does_not_reuse_stale_glyphs() -> None:
    np = pytest.importorskip("numpy")

    class BadFlow:
        @staticmethod
        def calcOpticalFlowFarneback(current, previous, *_args):
            return np.full((*current.shape, 2), np.nan, dtype=np.float32)

    analyzer = VideoFrameAnalyzer(
        output_width=4, char_aspect_ratio=.5,
        flow_backend=(BadFlow, np), temporal_stability=True,
    )
    gray = Image.new("L", (32, 16), 90)
    analyzer._previous_gray = gray
    analyzer._previous_characters = tuple(tuple("x" for _ in range(4)) for _ in range(2))
    warped = analyzer._flow_warp(gray.copy(), 4, 2)
    assert warped is not None
    assert all(character is None for row in warped for character in row)


def test_guidance_simple_region_uses_brightness_fallback() -> None:
    profiles = {
        ".": GlyphProfile(".", .08, 0, .0),
        "-": GlyphProfile("-", .35, 0, .95),
        "|": GlyphProfile("|", .35, 1.57, .95),
    }
    analyzer = VideoFrameAnalyzer(
        output_width=8, char_aspect_ratio=.5, glyph_profiles=profiles,
        temporal_stability=False,
    )
    cell = converter.RenderedCell(".", 0, 0, 0)
    direction = DirectionCell(0, .95, .1)
    assert analyzer._choose_character(cell, direction, None, 1.0, "directional") == "-"
    assert analyzer._choose_character(cell, direction, None, 1.0, "simple") == "."
    assert analyzer._choose_character(cell, direction, None, 0.0, "auto") == "."


def test_scene_cut_discards_existing_guidance_map() -> None:
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    analyzer = VideoFrameAnalyzer(
        output_width=8, char_aspect_ratio=.5, flow_backend=(cv2, np),
        temporal_stability=True,
    )
    analyzer._previous_gray = Image.new("L", (160, 80), 0)
    analyzer._previous_characters = tuple(tuple("." for _ in range(8)) for _ in range(4))
    guidance = parse_guidance({"regions": [{
        "id": "subject", "category": "object", "layer": "foreground",
        "polygon": [[100, 100], [900, 100], [900, 900], [100, 900]],
        "importance": 1, "detail_priority": 1, "suggested_scale": 1,
        "glyph_family": "directional", "confidence": 1,
    }]}, (160, 80))
    analyzer.set_guidance(guidance)
    assert analyzer._guidance_grid is not None
    analyzer._flow_warp(Image.new("L", (160, 80), 255), 8, 4)
    assert analyzer.last_scene_cut
    assert analyzer._guidance_grid is None


def test_flow_warps_guidance_grid_using_existing_motion_field() -> None:
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    from scene_guidance import GuidanceGrid, warp_guidance_grid

    importance = [[0.0] * 8 for _ in range(4)]
    detail = [[0.0] * 8 for _ in range(4)]
    family = [["auto"] * 8 for _ in range(4)]
    importance[1][3] = detail[1][3] = 1.0
    family[1][3] = "directional"
    grid = GuidanceGrid(
        tuple(tuple(row) for row in importance),
        tuple(tuple(row) for row in detail),
        tuple(tuple(row) for row in family),
    )
    # current x maps one cell left into the previous image (4 analysis pixels).
    flow = np.zeros((16, 32, 2), dtype=np.float32)
    flow[:, :, 0] = -4
    warped = warp_guidance_grid(grid, flow, (cv2, np))
    assert warped.importance[1][4] > 0.9
    assert warped.glyph_family[1][4] == "directional"


def test_ai_guidance_falls_back_when_existing_flow_backend_is_unavailable(capsys) -> None:
    from ai_guidance import GuidanceResult

    class Worker:
        def __init__(self):
            self.closed = False

        @property
        def busy(self):
            return False

        def submit(self, *_args):
            raise AssertionError("AI guidance should not submit without flow")

        def take_latest(self):
            return GuidanceResult(1, 0, None, 0, "unused")

        def close(self):
            self.closed = True

    worker = Worker()
    clock, source, renderer = FakeClock(), FakeSource([0]), FakeRenderer()
    playback = VideoPlayback(
        source, renderer, output_width=4, clock=clock, sleeper=clock.sleep,
        convert_frame=_cell_frame, temporal_stability=False, guidance_worker=worker,
    )
    stats = playback.run()
    assert stats.ai_guidance_enabled is False
    assert worker.closed
    assert "continuing with the normal video renderer" in capsys.readouterr().err


def test_restart_requests_fresh_ai_guidance_for_first_frame() -> None:
    from ai_guidance import GuidanceResult

    guidance = parse_guidance({"regions": []}, (16, 8))

    class Worker:
        def __init__(self):
            self.submissions = 0
            self.result = None
            self.closed = False

        @property
        def busy(self):
            return False

        def submit(self, image, frame_index):
            self.submissions += 1
            self.result = GuidanceResult(self.submissions, frame_index, guidance, 1.0)
            return self.submissions

        def take_latest(self):
            result, self.result = self.result, None
            return result

        def close(self):
            self.closed = True

    class RestartRenderer(FakeRenderer):
        def __init__(self):
            super().__init__()
            self.restart_commands = ["restart"]

        def consume_control_commands(self):
            if self.restart_commands:
                return [self.restart_commands.pop(0)]
            return []

    worker = Worker()
    clock, source = FakeClock(), FakeSource([0, .1, .2])
    source.frames = [
        VideoFrame(Image.new("RGB", (16, 8), (80, 100, 120)), timestamp, index)
        for index, timestamp in enumerate((0, .1, .2))
    ]
    playback = VideoPlayback(
        source, renderer=RestartRenderer(), output_width=1, char_aspect_ratio=.5,
        clock=clock, sleeper=clock.sleep, convert_frame=_cell_frame,
        guidance_worker=worker, temporal_stability=False, directional_rendering=False,
    )
    # Force a deterministic flow backend so AI guidance is considered enabled.
    playback.ai_guidance_enabled = True
    playback.run(max_frames=1)
    assert worker.submissions >= 2
    assert worker.closed


def test_async_ai_guidance_arrives_without_blocking_video_clock() -> None:
    pytest.importorskip("cv2")
    pytest.importorskip("numpy")
    from ai_guidance import GuidanceResult

    guidance = parse_guidance({"regions": [{
        "id": "moving-subject", "category": "person", "layer": "foreground",
        "polygon": [[100, 100], [900, 100], [900, 900], [100, 900]],
        "importance": 0.9, "detail_priority": 0.9, "suggested_scale": 1,
        "glyph_family": "directional", "confidence": 0.9,
    }]}, (32, 16))

    class ImmediateWorker:
        def __init__(self):
            self.result = None
            self.closed = False
            self.sequence = 0

        @property
        def busy(self):
            return False

        def submit(self, image, frame_index):
            self.sequence += 1
            self.result = GuidanceResult(
                self.sequence, frame_index, guidance, 2.5
            )
            return self.sequence

        def take_latest(self):
            result, self.result = self.result, None
            return result

        def close(self):
            self.closed = True

    worker = ImmediateWorker()
    clock, source, renderer = FakeClock(), FakeSource([0, .1]), FakeRenderer()
    source.frames = [
        VideoFrame(Image.new("RGB", (32, 16), (80, 100, 120)), timestamp, index)
        for index, timestamp in enumerate((0, .1))
    ]
    playback = VideoPlayback(
        source, renderer, output_width=1, char_aspect_ratio=.5,
        clock=clock, sleeper=clock.sleep, convert_frame=_cell_frame,
        guidance_worker=worker,
    )
    stats = playback.run()
    assert stats.frames_rendered == 2
    assert stats.ai_guidance_enabled
    assert stats.ai_guidance_updates == 1
    assert stats.ai_inference_ms == pytest.approx(2.5)
    assert worker.closed
