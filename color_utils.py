"""Shared xterm-256 color quantization helpers.

This module is dependency-free so both the still-image converter and the
Pygame renderer can use the same palette math without introducing a cycle.
"""

from __future__ import annotations

from typing import Any


RGBColor = tuple[int, int, int]

CUBE_LEVELS = (0, 95, 135, 175, 215, 255)

# Precomputed per-channel tables preserve the original nearest-level tie
# behavior (the earliest cube level wins) without repeating the pure-Python
# ``min(range(6), ...)`` loop for every cell.
_CUBE_POSITIONS = tuple(
    min(range(6), key=lambda index: abs(value - CUBE_LEVELS[index]))
    for value in range(256)
)
_CUBE_VALUES = tuple(CUBE_LEVELS[position] for position in _CUBE_POSITIONS)
_GRAY_STEPS = tuple(
    min(23, max(0, round((total / 3 - 8) / 10)))
    for total in range(766)
)


def validate_rgb_color(color: Any, name: str = "RGB color") -> None:
    """Validate a three-channel 8-bit RGB color and reject boolean channels."""
    try:
        is_three = len(color) == 3
    except TypeError:
        is_three = False
    if not is_three:
        raise ValueError(f"{name} must contain three integer channels from 0 to 255.")
    if any(
        not isinstance(channel, int)
        or isinstance(channel, bool)
        or not 0 <= channel <= 255
        for channel in color
    ):
        raise ValueError(f"{name} must contain three integer channels from 0 to 255.")


def rgb_to_xterm256(rgb: RGBColor) -> RGBColor:
    """Quantize RGB to the nearest xterm 256-color cube or gray-ramp color."""
    validate_rgb_color(rgb, "RGB color")
    red, green, blue = rgb
    cube_red = _CUBE_VALUES[red]
    cube_green = _CUBE_VALUES[green]
    cube_blue = _CUBE_VALUES[blue]

    gray_step = _GRAY_STEPS[red + green + blue]
    gray_value = 8 + 10 * gray_step

    cube_distance = (
        (red - cube_red) ** 2
        + (green - cube_green) ** 2
        + (blue - cube_blue) ** 2
    )
    gray_distance = (
        (red - gray_value) ** 2
        + (green - gray_value) ** 2
        + (blue - gray_value) ** 2
    )
    if gray_distance < cube_distance:
        return gray_value, gray_value, gray_value
    return cube_red, cube_green, cube_blue


def xterm256_color_index(rgb: RGBColor) -> int:
    """Return the xterm 256-color palette index nearest to an RGB color."""
    validate_rgb_color(rgb, "RGB color")
    red, green, blue = rgb
    red_position = _CUBE_POSITIONS[red]
    green_position = _CUBE_POSITIONS[green]
    blue_position = _CUBE_POSITIONS[blue]
    cube_red = CUBE_LEVELS[red_position]
    cube_green = CUBE_LEVELS[green_position]
    cube_blue = CUBE_LEVELS[blue_position]
    cube_index = (
        16 + 36 * red_position + 6 * green_position + blue_position
    )

    gray_step = _GRAY_STEPS[red + green + blue]
    gray_value = 8 + 10 * gray_step
    cube_distance = (
        (red - cube_red) ** 2
        + (green - cube_green) ** 2
        + (blue - cube_blue) ** 2
    )
    gray_distance = (
        (red - gray_value) ** 2
        + (green - gray_value) ** 2
        + (blue - gray_value) ** 2
    )
    if gray_distance < cube_distance:
        return 232 + gray_step
    return cube_index


__all__ = [
    "RGBColor",
    "rgb_to_xterm256",
    "validate_rgb_color",
    "xterm256_color_index",
]
