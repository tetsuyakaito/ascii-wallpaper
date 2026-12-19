"""Deterministic tests for the public image-to-ASCII conversion API."""

from __future__ import annotations

from pathlib import Path
import sys

import pytest
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import color_utils
import converter
import render_presets


@pytest.fixture
def image_factory(tmp_path: Path):
    """Return a helper that creates temporary Pillow images for a test."""

    def create_image(
        name: str,
        color: tuple[int, ...],
        size: tuple[int, int] = (8, 4),
        mode: str = "RGB",
        image_format: str | None = None,
    ) -> Path:
        path = tmp_path / name
        image = Image.new(mode, size, color)
        image.save(path, format=image_format)
        return path

    return create_image


@pytest.mark.parametrize(
    ("rgb", "expected"),
    [
        ((0, 0, 0), 0.0),
        ((255, 255, 255), 255.0),
        ((255, 0, 0), 76.245),
        ((0, 255, 0), 149.685),
        ((0, 0, 255), 29.07),
        ((128, 128, 128), 128.0),
    ],
)
def test_calculate_luminance_known_colors(
    rgb: tuple[int, int, int], expected: float
) -> None:
    assert converter.calculate_luminance(rgb) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("brightness", "expected"),
    [(0, 0.0), (255, 255.0)],
)
def test_luminance_boundary_values(brightness: int, expected: float) -> None:
    assert converter.calculate_luminance((brightness,) * 3) == expected


def test_character_mapping_endpoints_and_intermediate_value() -> None:
    charset = " .#"
    assert converter.map_brightness_to_character(0, charset) == " "
    assert converter.map_brightness_to_character(255, charset) == "#"
    assert converter.map_brightness_to_character(128, charset) == "."


def test_character_mapping_clamps_out_of_range_values() -> None:
    charset = "abc"
    assert converter.map_brightness_to_character(-500, charset) == "a"
    assert converter.map_brightness_to_character(500, charset) == "c"


def test_calibrated_character_mapping_is_monotonic_by_measured_coverage() -> None:
    charset = "ABC"
    coverage = {"A": 0.8, "B": 0.6, "C": 0.15}
    mapped = [
        converter.map_brightness_to_calibrated_character(value, charset, coverage)
        for value in (0, 64, 128, 192, 255)
    ]
    densities = [coverage[character] for character in mapped]
    assert densities == sorted(densities, reverse=True)
    assert mapped[0] == "A"
    assert mapped[-1] == "C"


def test_calibrated_mapping_uses_measured_density_not_even_palette_indices() -> None:
    charset = "abcd"
    coverage = {"a": 0.9, "b": 0.88, "c": 0.3, "d": 0.0}
    # Index-even quantization would choose b here; measured coverage is closer to c.
    assert converter.map_brightness_to_calibrated_character(100, charset, coverage) == "c"


def test_near_duplicate_glyph_densities_collapse_deterministically() -> None:
    charset = "abc"
    coverage = {"a": 0.5, "b": 0.501, "c": 0.1}
    mapped = {
        converter.map_brightness_to_calibrated_character(value, charset, coverage)
        for value in range(256)
    }
    assert "b" not in mapped
    assert mapped <= {"a", "c"}


@pytest.mark.parametrize("charset", ["", "x"])
def test_character_mapping_rejects_empty_or_single_character_palettes(
    charset: str,
) -> None:
    with pytest.raises(ValueError):
        converter.map_brightness_to_character(128, charset)


def test_character_mapping_rejects_duplicate_palette_characters() -> None:
    with pytest.raises(ValueError, match="duplicate"):
        converter.map_brightness_to_character(128, "aba")


@pytest.mark.parametrize(
    "character",
    ["█", "░", "▀", "─", "╬", "═", "●", "◊", "⣿", "⠁", "⠀"],
)
def test_rendered_cell_accepts_extended_unicode_glyphs(character: str) -> None:
    cell = converter.RenderedCell(character, 10, 20, 30, (40, 50, 60))
    assert cell.character == character
    assert cell.background == (40, 50, 60)
    assert converter.RenderedCell(character, 10, 20, 30).background is None


