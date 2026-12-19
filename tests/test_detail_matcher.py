"""Detail-preset matcher regressions: Braille atlas, background fill, presets."""

from __future__ import annotations

from dataclasses import replace
import sys

from PIL import Image
import pytest

import converter
import glyph_matching
from glyph_matching import (
    GlyphAtlas,
    GlyphAtlasEntry,
    MATCHER_ALGORITHM_VERSION,
    calibrate_glyph_atlas,
    match_image_cells,
)
from render_presets import (
    BRAILLE_BASE,
    BRAILLE_GLYPHS,
    GLYPHSETS,
    PRESETS,
    RenderPreset,
    braille_alpha_mask,
    braille_dot_grid,
    is_braille_character,
)
from scene_guidance import GuidanceGrid


class _Color:
    def __init__(self, alpha: int):
        self.a = alpha


class _Surface:
    def __init__(self, mask: bytes, size: tuple[int, int]):
        self.mask = mask
        self.size = size

    def get_size(self) -> tuple[int, int]:
        return self.size

    def get_at(self, position: tuple[int, int]) -> _Color:
        x, y = position
        return _Color(self.mask[y * self.size[0] + x])


class _PatternFont:
    """Deterministic font double; Braille itself is synthesized by the atlas."""

    def __init__(self, cell_size: tuple[int, int] = (8, 16), tofu: bool = False):
        self.cell_size = cell_size
        self.tofu = tofu

    def metrics(self, character: str) -> tuple[int, int, int, int, int]:
        return (0, 1, 0, 1, 1)

    def render(self, character: str, _antialias: bool, _color) -> _Surface:
        width, height = self.cell_size
        pixel_count = width * height
        if character == " ":
            mask = bytearray(pixel_count)
        elif self.tofu:
            # Simulates a font exposing codepoints but with one tofu raster.
            mask = bytearray(pixel_count)
            mask[0] = 255
        elif character == "█":
            mask = bytearray(b"\xff" * pixel_count)
        else:
            # Deterministic per-codepoint ink so extended glyphs stay distinct.
            seed = (ord(character) * 2654435761 + 12345) & 0xFFFFFFFF
            mask = bytearray(pixel_count)
            for index in range(pixel_count):
                seed = (1664525 * seed + 1013904223) & 0xFFFFFFFF
                mask[index] = 255 if ((seed >> 16) & 3) == 0 else 0
            mask[ord(character) % pixel_count] = 255
        return _Surface(bytes(mask), self.cell_size)


def _make_entry(
    character: str,
    mask: bytes,
    texture: float,
    cell_size: tuple[int, int],
    *,
    coherence: float = 0.0,
) -> GlyphAtlasEntry:
    coverage = sum(mask) / 255.0 / len(mask)
    rows = (0.0,) * cell_size[1]
    columns = (0.0,) * cell_size[0]
    return GlyphAtlasEntry(
        character, mask, coverage, 0.0, coherence, texture,
        rows, columns, cell_size,
    )


def _solid_atlas(
    cell_size: tuple[int, int] = (2, 2),
) -> GlyphAtlas:
    """Dense glyph first (as calibrated atlases are sorted), space last."""
    width, height = cell_size
    full = bytes([255]) * (width * height)
    blank = bytes(width * height)
    return GlyphAtlas(
        (
            _make_entry("@", full, 0.2, cell_size),
            _make_entry(" ", blank, 0.0, cell_size),
        ),
        cell_size, "font", 12, True,
    )


def _glyph_image(
    width: int,
    height: int,
    color: tuple[int, int, int],
) -> Image.Image:
    return Image.new("RGB", (width, height), color)


def _cell_grid(
    width: int,
    height: int,
) -> list[list[converter.RenderedCell]]:
    return [
        [converter.RenderedCell(" ", 0, 0, 0) for _ in range(width)]
        for _ in range(height)
    ]


