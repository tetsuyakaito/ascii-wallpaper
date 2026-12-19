from __future__ import annotations

import math

from PIL import Image
import pytest

from glyph_matching import GlyphAtlas, GlyphAtlasEntry
from quick_video import QuickVideoConverter
from render_presets import resolve_quality
from sharp_video import SharpVideoConverter


def _entry(character: str, mask: bytes, angle: float) -> GlyphAtlasEntry:
    return GlyphAtlasEntry(
        character, mask, sum(mask) / (255 * 64), angle, 0.8 if character != " " else 0,
        0.15 if character != " " else 0, (0.0,) * 8, (0.0,) * 8, (8, 8),
    )


def _test_atlas() -> GlyphAtlas:
    return GlyphAtlas(
        (
            _entry(" ", bytes(64), 0),
            _entry("|", bytes(255 if i % 8 in (3, 4) else 0 for i in range(64)), math.pi / 2),
            _entry("-", bytes(255 if i // 8 in (3, 4) else 0 for i in range(64)), 0),
        ),
        (8, 8), "test-font", 8, True,
    )


def _two_cells(first, second, background=(0, 0, 0), ink=(220, 135, 65)):
    image = Image.new("RGB", (16, 8), background)
    image.paste(ink, (0, 0, 8, 8), Image.frombytes("L", (8, 8), first))
    image.paste(ink, (8, 0, 16, 8), Image.frombytes("L", (8, 8), second))
    return image


def test_sharp_disambiguates_equal_density_horizontal_and_vertical_strokes():
    pytest.importorskip("numpy")
    atlas = _test_atlas()
    _, vertical, horizontal = (entry.alpha_mask for entry in atlas.entries)
    image = _two_cells(vertical, horizontal)
    args = ((2, 1), atlas, resolve_quality("fast", is_video=True),
            (0, 0, 0), "truecolor", (240, 240, 240))
    quick = QuickVideoConverter(*args).convert(image)[0]
    assert quick[0].character == quick[1].character  # same mean; Quick sees no shape
    sharp = SharpVideoConverter(*args)
    first = sharp.convert(image)[0]
    assert [cell.character for cell in first] == ["|", "-"]
    assert {(c.red, c.green, c.blue, c.background) for c in first} == {(220, 135, 65, None)}
    assert sharp.convert(image)[0] == first
    swapped = sharp.convert(_two_cells(horizontal, vertical))[0]
    assert [cell.character for cell in swapped] == ["-", "|"]


def test_sharp_keeps_solid_background_and_dark_ink_on_colored_canvas(monkeypatch):
    pytest.importorskip("numpy")
    import sharp_video

    # Force separate batches to exercise strip slicing and temporal state.
    monkeypatch.setattr(sharp_video, "_MAX_BATCH_CELLS", 2)
    atlas = _test_atlas()
    background, ink = (230, 205, 160), (25, 70, 45)
    blank, vertical, horizontal = (entry.alpha_mask for entry in atlas.entries)
    image = Image.new("RGB", (16, 16), background)
    image.paste(_two_cells(blank, vertical, background, ink), (0, 0))
    image.paste(_two_cells(horizontal, blank, background, ink), (0, 8))
    converter = SharpVideoConverter(
        (2, 2), atlas, resolve_quality("fast", is_video=True),
        background, "truecolor", (10, 10, 10),
    )
    result = converter.convert(image)
    assert [[cell.character for cell in row] for row in result] == [[" ", "|"], ["-", " "]]
    assert (result[1][0].red, result[1][0].green, result[1][0].blue) == ink
    assert all(cell.background is None for row in result for cell in row)
