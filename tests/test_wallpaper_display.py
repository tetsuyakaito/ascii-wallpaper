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


def test_wallpaper_cli_exposes_quality_presets_and_glyph_only() -> None:
    parser = make_parser()
    defaults = parser.parse_args(["samples/img2.jpg"])
    assert defaults.quality is None
    assert defaults.glyph_only is False
    assert defaults.graphics_glyphs is False
    graphics = parser.parse_args(["samples/img2.jpg", "--graphics-glyphs", "--background-fill"])
    assert graphics.graphics_glyphs and graphics.background_fill
    with pytest.raises(SystemExit):
        parser.parse_args(["samples/img2.jpg", "--text-only", "--graphics-glyphs"])

    args = parser.parse_args(
        ["samples/img2.jpg", "--quality", "fast", "--glyph-only"]
    )
    assert args.quality == "fast"
    assert args.glyph_only is True
    assert parser.parse_args(
        ["samples/img2.jpg", "--quality", "detailed"]
    ).quality == "detailed"
    with pytest.raises(SystemExit):
        parser.parse_args(["samples/img2.jpg", "--quality", "ultra"])


def test_quality_defaults_and_glyph_only_match_render_preset_contract() -> None:
    from render_presets import resolve_quality

    assert resolve_quality(None, is_video=False).name == "detailed"
    assert resolve_quality(None, is_video=True).name == "balanced"
    glyph_only = resolve_quality(None, is_video=False, glyph_only=True)
    assert glyph_only.background_fill is False
    assert glyph_only.charset == resolve_quality(None, is_video=False).charset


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


def test_valid_video_cache_skips_font_calibration_and_cache_builder(monkeypatch, capsys) -> None:
    import builtins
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
        render_size = (1920, 1200)
        cell_metrics = (10, 19)
        font_path = "/test/font.ttf"
        config = SimpleNamespace(
            font_size=16, antialias=True, monochrome_color=(230, 230, 230)
        )

        def calibrate_glyph_atlas(self):
            raise AssertionError("a cache hit must skip glyph/font calibration")

    captured_settings = {}

    def fake_settings(**kwargs):
        captured_settings.update(kwargs)
        return {"ai_guidance": False}

    original_import = builtins.__import__

    def without_numpy(name, *args, **kwargs):
        if name == "numpy":
            raise AssertionError("a cache hit must not load the glyph matching library")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_numpy)
    monkeypatch.setattr(video_source, "VideoSource", Source)
    monkeypatch.setattr(wallpaper, "PreRenderedVideoCache", Cache)
    monkeypatch.setattr(wallpaper, "make_render_settings", fake_settings)
    monkeypatch.setattr(wallpaper, "calculate_wallpaper_grid", lambda *_args, **_kwargs: (190, 56))
    monkeypatch.setattr(
        wallpaper, "build_pre_rendered_video",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("cache builder called on hit")),
    )
    monkeypatch.setattr(cached_video_playback, "CachedVideoPlayback", FakePlayback)
    args = make_parser().parse_args(["samples/vid1.mp4"])

    result = wallpaper._run_cached_video(args, Renderer())

    assert result.frames_rendered == 1
    assert "NumPy is unavailable" not in capsys.readouterr().err
    from render_presets import resolve_quality

    video_preset = resolve_quality(None, is_video=True)
    assert captured_settings["output_resolution"] == (1920, 1200)
    assert captured_settings["render_preset"] == video_preset
    assert captured_settings["charset"] == video_preset.charset


