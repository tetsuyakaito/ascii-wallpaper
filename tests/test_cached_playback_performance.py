from pathlib import Path

from PIL import Image

from cached_video_playback import CachedVideoPlayback
from video_source import VideoFrame


def test_cached_video_clock_starts_after_decoder_preroll():
    class Clock:
        now = 0.0

        def __call__(self):
            return self.now

        def sleep(self, seconds):
            self.now += seconds

    class SlowStart:
        path = Path('cache.mkv')

        def __init__(self, clock):
            self.clock = clock
            self.index = 0

        def __next__(self):
            if self.index == 3:
                raise StopIteration
            if self.index == 0:
                self.clock.sleep(0.25)
            else:
                self.clock.sleep(0.005)
            rgb = (self.index, 0, 0)
            frame = VideoFrame(
                Image.new('RGB', (1, 1), rgb), self.index / 30, self.index
            )
            self.index += 1
            return frame

        def close(self):
            pass

    class Display:
        def __init__(self):
            self.values = []

        def process_events(self):
            return True

        def render_raster_image(self, image):
            self.values.append(image.getpixel((0, 0))[0])

        def close(self):
            pass

    clock = Clock()
    display = Display()
    stats = CachedVideoPlayback(
        SlowStart(clock), display, clock=clock, sleeper=clock.sleep
    ).run()

    assert display.values == [0, 1, 2]
    assert stats.dropped_frames == 0


def test_lossless_rgb_playback_bypasses_pillow_and_respects_row_padding(tmp_path):
    from fractions import Fraction
    from types import SimpleNamespace

    import pytest

    from video_source import VideoSource
    from wallpaper_display import WallpaperRenderer

    av = pytest.importorskip('av')
    path = tmp_path / 'odd-width-rgb-cache.mkv'
    rate = 30
    image = Image.new('RGB', (19, 7))
    image.putdata([(i % 256, (i * 7) % 256, (i * 31) % 256) for i in range(133)])
    with av.open(str(path), mode='w', format='matroska') as writer:
        try:
            stream = writer.add_stream('libx264rgb', rate=rate)
        except av.codec.codec.UnknownCodecError:
            pytest.skip('lossless RGB encoder is unavailable')
        stream.codec_context.width, stream.codec_context.height = image.size
        stream.codec_context.pix_fmt = 'bgr24'
        stream.codec_context.options = {'crf': '0', 'preset': 'ultrafast'}
        stream.time_base = Fraction(1, 1000)
        for timestamp in (0, 30, 100):
            frame = av.VideoFrame.from_image(image)
            frame.pts = timestamp
            frame.time_base = Fraction(1, 1000)
            for packet in stream.encode(frame):
                writer.mux(packet)
        for packet in stream.encode():
            writer.mux(packet)
    with VideoSource(path) as source:
        expected = [(frame.timestamp, frame.image.tobytes()) for frame in source]
    assert len(expected) == 3
    assert all(payload == image.tobytes() for _ts, payload in expected)

    def no_pillow(*args):
        pytest.fail('cached renderer unnecessarily used the Pillow fallback')

    class Direct(WallpaperRenderer):
        def __init__(self):
            self._closed = False
            self.frames = []
            self._GdkPixbuf = SimpleNamespace(
                Pixbuf=SimpleNamespace(new_from_bytes=self._consume),
                Colorspace=SimpleNamespace(RGB='rgb'),
            )
            self._GLib = SimpleNamespace(Bytes=SimpleNamespace(new=bytes))
            self._drawing_area = SimpleNamespace(queue_draw=lambda: None)

        def _consume(self, data, _colorspace, _alpha, _bits, width, height, stride):
            assert (width, height) == image.size
            assert stride >= width * 3
            assert len(data) == stride * height
            self.frames.append(b''.join(
                data[j * stride : j * stride + width * 3] for j in range(height)
            ))

        render_raster_image = no_pillow

        def _drain_gtk_events(self):
            pass

        def process_events(self):
            return True

        def close(self):
            self._closed = True

    with VideoSource(path) as source:
        direct_timestamps = [source.next_raster_frame().timestamp for _ in expected]
        assert direct_timestamps == [ts for ts, _ in expected]
        source.restart()
        renderer = Direct()

        class Clock:
            now = 0.0

            def __call__(self):
                return self.now

            def sleep(self, delta):
                self.now += delta

        clock = Clock()
        stats = CachedVideoPlayback(
            source, renderer, clock=clock, sleeper=clock.sleep
        ).run()
        assert stats.dropped_frames == 0
        assert renderer.frames == [payload for _ts, payload in expected]
