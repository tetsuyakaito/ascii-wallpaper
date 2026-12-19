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


def test_blank_cells_stay_blank_during_animation() -> None:
    engine = AnimationEngine(
        [" @", "  "],
        AnimationConfig(
            strength=1.0,
            wave=GlyphWaveConfig(enabled=True, speed=3.0, amplitude=1.0),
            shimmer=AmbientShimmerConfig(enabled=True, count=4),
            light_sweep=LightSweepConfig(enabled=True),
        ),
        charset="@ ",
    )
    for timestamp in (0.0, 0.7, 2.4):
        frame = engine.generate_frame(timestamp)
        assert frame.cells[0][0].character == " "
        assert frame.cells[1][0].character == " "
        assert frame.cells[1][1].character == " "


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


def patterned_background_grid(
    width: int = 8,
    height: int = 4,
    character: str = "c",
    rgb: tuple[int, int, int] = (100, 100, 100),
) -> list[list[converter.RenderedCell]]:
    """Build cells with alternating per-cell backgrounds to catch dropped fills."""
    backgrounds = ((11, 22, 33), (44, 55, 66))
    return [
        [
            converter.RenderedCell(
                character, *rgb, backgrounds[(x + y) % 2]
            )
            for x in range(width)
        ]
        for y in range(height)
    ]


def assert_frame_preserves_backgrounds(frame, base) -> None:
    for y, row in enumerate(frame.cells):
        for x, cell in enumerate(row):
            assert cell.background == base[y][x].background


def test_wave_and_light_sweep_preserve_each_cell_background() -> None:
    base = patterned_background_grid()
    engine = AnimationEngine(
        base,
        AnimationConfig(
            wave=GlyphWaveConfig(
                enabled=True, speed=1, wavelength=4, amplitude=1
            ),
            light_sweep=LightSweepConfig(
                enabled=True, speed=2, width=3, intensity=1
            ),
        ),
        charset=CHARSET,
    )

    changed_cells = 0
    for timestamp in (0.0, 0.5, 1.0, 1.75):
        frame = engine.generate_frame(timestamp)
        assert_frame_preserves_backgrounds(frame, base)
        changed_cells += sum(
            frame.cells[y][x] != base[y][x]
            for y in range(engine.height)
            for x in range(engine.width)
        )
    assert changed_cells > 0


def test_shimmer_preserves_each_cell_background() -> None:
    base = patterned_background_grid(width=20, height=2)
    engine = AnimationEngine(
        base,
        AnimationConfig(
            shimmer=AmbientShimmerConfig(
                enabled=True, count=12, amplitude=0.5, frequency=0.5, seed=19
            )
        ),
        charset=CHARSET,
    )

    start = engine.generate_frame(0)
    later = engine.generate_frame(0.5)
    assert_frame_preserves_backgrounds(start, base)
    assert_frame_preserves_backgrounds(later, base)

    changed_colors = sum(
        (start.cells[y][x].red, start.cells[y][x].green, start.cells[y][x].blue)
        != (later.cells[y][x].red, later.cells[y][x].green, later.cells[y][x].blue)
        for y in range(engine.height)
        for x in range(engine.width)
    )
    assert changed_colors > 0


def test_particles_preserve_the_replaced_cell_background() -> None:
    base = patterned_background_grid(width=12, height=8)
    engine = AnimationEngine(
        base,
        AnimationConfig(
            particles=ParticleConfig(
                enabled=True,
                count=4,
                speed=5,
                lifetime=20,
                seed=18,
                region=RectRegion(2, 1, 6, 5),
            )
        ),
        charset=CHARSET,
    )

    for timestamp in (0.0, 1.0, 2.5):
        frame = engine.generate_frame(timestamp)
        particle_positions = [
            (x, y)
            for y, row in enumerate(frame.cells)
            for x, cell in enumerate(row)
            if cell.character == "*"
        ]
        assert particle_positions
        assert_frame_preserves_backgrounds(frame, base)
        for x, y in particle_positions:
            assert frame.cells[y][x].background == base[y][x].background


def test_combined_effects_preserve_every_cell_background() -> None:
    base = patterned_background_grid(width=12, height=6, rgb=(80, 90, 100))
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

    changed_cells = 0
    for timestamp in (0.0, 0.8, 5.0):
        frame = engine.generate_frame(timestamp)
        assert_frame_preserves_backgrounds(frame, base)
        changed_cells += sum(
            frame.cells[y][x] != base[y][x]
            for y in range(engine.height)
            for x in range(engine.width)
        )
    assert changed_cells > 0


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


