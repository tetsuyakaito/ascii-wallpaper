from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from wallpaper import main as wallpaper_main, make_parser
from wallpaper_display import (
    WallpaperDisplayError,
    WallpaperRenderer,
    contain_geometry,
    select_wallpaper_backend,
)


def test_backend_selection_uses_x11_desktop_window() -> None:
    assert select_wallpaper_backend("x11", layer_shell_supported=False) == "x11"


def test_wayland_requires_supported_layer_shell() -> None:
    assert (
        select_wallpaper_backend("wayland", layer_shell_supported=True)
        == "wayland-layer-shell"
    )
    with pytest.raises(WallpaperDisplayError, match="does not expose the wlr-layer-shell"):
        select_wallpaper_backend("wayland", layer_shell_supported=False)


def test_unknown_session_is_rejected_instead_of_opening_a_preview_window() -> None:
    with pytest.raises(WallpaperDisplayError, match="supports an X11 desktop"):
        select_wallpaper_backend(None, layer_shell_supported=False)


def test_wallpaper_cli_is_separate_and_accepts_image_and_video_options() -> None:
    args = make_parser().parse_args(
        [
            "samples/vid1.mp4", "--width", "160", "--loop", "--speed", "0.75",
            "--color-mode", "256color", "--background", "12,34,56",
        ]
    )
    assert args.source.name == "vid1.mp4"
    assert args.width == 160
    assert args.loop is True
    assert args.speed == 0.75
    assert args.color_mode == "256color"
    assert args.background == (12, 34, 56)


def test_wallpaper_width_defaults_to_automatic_but_keeps_manual_override() -> None:
    parser = make_parser()
    assert parser.parse_args(["samples/img2.jpg"]).width is None
    assert parser.parse_args(["samples/img2.jpg", "--width", "80"]).width == 80


def test_wallpaper_stop_request_exits_the_renderer_event_loop() -> None:
    renderer = object.__new__(WallpaperRenderer)
    renderer._running = True
    renderer._closed = False
    renderer.request_stop()
    assert renderer.process_events() is False


def test_wallpaper_video_cache_cli_modes_are_explicit_and_mutually_exclusive() -> None:
    parser = make_parser()
    assert parser.parse_args(["samples/vid1.mp4"]).live is False
    assert parser.parse_args(["samples/vid1.mp4", "--live"]).live is True
    assert parser.parse_args(["samples/vid1.mp4", "--rebuild-cache"]).rebuild_cache is True
    with pytest.raises(SystemExit):
        parser.parse_args(["samples/vid1.mp4", "--live", "--rebuild-cache"])


def test_clear_video_cache_exits_without_creating_a_desktop_surface(
    tmp_path, monkeypatch, capsys
) -> None:
    import wallpaper

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    def forbidden_renderer(*_args, **_kwargs):
        raise AssertionError("clearing the cache must not create a wallpaper window")

    monkeypatch.setattr(wallpaper, "WallpaperRenderer", forbidden_renderer)
    assert wallpaper_main(["samples/vid1.mp4", "--clear-cache"]) == 0
    assert "Removed 0 cached file(s)" in capsys.readouterr().out


def test_valid_video_cache_skips_font_calibration_and_cache_builder(monkeypatch) -> None:
    import cached_video_playback
    import video_source
    import wallpaper
    from video_cache import CacheEntry

    metadata = SimpleNamespace(
        width=736, height=414, frame_rate=30.0, duration=13.1,
        start_time=0.0, codec="h264",
    )

    class Source:
        def __init__(self, path):
            self.path = path
            self.metadata = metadata

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    class Cache:
        def identify(self, source, settings):
            assert settings["ai_guidance"] is False
            return "identity"

        def lookup(self, identity):
            assert identity == "identity"
            return CacheEntry(
                Path("cached.avi"), Path("cached.json"),
                {"output_frame_count": 393, "output_bytes": 1024},
            )

    class FakePlayback:
        constructed = False

        def __init__(self, source, renderer, **kwargs):
            self.constructed = True
            assert source.path == Path("cached.avi")
            assert kwargs["duration"] == pytest.approx(13.1)

        def run(self):
            return SimpleNamespace(frames_rendered=1, actual_fps=30.0, dropped_frames=0)

    class Renderer:
        cell_metrics = (10, 19)
        font_path = "/test/font.ttf"
        config = SimpleNamespace(
            font_size=16, antialias=True, monochrome_color=(230, 230, 230)
        )

        def calibrate_glyph_atlas(self):
            raise AssertionError("a cache hit must skip glyph/font calibration")

    monkeypatch.setattr(video_source, "VideoSource", Source)
    monkeypatch.setattr(wallpaper, "PreRenderedVideoCache", Cache)
    monkeypatch.setattr(wallpaper, "make_render_settings", lambda **_kwargs: {"ai_guidance": False})
    monkeypatch.setattr(wallpaper, "calculate_wallpaper_grid", lambda *_args, **_kwargs: (190, 56))
    monkeypatch.setattr(
        wallpaper, "build_pre_rendered_video",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("cache builder called on hit")),
    )
    monkeypatch.setattr(cached_video_playback, "CachedVideoPlayback", FakePlayback)
    args = make_parser().parse_args(["samples/vid1.mp4"])

    result = wallpaper._run_cached_video(args, Renderer())

    assert result.frames_rendered == 1


