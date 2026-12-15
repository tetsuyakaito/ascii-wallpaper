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