def test_charset_validation_accepts_extended_and_braille_presets() -> None:
    charsets = (
        " ░▒▓█",
        " ⠀⠁⣿",
        render_presets.GLYPHSETS["extended"],
        render_presets.GLYPHSETS["braille"],
    )
    for charset in charsets:
        assert len(set(charset)) == len(charset)
        # Mapping exercises the shared charset validation at both endpoints.
        assert converter.map_brightness_to_character(0, charset) in charset
        assert converter.map_brightness_to_character(255, charset) in charset


def test_charset_validation_still_rejects_control_characters() -> None:
    for charset in ("ab\n", "ab\r", "ab\x00", "ab\x7f"):
        with pytest.raises(ValueError, match="newline|control"):
            converter.map_brightness_to_character(128, charset)


def test_convert_image_accepts_braille_charset_and_preserves_cells() -> None:
    image = Image.new("RGB", (4, 2), (0, 0, 0))
    cells = converter.convert_image_to_cells(
        image, output_width=4, charset="⣿ ", char_aspect_ratio=1
    )
    assert cells
    assert {cell.character for row in cells for cell in row} <= {"⣿", " "}
    assert cells[0][0].character == "⣿"
    assert converter.render_cells(cells, "monochrome") == "⣿⣿⣿⣿\n⣿⣿⣿⣿"


def test_load_valid_jpeg_and_png(image_factory) -> None:
    jpeg_path = image_factory("valid.jpg", (13, 97, 201), image_format="JPEG")
    png_path = image_factory("valid.png", (13, 97, 201), image_format="PNG")

    for path in (jpeg_path, png_path):
        image = converter.load_image(path)
        assert image.mode == "RGB"
        assert image.size == (8, 4)

    # PNG is lossless, so its source RGB channels should be retained exactly.
    assert converter.load_image(png_path).getpixel((0, 0)) == (13, 97, 201)


def test_load_transparent_png_composites_over_white(image_factory) -> None:
    path = image_factory(
        "transparent.png", (12, 34, 56, 0), mode="RGBA", image_format="PNG"
    )
    image = converter.load_image(path)
    assert image.mode == "RGB"
    assert image.getpixel((0, 0)) == (255, 255, 255)


def test_load_rejects_unsupported_file(tmp_path: Path) -> None:
    path = tmp_path / "notes.txt"
    path.write_text("plain text, not an image", encoding="utf-8")
    with pytest.raises(ValueError, match="Unsupported or unrecognized"):
        converter.load_image(path)


def test_load_missing_file_reports_file_not_found(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="does not exist"):
        converter.load_image(tmp_path / "missing.png")


