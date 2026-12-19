from dataclasses import dataclass

from PIL import Image

from video_cache import make_render_settings
from wallpaper import make_parser
from wallpaper_quality import center_cover_box, cover_cell_raster, cover_source_image


def test_cover_crops_wide_source_equally_on_both_sides():
    assert center_cover_box((1920, 1080), (1920, 1200)) == (96, 0, 1824, 1080)
    source = Image.new("RGB", (320, 180), "white")
    source.paste("red", (0, 0, 16, 180))
    source.paste("green", (304, 0, 320, 180))
    cropped = cover_source_image(source, (1920, 1200))
    assert cropped.size == (288, 180)
    assert cropped.getpixel((0, 0)) == (255, 255, 255)
    assert cropped.getpixel((287, 0)) == (255, 255, 255)


def test_cover_crops_portrait_vertically_and_keeps_same_aspect_input():
    assert center_cover_box((1200, 1920), (1920, 1200)) == (0, 585, 1200, 1335)
    source = Image.new("RGB", (192, 120))
    assert cover_source_image(source, (1920, 1200)) is source
    assert center_cover_box((1, 5), (1920, 1200)) == (0, 2, 1, 3)


def test_native_and_low_column_cover_have_no_outer_canvas_bars():
    @dataclass
    class Frame:
        cells: tuple[tuple[None, ...], ...]

    output = (1920, 1200)
    calls = []

    def rasterize(frame, size):
        calls.append(size)
        return Image.new("RGB", size, (27, 63, 98))

    frame = Frame(tuple((None,) * 80 for _ in range(26)))
    raster = cover_cell_raster(frame, output, (10, 19), rasterize)
    assert calls == [(800, 494)]
    assert raster.size == output
    assert raster.getpixel((0, 0)) == (27, 63, 98)
    assert raster.getpixel((1919, 1199)) == (27, 63, 98)


def test_contain_settings_exactly_match_pre_cover_settings(tmp_path):
    font = tmp_path / "font.ttf"
    font.write_bytes(b"font")
    common = dict(
        source_size=(1920, 1080),
        grid_size=(192, 57),
        output_resolution=(1920, 1200),
        font_path=font,
        font_size=16,
        antialias=True,
        cell_size=(10, 19),
        charset=" #",
        color_mode="truecolor",
        background_color=(0, 0, 0),
        monochrome_color=(230, 230, 230),
        char_aspect_ratio=10 / 19,
        width_override=None,
    )
    old = make_render_settings(**common)
    contain = make_render_settings(**common, fit="contain")
    cover = make_render_settings(**common, fit="cover")
    assert contain == old
    assert contain["geometry"] == {
        "char_aspect_ratio": 10 / 19, "fit": "centered-contain", "crop": False
    }
    assert cover["geometry"] == {
        "char_aspect_ratio": 10 / 19, "fit": "centered-cover-v1", "crop": True
    }


def test_wallpaper_defaults_to_cover_but_accepts_contain():
    parser = make_parser()
    assert parser.parse_args(["demo.mp4"]).fit == "cover"
    assert parser.parse_args(["demo.mp4", "--fit", "contain"]).fit == "contain"


def test_cached_build_methods_are_exclusive_and_distinct(tmp_path):
    import pytest

    font = tmp_path / "font.ttf"
    font.write_bytes(b"font")
    common = dict(
        source_size=(1920, 1080), grid_size=(192, 63), output_resolution=(1920, 1200),
        font_path=font, font_size=16, antialias=True, cell_size=(10, 19), charset=" #",
        color_mode="truecolor", background_color=(0, 0, 0),
        monochrome_color=(230, 230, 230), char_aspect_ratio=10 / 19,
        width_override=None, fit="cover",
    )
    regular = make_render_settings(**common)
    quick = make_render_settings(**common, quick_build=True)
    sharp = make_render_settings(**common, sharp_build=True)
    assert len({config["glyphs"]["matcher"] for config in (regular, quick, sharp)}) == 3
    assert quick["temporal_stability"]["flow_backend"] == "disabled"
    assert sharp["temporal_stability"]["flow_backend"] == "disabled"
    assert quick["geometry"] == sharp["geometry"] == regular["geometry"]
    assert make_parser().parse_args(["demo.mp4", "--sharp-build"]).sharp_build
    with pytest.raises(SystemExit):
        make_parser().parse_args(["demo.mp4", "--sharp-build", "--quick-build"])