def test_braille_dot_grid_uses_unicode_dot_ordering() -> None:
    assert braille_dot_grid(chr(BRAILLE_BASE)) == ((False, False),) * 4
    assert braille_dot_grid(chr(BRAILLE_BASE + 0x01))[0] == (True, False)  # dot 1
    assert braille_dot_grid(chr(BRAILLE_BASE + 0x08))[0] == (False, True)  # dot 4
    assert braille_dot_grid(chr(BRAILLE_BASE + 0x40))[3] == (True, False)  # dot 7
    assert braille_dot_grid(chr(BRAILLE_BASE + 0x80))[3] == (False, True)  # dot 8
    assert all(cell for row in braille_dot_grid(chr(BRAILLE_BASE + 0xFF)) for cell in row)
    single_dots = {
        braille_alpha_mask(chr(BRAILLE_BASE + (1 << bit)), 8, 16)
        for bit in range(8)
    }
    assert len(single_dots) == 8


def test_all_nonblank_braille_patterns_have_distinct_synthetic_masks() -> None:
    blank = chr(BRAILLE_BASE)
    masks = {
        character: braille_alpha_mask(character, 8, 16)
        for character in BRAILLE_GLYPHS
    }
    assert masks[blank] == bytes(8 * 16)
    assert len({mask for character, mask in masks.items() if character != blank}) == 255
    # Deterministic and correctly sized.
    assert braille_alpha_mask("⣿", 8, 16) == masks["⣿"]
    assert all(len(mask) == 8 * 16 for mask in masks.values())


def test_calibrated_extended_braille_atlas_has_blocks_and_all_braille() -> None:
    atlas = calibrate_glyph_atlas(
        _PatternFont(),
        cell_size=(8, 16),
        font_path="pattern-font",
        font_size=12,
        charset=GLYPHSETS["braille"],
    )
    assert "█" in atlas.charset
    braille_entries = [
        entry for entry in atlas.entries if is_braille_character(entry.character)
    ]
    assert len(braille_entries) == 255
    assert set(entry.character for entry in braille_entries) == (
        set(BRAILLE_GLYPHS) - {chr(BRAILLE_BASE)}
    )
    assert len(atlas.entries) >= 350  # extended + synthetic Braille, deduplicated
    assert atlas.charset.count(" ") == 1
    coverages = [entry.coverage for entry in atlas.entries]
    assert coverages == sorted(coverages, reverse=True)

    # Fresh calibration is deterministic even though the font lacks Braille.
    again = calibrate_glyph_atlas(
        _PatternFont(),
        cell_size=(8, 16),
        font_path="pattern-font",
        font_size=12,
        charset=GLYPHSETS["braille"],
    )
    assert again.charset == atlas.charset
    assert [entry.coverage for entry in again.entries] == coverages
    assert all(
        first.alpha_mask == second.alpha_mask
        for first, second in zip(atlas.entries, again.entries)
    )


def test_synthetic_braille_ignores_a_tofu_rendering_font() -> None:
    charset = BRAILLE_GLYPHS + " "
    atlas = calibrate_glyph_atlas(
        _PatternFont(tofu=True),
        cell_size=(8, 16),
        font_path="tofu-font",
        font_size=12,
        charset=charset,
    )
    braille_entries = [
        entry for entry in atlas.entries if is_braille_character(entry.character)
    ]
    assert len(braille_entries) == 255
    assert len(atlas.entries) == 256  # all 255 nonblank Braille + blank space
    assert atlas.entries[-1].character == " "
    for entry in braille_entries:
        assert entry.alpha_mask == braille_alpha_mask(entry.character, 8, 16)


def test_presets_expose_background_median_window() -> None:
    assert PRESETS["fast"].background_median == 3
    assert PRESETS["balanced"].background_median == 9
    assert PRESETS["detailed"].background_median == 9
    assert PRESETS["detailed"].as_metadata()["background_median"] == 9
    with pytest.raises(ValueError, match="odd"):
        replace(PRESETS["fast"], background_median=4)


