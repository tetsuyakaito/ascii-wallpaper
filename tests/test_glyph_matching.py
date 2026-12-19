from __future__ import annotations

import math
import sys

from PIL import Image
import pytest

import converter
from glyph_matching import (
    GlyphAtlas,
    GlyphAtlasEntry,
    PRINTABLE_ASCII,
    calibrate_glyph_atlas,
    match_image_cells,
)
from scene_guidance import GuidanceGrid
from wallpaper_quality import calculate_wallpaper_grid


class _Surface:
    def __init__(self, mask: tuple[int, ...], size: tuple[int, int]):
        self.mask = mask
        self.size = size

    def get_size(self):
        return self.size

    def get_at(self, position):
        x, y = position
        return _Color(self.mask[y * self.size[0] + x])


class _Color:
    def __init__(self, alpha):
        self.a = alpha


class _FakeFont:
    def __init__(self):
        self.masks = {
            " ": (0, 0, 0, 0),
            "x": (255, 0, 255, 0),
            "|": (0, 255, 0, 255),
            "-": (0, 255, 0, 255),
        }

    def metrics(self, character):
        if character == "?":
            return None
        return (0, 1, 0, 1, 1)

    def render(self, character, _antialias, _color):
        return _Surface(self.masks[character], (2, 2))


def _entry(character: str, mask: bytes, coverage: float) -> GlyphAtlasEntry:
    return GlyphAtlasEntry(
        character, mask, coverage, 0.0, 1.0, 0.0,
        (0.0, 0.0), (0.0, 0.0), (2, 2),
    )


def test_candidate_generation_is_full_printable_ascii() -> None:
    assert PRINTABLE_ASCII == "".join(chr(value) for value in range(32, 127))
    assert len(PRINTABLE_ASCII) == 95


def test_atlas_filters_unsupported_and_duplicate_rasters_and_sorts_density() -> None:
    atlas = calibrate_glyph_atlas(
        _FakeFont(),
        cell_size=(2, 2),
        font_path="test-font.ttf",
        font_size=12,
        charset=" ?x|-",
    )
    assert "?" not in atlas.charset
    assert atlas.charset.count(" ") == 1
    assert len(atlas.entries) == 3  # space, x, and one distinct solid mask
    coverages = [entry.coverage for entry in atlas.entries]
    assert coverages == sorted(coverages, reverse=True)
    assert atlas.entries[-1].character == " "


def test_pixel_matching_uses_glyph_shape_not_only_density() -> None:
    atlas = GlyphAtlas(
        (_entry("|", bytes((0, 255, 0, 255)), 0.5),
         _entry("-", bytes((0, 0, 255, 255)), 0.5),
         _entry(" ", bytes(4), 0.0)),
        (2, 2), "font", 12, True,
    )
    image = Image.new("RGB", (2, 2), (0, 0, 0))
    image.putdata([(0, 0, 0), (255, 255, 255), (0, 0, 0), (255, 255, 255)])
    cells = [[converter.RenderedCell(" ", 0, 0, 0)]]
    result, matching_ms = match_image_cells(image, cells, atlas)
    assert result[0][0].character == "|"
    assert result[0][0].background is None
    assert result[0][0].red > 240
    assert matching_ms >= 0


def test_pixel_matching_has_an_optional_numpy_free_fallback(monkeypatch) -> None:
    atlas = GlyphAtlas(
        (_entry("|", bytes((0, 255, 0, 255)), 0.5), _entry(" ", bytes(4), 0.0)),
        (2, 2), "font", 12, True,
    )
    image = Image.new("RGB", (2, 2), (0, 0, 0))
    image.putdata([(0, 0, 0), (255, 255, 255), (0, 0, 0), (255, 255, 255)])
    monkeypatch.setitem(sys.modules, "numpy", None)
    result, _ = match_image_cells(
        image, [[converter.RenderedCell(" ", 0, 0, 0)]], atlas
    )
    assert result[0][0].character == "|"


def test_color_modes_keep_rgb_or_quantize_the_fitted_foreground() -> None:
    atlas = GlyphAtlas(
        (_entry("|", bytes((255, 0, 255, 0)), 0.5), _entry(" ", bytes(4), 0.0)),
        (2, 2), "font", 12, True,
    )
    image = Image.new("RGB", (2, 2), (0, 0, 0))
    image.putdata([(255, 0, 0), (0, 0, 0), (255, 0, 0), (0, 0, 0)])
    cells = [[converter.RenderedCell(" ", 0, 0, 0)]]
    truecolor, _ = match_image_cells(image, cells, atlas, color_mode="truecolor")
    assert truecolor[0][0].red > 240
    assert truecolor[0][0].green < 10
    quantized, _ = match_image_cells(
        image, cells, atlas, color_mode="256color",
        quantize_rgb=lambda rgb: (255, 0, 0),
    )
    assert (quantized[0][0].red, quantized[0][0].green, quantized[0][0].blue) == (255, 0, 0)


