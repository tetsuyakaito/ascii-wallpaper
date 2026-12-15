"""Resolution helpers for font-sized native wallpaper grids."""

from __future__ import annotations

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


__all__ = ["calculate_wallpaper_grid"]