@pytest.mark.parametrize("graphics", [False, True])
def test_cached_video_builds_with_preset_charset_and_glyph_only_settings(
    monkeypatch, capsys, graphics
) -> None:
    import builtins
    import cached_video_playback
    import video_source
    import wallpaper
    from render_presets import resolve_quality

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

    class Cache:
        instances = []

        def __init__(self):
            self.identities = []
            Cache.instances.append(self)

        def identify(self, source, settings):
            self.identities.append(settings)
            return SimpleNamespace(
                key="identity", source_directory=Path("unused-cache")
            )

        def lookup(self, _identity):
            return None

    class Renderer:
        render_size = (1920, 1200)
        cell_metrics = (8, 16)
        font_path = "/test/font.ttf"
        config = SimpleNamespace(
            font_size=16, antialias=True, monochrome_color=(230, 230, 230)
        )

        def __init__(self):
            self.calibrated_charsets = []

        def calibrate_glyph_atlas(self, charset=None):
            self.calibrated_charsets.append(charset)
            return SimpleNamespace(entries=[object()], charset=charset)

    entry = SimpleNamespace(video_path=Path("cached.mkv"), metadata={})
    stats = SimpleNamespace(
        frames=3, elapsed_seconds=1.0, output_bytes=1024,
        conversion_seconds=0.1, direction_seconds=0.1,
        glyph_matching_seconds=0.1, color_reconstruction_seconds=0.1,
        rasterization_seconds=0.1, encoding_seconds=0.1,
        validation_seconds=0.1,
    )
    captured = {}

    class FakePlayback:
        def __init__(self, source, renderer, **kwargs):
            captured["playback_kwargs"] = kwargs

        def run(self):
            return SimpleNamespace(frames_rendered=3, actual_fps=30.0, dropped_frames=0)

    def fake_settings(**kwargs):
        captured["settings_kwargs"] = kwargs
        return {
            "ai_guidance": False,
            "render": kwargs["render_preset"].as_metadata(),
            "glyphs": {"charset": kwargs["charset"]},
        }

    def fake_build(*args, **kwargs):
        captured["build_args"] = args
        captured["build_kwargs"] = kwargs
        return entry, stats, False

    original_import = builtins.__import__

    def without_numpy(name, *args, **kwargs):
        if name == "numpy":
            raise ImportError("simulated old environment")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_numpy)
    monkeypatch.setattr(video_source, "VideoSource", Source)
    monkeypatch.setattr(wallpaper, "PreRenderedVideoCache", Cache)
    monkeypatch.setattr(wallpaper, "make_render_settings", fake_settings)
    monkeypatch.setattr(wallpaper, "calculate_wallpaper_grid", lambda *_a, **_k: (190, 56))
    monkeypatch.setattr(wallpaper, "build_pre_rendered_video", fake_build)
    monkeypatch.setattr(cached_video_playback, "CachedVideoPlayback", FakePlayback)
    monkeypatch.setattr(wallpaper, "make_guidance_worker", lambda **_kwargs: None)

    argv = ["samples/vid1.mp4", "--quality", "detailed", "--glyph-only"]
    if graphics:
        argv.append("--graphics-glyphs")
    args = make_parser().parse_args(argv)
    preset = resolve_quality("detailed", is_video=True, glyph_only=True, graphics_glyphs=graphics)
    renderer = Renderer()

    result = wallpaper._run_cached_video(args, renderer)

    assert result.frames_rendered == 3
    assert renderer.calibrated_charsets == [preset.charset]
    assert captured["settings_kwargs"]["output_resolution"] == (1920, 1200)
    assert captured["settings_kwargs"]["charset"] == preset.charset
    assert captured["settings_kwargs"]["render_preset"] == preset
    assert captured["settings_kwargs"]["render_preset"].background_fill is False
    assert captured["build_kwargs"]["render_preset"] == preset
    assert captured["build_args"][4].charset == preset.charset
    assert Cache.instances[0].identities[0]["render"]["background_fill"] is False
    logs = capsys.readouterr()
    assert f"Calibrated 1 {preset.glyph_set} glyphs" in logs.out
    assert "much slower Python matcher" in logs.err
    assert "pip install -r requirements.txt" in logs.err


def test_video_cache_identity_includes_quality_and_glyph_only(tmp_path) -> None:
    from render_presets import resolve_quality
    from video_cache import PreRenderedVideoCache, make_render_settings

    font_path = tmp_path / "font.ttf"
    font_path.write_bytes(b"test-font")
    source_path = tmp_path / "source.mp4"
    source_path.write_bytes(b"test-video")
    common = {
        "source_size": (320, 180),
        "grid_size": (40, 20),
        "output_resolution": (1920, 1080),
        "font_path": font_path,
        "font_size": 16,
        "antialias": True,
        "cell_size": (8, 16),
        "color_mode": "truecolor",
        "background_color": (0, 0, 0),
        "monochrome_color": (230, 230, 230),
        "char_aspect_ratio": 0.5,
        "width_override": None,
    }
    detailed = resolve_quality("detailed", is_video=True)
    filled = resolve_quality("detailed", is_video=True, background_fill=True)
    detailed_settings = make_render_settings(
        **common, charset=detailed.charset, render_preset=detailed
    )
    filled_settings = make_render_settings(
        **common, charset=filled.charset, render_preset=filled
    )

    assert detailed_settings["render"]["name"] == "detailed"
    assert detailed_settings["render"]["background_fill"] is False
    assert filled_settings["render"]["background_fill"] is True
    assert detailed_settings != filled_settings

    cache = PreRenderedVideoCache(root=tmp_path / "cache")
    detailed_identity = cache.identify(source_path, detailed_settings)
    filled_identity = cache.identify(source_path, filled_settings)
    assert detailed_identity.key != filled_identity.key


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
    renderer.render_size = renderer._window_size = (800, 600)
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