def _guidance_test_atlas() -> GlyphAtlas:
    return GlyphAtlas((
        GlyphAtlasEntry(
            "L", bytes((255, 0, 255, 0)), 0.5, 0.0, 0.2, 0.2,
            (0.0, 0.0), (0.0, 0.0), (2, 2),
        ),
        GlyphAtlasEntry(
            "R", bytes((0, 255, 0, 255)), 0.5, 0.0, 0.9, 0.9,
            (0.0, 0.0), (0.0, 0.0), (2, 2),
        ),
    ), (2, 2), "font", 12, True)


def _guidance_test_image() -> Image.Image:
    image = Image.new("RGB", (2, 2), (0, 0, 0))
    image.putdata([(255, 0, 0), (0, 255, 0), (255, 0, 0), (0, 255, 0)])
    return image


@pytest.mark.parametrize("disable_numpy", [False, True])
def test_guidance_bias_changes_synthetic_atlas_characters_and_colors(
    monkeypatch, disable_numpy: bool
) -> None:
    if disable_numpy:
        monkeypatch.setitem(sys.modules, "numpy", None)
    atlas = _guidance_test_atlas()
    image = _guidance_test_image()
    cells = [[converter.RenderedCell(" ", 0, 0, 0)]]
    unguided, _ = match_image_cells(image, cells, atlas)
    assert unguided[0][0].character == "L"
    assert (unguided[0][0].red, unguided[0][0].green) == (255, 0)

    guidance = GuidanceGrid(
        importance=((1.0,),),
        detail=((1.0,),),
        glyph_family=(("texture",),),
    )
    guided, _ = match_image_cells(image, cells, atlas, guidance_grid=guidance)
    assert guided[0][0].character == "R"
    assert (guided[0][0].red, guided[0][0].green) == (0, 255)

    simple = GuidanceGrid(
        importance=((1.0,),),
        detail=((1.0,),),
        glyph_family=(("simple",),),
    )
    simple_result, _ = match_image_cells(image, cells, atlas, guidance_grid=simple)
    assert simple_result[0][0].character == "L"


def test_guidance_bias_preserves_preferred_and_color_fitting() -> None:
    tied_atlas = GlyphAtlas((
        GlyphAtlasEntry(
            "L", bytes((255, 0, 255, 0)), 0.5, 0.0, 0.5, 0.5,
            (0.0, 0.0), (0.0, 0.0), (2, 2),
        ),
        GlyphAtlasEntry(
            "R", bytes((0, 255, 0, 255)), 0.5, 0.0, 0.5, 0.5,
            (0.0, 0.0), (0.0, 0.0), (2, 2),
        ),
    ), (2, 2), "font", 12, True)
    image = _guidance_test_image()
    cells = [[converter.RenderedCell(" ", 0, 0, 0)]]
    guidance = GuidanceGrid(
        importance=((1.0,),),
        detail=((1.0,),),
        glyph_family=(("texture",),),
    )
    # Tied guided scores keep the existing preferred-glyph tie-break.
    preferred, _ = match_image_cells(
        image, cells, tied_atlas,
        preferred_characters=(("R",),),
        guidance_grid=guidance,
    )
    assert preferred[0][0].character == "R"
    # Foreground color is refitted against the selected glyph's mask.
    assert (preferred[0][0].red, preferred[0][0].green) == (0, 255)


def test_guidance_grid_dimensions_must_match_cells() -> None:
    atlas = _guidance_test_atlas()
    image = _guidance_test_image()
    cells = [[converter.RenderedCell(" ", 0, 0, 0)]]
    guidance = GuidanceGrid(
        importance=((1.0, 1.0),),
        detail=((1.0, 1.0),),
        glyph_family=(("texture", "texture"),),
    )
    with pytest.raises(ValueError, match="Guidance importance grid dimensions"):
        match_image_cells(image, cells, atlas, guidance_grid=guidance)


def test_image_wallpaper_engine_uses_atlas_cells_as_its_animation_base() -> None:
    from pathlib import Path

    from preview import _animation_engine

    atlas = GlyphAtlas(
        (_entry("|", bytes((0, 255, 0, 255)), 0.5), _entry(" ", bytes(4), 0.0)),
        (2, 2), "font", 12, True,
    )
    image = Image.new("RGB", (2, 2), (0, 0, 0))
    image.putdata([(0, 0, 0), (255, 255, 255), (0, 0, 0), (255, 255, 255)])
    engine = _animation_engine(
        Path("unused-image.jpg"), 1, char_aspect_ratio=.5,
        charset=atlas.charset, glyph_atlas=atlas, source_image=image,
    )
    assert engine.width == 1
    assert engine.height == 1
    assert engine._base[0][0].character == "|"


@pytest.mark.parametrize(
    ("source", "expected_max"),
    [((1920, 1080), (192, 57)), ((1179, 2556), (50, 57))],
)
def test_automatic_full_hd_grid_uses_font_metrics_and_preserves_aspect(source, expected_max):
    width, height = calculate_wallpaper_grid(source, (1920, 1080), (10, 19))
    assert width <= expected_max[0]
    assert height <= expected_max[1]
    represented_ratio = width * 10 / (height * 19)
    source_ratio = source[0] / source[1]
    assert represented_ratio == pytest.approx(source_ratio, rel=0.025)


