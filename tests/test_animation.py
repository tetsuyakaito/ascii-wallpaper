"""Synthetic tests for deterministic ASCII animation effects."""

from __future__ import annotations

from pathlib import Path
import sys

import pytest
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import converter
from animation import (
    AmbientShimmerConfig,
    AnimationConfig,
    AnimationEngine,
    GlyphWaveConfig,
    LightSweepConfig,
    ParticleConfig,
    RectRegion,
)


CHARSET = "abcde"


def text_grid(width: int = 8, height: int = 4, character: str = "c") -> str:
    return "\n".join(character * width for _ in range(height))


def color_grid(
    width: int = 8,
    height: int = 4,
    character: str = "c",
    rgb: tuple[int, int, int] = (100, 100, 100),
) -> list[list[converter.RenderedCell]]:
    return [
        [converter.RenderedCell(character, *rgb) for _ in range(width)]
        for _ in range(height)
    ]


def test_same_timestamp_and_seed_produce_identical_frames() -> None:
    config = AnimationConfig(
        wave=GlyphWaveConfig(enabled=True),
        shimmer=AmbientShimmerConfig(enabled=True, count=12, seed=27),
        particles=ParticleConfig(enabled=True, count=5, seed=13),
        light_sweep=LightSweepConfig(enabled=True),
    )
    first_engine = AnimationEngine(color_grid(), config, charset=CHARSET)
    second_engine = AnimationEngine(color_grid(), config, charset=CHARSET)

    expected = first_engine.generate_frame(1.25)
    assert first_engine.generate_frame(1.25) == expected
    assert second_engine.generate_frame(1.25) == expected


def test_zero_strength_keeps_all_cells_static() -> None:
    config = AnimationConfig(
        strength=0,
        wave=GlyphWaveConfig(enabled=True, amplitude=1),
        shimmer=AmbientShimmerConfig(enabled=True, count=20, seed=5),
        particles=ParticleConfig(enabled=True, count=20, seed=8),
        light_sweep=LightSweepConfig(enabled=True, intensity=1),
    )
    engine = AnimationEngine(color_grid(), config, charset=CHARSET)
    start = engine.generate_frame(0)
    later = engine.generate_frame(25)

    assert all(value == 0 for row in engine.strength_map for value in row)
    assert start.cells == later.cells


def test_strength_map_scales_and_exposes_per_cell_strength() -> None:
    strengths = ((0.0, 0.25, 0.5, 1.0),)
    engine = AnimationEngine(
        "cccc",
        AnimationConfig(
            strength=0.5,
            strength_map=strengths,
            wave=GlyphWaveConfig(enabled=True, amplitude=1, wavelength=4),
        ),
        charset=CHARSET,
    )
    assert engine.strength_map == ((0.0, 0.125, 0.25, 0.5),)
    assert len(engine.protected_mask) == 1
    assert engine.protected_mask[0] == (False, False, False, False)


def test_protected_region_is_unchanged_by_combined_effects() -> None:
    base = color_grid(width=10, height=5)
    config = AnimationConfig(
        protected_regions=(RectRegion(3, 1, 4, 3),),
        wave=GlyphWaveConfig(enabled=True, amplitude=1, wavelength=5),
        shimmer=AmbientShimmerConfig(enabled=True, count=50, amplitude=0.8, seed=4),
        particles=ParticleConfig(enabled=True, count=30, seed=2),
        light_sweep=LightSweepConfig(enabled=True, intensity=1),
    )
    engine = AnimationEngine(base, config, charset=CHARSET)

    for timestamp in (0, 0.75, 5.0):
        frame = engine.generate_frame(timestamp)
        for y in range(1, 4):
            for x in range(3, 7):
                assert frame.cells[y][x] == base[y][x]
                assert engine.strength_map[y][x] == 0
                assert engine.protected_mask[y][x]


def test_wave_moves_over_time_by_at_most_one_density_level() -> None:
    engine = AnimationEngine(
        text_grid(width=8, height=1),
        AnimationConfig(
            wave=GlyphWaveConfig(
                enabled=True,
                speed=1,
                wavelength=4,
                amplitude=1,
                direction="horizontal",
            )
        ),
        charset=CHARSET,
    )
    first = engine.generate_frame(0)
    later = engine.generate_frame(0.5)

    first_glyphs = "".join(cell.character for cell in first.cells[0])
    later_glyphs = "".join(cell.character for cell in later.cells[0])
    assert first_glyphs != later_glyphs
    base_level = CHARSET.index("c")
    assert all(abs(CHARSET.index(cell.character) - base_level) <= 1 for cell in later.cells[0])


@pytest.mark.parametrize("direction", ["horizontal", "vertical", "diagonal"])
def test_wave_supports_all_directions(direction: str) -> None:
    engine = AnimationEngine(
        text_grid(width=6, height=4),
        AnimationConfig(
            wave=GlyphWaveConfig(
                enabled=True, speed=2, amplitude=1, wavelength=5, direction=direction
            )
        ),
        charset=CHARSET,
    )
    frame = engine.generate_frame(0.7)
    assert frame.width == 6
    assert frame.height == 4


