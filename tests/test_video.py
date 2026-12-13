"""Video decoding and timestamp playback tests with generated fixtures."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path
import sys

import pytest
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

av = pytest.importorskip("av")
from video_playback import VideoPlayback
from video_source import VideoFrame, VideoSource, VideoSourceError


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


def test_playback_uses_variable_timestamps_directly_and_closes_resources() -> None:
    clock, source, renderer = FakeClock(), FakeSource([5.0, 5.04, 5.3]), FakeRenderer()
    playback = VideoPlayback(
        source, renderer, output_width=4, clock=clock, sleeper=clock.sleep,
        convert_frame=lambda image, **kwargs: [["cell"]],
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
        return [["cell"]]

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
        loop=True, convert_frame=lambda image, **kwargs: [["cell"]],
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