def test_wallpaper_contain_scaling_preserves_full_source_frame() -> None:
    assert contain_geometry((400, 200), (1000, 800)) == (2.5, 0.0, 150.0)
    assert contain_geometry((200, 400), (1000, 500)) == (1.25, 375.0, 0.0)


class _Pixbuf:
    created = []

    @staticmethod
    def new_from_bytes(data, colorspace, has_alpha, bits, width, height, stride):
        value = (data, colorspace, has_alpha, bits, width, height, stride)
        _Pixbuf.created.append(value)
        return value


class _Bytes:
    @staticmethod
    def new(data):
        return data


class _DrawingArea:
    def __init__(self):
        self.queued = False
        self.request = None
        self.native_region = None

    def queue_draw(self):
        self.queued = True

    def set_size_request(self, width, height):
        self.request = (width, height)

    def connect(self, *_args):
        return None

    def get_window(self):
        area = self

        class Native:
            def input_shape_combine_region(self, region, x, y):
                area.native_region = (region, x, y)

        return Native()

    def get_allocation(self):
        return SimpleNamespace(width=800, height=600)


def _attach_gtk_stubs(renderer: WallpaperRenderer) -> None:
    renderer._GdkPixbuf = type(
        "GdkPixbuf", (), {"Pixbuf": _Pixbuf, "Colorspace": type("Colorspace", (), {"RGB": "rgb"})}
    )
    renderer._GLib = type("GLib", (), {"Bytes": _Bytes})
    renderer._drawing_area = _DrawingArea()
    renderer._drain_gtk_events = lambda: None


def test_raster_cache_frames_are_presented_on_the_existing_wallpaper_surface() -> None:
    from PIL import Image

    renderer = object.__new__(WallpaperRenderer)
    renderer._closed = False
    _attach_gtk_stubs(renderer)
    image = Image.new("RGB", (3, 2), (12, 34, 56))

    renderer.render_raster_image(image)

    data, colorspace, has_alpha, bits, width, height, stride = renderer._pixbuf
    assert (colorspace, has_alpha, bits, width, height, stride) == ("rgb", False, 8, 3, 2, 9)
    assert data == image.tobytes()
    assert renderer._drawing_area.queued is True


def test_render_frame_uses_public_render_frame_rgb_capture_api() -> None:
    class Renderer:
        cell_metrics = (10, 10)
        window_size = (800, 600)

        def __init__(self):
            self.resized = []
            self.captured = []

        def resize_window(self, size):
            self.resized.append(size)
            self.window_size = size

        def render_frame_rgb(self, frame, performance=None):
            self.captured.append((frame, performance))
            return b"\x01\x02\x03" * 8, 4, 2

    renderer = object.__new__(WallpaperRenderer)
    renderer._closed = False
    renderer._window_size = (800, 600)
    _attach_gtk_stubs(renderer)
    fake = Renderer()
    renderer._renderer = fake
    frame = SimpleNamespace(cells=[[object(), object()]])
    performance = object()

    renderer.render_frame(frame, performance)

    assert fake.resized == [(20, 10)]
    assert fake.captured == [(frame, performance)]
    data, _colorspace, _alpha, _bits, width, height, stride = renderer._pixbuf
    assert (width, height, stride) == (4, 2, 12)
    assert data == b"\x01\x02\x03" * 8