def test_render_frame_preserves_background_cells_with_larger_font_metrics() -> None:
    from converter import RenderedCell

    class Renderer:
        cell_metrics = (16, 38)
        window_size = (1920, 1080)

        def __init__(self):
            self.resized = []
            self.captured = []

        def resize_window(self, size):
            self.resized.append(size)
            self.window_size = size

        def render_frame_rgb(self, frame, performance=None):
            self.captured.append((frame, performance))
            return b"\x0a\x14\x1e" * 18, 6, 3

    renderer = object.__new__(WallpaperRenderer)
    renderer._closed = False
    renderer.render_size = renderer._window_size = (1920, 1080)
    _attach_gtk_stubs(renderer)
    fake = Renderer()
    renderer._renderer = fake
    cell = RenderedCell("█", 200, 100, 50, background=(10, 20, 30))
    frame = SimpleNamespace(cells=[[cell, cell]])
    performance = object()

    renderer.render_frame(frame, performance)

    assert fake.resized == [(32, 38)]
    assert fake.captured == [(frame, performance)]
    assert fake.captured[0][0].cells[0][0].background == (10, 20, 30)
    data, _colorspace, _alpha, _bits, width, height, stride = renderer._pixbuf
    assert (width, height, stride) == (6, 3, 18)
    assert data == b"\x0a\x14\x1e" * 18


def test_calibrate_glyph_atlas_forwards_extended_charset() -> None:
    from render_presets import GLYPHSETS

    atlas = object()

    class Renderer:
        def calibrate_glyph_atlas(self, charset=None):
            self.charset = charset
            return atlas

    renderer = object.__new__(WallpaperRenderer)
    renderer._renderer = Renderer()

    assert renderer.calibrate_glyph_atlas(GLYPHSETS["braille"]) is atlas
    assert renderer._renderer.charset == GLYPHSETS["braille"]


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

    monitor = SimpleNamespace(
        get_geometry=lambda: SimpleNamespace(width=800, height=600, x=0, y=0),
        get_scale_factor=lambda: 1,
    )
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
    render_size = (1600, 1200)
    render_size_source = "test monitor"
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
        self.calibrated_charset = None
        self.closed = False

    def calibrate_glyph_atlas(self, charset=None):
        self.calibrated_charset = charset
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


class _FakeStaticRenderer:
    backend = "x11"
    render_size = (1600, 1200)
    render_size_source = "test monitor"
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
        self.calibrated_charsets = []
        self.frames = []
        self._running = True
        self.closed = False

    def calibrate_glyph_atlas(self, charset=None):
        self.calibrated_charsets.append(charset)
        return self.atlas

    def process_events(self):
        running = self._running
        self._running = False
        return running

    def consume_control_commands(self):
        return []

    def render_frame(self, frame, performance=None):
        self.frames.append((frame, performance))

    def request_stop(self):
        self._running = False

    def close(self):
        self.closed = True


@pytest.mark.parametrize("graphics", [False, True])
def test_static_wallpaper_uses_preset_atlas_and_realtime_preview_presents_background(
    monkeypatch, tmp_path, capsys, graphics
) -> None:
    from PIL import Image

    import converter
    import wallpaper
    from render_presets import resolve_quality

    image_path = tmp_path / "still.png"
    Image.new("RGB", (32, 16), (10, 20, 30)).save(image_path)
    atlas = _atlas_stub(" #", {" ": 0.0, "#": 0.5})
    rendered = _FakeStaticRenderer(atlas)
    background_cell = converter.RenderedCell(
        "#", 200, 100, 50, background=(10, 20, 30)
    )
    captured = {}

    class Engine:
        width = 1
        height = 1

        def generate_frame(self, timestamp):
            captured["timestamp"] = timestamp
            return SimpleNamespace(cells=((background_cell,),))

    def build_engine(*args, **kwargs):
        captured["build_args"] = args
        captured["build_kwargs"] = kwargs
        return Engine()

    monkeypatch.setattr(wallpaper, "WallpaperRenderer", lambda *_args, **_kwargs: rendered)
    monkeypatch.setattr(wallpaper, "build_animation_engine", build_engine)
    monkeypatch.setattr(wallpaper, "make_guidance_worker", lambda **_kwargs: None)

    args = [str(image_path), "--quality", "detailed", "--no-ai-guidance"]
    if graphics:
        args.append("--graphics-glyphs")
    assert wallpaper_main(args) == 0

    preset = resolve_quality("detailed", is_video=False, graphics_glyphs=graphics)
    assert rendered.calibrated_charsets == [preset.charset]
    assert captured["build_kwargs"]["render_preset"] == preset
    assert captured["build_kwargs"]["charset"] == atlas.charset
    assert captured["build_kwargs"]["glyph_coverage"] == {" ": 0.0, "#": 0.5}
    assert captured["build_kwargs"]["glyph_atlas"] is atlas
    # The matcher-owned cell background survives into the frame the wallpaper
    # renderer receives from RealtimePreview.
    assert rendered.frames[0][0].cells[0][0].background == (10, 20, 30)
    assert rendered.closed is True
    output = capsys.readouterr().out
    assert f"Render quality: detailed (glyph set: {preset.glyph_set}; background fill: off)." in output
    assert f"Font-calibrated {preset.glyph_set} atlas: 2 glyphs" in output