def test_background_fill_populates_cell_backgrounds_and_off_keeps_none() -> None:
    atlas = _solid_atlas()
    image = _glyph_image(4, 4, (220, 210, 200))
    cells = _cell_grid(2, 2)

    filled, _ = match_image_cells(image, cells, atlas, preset=PRESETS["fast"])
    assert all(cell.background == (220, 210, 200) for row in filled for cell in row)
    assert all(cell.character == " " for row in filled for cell in row)

    disabled, _ = match_image_cells(
        image, cells, atlas, preset=PRESETS["fast"], background_fill=False
    )
    assert all(cell.background is None for row in disabled for cell in row)

    legacy, _ = match_image_cells(image, cells, atlas)
    assert all(cell.background is None for row in legacy for cell in row)
    assert all(cell.character == "@" for row in legacy for cell in row)


def test_flat_bright_cell_prefers_space_with_fill_not_densest_glyph() -> None:
    atlas = _solid_atlas()
    image = _glyph_image(4, 4, (220, 220, 220))
    cells = _cell_grid(2, 2)
    fitted, _ = match_image_cells(image, cells, atlas, preset=PRESETS["fast"])
    assert all(cell.character == " " for row in fitted for cell in row)
    assert all(cell.background == (220, 220, 220) for row in fitted for cell in row)


@pytest.mark.parametrize("disable_numpy", [False, True])
@pytest.mark.parametrize("shade, canvas, expected", [
    (220, 0, "@"),
    (20, 0, "@"),
    (0, 0, " "),
    (50, 150, "@"),
    (50, 50, " "),
])
def test_glyph_only_matches_the_actual_canvas(monkeypatch, disable_numpy, shade, canvas, expected):
    if disable_numpy:
        monkeypatch.setitem(sys.modules, "numpy", None)
    else:
        pytest.importorskip("numpy")
    color = (shade,) * 3
    fitted, _ = match_image_cells(
        _glyph_image(4, 4, color), _cell_grid(2, 2), _solid_atlas(),
        preset=PRESETS["fast"], background_fill=False, background_color=(canvas,) * 3,
    )
    assert all(cell.character == expected for row in fitted for cell in row)
    assert all(cell.background is None for row in fitted for cell in row)
    if expected != " ":
        assert all((cell.red, cell.green, cell.blue) == color for row in fitted for cell in row)


def test_flat_region_keeps_blank_cells_against_diversity_tiebreak() -> None:
    # Low real-world glyph coverage makes coverage_tiebreak*coverage smaller
    # than diversity_tolerance; flat cells must still stay blank.
    cell_size = (2, 2)
    atlas = GlyphAtlas(
        (
            _make_entry("@", bytes((255, 0, 0, 0)), 0.2, cell_size),
            _make_entry(" ", bytes(4), 0.0, cell_size),
        ),
        cell_size, "font", 12, True,
    )
    image = _glyph_image(4, 4, (220, 220, 220))
    cells = _cell_grid(2, 2)
    fitted, _ = match_image_cells(image, cells, atlas, preset=PRESETS["balanced"])
    assert all(cell.character == " " for row in fitted for cell in row)
    assert all(cell.background == (220, 220, 220) for row in fitted for cell in row)


def test_bright_hair_on_bright_sky_keeps_glyph_shape_and_real_background() -> None:
    cell_size = (4, 4)
    width, height = cell_size
    top_row = bytearray(width * height)
    top_row[0:width] = b"\xff" * width
    space = bytes(width * height)
    atlas = GlyphAtlas(
        (
            _make_entry("█", bytes([255]) * (width * height), 0.2, cell_size),
            _make_entry("^", bytes(top_row), 0.2, cell_size),
            _make_entry(" ", space, 0.0, cell_size),
        ),
        cell_size, "font", 12, True,
    )
    sky = (210, 215, 220)
    image = Image.new("RGB", (12, 12), sky)
    for x in range(4, 8):
        image.putpixel((x, 4), (255, 255, 255))
    cells = _cell_grid(3, 3)
    result, _ = match_image_cells(image, cells, atlas, preset=PRESETS["fast"])

    center = result[1][1]
    assert center.character == "^"
    assert center.background == sky
    assert (center.red, center.green, center.blue) == (255, 255, 255)
    for y in range(3):
        for x in range(3):
            if (x, y) == (1, 1):
                continue
            assert result[y][x].character == " "
            assert result[y][x].background == sky