def test_load_rejects_corrupted_image(tmp_path: Path) -> None:
    path = tmp_path / "corrupted.jpg"
    Image.new("RGB", (64, 48), (20, 80, 150)).save(path, format="JPEG")
    encoded = path.read_bytes()
    path.write_bytes(encoded[: len(encoded) // 2])

    with pytest.raises(ValueError):
        converter.load_image(path)


@pytest.mark.parametrize(
    ("size", "output_width", "aspect", "expected"),
    [
        ((160, 90), 100, 0.5, (100, 28)),  # landscape
        ((90, 160), 100, 0.5, (100, 89)),  # portrait
        ((100, 100), 80, 0.5, (80, 40)),  # square
        ((10000, 1), 80, 0.5, (80, 1)),  # extremely wide, minimum one row
        ((1, 10000), 10, 0.5, (10, 50000)),  # extremely tall
        ((200, 100), 100, 1.0, (100, 50)),  # alternate character shape
        ((200, 100), 100, 0.75, (100, 38)),
    ],
)
def test_calculate_output_dimensions(
    size: tuple[int, int],
    output_width: int,
    aspect: float,
    expected: tuple[int, int],
) -> None:
    assert converter.calculate_output_dimensions(
        size[0], size[1], output_width, aspect
    ) == expected


@pytest.mark.parametrize(
    ("metrics", "expected"),
    [((10, 19), 10 / 19), ((8, 16), 0.5), ((20, 10), 2.0)],
)
def test_font_metrics_derive_character_aspect_ratio(metrics, expected) -> None:
    assert converter.calculate_character_aspect_ratio(*metrics) == pytest.approx(expected)


def test_missing_font_metrics_use_legacy_aspect_fallback() -> None:
    assert converter.calculate_character_aspect_ratio(None, 19) == 0.5


@pytest.mark.parametrize("source_size", [(300, 100), (100, 300)])
def test_font_aspect_ratio_preserves_portrait_and_landscape_proportions(source_size) -> None:
    aspect = converter.calculate_character_aspect_ratio(10, 19)
    columns, rows = converter.calculate_output_dimensions(*source_size, 80, aspect)
    source_display_ratio = source_size[0] / source_size[1]
    rendered_ratio = columns * 10 / (rows * 19)
    assert abs(rendered_ratio - source_display_ratio) < 0.02


@pytest.mark.parametrize("width", [0, -1, 1.5, True])
def test_calculate_output_dimensions_rejects_invalid_width(width) -> None:
    with pytest.raises(ValueError, match="positive integer"):
        converter.calculate_output_dimensions(10, 10, width)


@pytest.mark.parametrize("aspect", [0, -0.5, float("nan"), float("inf")])
def test_calculate_output_dimensions_rejects_invalid_aspect(aspect: float) -> None:
    with pytest.raises(ValueError, match="aspect ratio"):
        converter.calculate_output_dimensions(10, 10, 10, aspect)


def test_resize_image_uses_calculated_dimensions() -> None:
    source = Image.new("RGB", (40, 20), (0, 0, 0))
    resized = converter.resize_image(source, 30, char_aspect_ratio=0.5)
    assert resized.size == (30, 8)
    assert resized.mode == "RGB"


def test_luminance_adjustments_and_defaults() -> None:
    assert converter.adjust_luminance(91) == pytest.approx(91)
    assert converter.adjust_luminance(80, brightness=1.5) == pytest.approx(120)
    assert converter.adjust_luminance(80, contrast=2) == pytest.approx(32.5)
    assert converter.adjust_luminance(64, gamma=2) == pytest.approx(127.7497553814)
    assert converter.adjust_luminance(64, gamma=0.5) == pytest.approx(16.0627450980)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"brightness": -1},
        {"contrast": float("inf")},
        {"gamma": 0},
        {"gamma": float("nan")},
    ],
)
def test_luminance_adjustments_reject_invalid_parameters(kwargs) -> None:
    with pytest.raises(ValueError):
        converter.adjust_luminance(100, **kwargs)


@pytest.mark.parametrize(
    ("rgb", "expected"),
    [
        ((255, 0, 0), (255, 0, 0)),
        ((0, 255, 0), (0, 255, 0)),
        ((0, 0, 255), (0, 0, 255)),
        ((0, 0, 0), (0, 0, 0)),
        ((255, 255, 255), (255, 255, 255)),
        ((128, 128, 128), (128, 128, 128)),
    ],
)
def test_color_cells_preserve_rgb(image_factory, rgb, expected) -> None:
    path = image_factory("color.png", rgb, image_format="PNG")
    cells = converter.convert_to_cells(path, output_width=8, char_aspect_ratio=1)
    assert {(cell.red, cell.green, cell.blue) for row in cells for cell in row} == {
        expected
    }
    assert all(
        cell.character
        == converter.map_brightness_to_character(converter.calculate_luminance(rgb))
        for row in cells
        for cell in row
    )