def test_with_config_and_strength_map_reuse_cells_and_rebuild_derived_state() -> None:
    base = color_grid(width=8, height=4, character="c", rgb=(80, 120, 160))
    original_config = AnimationConfig(
        strength=0.5,
        wave=GlyphWaveConfig(enabled=True, amplitude=1, wavelength=4),
        shimmer=AmbientShimmerConfig(enabled=True, count=10, seed=7),
        light_sweep=LightSweepConfig(enabled=True, intensity=1),
    )
    engine = AnimationEngine(base, original_config, charset=CHARSET)
    strength_map = tuple(tuple(0.0 if x < 2 else 1.0 for x in range(8)) for _ in range(4))
    updated = engine.with_strength_map(strength_map)

    assert updated is not engine
    assert updated.width == engine.width and updated.height == engine.height
    assert updated.charset == engine.charset == CHARSET
    assert updated.density_order == CHARSET
    assert updated._base is engine._base
    assert updated.config.strength_map is strength_map
    assert updated.config.wave == original_config.wave
    assert updated.strength_map[0][0] == 0.0
    assert updated.strength_map[0][2] == pytest.approx(0.5)
    assert updated.protected_mask == engine.protected_mask
    # The original engine and its config remain untouched.
    assert engine.strength_map[0][0] == pytest.approx(0.5)

    frame = updated.generate_frame(0.75)
    assert frame.width == 8 and frame.height == 4
    for y in range(4):
        for x in range(2):
            assert frame.cells[y][x] == base[y][x]

    protected_config = AnimationConfig(
        protected_regions=(RectRegion(0, 0, 2, 4),),
        wave=GlyphWaveConfig(enabled=True, amplitude=1),
    )
    protected = updated.with_config(protected_config)
    assert protected.protected_mask[0][0] is True
    assert protected.strength_map[0][0] == 0.0
    assert protected.generate_frame(1.0).cells[0][0] == base[0][0]

    with pytest.raises(ValueError, match="configuration"):
        engine.with_config(object())
    with pytest.raises(ValueError, match="Strength map dimensions"):
        engine.with_strength_map(((1.0,),))


def test_explicit_density_order_drives_wave_glyph_ranks() -> None:
    # Coverage ranks are deliberately not in charset order.
    density_order = "bdac"
    engine = AnimationEngine(
        "dddd",
        AnimationConfig(
            wave=GlyphWaveConfig(
                enabled=True, speed=1, amplitude=1, wavelength=4,
                direction="horizontal",
            )
        ),
        charset="abcd",
        density_order=density_order,
    )
    assert engine.density_order == density_order
    # At t=1 the first column's sine phase is -pi/2, shifting one rank down.
    frame = engine.generate_frame(1.0)
    expected_density = density_order.index("d") - 1
    assert frame.cells[0][0].character == density_order[expected_density] == "b"

    # The same base with charset ordering would have produced "c" instead.
    plain = AnimationEngine(
        "dddd",
        AnimationConfig(
            wave=GlyphWaveConfig(
                enabled=True, speed=1, amplitude=1, wavelength=4,
                direction="horizontal",
            )
        ),
        charset="abcd",
    )
    assert plain.generate_frame(1.0).cells[0][0].character == "c"

    sequence_order = AnimationEngine(
        "dddd",
        AnimationConfig(
            wave=GlyphWaveConfig(
                enabled=True, speed=1, amplitude=1, wavelength=4,
                direction="horizontal",
            )
        ),
        charset="abcd",
        density_order=list("bdac"),
    )
    assert sequence_order.density_order == density_order


def test_density_order_from_coverage_sorts_nonmonotonic_coverage() -> None:
    from animation import density_order_from_coverage

    coverage = {"a": 0.1, "b": 0.9, "c": 0.2, "d": 0.8, "e": 0.8}
    assert density_order_from_coverage("abcde", coverage) == "bdeca"
    with pytest.raises(ValueError, match="missing"):
        density_order_from_coverage("abcd", {"a": 0.1, "b": 0.2, "c": 0.3})
    with pytest.raises(ValueError, match="coverage"):
        density_order_from_coverage("abcd", {"a": 0.1, "b": float("nan"), "c": 0.3, "d": 0.4})
    with pytest.raises(ValueError, match="permutation"):
        AnimationEngine("dddd", charset="abcd", density_order="abc!")
    with pytest.raises(ValueError, match="permutation"):
        AnimationEngine("dddd", charset="abcd", density_order="abc")


def test_preview_wave_uses_measured_coverage_density_ranks(monkeypatch) -> None:
    from pathlib import Path

    import preview

    coverage = {"a": 0.1, "b": 0.9, "c": 0.2, "d": 0.8}

    def fake_convert(image_path, output_width=4, charset="abcd", glyph_coverage=None, **_kwargs):
        return [[converter.RenderedCell("d", 100, 110, 120) for _ in range(4)]]

    monkeypatch.setattr(converter, "convert_to_cells", fake_convert)
    engine = preview._animation_engine(
        Path("unused.png"),
        4,
        char_aspect_ratio=1.0,
        glyph_coverage=coverage,
        charset="abcd",
    )
    assert engine.density_order == "bdca"
    # Wave speed 1.7 / wavelength 48 at t = 48 / (4 * 1.7) puts the first
    # column's shift near -0.675, moving "d" from rank 1 to rank 0 ("b")
    # rather than raw charset predecessor "c".
    timestamp = 48.0 / (4 * 1.7)
    frame = engine.generate_frame(timestamp)
    assert frame.cells[0][0].character == "b"
