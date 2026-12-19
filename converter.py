"""Convert still images into ASCII art and optionally render ANSI colors.

The conversion functions return text and do not depend on a terminal, so they
can also be reused by other rendering code later.
"""

from __future__ import annotations

import argparse
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Mapping, Sequence

from PIL import Image, UnidentifiedImageError

from color_utils import (
    rgb_to_xterm256 as rgb_to_xterm256,  # re-exported public helper
    validate_rgb_color,
    xterm256_color_index,
)


DEFAULT_CHARSET = "@#%*+=-:. "
DEFAULT_CHAR_ASPECT_RATIO = 0.5
GLYPH_DENSITY_TOLERANCE = 0.005
ColorMode = Literal["monochrome", "truecolor", "256color"]


@dataclass(frozen=True, slots=True)
class RenderedCell:
    """One output glyph and its RGB foreground color."""

    character: str
    red: int
    green: int
    blue: int
    background: tuple[int, int, int] | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.character, str)
            or len(self.character) != 1
            or not self.character.isprintable()
        ):
            raise ValueError("A rendered cell must contain one printable character.")
        channels = (self.red, self.green, self.blue)
        if any(
            not isinstance(channel, int)
            or isinstance(channel, bool)
            or not 0 <= channel <= 255
            for channel in channels
        ):
            raise ValueError("Rendered cell RGB channels must be integers from 0 to 255.")
        if self.background is not None and (
            not isinstance(self.background, tuple)
            or len(self.background) != 3
            or any(
                not isinstance(channel, int)
                or isinstance(channel, bool)
                or not 0 <= channel <= 255
                for channel in self.background
            )
        ):
            raise ValueError("Rendered cell background must be an RGB tuple or None.")


def _validate_charset(charset: str) -> None:
    """Reject palettes that cannot produce a useful one-character-per-pixel grid."""
    if not isinstance(charset, str):
        raise ValueError("The character palette must be a string.")
    if len(charset) < 2:
        raise ValueError("The character palette must contain at least two characters.")
    if "\n" in charset or "\r" in charset:
        raise ValueError("The character palette cannot contain newline characters.")
    if any(not character.isprintable() for character in charset):
        raise ValueError("The character palette cannot contain control characters.")
    if len(set(charset)) != len(charset):
        raise ValueError("The character palette cannot contain duplicate characters.")