def test_existing_converter_positional_api_remains_compatible(image_factory) -> None:
    path = image_factory("api-compat.png", (80, 120, 200), image_format="PNG")
    legacy_cells = converter.convert_to_cells(
        path, 8, converter.DEFAULT_CHARSET, 0.5, 1.0, 1.0, 1.0, False, 1.0
    )
    default_cells = converter.convert_to_cells(path, output_width=8)
    legacy_ascii = converter.convert_to_ascii(path, 8, converter.DEFAULT_CHARSET, 0.5)
    default_ascii = converter.convert_to_ascii(path, output_width=8)
    assert legacy_cells == default_cells
    assert legacy_ascii == default_ascii


def test_converter_can_use_calibrated_glyphs_without_changing_rgb(image_factory) -> None:
    path = image_factory("calibrated-color.png", (30, 150, 220), image_format="PNG")
    coverage = dict(zip(converter.DEFAULT_CHARSET, (0.8, 0.7, 0.5, 0.3, 0.2, 0.1, 0.06, 0.03, 0.01, 0.0)))
    cells = converter.convert_to_cells(
        path, output_width=8, glyph_coverage=coverage
    )
    assert {(cell.red, cell.green, cell.blue) for row in cells for cell in row} == {
        (30, 150, 220)
    }


@pytest.mark.parametrize(
    ("rgb", "expected_index"),
    [
        ((255, 0, 0), 196),
        ((0, 255, 0), 46),
        ((0, 0, 255), 21),
        ((0, 0, 0), 16),
        ((255, 255, 255), 231),
        ((128, 128, 128), 244),
    ],
)
def test_rgb_to_256_color_quantization(rgb, expected_index: int) -> None:
    assert converter.rgb_to_256_color_index(rgb) == expected_index


def test_truecolor_rendering_emits_foreground_and_reset_sequences() -> None:
    cells = [[
        converter.RenderedCell(" ", 255, 0, 0),
        converter.RenderedCell("X", 0, 255, 0),
    ], [
        converter.RenderedCell("B", 0, 0, 255),
        converter.RenderedCell(" ", 0, 0, 255),
    ]]
    output = converter.render_cells(cells, color_mode="truecolor")
    assert "\x1b[38;2;255;0;0m " in output
    assert "\x1b[38;2;0;255;0mX" in output
    assert "\x1b[0m\n" in output
    assert output.count("\x1b[0m") == 2
    assert output.endswith("\x1b[0m")


def test_256color_rendering_emits_palette_index_and_reset() -> None:
    cells = [[converter.RenderedCell("R", 255, 0, 0)]]
    assert converter.render_cells(cells, "256color") == (
        "\x1b[38;5;196mR\x1b[0m"
    )


def test_monochrome_and_no_color_rendering_are_plain_text(image_factory) -> None:
    path = image_factory("compat.png", (120, 30, 200), image_format="PNG")
    cells = converter.convert_to_cells(path, output_width=8, char_aspect_ratio=1)
    expected = converter.convert_to_ascii(
        path, output_width=8, char_aspect_ratio=1
    )
    assert converter.render_cells(cells, "monochrome") == expected
    assert converter.render_cells(cells, "truecolor", no_color=True) == expected
    assert "\x1b[" not in converter.render_cells(cells, "truecolor", no_color=True)


def test_save_ascii_writes_utf8_and_colored_output(tmp_path: Path) -> None:
    output_path = tmp_path / "ascii.txt"
    text = "é猫\nASCII"
    converter.save_ascii(text, output_path)
    assert output_path.read_bytes() == text.encode("utf-8")

    colored = converter.render_cells(
        [[converter.RenderedCell("R", 255, 0, 0)]], "truecolor"
    )
    color_path = tmp_path / "colored.txt"
    converter.save_ascii(colored, color_path)
    assert color_path.read_text(encoding="utf-8") == colored
    assert "\x1b[38;2;255;0;0m" in color_path.read_text(encoding="utf-8")