def test_static_wallpaper_glyph_only_disables_background_fill(
    monkeypatch, tmp_path, capsys
) -> None:
    from PIL import Image

    import wallpaper
    from render_presets import resolve_quality

    image_path = tmp_path / "still.png"
    Image.new("RGB", (32, 16), (10, 20, 30)).save(image_path)
    atlas = _atlas_stub(" #", {" ": 0.0, "#": 0.5})
    rendered = _FakeStaticRenderer(atlas)
    captured = {}

    class Engine:
        width = 1
        height = 1

        def generate_frame(self, _timestamp):
            from converter import RenderedCell

            return SimpleNamespace(cells=((RenderedCell("#", 1, 2, 3),),))

    def build_engine(*_args, **kwargs):
        captured.update(kwargs)
        return Engine()

    monkeypatch.setattr(wallpaper, "WallpaperRenderer", lambda *_args, **_kwargs: rendered)
    monkeypatch.setattr(wallpaper, "build_animation_engine", build_engine)
    monkeypatch.setattr(wallpaper, "make_guidance_worker", lambda **_kwargs: None)

    assert wallpaper_main(
        [str(image_path), "--quality", "fast", "--glyph-only", "--no-ai-guidance"]
    ) == 0

    preset = resolve_quality("fast", is_video=False, glyph_only=True)
    assert captured["render_preset"] == preset
    assert preset.background_fill is False
    assert "background fill: off" in capsys.readouterr().out


def test_coverage_helper_supports_extended_and_braille_atlas_default_palette() -> None:
    import converter
    import wallpaper
    from render_presets import GLYPHSETS

    for glyph_set in ("extended", "braille"):
        charset = GLYPHSETS[glyph_set]
        coverage = {
            character: index / max(1, len(charset) - 1)
            for index, character in enumerate(charset)
        }
        atlas = _atlas_stub(charset, coverage)
        assert (
            wallpaper._coverage_for_charset(atlas, converter.DEFAULT_CHARSET)
            == coverage
        )

    incomplete = {
        character: 0.5
        for character in GLYPHSETS["extended"]
        if character != " "
    }
    incomplete_atlas = _atlas_stub(GLYPHSETS["extended"], incomplete)
    assert (
        wallpaper._coverage_for_charset(
            incomplete_atlas, converter.DEFAULT_CHARSET
        )
        is None
    )


def test_live_video_passes_quality_preset_and_calibrates_its_charset(monkeypatch) -> None:
    import converter
    from render_presets import resolve_quality

    coverage = {character: 0.5 for character in converter.DEFAULT_CHARSET}
    atlas = _atlas_stub(" #", coverage)
    created, rendered = _patch_live_wallpaper(monkeypatch, atlas)
    preset = resolve_quality("fast", is_video=True, glyph_only=True)

    assert wallpaper_main(
        [
            "samples/vid1.mp4", "--live", "--quality", "fast", "--glyph-only",
            "--no-ai-guidance",
        ]
    ) == 0

    assert rendered.calibrated_charset == preset.charset
    kwargs = created["kwargs"]
    assert kwargs["render_preset"] == preset
    assert preset.background_fill is False
    assert kwargs["glyph_atlas"] is atlas
    assert kwargs["glyph_profiles"] is None
    assert kwargs["background_color"] == (0, 0, 0)
    assert kwargs["color_mode"] == "truecolor"
    assert kwargs["quantize_rgb"].__name__ == "rgb_to_xterm256"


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