def test_set_rgb_pixels_rejects_mismatched_payload_dimensions() -> None:
    renderer = object.__new__(WallpaperRenderer)
    renderer._closed = False
    _attach_gtk_stubs(renderer)
    with pytest.raises(ValueError, match="does not match"):
        renderer._set_rgb_pixels(b"\x00" * 5, 2, 2)
    with pytest.raises(ValueError, match="positive integers"):
        renderer._set_rgb_pixels(b"\x00" * 12, 0, 4)


def test_resize_window_updates_window_and_renderer() -> None:
    class Window:
        def __init__(self):
            self.size = None

        def resize(self, width, height):
            self.size = (width, height)

    class Renderer:
        def __init__(self):
            self.sizes = []

        def resize_window(self, size):
            self.sizes.append(size)

    renderer = object.__new__(WallpaperRenderer)
    renderer._closed = False
    renderer._drawing_area = _DrawingArea()
    renderer._window = Window()
    renderer._renderer = Renderer()

    renderer.resize_window((640, 480))

    assert renderer.window_size == (640, 480)
    assert renderer._drawing_area.request == (640, 480)
    assert renderer._window.size == (640, 480)
    assert renderer._renderer.sizes == [(640, 480)]
    with pytest.raises(ValueError, match="positive dimensions"):
        renderer.resize_window((0, 480))

    renderer.resize_window((320, 240))
    renderer._closed = True
    renderer.resize_window((100, 100))
    assert renderer.window_size == (320, 240)


def test_close_clears_pixbuf_and_destroys_window_even_when_renderer_close_fails() -> None:
    class Window:
        def __init__(self):
            self.destroyed = False

        def destroy(self):
            self.destroyed = True

    class Renderer:
        def close(self):
            raise RuntimeError("renderer close failed")

    renderer = object.__new__(WallpaperRenderer)
    renderer._closed = False
    renderer._pixbuf = object()
    renderer._renderer = Renderer()
    renderer._window = Window()
    renderer._drain_gtk_events = lambda: None

    with pytest.raises(RuntimeError, match="renderer close failed"):
        renderer.close()

    assert renderer._closed is True
    assert renderer._pixbuf is None
    assert renderer._window.destroyed is True
    renderer.close()  # idempotent


def test_context_manager_closes_wallpaper_renderer() -> None:
    renderer = object.__new__(WallpaperRenderer)
    renderer._closed = False
    renderer._pixbuf = object()
    renderer._drain_gtk_events = lambda: None
    renderer._renderer = None
    renderer._window = None

    with renderer as active:
        assert active is renderer
    assert renderer._closed is True
    assert renderer._pixbuf is None


def test_init_failure_after_window_creation_destroys_window_and_restores_env(
    monkeypatch,
) -> None:
    import wallpaper_display

    windows = []

    class FakeWindow:
        def __init__(self):
            self.destroyed = False
            windows.append(self)

        def connect(self, *_args):
            return None

        def add(self, _widget):
            return None

        def destroy(self):
            self.destroyed = True

        def __getattr__(self, _name):
            return lambda *_args, **_kwargs: None

    class FakeGtk:
        Window = FakeWindow
        DrawingArea = _DrawingArea

        @staticmethod
        def events_pending():
            return False

        @staticmethod
        def main_iteration_do(_blocking):
            return None

    monitor = SimpleNamespace(get_geometry=lambda: SimpleNamespace(width=800, height=600, x=0, y=0))
    display = SimpleNamespace(get_primary_monitor=lambda: monitor, get_n_monitors=lambda: 1, get_monitor=lambda _i: monitor)
    fake_gdk = SimpleNamespace(
        Display=SimpleNamespace(get_default=lambda: display),
        WindowTypeHint=SimpleNamespace(DESKTOP="desktop"),
        cairo_set_source_pixbuf=lambda *_args: None,
    )
    fake_pixbuf = SimpleNamespace(
        Pixbuf=_Pixbuf, Colorspace=SimpleNamespace(RGB="rgb")
    )
    fake_glib = SimpleNamespace(Bytes=_Bytes)
    fake_cairo = SimpleNamespace(Region=lambda: object())

    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv("SDL_VIDEODRIVER", "original-video")
    monkeypatch.setenv("SDL_AUDIODRIVER", "original-audio")
    monkeypatch.setattr(
        wallpaper_display,
        "_load_gtk",
        lambda *, wayland: (FakeGtk, fake_gdk, fake_pixbuf, fake_glib, None, fake_cairo),
    )

    def failing_renderer(*_args, **_kwargs):
        raise RuntimeError("pygame init failed")

    monkeypatch.setattr(wallpaper_display, "PygameRenderer", failing_renderer)

    with pytest.raises(RuntimeError, match="pygame init failed"):
        WallpaperRenderer()

    assert windows and windows[0].destroyed is True
    import os

    assert os.environ["SDL_VIDEODRIVER"] == "original-video"
    assert os.environ["SDL_AUDIODRIVER"] == "original-audio"