def test_save_ascii_reports_missing_output_directory(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        converter.save_ascii("output", tmp_path / "missing" / "ascii.txt")


def test_full_monochrome_and_color_pipeline(image_factory) -> None:
    path = image_factory("integration.png", (180, 60, 30), size=(12, 8), image_format="PNG")
    monochrome = converter.convert_to_ascii(path, output_width=9, dither=True)
    cells = converter.convert_to_cells(path, output_width=9, dither=True)
    color_text = converter.render_cells(cells, "truecolor")

    assert len(monochrome.splitlines()) == 3
    assert all(len(row) == 9 for row in monochrome.splitlines())
    assert len(cells) == 3 and all(len(row) == 9 for row in cells)
    assert "\x1b[38;2;180;60;30m" in color_text
    assert color_text.count("\x1b[0m") == len(cells)


def test_cli_preserves_monochrome_and_supports_colored_plain_and_file_output(
    image_factory, tmp_path: Path, capsys
) -> None:
    path = image_factory("cli.png", (30, 150, 220), image_format="PNG")
    mono_expected = converter.convert_to_ascii(
        path, output_width=8, char_aspect_ratio=1
    )

    assert converter.main([str(path), "--width", "8", "--aspect", "1"]) == 0
    assert capsys.readouterr().out == mono_expected + "\n"

    output_path = tmp_path / "colored.txt"
    assert converter.main(
        [
            str(path), "--width", "8", "--aspect", "1",
            "--color-mode", "truecolor", "--output", str(output_path),
        ]
    ) == 0
    colored_output = capsys.readouterr()
    assert "\x1b[38;2;30;150;220m" in colored_output.out
    assert "Saved ASCII art" in colored_output.err
    assert output_path.read_text(encoding="utf-8") == colored_output.out.rstrip("\n")

    assert converter.main(
        [
            str(path), "--width", "8", "--aspect", "1",
            "--color-mode", "256color", "--no-color",
        ]
    ) == 0
    plain_output = capsys.readouterr().out
    assert "\x1b[" not in plain_output


@pytest.mark.parametrize(
    "channels",
    [
        (True, 0, 0),
        (0, True, 0),
        (0, 0, True),
        (True, True, True),
    ],
)
def test_rendered_cell_rejects_boolean_rgb_channels(
    channels: tuple[int, int, int],
) -> None:
    with pytest.raises(ValueError, match="Rendered cell RGB"):
        converter.RenderedCell("#", *channels)
    with pytest.raises(ValueError):
        converter.calculate_luminance(channels)
    with pytest.raises(ValueError):
        converter.adjust_rgb_color(channels)


def test_rendered_cell_rejects_boolean_background_channel() -> None:
    with pytest.raises(ValueError, match="background"):
        converter.RenderedCell("#", 0, 0, 0, (True, 0, 0))


@pytest.mark.parametrize("rgb", [(1, 2), (1, 2, 3, 4), (1, 2, 300), (1, 2, "3"), None])
def test_256color_quantizers_reject_invalid_rgb_values(rgb) -> None:
    with pytest.raises(ValueError):
        color_utils.rgb_to_xterm256(rgb)
    with pytest.raises(ValueError):
        color_utils.xterm256_color_index(rgb)
    with pytest.raises(ValueError):
        converter.rgb_to_256_color_index(rgb)


@pytest.mark.parametrize(
    "invalid_value",
    ["1", None, True, float("nan"), float("inf"), float("-inf")],
)
def test_numeric_validation_raises_value_error_for_non_numbers(
    invalid_value,
) -> None:
    with pytest.raises(ValueError):
        converter.calculate_output_dimensions(10, 10, 10, invalid_value)
    with pytest.raises(ValueError):
        converter.adjust_luminance(100, brightness=invalid_value)
    with pytest.raises(ValueError):
        converter.adjust_luminance(invalid_value)
    with pytest.raises(ValueError):
        converter.map_brightness_to_character(invalid_value)


@pytest.mark.parametrize(
    "invalid_value",
    ["x", None, True, float("nan"), float("inf")],
)
def test_dithering_rejects_non_finite_or_non_numeric_luminance(
    invalid_value,
) -> None:
    with pytest.raises(ValueError, match="finite"):
        converter.apply_floyd_steinberg_dithering([[invalid_value]], " .#")


def test_load_rejects_decompression_bomb_image(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "large.png"
    Image.new("RGB", (64, 48), (20, 80, 150)).save(path, format="PNG")
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)

    with pytest.raises(ValueError, match="too large"):
        converter.load_image(path)


def test_color_utils_quantization_parity_for_representative_colors() -> None:
    cube_levels = (0, 95, 135, 175, 215, 255)
    samples = [
        (red, green, blue)
        for red in cube_levels
        for green in cube_levels
        for blue in cube_levels
    ]
    samples.extend((value, value, value) for value in range(256))
    samples.extend(
        ((index * 37) % 256, (index * 91) % 256, (index * 143) % 256)
        for index in range(2000)
    )

    def palette_rgb(index: int) -> tuple[int, int, int]:
        if index >= 232:
            value = 8 + 10 * (index - 232)
            return value, value, value
        offset = index - 16
        return (
            cube_levels[offset // 36],
            cube_levels[(offset % 36) // 6],
            cube_levels[offset % 6],
        )

    for rgb in samples:
        quantized = color_utils.rgb_to_xterm256(rgb)
        index = color_utils.xterm256_color_index(rgb)
        assert converter.rgb_to_xterm256(rgb) == quantized
        assert converter.rgb_to_256_color_index(rgb) == index
        assert palette_rgb(index) == quantized


def test_color_utils_rejects_boolean_channels() -> None:
    for rgb in ((True, 0, 0), (0, False, 0), (0, 0, True)):
        with pytest.raises(ValueError):
            color_utils.rgb_to_xterm256(rgb)
        with pytest.raises(ValueError):
            color_utils.xterm256_color_index(rgb)
        with pytest.raises(ValueError):
            converter.rgb_to_256_color_index(rgb)


def test_calibrated_lookup_matches_linear_reference_at_density_boundaries():
    from fractions import Fraction

    levels = [("@", 0.875), ("#", 0.625), ("*", 0.5), (".", 0.125), (" ", 0.0)]
    for level in range(-1, 1022):
        value = float(Fraction(level, 4))
        clamped = min(255.0, max(0.0, value))
        target = levels[0][1] + (levels[-1][1] - levels[0][1]) * (clamped / 255.0)
        expected = min(levels, key=lambda item: abs(item[1] - target))[0]
        assert converter._map_brightness_to_glyph_levels(value, levels) == expected


def test_unadjusted_video_cells_keep_exact_resized_rgb_and_reference_glyphs():
    from PIL import Image

    image = Image.new("RGB", (4, 2))
    image.putdata([(0, 0, 0), (1, 2, 128), (254, 255, 1), (25, 124, 51),
                   (255, 255, 255), (16, 15, 14), (122, 128, 9), (254, 254, 254)])
    charset = "@#:. "
    density = dict(zip(charset, (0.9, 0.72, 0.44, 0.1, 0.0)))
    aspect = 1.0
    result = converter.convert_image_to_cells(
        image, output_width=4, charset=charset, char_aspect_ratio=aspect,
        glyph_coverage=density,
    )
    samples = list(converter.resize_image(image, 4, aspect).get_flattened_data())
    levels = converter._calibrated_glyph_levels(charset, density)
    for sample, cell in zip(samples, (cell for row in result for cell in row)):
        brightness = converter.adjust_luminance(converter.calculate_luminance(sample))
        target = levels[0][1] + (levels[-1][1] - levels[0][1]) * (brightness / 255.0)
        expected = min(levels, key=lambda item: abs(item[1] - target))[0]
        assert (cell.character, cell.red, cell.green, cell.blue) == (expected, *sample)