def test_wide_background_median_keeps_bright_feature_silhouette() -> None:
    cell_size = (4, 4)
    width, height = cell_size
    atlas = GlyphAtlas(
        (
            _make_entry("█", bytes([255]) * (width * height), 0.2, cell_size),
            _make_entry("⠿", braille_alpha_mask("⠿", *cell_size), 0.2, cell_size),
            _make_entry(" ", bytes(width * height), 0.0, cell_size),
        ),
        cell_size, "font", 12, True,
    )
    sky = (200, 204, 208)
    bright = (255, 255, 255)
    image = Image.new("RGB", (44, 44), sky)
    for y in range(16, 28):  # 3x3-cell bright island on a flat bright sky
        for x in range(16, 28):
            image.putpixel((x, y), bright)

    # The preset-configurable median window is the regression: 3 cells lets
    # the island fill its own background, 9 cells sees the surrounding sky.
    narrow_background = glyph_matching._estimate_background_grid(
        image, 11, 11, 3
    ).getpixel((5, 5))
    wide_background = glyph_matching._estimate_background_grid(
        image, 11, 11, 9
    ).getpixel((5, 5))
    assert narrow_background == bright
    assert wide_background == sky

    narrow_preset = replace(PRESETS["detailed"], background_median=3)
    wide_preset = PRESETS["detailed"]
    cells = _cell_grid(11, 11)
    narrow, _ = match_image_cells(image, cells, atlas, preset=narrow_preset)
    wide, _ = match_image_cells(image, cells, atlas, preset=wide_preset)
    block = lambda result: [  # noqa: E731 - local readability helper
        result[y][x] for y in range(4, 7) for x in range(4, 7)
    ]
    narrow_block = block(narrow)
    wide_block = block(wide)
    assert narrow[5][5].character == " "  # collapsed into its own background
    assert wide[5][5].character != " "
    assert sum(cell.character != " " for cell in wide_block) > sum(
        cell.character != " " for cell in narrow_block
    )
    assert all(cell.character != " " for cell in wide_block)


def test_256color_and_monochrome_background_behavior() -> None:
    atlas = _solid_atlas()
    image = _glyph_image(4, 4, (220, 210, 200))
    cells = _cell_grid(2, 2)
    quantized, _ = match_image_cells(
        image, cells, atlas, preset=PRESETS["fast"], color_mode="256color",
        quantize_rgb=lambda _rgb: (1, 2, 3),
    )
    assert all(cell.background == (220, 210, 200) for row in quantized for cell in row)
    assert all((cell.red, cell.green, cell.blue) == (1, 2, 3)
               for row in quantized for cell in row)

    monochrome, _ = match_image_cells(
        image, cells, atlas, preset=PRESETS["fast"], color_mode="monochrome",
        monochrome_color=(230, 230, 230),
    )
    assert all(cell.background is None for row in monochrome for cell in row)
    assert all((cell.red, cell.green, cell.blue) == (230, 230, 230)
               for row in monochrome for cell in row)


@pytest.mark.parametrize("fill_background", [False, True])
def test_numpy_free_fallback_matches_numpy_scores(
    monkeypatch, fill_background: bool
) -> None:
    cell_size = (2, 2)
    atlas = GlyphAtlas(
        (
            _make_entry("|", bytes((255, 0, 255, 0)), 0.2, cell_size),
            _make_entry("-", bytes((255, 255, 0, 0)), 0.2, cell_size),
            _make_entry(" ", bytes(4), 0.0, cell_size),
        ),
        cell_size, "font", 12, True,
    )
    image = Image.new("RGB", (4, 2), (0, 0, 0))
    for y in range(2):
        image.putpixel((0, y), (255, 255, 255))
    cells = _cell_grid(2, 1)
    options = dict(preset=PRESETS["fast"], background_fill=fill_background)

    expected, _ = match_image_cells(image, cells, atlas, **options)
    monkeypatch.setitem(sys.modules, "numpy", None)
    fallback, _ = match_image_cells(image, cells, atlas, **options)

    assert [[(cell.character, cell.background, cell.red, cell.green, cell.blue)
             for cell in row] for row in fallback] == [
        [(cell.character, cell.background, cell.red, cell.green, cell.blue)
         for cell in row] for row in expected
    ]


