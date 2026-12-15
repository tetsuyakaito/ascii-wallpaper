from __future__ import annotations

from pathlib import Path

import pytest

from wallpaper import main as wallpaper_main, make_parser
from wallpaper_display import (
    WallpaperDisplayError,
    WallpaperRenderer,
    cover_geometry,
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
    from types import SimpleNamespace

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


@pytest.mark.parametrize(
    ("image_size", "viewport_size", "expected"),
    [
        ((400, 200), (1000, 800), (4.0, -300.0, 0.0)),
        ((200, 400), (1000, 500), (5.0, 0.0, -750.0)),
    ],
)
def test_wallpaper_cover_scaling_fills_screen_without_distortion(
    image_size, viewport_size, expected
) -> None:
    assert cover_geometry(image_size, viewport_size) == expected


def test_wallpaper_cover_scaling_rejects_invalid_dimensions() -> None:
    with pytest.raises(ValueError, match="dimensions must be positive"):
        cover_geometry((0, 100), (800, 600))


def test_wallpaper_contain_scaling_preserves_full_source_frame() -> None:
    assert contain_geometry((400, 200), (1000, 800)) == (2.5, 0.0, 150.0)
    assert contain_geometry((200, 400), (1000, 500)) == (1.25, 375.0, 0.0)


def test_raster_cache_frames_are_presented_on_the_existing_wallpaper_surface() -> None:
    from PIL import Image

    class Pixbuf:
        @staticmethod
        def new_from_bytes(data, colorspace, has_alpha, bits, width, height, stride):
            return (data, colorspace, has_alpha, bits, width, height, stride)

    class Bytes:
        @staticmethod
        def new(data):
            return data

    class DrawingArea:
        def __init__(self):
            self.queued = False

        def queue_draw(self):
            self.queued = True

    renderer = object.__new__(WallpaperRenderer)
    renderer._closed = False
    renderer._GdkPixbuf = type("GdkPixbuf", (), {"Pixbuf": Pixbuf, "Colorspace": type("Colorspace", (), {"RGB": "rgb"})})
    renderer._GLib = type("GLib", (), {"Bytes": Bytes})
    renderer._drawing_area = DrawingArea()
    renderer._drain_gtk_events = lambda: None
    image = Image.new("RGB", (3, 2), (12, 34, 56))

    renderer.render_raster_image(image)

    data, colorspace, has_alpha, bits, width, height, stride = renderer._pixbuf
    assert (colorspace, has_alpha, bits, width, height, stride) == ("rgb", False, 8, 3, 2, 9)
    assert data == image.tobytes()
    assert renderer._drawing_area.queued is True