def _output(width, height, *, x=0, logical=(1536, 960), transform="Normal"):
    return {
        "current_mode": 0, "modes": [{"width": width, "height": height}],
        "logical": dict(x=x, y=0, width=logical[0], height=logical[1], transform=transform),
    }


@pytest.mark.parametrize("transform,expected", [
    ("Normal", (1920, 1200)), ("90", (1200, 1920)),
    ("Flipped270", (1200, 1920)), ("Flipped", (1920, 1200)),
])
def test_niri_matches_selected_active_output_and_applies_rotation(transform, expected):
    from wallpaper_display import _niri_mode_size

    geometry = SimpleNamespace(x=0, y=0, width=1536, height=960)
    outputs = {"HDMI-A-1": _output(3840, 2160, x=1536),
               "off": {"current_mode": None, "logical": None, "modes": []},
               "eDP-1": _output(1920, 1200, transform=transform)}
    assert _niri_mode_size(outputs, geometry) == expected


def test_niri_ambiguous_or_unusable_modes_do_not_guess():
    from wallpaper_display import _niri_mode_size

    geometry = SimpleNamespace(x=0, y=0, width=1536, height=960)
    for outputs in (
        {"a": _output(1920, 1200), "b": _output(2560, 1600)},
        {"a": _output(1920, 1200, x=1536), "b": _output(800, 600, x=4096)},
        {"a": {**_output(1920, 1200), "current_mode": False}},
        {"a": _output(192000, 1200)}, {"a": _output(1920, 1200, transform="unknown")},
    ):
        assert _niri_mode_size(outputs, geometry) is None


def test_niri_fractional_native_mode_preferred_else_use_gtk(monkeypatch):
    import json
    import subprocess
    import wallpaper_display as wd

    geometry = SimpleNamespace(x=0, y=0, width=1536, height=960)
    monitor = SimpleNamespace(get_scale_factor=lambda: 2)
    def query(args, **kwargs):
        assert args == ["niri", "msg", "-j", "outputs"] and 0 < kwargs["timeout"] <= 2
        return SimpleNamespace(stdout=json.dumps({"eDP-1": _output(1920, 1200)}).encode())

    monkeypatch.setattr(wd.subprocess, "run", query)
    assert wd._native_target(monitor, geometry, niri=True)[0] == (1920, 1200)
    assert wd._native_target(monitor, geometry, niri=False)[0] == (3072, 1920)

    def unavailable(*args, **kwargs):
        raise subprocess.TimeoutExpired("niri", 1)

    monkeypatch.setattr(wd.subprocess, "run", unavailable)
    assert wd._native_target(monitor, geometry, niri=True)[0] == (3072, 1920)


def test_render_size_option_is_optional_and_independent_of_columns():
    parser = make_parser()
    assert parser.parse_args(["demo.mp4"]).render_size is None
    args = parser.parse_args(["demo.mp4", "--render-size", "1920x1200", "--width", "80"])
    assert args.render_size == (1920, 1200) and args.width == 80
    with pytest.raises(SystemExit):
        parser.parse_args(["demo.mp4", "--render-size", "0x1200"])


def test_16_10_grid_uses_extra_rows_for_matching_content_and_preserves_widescreen():
    from wallpaper_quality import calculate_wallpaper_grid

    cell = (10, 19)
    size = (1920, 1200)
    grid = calculate_wallpaper_grid(size, size, cell)
    old_grid = calculate_wallpaper_grid(size, (1920, 1080), cell)
    assert grid[1] > old_grid[1]
    wide = calculate_wallpaper_grid((1920, 1080), size, cell)
    bars = (size[1] - wide[1] * cell[1]) / 2
    assert abs(bars - 60) <= cell[1]


@pytest.mark.parametrize("source,extra", [
    ("image.png", []),
    ("video.mp4", ["--live"]),
    ("video.mp4", ["--clear-cache"]),
    ("video.mp4", ["--graphics-glyphs"]),
    ("video.mp4", ["--background-fill"]),
    ("video.mp4", ["--ai-guidance"]),
])
def test_quick_build_rejects_incompatible_modes_before_opening_desktop(
    source, extra, monkeypatch, capsys
):
    import wallpaper

    monkeypatch.setattr(
        wallpaper, "WallpaperRenderer",
        lambda *args, **kwargs: pytest.fail("invalid flags must not open the desktop"),
    )
    with pytest.raises(SystemExit) as error:
        wallpaper.main([source, "--quick-build", *extra])
    assert error.value.code == 2
    assert "--quick-build" in capsys.readouterr().err