@pytest.mark.parametrize("disable_numpy", [False, True])
def test_guidance_still_biases_preset_matching(monkeypatch, disable_numpy: bool) -> None:
    if disable_numpy:
        monkeypatch.setitem(sys.modules, "numpy", None)
    cell_size = (2, 2)
    atlas = GlyphAtlas(
        (
            _make_entry("L", bytes((255, 0, 255, 0)), 0.2, cell_size, coherence=0.2),
            _make_entry("R", bytes((0, 255, 0, 255)), 0.9, cell_size, coherence=0.9),
        ),
        cell_size, "font", 12, True,
    )
    image = Image.new("RGB", (2, 2), (0, 0, 0))
    image.putdata([(255, 0, 0), (0, 255, 0), (255, 0, 0), (0, 255, 0)])
    cells = _cell_grid(1, 1)
    unguided, _ = match_image_cells(
        image, cells, atlas, preset=PRESETS["fast"], background_fill=False
    )
    assert unguided[0][0].character == "L"
    guidance = GuidanceGrid(
        importance=((1.0,),),
        detail=((1.0,),),
        glyph_family=(("texture",),),
    )
    guided, _ = match_image_cells(
        image, cells, atlas, preset=PRESETS["fast"], background_fill=False,
        guidance_grid=guidance,
    )
    assert guided[0][0].character == "R"
    assert (guided[0][0].red, guided[0][0].green) == (0, 255)


def test_matcher_version_agrees_with_video_cache() -> None:
    from video_cache import GLYPH_MATCHER_VERSION

    assert MATCHER_ALGORITHM_VERSION == GLYPH_MATCHER_VERSION
    assert MATCHER_ALGORITHM_VERSION == "font-atlas-pixel-and-direction-v4"


def test_render_preset_metadata_keeps_public_contract() -> None:
    metadata = PRESETS["detailed"].as_metadata()
    assert isinstance(PRESETS["detailed"], RenderPreset)
    assert metadata["name"] == "detailed"
    assert metadata["glyph_set"] == "braille"
    assert metadata["charset"] == GLYPHSETS["braille"]
    assert metadata["background_fill"] is True


def test_text_only_preserves_quality_but_excludes_graphics() -> None:
    from render_presets import PRINTABLE_ASCII, resolve_quality

    detailed = resolve_quality("detailed")
    text = resolve_quality("detailed", text_only=True)
    graphics = resolve_quality("detailed", graphics_glyphs=True)
    assert text == detailed == replace(
        graphics, charset=PRINTABLE_ASCII, glyph_set="ascii", background_fill=False,
    )
    assert graphics == replace(PRESETS["detailed"], background_fill=False)
    assert "A" in text.charset and "█" not in text.charset and "⣿" not in text.charset
    assert "█" in graphics.charset and "⣿" in graphics.charset
    assert resolve_quality("detailed", background_fill=True).charset == PRINTABLE_ASCII
    assert resolve_quality("detailed", graphics_glyphs=True, background_fill=True) == PRESETS["detailed"]
    with pytest.raises(ValueError, match="cannot paint"):
        resolve_quality("detailed", text_only=True, background_fill=True)
    with pytest.raises(ValueError, match="cannot use graphics"):
        resolve_quality("detailed", text_only=True, graphics_glyphs=True)


@pytest.mark.parametrize("radius", [0.4, 1.0, 1.4, 2.5, 4.0])
@pytest.mark.parametrize("position", [(19, 23), (0, 0), (195, 140), None])
def test_sparse_unsharp_matches_pillow_full_frame(radius, position):
    import random
    from PIL import Image, ImageFilter
    from render_presets import _sharpen_rgb

    source = Image.new("RGB", (224, 160))
    if position is not None:
        rng = random.Random(83)
        patch = Image.new("RGB", (29, 20))
        patch.putdata([tuple(rng.randrange(256) for _ in range(3)) for _ in range(29*20)])
        source.paste(patch, position)
    expected = source.filter(ImageFilter.UnsharpMask(radius=radius, percent=125, threshold=3))
    actual = _sharpen_rgb(source.copy(), radius, 125)
    assert actual.tobytes() == expected.tobytes()
