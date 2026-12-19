"""Resolution helpers for font-sized native wallpaper grids."""

from __future__ import annotations

from PIL import Image, ImageOps

import converter


def calculate_wallpaper_grid(
    source_size: tuple[int, int],
    display_size: tuple[int, int],
    cell_size: tuple[int, int],
    *,
    width_override: int | None = None,
) -> tuple[int, int]:
    """Return the largest source-proportional glyph grid fitting the display.

    The returned width is capped by the physical display columns when automatic
    sizing is used. Explicit widths are honored even when they require the
    renderer's existing fit behavior.
    """
    values = (*source_size, *display_size, *cell_size)
    if any(not isinstance(value, int) or isinstance(value, bool) or value < 1 for value in values):
        raise ValueError("Source, display, and cell dimensions must be positive integers.")
    if width_override is not None and (
        not isinstance(width_override, int)
        or isinstance(width_override, bool)
        or width_override < 1
    ):
        raise ValueError("Manual output width must be a positive integer.")

    char_aspect = converter.calculate_character_aspect_ratio(*cell_size)
    if width_override is not None:
        return converter.calculate_output_dimensions(
            *source_size, width_override, char_aspect
        )

    max_columns = max(1, display_size[0] // cell_size[0])
    max_rows = max(1, display_size[1] // cell_size[1])
    for columns in range(max_columns, 0, -1):
        _columns, rows = converter.calculate_output_dimensions(
            *source_size, columns, char_aspect
        )
        if rows <= max_rows:
            return columns, rows
    return 1, 1


def center_cover_box(
    source_size: tuple[int, int], target_size: tuple[int, int]
) -> tuple[int, int, int, int]:
    """Integer crop of the source to the target aspect, centered on both axes."""
    sw, sh = source_size
    tw, th = target_size
    if any(
        not isinstance(dim, int) or isinstance(dim, bool) or dim < 1
        for dim in (sw, sh, tw, th)
    ):
        raise ValueError("Source and target dimensions must be positive integers.")
    # Integer arithmetic, rounded to the nearest source pixel, does not
    # introduce floating point drift or allocate a resized source.
    if sw * th > sh * tw:
        width = max(1, (sh * tw + th // 2) // th)
        left = (sw - width) // 2
        return left, 0, left + width, sh
    if sw * th < sh * tw:
        height = max(1, (sw * th + tw // 2) // tw)
        top = (sh - height) // 2
        return 0, top, sw, top + height
    return 0, 0, sw, sh


def cover_source_size(
    source_size: tuple[int, int], target_size: tuple[int, int]
) -> tuple[int, int]:
    left, top, right, bottom = center_cover_box(source_size, target_size)
    return right - left, bottom - top


def cover_source_image(image: Image.Image, target_size: tuple[int, int]) -> Image.Image:
    """Crop before glyph selection so all surviving text is fitted to the visible source."""
    box = center_cover_box(image.size, target_size)
    if box == (0, 0, *image.size):
        return image
    return image.crop(box)


def cover_cell_raster(frame, target_size, cell_size, rasterize) -> Image.Image:
    """Uniformly fit a text grid to the target even at a low manual column count."""
    rows = frame.cells
    if not rows or not rows[0]:
        return rasterize(frame, target_size)
    columns, lines = len(rows[0]), len(rows)
    cell_width, cell_height = cell_size
    natural_width, natural_height = columns * cell_width, lines * cell_height
    target_width, target_height = target_size
    # Normal and low-column grids render at native glyph size. Limit unusual
    # oversized grids to a scratch image at most as large as the final raster.
    if natural_width <= target_width and natural_height <= target_height:
        content_size = natural_width, natural_height
        image = rasterize(frame, content_size)
    else:
        image = rasterize(frame, target_size)
        scale = min(1.0, target_width / natural_width, target_height / natural_height)
        width = min(target_width, columns * max(1, round(cell_width * scale)))
        height = min(target_height, lines * max(1, round(cell_height * scale)))
        left = (target_width - width) // 2
        top = (target_height - height) // 2
        if (width, height) != target_size:
            image = image.crop((left, top, left + width, top + height))
    if image.size == target_size:
        return image
    return ImageOps.fit(image, target_size, Image.Resampling.BILINEAR)


__all__ = [
    "calculate_wallpaper_grid",
    "center_cover_box",
    "cover_cell_raster",
    "cover_source_image",
    "cover_source_size",
]
