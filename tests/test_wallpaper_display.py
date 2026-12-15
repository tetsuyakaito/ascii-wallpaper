from __future__ import annotations

import pytest

from wallpaper import make_parser
from wallpaper_display import (
    WallpaperDisplayError,
    WallpaperRenderer,
    cover_geometry,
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


def test_wallpaper_stop_request_exits_the_renderer_event_loop() -> None:
    renderer = object.__new__(WallpaperRenderer)
    renderer._running = True
    renderer._closed = False
    renderer.request_stop()
    assert renderer.process_events() is False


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