def test_shimmer_is_gentle_seeded_and_changes_visual_properties_only() -> None:
    base = color_grid(width=20, height=2, rgb=(100, 100, 100))
    config = AnimationConfig(
        shimmer=AmbientShimmerConfig(
            enabled=True, count=12, amplitude=0.5, frequency=0.5, seed=19
        )
    )
    engine = AnimationEngine(base, config, charset=CHARSET)
    start = engine.generate_frame(0)
    later = engine.generate_frame(0.5)

    changed_colors = 0
    for y in range(start.height):
        for x in range(start.width):
            original = start.cells[y][x]
            changed = later.cells[y][x]
            assert changed.character == original.character
            if (changed.red, changed.green, changed.blue) != (
                original.red, original.green, original.blue
            ):
                changed_colors += 1
    assert 0 < changed_colors <= 12
    assert engine.generate_frame(0.5) == later


def test_particles_move_in_their_configured_region() -> None:
    config = AnimationConfig(
        particles=ParticleConfig(
            enabled=True,
            count=4,
            speed=5,
            lifetime=20,
            seed=18,
            region=RectRegion(2, 1, 6, 5),
        )
    )
    engine = AnimationEngine(text_grid(width=12, height=8), config, charset=CHARSET)
    first = engine.generate_frame(0)
    later = engine.generate_frame(1)

    first_positions = {
        (x, y)
        for y, row in enumerate(first.cells)
        for x, cell in enumerate(row)
        if cell.character == "*"
    }
    later_positions = {
        (x, y)
        for y, row in enumerate(later.cells)
        for x, cell in enumerate(row)
        if cell.character == "*"
    }
    assert first_positions
    assert later_positions
    assert first_positions != later_positions
    assert all(2 <= x < 8 and 1 <= y < 6 for x, y in first_positions | later_positions)


def test_light_sweep_changes_brightness_without_changing_glyphs() -> None:
    base = color_grid(width=12, height=1, rgb=(40, 40, 40))
    engine = AnimationEngine(
        base,
        AnimationConfig(
            light_sweep=LightSweepConfig(
                enabled=True, speed=2, width=3, intensity=1, direction="horizontal"
            )
        ),
        charset=CHARSET,
    )
    first = engine.generate_frame(0)
    later = engine.generate_frame(2)

    assert [cell.character for cell in first.cells[0]] == [
        cell.character for cell in later.cells[0]
    ]
    assert [cell.red for cell in first.cells[0]] != [
        cell.red for cell in later.cells[0]
    ]


def test_multiple_effects_can_be_combined() -> None:
    base = color_grid(width=12, height=6, rgb=(80, 90, 100))
    engine = AnimationEngine(
        base,
        AnimationConfig(
            wave=GlyphWaveConfig(enabled=True, amplitude=1, wavelength=6),
            shimmer=AmbientShimmerConfig(enabled=True, count=10, seed=9),
            particles=ParticleConfig(enabled=True, count=3, seed=1),
            light_sweep=LightSweepConfig(enabled=True, intensity=0.6),
        ),
        charset=CHARSET,
    )
    frame = engine.generate_frame(0.8)
    assert frame.cells != tuple(tuple(row) for row in base)
    assert len(frame.render("truecolor").splitlines()) == 6


def test_timestamp_must_be_finite() -> None:
    engine = AnimationEngine(text_grid(), charset=CHARSET)
    for timestamp in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="finite"):
            engine.generate_frame(timestamp)


@pytest.mark.parametrize(
    "factory",
    [
        lambda: GlyphWaveConfig(speed=-1),
        lambda: GlyphWaveConfig(amplitude=1.1),
        lambda: GlyphWaveConfig(wavelength=0),
        lambda: GlyphWaveConfig(direction="sideways"),
        lambda: AmbientShimmerConfig(count=-1),
        lambda: ParticleConfig(count=-1),
        lambda: ParticleConfig(lifetime=0),
        lambda: ParticleConfig(glyph="too long"),
        lambda: LightSweepConfig(width=0),
        lambda: AnimationConfig(strength=1.1),
        lambda: RectRegion(-1, 0, 1, 1),
    ],
)
def test_invalid_configuration_is_rejected(factory) -> None:
    with pytest.raises(ValueError):
        factory()


def test_invalid_strength_map_and_region_bounds_are_rejected() -> None:
    with pytest.raises(ValueError, match="dimensions"):
        AnimationEngine("cccc", AnimationConfig(strength_map=((1.0, 1.0),)), charset=CHARSET)
    with pytest.raises(ValueError, match="between 0 and 1"):
        AnimationEngine("cccc", AnimationConfig(strength_map=((0, 0.5, 1.5, 1),)), charset=CHARSET)
    with pytest.raises(ValueError, match="fit inside"):
        AnimationEngine(
            "cccc",
            AnimationConfig(protected_regions=(RectRegion(3, 0, 2, 1),)),
            charset=CHARSET,
        )


@pytest.mark.parametrize("base", ["", "abc\nab", "zzzz", []])
def test_invalid_or_empty_base_ascii_is_rejected(base) -> None:
    with pytest.raises(ValueError):
        AnimationEngine(base, charset=CHARSET)


def test_converter_color_cells_are_accepted_without_losing_rgb(tmp_path) -> None:
    image_path = tmp_path / "converter-output.png"
    Image.new("RGB", (6, 4), (10, 80, 220)).save(image_path)
    cells = converter.convert_to_cells(
        image_path, output_width=6, char_aspect_ratio=1
    )
    engine = AnimationEngine(cells)
    frame = engine.generate_frame(0)
    assert (frame.cells[0][0].red, frame.cells[0][0].green, frame.cells[0][0].blue) == (
        10, 80, 220
    )