class _FakeLiveRenderer:
    backend = "x11"
    window_size = (800, 600)
    cell_metrics = (8, 16)
    font_path = "/test/font.ttf"
    config = SimpleNamespace(
        font_size=16,
        antialias=True,
        monochrome_color=(230, 230, 230),
    )

    def __init__(self, atlas):
        self.atlas = atlas
        self.closed = False

    def calibrate_glyph_atlas(self):
        return self.atlas

    def calibrate_video_glyph_profiles(self):
        return {}

    def request_stop(self):
        return None

    def close(self):
        self.closed = True


def _atlas_stub(charset: str, coverage: dict[str, float]):
    return SimpleNamespace(
        entries=[object() for _ in charset],
        charset=charset,
        coverage=coverage,
        cell_size=(8, 16),
    )


def _patch_live_wallpaper(monkeypatch, atlas):
    import video_playback
    import video_source
    import wallpaper

    metadata = SimpleNamespace(
        width=736, height=414, frame_rate=30.0, duration=13.1,
        start_time=0.0, codec="h264",
    )

    class Source:
        def __init__(self, path):
            self.path = Path(path)
            self.metadata = metadata

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    created = {}

    class FakePlayback:
        def __init__(self, source, renderer, **kwargs):
            created["source"] = source
            created["renderer"] = renderer
            created["kwargs"] = kwargs

        def run(self):
            return SimpleNamespace(frames_rendered=2, actual_fps=60.0, dropped_frames=0)

    rendered = _FakeLiveRenderer(atlas)
    monkeypatch.setattr(video_source, "VideoSource", Source)
    monkeypatch.setattr(video_playback, "VideoPlayback", FakePlayback)
    monkeypatch.setattr(wallpaper, "WallpaperRenderer", lambda *_args, **_kwargs: rendered)
    monkeypatch.setattr(wallpaper, "make_guidance_worker", lambda **_kwargs: None)
    return created, rendered


def test_live_video_passes_no_coverage_when_atlas_omits_default_charset(monkeypatch) -> None:
    import converter

    assert set(converter.DEFAULT_CHARSET) - {" ", "#"}
    atlas = _atlas_stub(" #", {" ": 0.0, "#": 0.5})
    created, rendered = _patch_live_wallpaper(monkeypatch, atlas)

    assert wallpaper_main(["samples/vid1.mp4", "--live", "--no-ai-guidance"]) == 0

    assert created["kwargs"]["glyph_coverage"] is None
    assert created["kwargs"]["glyph_atlas"] is atlas
    assert rendered.closed is True


def test_live_video_passes_calibrated_coverage_when_charset_matches(monkeypatch) -> None:
    import converter

    coverage = {
        character: index / max(1, len(converter.DEFAULT_CHARSET) - 1)
        for index, character in enumerate(converter.DEFAULT_CHARSET)
    }
    atlas = _atlas_stub(converter.DEFAULT_CHARSET, coverage)
    created, _rendered = _patch_live_wallpaper(monkeypatch, atlas)

    assert wallpaper_main(["samples/vid1.mp4", "--live", "--no-ai-guidance"]) == 0

    assert created["kwargs"]["glyph_coverage"] == coverage


def test_unavailable_encoder_falls_back_to_live_playback(monkeypatch, capsys) -> None:
    import converter
    import wallpaper
    from video_cache import VideoEncoderUnavailableError

    coverage = {character: 0.5 for character in converter.DEFAULT_CHARSET}
    atlas = _atlas_stub(converter.DEFAULT_CHARSET, coverage)
    created, rendered = _patch_live_wallpaper(monkeypatch, atlas)

    def fail_cache(*_args, **_kwargs):
        raise VideoEncoderUnavailableError("libx264rgb is unavailable")

    monkeypatch.setattr(wallpaper, "_run_cached_video", fail_cache)

    assert wallpaper_main(["samples/vid1.mp4", "--no-ai-guidance"]) == 0

    assert "libx264rgb is unavailable" in capsys.readouterr().err
    assert "glyph_coverage" in created["kwargs"]
    assert created["kwargs"]["glyph_coverage"] == coverage
    assert rendered.closed is True
