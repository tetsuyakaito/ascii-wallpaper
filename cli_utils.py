"""Shared CLI parsing and input-type helpers for preview and wallpaper modes."""

from __future__ import annotations

import argparse
from typing import Literal


RGBColor = tuple[int, int, int]

VIDEO_SUFFIXES = frozenset({
    ".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".mpeg", ".mpg",
})


def parse_rgb(value: str) -> RGBColor:
    """Parse a comma-separated 8-bit RGB value for argparse options."""
    try:
        channels = tuple(int(channel.strip()) for channel in value.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError(
            "background must be three comma-separated integers"
        ) from None
    if len(channels) != 3 or any(channel < 0 or channel > 255 for channel in channels):
        raise argparse.ArgumentTypeError(
            "background channels must be between 0 and 255"
        )
    return channels  # type: ignore[return-value]


def parse_resolution(value: str) -> tuple[int, int]:
    """Parse a WIDTHxHEIGHT window resolution value for argparse options."""
    try:
        width_text, height_text = value.lower().split("x", maxsplit=1)
        width, height = int(width_text), int(height_text)
    except (ValueError, AttributeError):
        raise argparse.ArgumentTypeError(
            "resolution must be written WIDTHxHEIGHT"
        ) from None
    if width < 1 or height < 1:
        raise argparse.ArgumentTypeError("resolution dimensions must be positive")
    return width, height


__all__ = [
    "RGBColor",
    "VIDEO_SUFFIXES",
    "parse_resolution",
    "parse_rgb",
]