def _is_finite_number(value: object) -> bool:
    """Return whether ``value`` is a finite int/float (booleans excluded)."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _validate_finite_value(value: float, name: str) -> float:
    """Validate that a numeric parameter is finite and return it as a float."""
    if not _is_finite_number(value):
        if isinstance(value, float) and math.isnan(value):
            raise ValueError(f"{name} must be a number, not NaN.")
        raise ValueError(f"{name} must be a finite number.")
    return float(value)


def _validate_positive_finite(value: float, name: str) -> None:
    """Validate a parameter that must be a finite number greater than zero."""
    if not _is_finite_number(value) or value <= 0:
        raise ValueError(f"{name} must be a finite number greater than zero.")


def _validate_adjustment(value: float, name: str) -> None:
    """Validate an adjustment factor that must be finite and nonnegative."""
    if not _is_finite_number(value) or value < 0:
        raise ValueError(f"{name} must be a finite number greater than or equal to zero.")


def load_image(image_path: str | Path) -> Image.Image:
    """Open a still image and return an independent RGB copy.

    Pillow's ``load`` call catches many truncated or otherwise damaged files.
    Multi-frame images are rejected so this function does not silently imply
    GIF or video frame support. Transparency is composited over white because
    plain terminal foreground colors do not carry an alpha channel.
    """
    path = Path(image_path)
    if not path.exists():
        raise FileNotFoundError(f"Input image does not exist: {path}")
    if not path.is_file():
        raise ValueError(f"Input image path is not a file: {path}")

    try:
        with Image.open(path) as source:
            if getattr(source, "n_frames", 1) > 1:
                raise ValueError(
                    "Animated or multi-frame images are not supported; use a still image."
                )
            source.load()
            if "A" in source.getbands() or "transparency" in source.info:
                rgba_image = source.convert("RGBA")
                white_background = Image.new("RGBA", rgba_image.size, "white")
                return Image.alpha_composite(white_background, rgba_image).convert("RGB")
            return source.convert("RGB")
    except UnidentifiedImageError:
        raise ValueError(
            f"Unsupported or unrecognized image format: {path}"
        ) from None
    except Image.DecompressionBombError:
        raise ValueError(
            f"Image is too large to safely decode (decompression bomb protection): {path}"
        ) from None
    except OSError:
        raise ValueError(f"Could not read image (it may be corrupted): {path}") from None


def calculate_output_dimensions(
    original_width: int,
    original_height: int,
    output_width: int,
    char_aspect_ratio: float = DEFAULT_CHAR_ASPECT_RATIO,
) -> tuple[int, int]:
    """Return ASCII columns and rows while correcting for character cell shape.

    ``char_aspect_ratio`` is character width divided by character height. The
    row count follows ``width * (source height / source width) * aspect`` and
    is rounded to the nearest whole row, with a minimum of one.
    """
    if (
        not isinstance(original_width, int)
        or isinstance(original_width, bool)
        or not isinstance(original_height, int)
        or isinstance(original_height, bool)
        or original_width <= 0
        or original_height <= 0
    ):
        raise ValueError("Original image dimensions must be greater than zero.")
    if (
        not isinstance(output_width, int)
        or isinstance(output_width, bool)
        or output_width <= 0
    ):
        raise ValueError("Output width must be a positive integer.")
    _validate_positive_finite(char_aspect_ratio, "Character aspect ratio")

    output_height = round(
        output_width * (original_height / original_width) * char_aspect_ratio
    )
    return output_width, max(1, output_height)


def resize_image(
    image: Image.Image,
    output_width: int,
    char_aspect_ratio: float = DEFAULT_CHAR_ASPECT_RATIO,
) -> Image.Image:
    """Resize an image to its ASCII grid size using high-quality Lanczos sampling."""
    width, height = calculate_output_dimensions(
        image.width, image.height, output_width, char_aspect_ratio
    )
    rgb_image = image.convert("RGB")
    return rgb_image.resize((width, height), Image.Resampling.LANCZOS)


def calculate_luminance(rgb: tuple[int, int, int]) -> float:
    """Calculate perceived brightness with the Rec. 601 luma weights.

    The result is ``0.299R + 0.587G + 0.114B`` on the usual 0–255 scale.
    Green contributes most because human vision is most sensitive to it.
    """
    validate_rgb_color(rgb, "RGB color")
    red, green, blue = rgb
    return 0.299 * red + 0.587 * green + 0.114 * blue


def map_brightness_to_character(
    brightness: float,
    charset: str = DEFAULT_CHARSET,
) -> str:
    """Map darkness to dense glyphs and brightness to lighter glyphs.

    The palette is expected to run from visually dense to visually light.
    Glyph density differs across fonts and terminals, so a palette may need
    adjustment for the font where the output will be displayed.
    """
    _validate_charset(charset)
    return charset[_brightness_to_palette_index(brightness, len(charset))]


def _calibrated_glyph_levels(
    charset: str,
    glyph_coverage: Mapping[str, float],
    density_tolerance: float = GLYPH_DENSITY_TOLERANCE,
) -> list[tuple[str, float]]:
    """Validate and return unique glyphs ordered from densest to lightest.

    Near-identical coverages are represented by the earliest glyph in the
    supplied charset, making calibration deterministic across runs.
    """
    _validate_charset(charset)
    if not isinstance(glyph_coverage, Mapping):
        raise ValueError("Glyph coverage must map each charset character to a value.")
    if not _is_finite_number(density_tolerance) or density_tolerance < 0:
        raise ValueError("Density tolerance must be finite and nonnegative.")
    for character in charset:
        if character not in glyph_coverage:
            raise ValueError(f"Glyph coverage is missing character {character!r}.")
        density = glyph_coverage[character]
        if not _is_finite_number(density) or not 0 <= density <= 1:
            raise ValueError("Glyph coverage values must be finite numbers from 0 to 1.")

    ordered = sorted(
        ((character, float(glyph_coverage[character])) for character in charset),
        key=lambda item: (-item[1], charset.index(item[0])),
    )
    groups: list[list[tuple[str, float]]] = []
    for item in ordered:
        if not groups or groups[-1][0][1] - item[1] > density_tolerance:
            groups.append([item])
        else:
            groups[-1].append(item)
    levels = [
        min(group, key=lambda item: charset.index(item[0])) for group in groups
    ]
    return sorted(levels, key=lambda item: -item[1])


def map_brightness_to_calibrated_character(
    brightness: float,
    charset: str,
    glyph_coverage: Mapping[str, float],
    density_tolerance: float = GLYPH_DENSITY_TOLERANCE,
) -> str:
    """Choose the glyph whose measured ink coverage best matches brightness.

    Dark input targets the densest measured glyph; bright input targets the
    lightest. Legacy callers can continue using ``map_brightness_to_character``.
    """
    brightness = _validate_finite_value(brightness, "Brightness")
    levels = _calibrated_glyph_levels(charset, glyph_coverage, density_tolerance)
    return _map_brightness_to_glyph_levels(brightness, levels)


def _map_brightness_to_glyph_levels(
    brightness: float, levels: Sequence[tuple[str, float]]
) -> str:
    brightness = _validate_finite_value(brightness, "Brightness")
    brightness = min(255.0, max(0.0, brightness))
    densest, lightest = levels[0][1], levels[-1][1]
    target = densest + (lightest - densest) * (brightness / 255.0)
    # Densities descend. Only the two neighbors of the insertion point
    # can win; exact ties still prefer the earlier (denser) level.
    left, right = 0, len(levels)
    while left < right:
        middle = (left + right) // 2
        if levels[middle][1] > target:
            left = middle + 1
        else:
            right = middle
    if left == 0:
        return levels[0][0]
    previous, count = left - 1, len(levels)
    above_error = abs(levels[previous][1] - target)
    if left < count and abs(levels[left][1] - target) < above_error:
        return levels[left][0]
    # Preserve the first minimum even if extremely close custom densities
    # on the upper side round to the same error at floating-point precision.
    while previous and abs(levels[previous - 1][1] - target) == above_error:
        previous -= 1
    return levels[previous][0]


def calculate_character_aspect_ratio(
    cell_width: float | None,
    cell_height: float | None,
    fallback: float = DEFAULT_CHAR_ASPECT_RATIO,
) -> float:
    """Derive width/height from font cell metrics, or use the legacy fallback."""
    _validate_positive_finite(fallback, "Fallback character aspect ratio")
    if cell_width is None or cell_height is None:
        return fallback
    _validate_positive_finite(cell_width, "Font cell width")
    _validate_positive_finite(cell_height, "Font cell height")
    return cell_width / cell_height


def _brightness_to_palette_index(brightness: float, palette_size: int) -> int:
    """Return the nearest evenly spaced palette level for a brightness value."""
    brightness = _validate_finite_value(brightness, "Brightness")
    clamped_brightness = min(255.0, max(0.0, brightness))
    index = round((clamped_brightness / 255.0) * (palette_size - 1))
    return min(palette_size - 1, max(0, index))


def adjust_luminance(
    luminance: float,
    brightness: float = 1.0,
    contrast: float = 1.0,
    gamma: float = 1.0,
) -> float:
    """Adjust a luminance value before it is mapped to a character.

    Brightness multiplies luminance. Contrast expands or compresses values
    around middle gray (127.5), using ``127.5 + (Y - 127.5) * contrast``.
    The result is clamped after each linear adjustment. Gamma then applies
    ``255 * (Y / 255) ** (1 / gamma)``; gamma above one brightens midtones,
    while gamma below one darkens them. A value of one disables each adjustment.
    """
    luminance = _validate_finite_value(luminance, "Luminance")
    _validate_adjustment(brightness, "Brightness")
    _validate_adjustment(contrast, "Contrast")
    _validate_positive_finite(gamma, "Gamma")

    return _adjust_luminance(luminance, brightness, contrast, gamma)


def _adjust_luminance(luminance: float, brightness: float, contrast: float, gamma: float) -> float:
    """Tone arithmetic for already-validated samples and settings."""
    value = min(255.0, max(0.0, luminance))
    value = min(255.0, max(0.0, value * brightness))
    value = min(255.0, max(0.0, 127.5 + (value - 127.5) * contrast))
    if gamma != 1.0:
        value = 255.0 * (value / 255.0) ** (1.0 / gamma)
    return value


def adjust_rgb_color(
    rgb: tuple[int, int, int],
    saturation: float = 1.0,
    brightness: float = 1.0,
    contrast: float = 1.0,
    gamma: float = 1.0,
) -> tuple[int, int, int]:
    """Adjust an RGB foreground color while reusing the luminance tone curve.

    Saturation scales each channel's distance from the pixel's luminance. The
    existing brightness, contrast, and gamma curve is then applied to each
    channel, keeping color processing separate from glyph selection.
    """
    _validate_adjustment(saturation, "Saturation")
    luminance = calculate_luminance(rgb)
    saturated_rgb = tuple(
        min(255.0, max(0.0, luminance + (channel - luminance) * saturation))
        for channel in rgb
    )
    return tuple(
        round(adjust_luminance(channel, brightness, contrast, gamma))
        for channel in saturated_rgb
    )


def apply_floyd_steinberg_dithering(
    luminance_matrix: Sequence[Sequence[float]],
    charset: str = DEFAULT_CHARSET,
    glyph_coverage: Mapping[str, float] | None = None,
) -> list[str]:
    """Quantize luminance while diffusing each pixel's error to later pixels.

    The nearest evenly spaced palette brightness is selected for each pixel.
    Its quantization error is added to unprocessed neighbors: 7/16 to the
    right, then 3/16, 5/16, and 1/16 to the three pixels below. A working copy
    keeps the input unchanged. Error at the image borders is discarded.
    """
    _validate_charset(charset)
    if not luminance_matrix:
        return []

    width = len(luminance_matrix[0])
    if any(len(row) != width for row in luminance_matrix):
        raise ValueError("The luminance matrix must be rectangular.")

    work = [list(row) for row in luminance_matrix]
    if any(
        not _is_finite_number(value) for row in work for value in row
    ):
        raise ValueError("Luminance values must be finite numbers.")

    height = len(work)
    palette_size = len(charset)
    calibrated_levels = (
        _calibrated_glyph_levels(charset, glyph_coverage)
        if glyph_coverage is not None
        else None
    )
    rows: list[str] = []
    for y in range(height):
        output_row: list[str] = []
        for x in range(width):
            old_value = min(255.0, max(0.0, work[y][x]))
            if calibrated_levels is None:
                palette_index = _brightness_to_palette_index(old_value, palette_size)
                output_row.append(charset[palette_index])
                quantized_value = palette_index * 255.0 / (palette_size - 1)
            else:
                densest, lightest = calibrated_levels[0][1], calibrated_levels[-1][1]
                if densest == lightest:
                    character, quantized_value = calibrated_levels[0][0], old_value
                else:
                    character = _map_brightness_to_glyph_levels(old_value, calibrated_levels)
                    density = next(
                        value for glyph, value in calibrated_levels if glyph == character
                    )
                    quantized_value = 255.0 * (densest - density) / (densest - lightest)
                output_row.append(character)
            error = old_value - quantized_value
            for neighbor_x, neighbor_y, weight in (
                (x + 1, y, 7 / 16),
                (x - 1, y + 1, 3 / 16),
                (x, y + 1, 5 / 16),
                (x + 1, y + 1, 1 / 16),
            ):
                if 0 <= neighbor_x < width and neighbor_y < height:
                    work[neighbor_y][neighbor_x] += error * weight
        rows.append("".join(output_row))
    return rows


def _prepare_ascii_grid(
    image_path: str | Path,
    output_width: int,
    charset: str,
    char_aspect_ratio: float,
    brightness: float,
    contrast: float,
    gamma: float,
    dither: bool,
    glyph_coverage: Mapping[str, float] | None,
) -> tuple[Image.Image, list[str]]:
    """Load and resize an image, then calculate its adjusted glyph grid."""
    return _prepare_ascii_image(
        load_image(image_path), output_width, charset, char_aspect_ratio,
        brightness, contrast, gamma, dither, glyph_coverage,
    )


def _prepare_ascii_image(
    source_image: Image.Image,
    output_width: int,
    charset: str,
    char_aspect_ratio: float,
    brightness: float,
    contrast: float,
    gamma: float,
    dither: bool,
    glyph_coverage: Mapping[str, float] | None,
) -> tuple[Image.Image, list[str]]:
    """Resize an already-decoded image and calculate its adjusted glyph grid."""
    _validate_charset(charset)
    _validate_adjustment(brightness, "Brightness")
    _validate_adjustment(contrast, "Contrast")
    _validate_positive_finite(gamma, "Gamma")

    image = resize_image(source_image, output_width, char_aspect_ratio)
    pixels = image.load()
    # The RGB Pillow resize guarantees byte channels; validate options once
    # above rather than revalidating this known input and the same factors
    # for every cell on a frame. Keep the Rec.601 and tone arithmetic intact.
    luminance_matrix: list[list[float]] = []
    for y in range(image.height):
        luminance_row: list[float] = []
        for x in range(image.width):
            red, green, blue = pixels[x, y]
            luminance = 0.299 * red + 0.587 * green + 0.114 * blue
            luminance_row.append(
                _adjust_luminance(luminance, brightness, contrast, gamma)
            )
        luminance_matrix.append(luminance_row)

    if dither:
        glyph_rows = apply_floyd_steinberg_dithering(
            luminance_matrix, charset, glyph_coverage
        )
    elif glyph_coverage is not None:
        calibrated_levels = _calibrated_glyph_levels(charset, glyph_coverage)
        glyph_rows = [
            "".join(
                _map_brightness_to_glyph_levels(value, calibrated_levels)
                for value in row
            )
            for row in luminance_matrix
        ]
    else:
        glyph_rows = [
            "".join(map_brightness_to_character(value, charset) for value in row)
            for row in luminance_matrix
        ]
    return image, glyph_rows


def convert_to_cells(
    image_path: str | Path,
    output_width: int = 100,
    charset: str = DEFAULT_CHARSET,
    char_aspect_ratio: float = DEFAULT_CHAR_ASPECT_RATIO,
    brightness: float = 1.0,
    contrast: float = 1.0,
    gamma: float = 1.0,
    dither: bool = False,
    saturation: float = 1.0,
    glyph_coverage: Mapping[str, float] | None = None,
) -> list[list[RenderedCell]]:
    """Convert an image into glyph and RGB cells without terminal escapes.

    Glyph selection uses the same adjusted luminance pipeline as
    :func:`convert_to_ascii`. Foreground colors are adjusted independently and
    retain their RGB channels for later truecolor or 256-color rendering.
    """
    _validate_adjustment(saturation, "Saturation")
    image, glyph_rows = _prepare_ascii_grid(
        image_path,
        output_width,
        charset,
        char_aspect_ratio,
        brightness,
        contrast,
        gamma,
        dither,
        glyph_coverage,
    )

    pixels = image.load()
    cell_rows: list[list[RenderedCell]] = []
    for y, glyph_row in enumerate(glyph_rows):
        cell_row: list[RenderedCell] = []
        for x, character in enumerate(glyph_row):
            red, green, blue = adjust_rgb_color(
                pixels[x, y], saturation, brightness, contrast, gamma
            )
            cell_row.append(RenderedCell(character, red, green, blue))
        cell_rows.append(cell_row)
    return cell_rows


def convert_image_to_cells(
    image: Image.Image,
    output_width: int = 100,
    charset: str = DEFAULT_CHARSET,
    char_aspect_ratio: float = DEFAULT_CHAR_ASPECT_RATIO,
    brightness: float = 1.0,
    contrast: float = 1.0,
    gamma: float = 1.0,
    dither: bool = False,
    saturation: float = 1.0,
    glyph_coverage: Mapping[str, float] | None = None,
) -> list[list[RenderedCell]]:
    """Convert an in-memory Pillow frame using the same pipeline as file input."""
    if not isinstance(image, Image.Image):
        raise ValueError("Expected a Pillow Image for in-memory conversion.")
    _validate_adjustment(saturation, "Saturation")
    resized, glyph_rows = _prepare_ascii_image(
        image, output_width, charset, char_aspect_ratio, brightness, contrast,
        gamma, dither, glyph_coverage,
    )
    pixels = resized.load()
    unadjusted = saturation == brightness == contrast == gamma == 1.0
    cells: list[list[RenderedCell]] = []
    for y, glyph_row in enumerate(glyph_rows):
        row = []
        for x, character in enumerate(glyph_row):
            rgb = pixels[x, y]
            # With identity controls the tone path rounds back to the same
            # byte channels. Avoid three no-op tone passes per video cell.
            if not unadjusted:
                rgb = adjust_rgb_color(rgb, saturation, brightness, contrast, gamma)
            row.append(RenderedCell(character, *rgb))
        cells.append(row)
    return cells


def convert_to_ascii(
    image_path: str | Path,
    output_width: int = 100,
    charset: str = DEFAULT_CHARSET,
    char_aspect_ratio: float = DEFAULT_CHAR_ASPECT_RATIO,
    brightness: float = 1.0,
    contrast: float = 1.0,
    gamma: float = 1.0,
    dither: bool = False,
    glyph_coverage: Mapping[str, float] | None = None,
) -> str:
    """Convert a still image into an ASCII string without printing or saving it.

    Brightness, contrast, and gamma are applied to luminance before character
    mapping. Brightness multiplies values, contrast scales around middle gray,
    and gamma applies a power curve. Each parameter defaults to ``1`` for no
    adjustment; the exact formulas are documented in :func:`adjust_luminance`.
    Set ``dither`` to use Floyd–Steinberg error diffusion instead of mapping
    each pixel independently.
    """
    _, rows = _prepare_ascii_grid(
        image_path,
        output_width,
        charset,
        char_aspect_ratio,
        brightness,
        contrast,
        gamma,
        dither,
        glyph_coverage,
    )
    return "\n".join(rows)


def rgb_to_256_color_index(rgb: tuple[int, int, int]) -> int:
    """Return the nearest xterm 256-color palette index for an RGB color.

    The candidate set includes the 6×6×6 color cube (indices 16–231) and the
    grayscale ramp (232–255). The candidate with the smallest squared RGB
    distance is selected.
    """
    validate_rgb_color(rgb, "RGB colors")
    return xterm256_color_index(rgb)


def render_cells(
    cells: Sequence[Sequence[RenderedCell]],
    color_mode: ColorMode = "truecolor",
    no_color: bool = False,
) -> str:
    """Render cell data as plain text or ANSI-colored terminal text.

    Color resets are written at every row end so formatting cannot leak into
    the terminal after output. Spaces receive the same foreground color as
    other glyphs, and line breaks are emitted only after resetting the color.
    """
    if color_mode not in ("monochrome", "truecolor", "256color"):
        raise ValueError(f"Unsupported color mode: {color_mode}")
    if not cells:
        return ""
    width = len(cells[0])
    if any(len(row) != width for row in cells):
        raise ValueError("The cell matrix must be rectangular.")

    if color_mode == "monochrome" or no_color:
        return "\n".join("".join(cell.character for cell in row) for row in cells)

    rendered_rows: list[str] = []
    for row in cells:
        pieces: list[str] = []
        previous_color: tuple[int, int, int] | int | None = None
        for cell in row:
            rgb = (cell.red, cell.green, cell.blue)
            if color_mode == "truecolor":
                color: tuple[int, int, int] | int = rgb
                if color != previous_color:
                    pieces.append(f"\x1b[38;2;{cell.red};{cell.green};{cell.blue}m")
            else:
                color = rgb_to_256_color_index(rgb)
                if color != previous_color:
                    pieces.append(f"\x1b[38;5;{color}m")
            pieces.append(cell.character)
            previous_color = color
        if row:
            pieces.append("\x1b[0m")
        rendered_rows.append("".join(pieces))
    return "\n".join(rendered_rows)


def save_ascii(ascii_art: str, output_path: str | Path) -> None:
    """Write ASCII art as UTF-8 text to ``output_path``."""
    Path(output_path).write_text(ascii_art, encoding="utf-8")


def _build_argument_parser() -> argparse.ArgumentParser:
    """Create the command-line parser and its user-facing help text."""
    parser = argparse.ArgumentParser(
        description="Convert a still image into monochrome or ANSI-colored ASCII art."
    )
    parser.add_argument("image", type=Path, help="Path to a supported still image")
    parser.add_argument(
        "--width", type=int, default=100,
        help="Number of ASCII columns (default: 100)",
    )
    parser.add_argument(
        "--aspect", type=float, default=0.5,
        help="Character width divided by character height (default: 0.5)",
    )
    parser.add_argument(
        "--charset", default=DEFAULT_CHARSET,
        help="Glyphs ordered from visually dense to light (default: %(default)s)",
    )
    parser.add_argument(
        "--brightness", type=float, default=1.0,
        help="Luminance multiplier: 1 keeps brightness unchanged (default: 1.0)",
    )
    parser.add_argument(
        "--contrast", type=float, default=1.0,
        help="Contrast around middle gray: 1 keeps contrast unchanged (default: 1.0)",
    )
    parser.add_argument(
        "--gamma", type=float, default=1.0,
        help="Gamma power curve: >1 brightens midtones; <1 darkens (default: 1.0)",
    )
    parser.add_argument(
        "--dither", action="store_true",
        help="Use Floyd-Steinberg error diffusion to improve tonal detail",
    )
    parser.add_argument(
        "--color-mode", choices=("monochrome", "truecolor", "256color"),
        default="monochrome",
        help="Output colors with monochrome, truecolor, or the 256-color palette (default: monochrome)",
    )
    parser.add_argument(
        "--no-color", action="store_true",
        help="Print plain characters without ANSI color escape sequences",
    )
    parser.add_argument(
        "--output", type=Path,
        help="Optional path where the ASCII art will be saved as UTF-8 text",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command-line interface and return a process exit status."""
    parser = _build_argument_parser()
    arguments = parser.parse_args(argv)
    try:
        conversion_options = {
            "output_width": arguments.width,
            "charset": arguments.charset,
            "char_aspect_ratio": arguments.aspect,
            "brightness": arguments.brightness,
            "contrast": arguments.contrast,
            "gamma": arguments.gamma,
            "dither": arguments.dither,
        }
        if arguments.color_mode == "monochrome":
            ascii_art = convert_to_ascii(arguments.image, **conversion_options)
        else:
            cells = convert_to_cells(arguments.image, **conversion_options)
            ascii_art = render_cells(
                cells, color_mode=arguments.color_mode, no_color=arguments.no_color
            )
        if arguments.output is not None:
            save_ascii(ascii_art, arguments.output)
    except (OSError, ValueError) as error:
        parser.error(str(error))

    print(ascii_art)
    if arguments.output is not None:
        print(f"Saved ASCII art to {arguments.output}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
