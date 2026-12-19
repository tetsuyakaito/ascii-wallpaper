"""Render quality presets, extended glyph sets, and detail enhancement.

The CLI presets share one deterministic definition so preview/wallpaper and
video-cache identities agree on glyph repertoire and tone handling.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import math
from typing import Literal

from PIL import Image, ImageFilter, ImageOps, __version__ as _PILLOW_VERSION


GlyphSetName = Literal["ascii", "extended", "braille"]
QualityName = Literal["fast", "balanced", "detailed"]

BRAILLE_BASE = 0x2800
BRAILLE_COLUMNS = 2
BRAILLE_ROWS = 4
# Unicode Braille bit order is dots 1..8. Columns are left/right; dots 7-8
# occupy the fourth (lower) row used by 8-dot computer Braille.
_BRAILLE_DOT_BITS = (
    (0x01, 0x08),
    (0x02, 0x10),
    (0x04, 0x20),
    (0x40, 0x80),
)


def _unique_chars(text: str) -> str:
    return "".join(dict.fromkeys(text))


PRINTABLE_ASCII = "".join(chr(codepoint) for codepoint in range(32, 127))
UNICODE_BLOCKS = "".join(chr(codepoint) for codepoint in range(0x2580, 0x25A0))
BOX_DRAWING = "─│┌┐└┘├┤┬┴┼═║╔╗╚╝╠╣╦╩╬╱╲╳"
GEOMETRIC_SHAPES = "●○◆◇■□▪▫"
BRAILLE_GLYPHS = "".join(chr(0x2800 + codepoint) for codepoint in range(256))

EXTENDED_CHARSET = _unique_chars(
    PRINTABLE_ASCII + UNICODE_BLOCKS + BOX_DRAWING + GEOMETRIC_SHAPES
)
BRAILLE_CHARSET = _unique_chars(EXTENDED_CHARSET + BRAILLE_GLYPHS)

GLYPHSETS: dict[str, str] = {
    "ascii": PRINTABLE_ASCII,
    "extended": EXTENDED_CHARSET,
    "braille": BRAILLE_CHARSET,
}


def _validate_braille_cell(character: str, cell_width: int, cell_height: int) -> None:
    if not isinstance(character, str) or len(character) != 1:
        raise ValueError("A Braille glyph must be exactly one character.")
    if not BRAILLE_BASE <= ord(character) <= BRAILLE_BASE + 0xFF:
        raise ValueError("Character is not in the Unicode Braille Patterns block.")
    for name, value in (("width", cell_width), ("height", cell_height)):
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ValueError(f"Braille cell {name} must be a positive integer.")


def is_braille_character(character: str) -> bool:
    """Return whether ``character`` is U+2800..U+28FF (Braille Patterns)."""
    return (
        isinstance(character, str)
        and len(character) == 1
        and BRAILLE_BASE <= ord(character) <= BRAILLE_BASE + 0xFF
    )


def braille_dot_grid(character: str) -> tuple[tuple[bool, bool], ...]:
    """Return 4 rows x 2 columns of dot occupancy for a Braille character.

    Row 0 is the top dot row, row 3 holds dots 7/8. This is the canonical
    Unicode bit layout, independent of any font.
    """
    _validate_braille_cell(character, 1, 1)
    bits = ord(character) - BRAILLE_BASE
    return tuple(
        tuple(bool(bits & _BRAILLE_DOT_BITS[row][column]) for column in range(2))
        for row in range(BRAILLE_ROWS)
    )


def braille_dot_geometry(
    character: str,
    cell_width: int,
    cell_height: int,
) -> tuple[tuple[float, float, float], ...]:
    """Return occupied ``(center_x, center_y, radius)`` dots in cell pixels.

    Geometry is centered in the requested cell and shared by the matcher atlas
    and the renderer, so synthetic Braille needs no font support and draws
    identically in both places.
    """
    _validate_braille_cell(character, cell_width, cell_height)
    grid = braille_dot_grid(character)
    pad_x = max(0, round(cell_width * 0.12))
    pad_y = max(0, round(cell_height * 0.08))
    usable_width = max(1, cell_width - 2 * pad_x)
    usable_height = max(1, cell_height - 2 * pad_y)
    column_spacing = usable_width / 2.0
    row_spacing = usable_height / 4.0
    radius = max(0.55, 0.45 * min(column_spacing, row_spacing))
    dots: list[tuple[float, float, float]] = []
    for row in range(BRAILLE_ROWS):
        for column in range(2):
            if not grid[row][column]:
                continue
            center_x = pad_x + usable_width * (column + 0.5) / 2.0
            center_y = pad_y + usable_height * (row + 0.5) / 4.0
            # Keep the rendered dot fully inside its cell on tiny grids.
            dot_radius = min(
                radius,
                center_x,
                cell_width - center_x,
                center_y,
                cell_height - center_y,
            )
            dots.append((center_x, center_y, max(0.1, dot_radius)))
    return tuple(dots)


def braille_alpha_mask(
    character: str,
    cell_width: int,
    cell_height: int,
    *,
    supersample: int = 3,
) -> bytes:
    """Return a deterministic anti-aliased alpha mask for one Braille glyph.

    The result is row-major, top-left origin, and exactly
    ``cell_width * cell_height`` bytes. Fonts that lack Braille coverage
    therefore still yield distinct, correctly shaped glyph candidates.
    """
    _validate_braille_cell(character, cell_width, cell_height)
    if (
        not isinstance(supersample, int)
        or isinstance(supersample, bool)
        or supersample < 1
    ):
        raise ValueError("Braille supersample must be a positive integer.")
    dots = braille_dot_geometry(character, cell_width, cell_height)
    if not dots:
        return bytes(cell_width * cell_height)
    sample_offsets = tuple(
        (sx + 0.5) / supersample
        for sx in range(supersample)
    )
    samples_per_pixel = supersample * supersample
    hit_counts = [0] * (cell_width * cell_height)
    for center_x, center_y, radius in dots:
        min_x = max(0, int(center_x - radius) - 1)
        max_x = min(cell_width - 1, int(center_x + radius) + 1)
        min_y = max(0, int(center_y - radius) - 1)
        max_y = min(cell_height - 1, int(center_y + radius) + 1)
        for pixel_y in range(min_y, max_y + 1):
            for pixel_x in range(min_x, max_x + 1):
                hits = 0
                for offset_y in sample_offsets:
                    sample_y = pixel_y + offset_y - center_y
                    for offset_x in sample_offsets:
                        sample_x = pixel_x + offset_x - center_x
                        if sample_x * sample_x + sample_y * sample_y <= radius * radius:
                            hits += 1
                if hits:
                    index = pixel_y * cell_width + pixel_x
                    hit_counts[index] = min(samples_per_pixel, hit_counts[index] + hits)
    return bytes(min(255, round(255 * hits / samples_per_pixel)) for hits in hit_counts)


@dataclass(frozen=True, slots=True)
class RenderPreset:
    """Deterministic visual-quality profile consumed by still/video pipelines."""

    name: str
    glyph_set: GlyphSetName
    charset: str
    background_fill: bool
    auto_levels: bool
    unsharp_percent: int
    unsharp_radius: float
    # Extra glyph-selection controls used by the atlas matcher.
    density_penalty: float
    coverage_tiebreak: float
    detail_weight: float
    # Median window (in cells) for the per-cell background estimate. A larger
    # window lets small bright/dark features keep their own foreground glyphs
    # instead of being absorbed into the background of their neighbourhood.
    background_median: int = 3

    def __post_init__(self) -> None:
        if (
            not isinstance(self.background_median, int)
            or isinstance(self.background_median, bool)
            or self.background_median < 1
            or self.background_median % 2 == 0
        ):
            raise ValueError("Background median size must be a positive odd integer.")

    def as_metadata(self) -> dict[str, object]:
        return {
            "name": self.name,
            "glyph_set": self.glyph_set,
            "charset": self.charset,
            "background_fill": self.background_fill,
            "auto_levels": self.auto_levels,
            "unsharp_percent": self.unsharp_percent,
            "unsharp_radius": self.unsharp_radius,
            "density_penalty": self.density_penalty,
            "coverage_tiebreak": self.coverage_tiebreak,
            "detail_weight": self.detail_weight,
            "background_median": self.background_median,
        }


PRESETS: dict[str, RenderPreset] = {
    "fast": RenderPreset(
        name="fast",
        glyph_set="ascii",
        charset=GLYPHSETS["ascii"],
        background_fill=True,
        auto_levels=False,
        unsharp_percent=0,
        unsharp_radius=1.0,
        density_penalty=0.06,
        coverage_tiebreak=0.0006,
        detail_weight=1.0,
        background_median=3,
    ),
    "balanced": RenderPreset(
        name="balanced",
        glyph_set="extended",
        charset=GLYPHSETS["extended"],
        background_fill=True,
        auto_levels=True,
        unsharp_percent=70,
        unsharp_radius=1.4,
        density_penalty=0.10,
        coverage_tiebreak=0.0005,
        detail_weight=1.25,
        background_median=9,
    ),
    "detailed": RenderPreset(
        name="detailed",
        glyph_set="braille",
        charset=GLYPHSETS["braille"],
        background_fill=True,
        auto_levels=True,
        unsharp_percent=140,
        unsharp_radius=2.0,
        density_penalty=0.14,
        coverage_tiebreak=0.0004,
        detail_weight=1.5,
        background_median=9,
    ),
}

QUALITY_CHOICES: tuple[str, ...] = tuple(PRESETS)
GLYPH_SET_CHOICES: tuple[str, ...] = tuple(GLYPHSETS)


def resolve_quality(
    quality: str | None,
    *,
    is_video: bool = False,
    glyph_only: bool = False,
    background_fill: bool = False,
    text_only: bool = False,
    graphics_glyphs: bool = False,
) -> RenderPreset:
    """Resolve quality tuning and the default printable text or opt-in graphics."""
    if quality is None:
        quality = "balanced" if is_video else "detailed"
    if not isinstance(quality, str) or quality not in PRESETS:
        allowed = ", ".join(QUALITY_CHOICES)
        raise ValueError(f"Unknown render quality {quality!r}; choose one of: {allowed}.")
    preset = PRESETS[quality]
    if text_only and background_fill:
        raise ValueError("Text-only rendering cannot paint cell backgrounds.")
    if text_only and graphics_glyphs:
        raise ValueError("Text-only rendering cannot use graphics glyphs.")
    paint = bool(background_fill) and not glyph_only
    # Palette selection is independent of contrast/sharpness and cell fill.
    # Preserve the old text-only and graphics metadata so valid caches can be reused.
    if not graphics_glyphs:
        preset = replace(preset, glyph_set="ascii", charset=PRINTABLE_ASCII)
    return replace(preset, background_fill=paint)


def _sharpen_rgb(
    rgb: Image.Image, radius: float, percent: int, threshold: int = 3
) -> Image.Image:
    """Sharpen sparse RGB frames without processing their pure black margins."""
    mask = ImageFilter.UnsharpMask(radius=radius, percent=percent, threshold=threshold)
    # This optimization relies on Pillow 13.0.0's compact-support Gaussian
    # approximation (three extended box passes) with boundary replication.
    # Keep the ordinary full-frame path on unverified builds/parameters.
    if _PILLOW_VERSION != "13.0.0" or not 0.0 < radius <= 4.0 or percent < 0:
        return rgb.filter(mask)
    bounds = rgb.getbbox()
    if bounds is None:
        return rgb
    left, top, right, bottom = bounds
    width, height = rgb.size
    padding = 8 + 6 * math.ceil(radius)
    area = (
        max(0, left - padding), max(0, top - padding),
        min(width, right + padding), min(height, bottom + padding),
    )
    if (area[2] - area[0]) * (area[3] - area[1]) >= width * height * 0.70:
        return rgb.filter(mask)
    # Clone/paste only after sharpening. Pixels outside the region are
    # exactly black: subtracting a nonnegative blur cannot brighten black.
    # Inside the nonblack box, padding preserves every contributing sample.
    # A crop touching an image edge preserves that original edge as well.
    rgb.paste(rgb.crop(area).filter(mask), area[:2])
    return rgb


def enhance_image(image: Image.Image, preset: RenderPreset | None) -> Image.Image:
    """Apply deterministic tone/local-contrast enhancement before matching."""
    if preset is None:
        return image
    rgb = image.convert("RGB")
    if preset.auto_levels:
        rgb = ImageOps.autocontrast(rgb, cutoff=(0.5, 0.5), preserve_tone=True)
    if preset.unsharp_percent > 0 and preset.unsharp_radius > 0:
        rgb = _sharpen_rgb(rgb, preset.unsharp_radius, preset.unsharp_percent)
    return rgb


__all__ = [
    "BOX_DRAWING",
    "BRAILLE_BASE",
    "BRAILLE_CHARSET",
    "BRAILLE_COLUMNS",
    "BRAILLE_GLYPHS",
    "BRAILLE_ROWS",
    "EXTENDED_CHARSET",
    "GEOMETRIC_SHAPES",
    "GLYPHSETS",
    "GLYPH_SET_CHOICES",
    "PRESETS",
    "PRINTABLE_ASCII",
    "QUALITY_CHOICES",
    "RenderPreset",
    "UNICODE_BLOCKS",
    "braille_alpha_mask",
    "braille_dot_geometry",
    "braille_dot_grid",
    "enhance_image",
    "is_braille_character",
    "resolve_quality",
]