def test_manual_grid_width_and_multiple_font_cell_aspects() -> None:
    assert calculate_wallpaper_grid(
        (1920, 1080), (1920, 1080), (10, 19), width_override=80
    ) == (80, 24)
    wide = calculate_wallpaper_grid((1920, 1080), (1920, 1080), (12, 16))
    narrow = calculate_wallpaper_grid((1920, 1080), (1920, 1080), (8, 20))
    assert wide[0] <= 160
    assert narrow[0] <= 240
    assert math.isclose(wide[0] * 12 / (wide[1] * 16), 16 / 9, rel_tol=0.04)
    assert math.isclose(narrow[0] * 8 / (narrow[1] * 20), 16 / 9, rel_tol=0.04)


def test_invalid_wallpaper_grid_inputs_are_rejected() -> None:
    with pytest.raises(ValueError, match="positive integers"):
        calculate_wallpaper_grid((0, 10), (1920, 1080), (10, 19))
    with pytest.raises(ValueError, match="Manual output width"):
        calculate_wallpaper_grid((10, 10), (100, 100), (10, 20), width_override=0)


def test_pixel_matcher_rejects_invalid_background_color() -> None:
    atlas = GlyphAtlas((_entry(" ", bytes(4), 0.0),), (2, 2), "font", 12, True)
    with pytest.raises(ValueError, match="Background color"):
        match_image_cells(
            Image.new("RGB", (2, 2)),
            [[converter.RenderedCell(" ", 0, 0, 0)]],
            atlas,
            background_color=(0, 0),
        )


def test_glyph_atlas_cache_reuses_the_active_font_calibration(monkeypatch) -> None:
    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    from renderer import PygameRenderer, RendererConfig

    renderer = PygameRenderer(RendererConfig(resolution=(320, 240), font_size=12))
    try:
        first = renderer.calibrate_glyph_atlas()
        second = renderer.calibrate_glyph_atlas()
        assert first is second
        assert first.cell_size == renderer.cell_metrics
        assert len(first.entries) > 40
        assert all(entry.rendered_size[0] > 0 for entry in first.entries)
    finally:
        renderer.close()


def test_sparse_black_glyphs_keep_dense_candidates_and_tie_behavior() -> None:
    """Exercise sparse rows without changing order or prior/diversity winners."""
    from dataclasses import replace
    import random
    from types import SimpleNamespace
    from glyph_matching import _match_with_numpy
    np = pytest.importorskip("numpy")

    entries = (
        replace(_entry("|", bytes((0, 255, 0, 255)), 0.5), texture=0.25),
        replace(_entry("-", bytes((0, 0, 255, 255)), 0.5), texture=0.25),
        replace(_entry(" ", bytes(4), 0), coherence=0),
    )
    atlas = GlyphAtlas(entries, (2, 2), "test", 12, True)
    rng = random.Random(12)
    width, height = 47, 15
    image = Image.new("RGB", (width * 2, height * 2))
    pixels = image.load()
    for y in range(1, height):
        for x in range(width):
            if rng.random() < 0.17:
                for dy in range(2):
                    for dx in range(2):
                        pixels[2*x + dx, 2*y + dy] = tuple(rng.randrange(256) for _ in range(3))
    cells = [[converter.RenderedCell(" ", 0, 0, 0) for _ in range(width)] for _ in range(height)]
    prior = [[rng.choice(atlas.charset) for _ in row] for row in cells]
    pref = [[rng.choice(atlas.charset) for _ in row] for row in cells]
    directions = [
        [SimpleNamespace(angle=rng.random()*math.pi, coherence=rng.random()) for _ in row]
        for row in cells
    ]

    def match(tiebreak):
        return _match_with_numpy(
            image, cells, atlas, np, (0, 0, 0), "truecolor", (255, 255, 255),
            None, directions, pref, prior, 0.0005, 0.003, {},
            paint_background=False, coverage_tiebreak=tiebreak,
        )

    exact = match(0.0)
    # A negative sentinel disables the shortcut yet still adds no cost.
    assert exact == match(-1.0)
    assert all(cell == converter.RenderedCell(" ", 0, 0, 0) for cell in exact[0])
    assert any(cell.character != " " for row in exact for cell in row)


def test_sparse_blank_tie_falls_back_for_custom_glyph_metrics() -> None:
    from dataclasses import replace

    pytest.importorskip("numpy")
    entries = (
        _entry("|", bytes((0, 255, 0, 255)), 0.5),
        replace(_entry(" ", bytes(4), 0), coherence=0),
    )
    atlas = GlyphAtlas(entries, (2, 2), "test", 12, True)
    image = Image.new("RGB", (2, 2), (0, 0, 0))
    result, _ = match_image_cells(image, [[converter.RenderedCell(" ", 0, 0, 0)]], atlas)
    # Custom '|' texture is zero too: normal first-minimum order wins.
    assert result[0][0].character == "|"
