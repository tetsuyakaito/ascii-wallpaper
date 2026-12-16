"""Time-based, structure-preserving animation for converted ASCII images.

The engine accepts plain ASCII rows from ``converter.convert_to_ascii`` or
RGB cell rows from ``converter.convert_to_cells``. It never loads or converts
the source image; callers prepare the base representation once and reuse it
for every frame.
"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Literal

import converter


WaveDirection = Literal["horizontal", "vertical", "diagonal"]


def _validate_finite(name: str, value: float, *, minimum: float = 0.0) -> None:
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(value)
        or value < minimum
    ):
        raise ValueError(f"{name} must be finite and at least {minimum}.")


def _validate_seed(seed: int, name: str) -> None:
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise ValueError(f"{name} must be an integer.")


def _validate_direction(direction: str) -> None:
    if direction not in ("horizontal", "vertical", "diagonal"):
        raise ValueError("Direction must be horizontal, vertical, or diagonal.")


@dataclass(frozen=True, slots=True)
class RectRegion:
    """An integer rectangle with a top-left origin and exclusive lower edges."""

    x: int
    y: int
    width: int
    height: int

    def __post_init__(self) -> None:
        values = (self.x, self.y, self.width, self.height)
        if any(not isinstance(value, int) or isinstance(value, bool) for value in values):
            raise ValueError("Region coordinates and dimensions must be integers.")
        if self.x < 0 or self.y < 0 or self.width < 1 or self.height < 1:
            raise ValueError("Region origin must be nonnegative and size must be positive.")


@dataclass(frozen=True, slots=True)
class GlyphWaveConfig:
    """Settings for a traveling wave that shifts glyphs by at most one level."""

    enabled: bool = False
    speed: float = 3.0  # character cells per second
    amplitude: float = 0.75  # palette levels; capped at one adjacent glyph
    wavelength: float = 18.0  # character cells
    direction: WaveDirection = "horizontal"

    def __post_init__(self) -> None:
        _validate_finite("Wave speed", self.speed)
        _validate_finite("Wave amplitude", self.amplitude)
        _validate_finite("Wave wavelength", self.wavelength, minimum=0.000001)
        if self.amplitude > 1.0:
            raise ValueError("Wave amplitude cannot exceed one palette level.")
        _validate_direction(self.direction)


@dataclass(frozen=True, slots=True)
class AmbientShimmerConfig:
    """Settings for seeded, gently pulsing cells."""

    enabled: bool = False
    count: int = 24
    amplitude: float = 0.08  # maximum proportional RGB brightness change
    frequency: float = 0.35  # cycles per second
    seed: int = 0
    eligible_characters: str | None = None

    def __post_init__(self) -> None:
        _validate_seed(self.seed, "Shimmer seed")
        if not isinstance(self.count, int) or isinstance(self.count, bool) or self.count < 0:
            raise ValueError("Shimmer count must be a nonnegative integer.")
        _validate_finite("Shimmer amplitude", self.amplitude)
        _validate_finite("Shimmer frequency", self.frequency)
        if self.amplitude > 1.0:
            raise ValueError("Shimmer amplitude cannot exceed 1.0.")
        if self.eligible_characters is not None and any(
            not character.isprintable() for character in self.eligible_characters
        ):
            raise ValueError("Eligible shimmer characters must be printable.")


@dataclass(frozen=True, slots=True)
class ParticleConfig:
    """Settings for small deterministic particles that move over the base."""

    enabled: bool = False
    count: int = 8
    speed: float = 4.0  # character cells per second
    lifetime: float = 4.0  # seconds before deterministic respawn
    glyph: str = "*"
    color: tuple[int, int, int] = (255, 255, 255)
    seed: int = 0
    region: RectRegion | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.count, int) or isinstance(self.count, bool) or self.count < 0:
            raise ValueError("Particle count must be a nonnegative integer.")
        _validate_finite("Particle speed", self.speed)
        _validate_finite("Particle lifetime", self.lifetime, minimum=0.000001)
        _validate_seed(self.seed, "Particle seed")
        if not isinstance(self.glyph, str) or len(self.glyph) != 1 or not self.glyph.isprintable():
            raise ValueError("Particle glyph must be one printable character.")
        if len(self.color) != 3 or any(
            not isinstance(channel, int)
            or isinstance(channel, bool)
            or not 0 <= channel <= 255
            for channel in self.color
        ):
            raise ValueError("Particle color must contain three integer RGB channels.")
        if self.region is not None and not isinstance(self.region, RectRegion):
            raise ValueError("Particle region must be a RectRegion or None.")


@dataclass(frozen=True, slots=True)
class LightSweepConfig:
    """Settings for a smooth, moving brightness gradient."""

    enabled: bool = False
    speed: float = 8.0  # character cells per second
    width: float = 12.0  # half-width of the illuminated region
    intensity: float = 0.35  # maximum proportional brightness increase
    direction: WaveDirection = "horizontal"

    def __post_init__(self) -> None:
        _validate_finite("Light sweep speed", self.speed)
        _validate_finite("Light sweep width", self.width, minimum=0.000001)
        _validate_finite("Light sweep intensity", self.intensity)
        if self.intensity > 1.0:
            raise ValueError("Light sweep intensity cannot exceed 1.0.")
        _validate_direction(self.direction)


@dataclass(frozen=True, slots=True)
class AnimationConfig:
    """Combined effect settings, strength map, and protected rectangles."""

    strength: float = 1.0
    strength_map: Sequence[Sequence[float]] | None = None
    protected_regions: tuple[RectRegion, ...] = ()
    wave: GlyphWaveConfig = field(default_factory=GlyphWaveConfig)
    shimmer: AmbientShimmerConfig = field(default_factory=AmbientShimmerConfig)
    particles: ParticleConfig = field(default_factory=ParticleConfig)
    light_sweep: LightSweepConfig = field(default_factory=LightSweepConfig)

    def __post_init__(self) -> None:
        _validate_finite("Animation strength", self.strength)
        if self.strength > 1.0:
            raise ValueError("Animation strength must be between 0 and 1.")
        if any(not isinstance(region, RectRegion) for region in self.protected_regions):
            raise ValueError("Protected regions must contain RectRegion values.")


@dataclass(frozen=True, slots=True)
class AnimationFrame:
    """One immutable timestamped frame of glyph and RGB cells."""

    timestamp: float
    cells: tuple[tuple[converter.RenderedCell, ...], ...]

    @property
    def width(self) -> int:
        """Number of character columns in this frame."""
        return len(self.cells[0]) if self.cells else 0

    @property
    def height(self) -> int:
        """Number of character rows in this frame."""
        return len(self.cells)

    def render(
        self,
        color_mode: converter.ColorMode = "monochrome",
        no_color: bool = False,
    ) -> str:
        """Render as plain glyphs or with the converter's ANSI color renderer."""
        return converter.render_cells(self.cells, color_mode, no_color)


@dataclass(frozen=True, slots=True)
class _BaseCell:
    cell: converter.RenderedCell
    density_index: int

    @property
    def character(self) -> str:
        return self.cell.character

    @property
    def rgb(self) -> tuple[int, int, int]:
        return self.cell.red, self.cell.green, self.cell.blue


@dataclass(frozen=True, slots=True)
class _ParticleSeed:
    start_x: float
    start_y: float
    angle: float
    birth_offset: float
    visibility: float


class AnimationEngine:
    """Generate frames from an already-converted ASCII image.

    The input image conversion is not repeated. Immutable base cells, effect
    phases, seeded shimmer selections, and per-cell strengths are prepared at
    construction. ``generate_frame(t)`` is a pure function of ``t`` and this
    engine's configuration, so requesting the same timestamp twice gives the
    same result regardless of prior calls.
    """

    def __init__(
        self,
        base_ascii: str | Sequence[str] | Sequence[Sequence[converter.RenderedCell]],
        config: AnimationConfig | None = None,
        charset: str = converter.DEFAULT_CHARSET,
        *,
        density_order: str | Sequence[str] | None = None,
    ) -> None:
        if config is not None and not isinstance(config, AnimationConfig):
            raise ValueError("Animation configuration must be an AnimationConfig instance.")
        self.config = config if config is not None else AnimationConfig()
        self.charset = _validate_charset(charset)
        self.density_order = _validate_density_order(self.charset, density_order)
        self._base = _coerce_base(base_ascii, self.density_order)
        self.height = len(self._base)
        self.width = len(self._base[0])
        self._initialize_derived()

    def _initialize_derived(self) -> None:
        protected = [[False] * self.width for _ in range(self.height)]
        for region in self.config.protected_regions:
            self._validate_region_bounds(region)
            for y in range(region.y, region.y + region.height):
                for x in range(region.x, region.x + region.width):
                    protected[y][x] = True
        self._protected = tuple(tuple(row) for row in protected)

        self.strength_map = self._prepare_strength_map()
        self._wave_phases = self._prepare_wave_phases()
        self._wave_angular_speed = (
            2 * math.pi * self.config.wave.speed / self.config.wave.wavelength
            if self.config.wave.enabled
            else 0.0
        )
        self._sweep_positions = self._prepare_sweep_positions()
        self._sweep_travel_range = self._prepare_sweep_travel_range()
        self._shimmer_angular_speed = 2 * math.pi * self.config.shimmer.frequency
        self._shimmer_phases = self._prepare_shimmer()
        self._particle_seeds = self._prepare_particles()

    def with_config(self, config: AnimationConfig) -> "AnimationEngine":
        """Return an engine with new effects reusing the existing base cells.

        The immutable base grid, charset, density ordering, dimensions, and
        per-cell density indices are shared rather than reconverted, so late
        configuration updates (such as AI guidance strength maps) preserve the
        exact glyphs and colors of the original render.
        """
        if not isinstance(config, AnimationConfig):
            raise ValueError("Animation configuration must be an AnimationConfig instance.")
        updated = object.__new__(AnimationEngine)
        updated.config = config
        updated.charset = self.charset
        updated.density_order = self.density_order
        updated._base = self._base
        updated.height = self.height
        updated.width = self.width
        updated._initialize_derived()
        return updated

    def with_strength_map(
        self, strength_map: Sequence[Sequence[float]] | None
    ) -> "AnimationEngine":
        """Return an engine whose strength map replaces the current one."""
        return self.with_config(replace(self.config, strength_map=strength_map))

    def _validate_region_bounds(self, region: RectRegion) -> None:
        if region.x + region.width > self.width or region.y + region.height > self.height:
            raise ValueError("Configured region must fit inside the ASCII image.")

    def _prepare_strength_map(self) -> tuple[tuple[float, ...], ...]:
        configured = self.config.strength_map
        if configured is None:
            rows = [[self.config.strength] * self.width for _ in range(self.height)]
        else:
            if len(configured) != self.height or any(
                len(row) != self.width for row in configured
            ):
                raise ValueError("Strength map dimensions must match the ASCII image.")
            rows = []
            for row in configured:
                values: list[float] = []
                for value in row:
                    if (
                        not isinstance(value, (int, float))
                        or isinstance(value, bool)
                        or not math.isfinite(value)
                        or not 0 <= value <= 1
                    ):
                        raise ValueError("Every strength-map value must be between 0 and 1.")
                    values.append(value * self.config.strength)
                rows.append(values)

        for y in range(self.height):
            for x in range(self.width):
                if self._protected[y][x]:
                    rows[y][x] = 0.0
        return tuple(tuple(row) for row in rows)

    def _projection(self, x: int, y: int, direction: WaveDirection) -> float:
        if direction == "horizontal":
            return float(x)
        if direction == "vertical":
            return float(y)
        return (x + y) / math.sqrt(2.0)

    def _prepare_wave_phases(self) -> tuple[tuple[float, ...], ...] | None:
        wave = self.config.wave
        if not wave.enabled:
            return None
        return tuple(
            tuple(
                2 * math.pi * self._projection(x, y, wave.direction) / wave.wavelength
                for x in range(self.width)
            )
            for y in range(self.height)
        )

    def _prepare_sweep_positions(self) -> tuple[tuple[float, ...], ...] | None:
        sweep = self.config.light_sweep
        if not sweep.enabled:
            return None
        return tuple(
            tuple(self._projection(x, y, sweep.direction) for x in range(self.width))
            for y in range(self.height)
        )

    def _prepare_sweep_travel_range(self) -> float | None:
        sweep = self.config.light_sweep
        if not sweep.enabled:
            return None
        if sweep.direction == "horizontal":
            extent = float(self.width)
        elif sweep.direction == "vertical":
            extent = float(self.height)
        else:
            extent = (self.width + self.height) / math.sqrt(2.0)
        return extent + 2 * sweep.width

    def _prepare_shimmer(self) -> dict[tuple[int, int], float]:
        shimmer = self.config.shimmer
        if not shimmer.enabled or shimmer.count == 0:
            return {}
        eligible_characters = shimmer.eligible_characters
        eligible = [
            (x, y)
            for y, row in enumerate(self._base)
            for x, cell in enumerate(row)
            if self.strength_map[y][x] > 0
            and not self._protected[y][x]
            and (eligible_characters is None or cell.character in eligible_characters)
        ]
        rng = random.Random(shimmer.seed)
        selected = rng.sample(eligible, min(shimmer.count, len(eligible)))
        return {position: rng.uniform(0.0, 2 * math.pi) for position in selected}

    def _prepare_particles(self) -> tuple[_ParticleSeed, ...]:
        particles = self.config.particles
        if not particles.enabled or particles.count == 0:
            return ()
        region = particles.region or RectRegion(0, 0, self.width, self.height)
        self._validate_region_bounds(region)
        rng = random.Random(particles.seed)
        return tuple(
            _ParticleSeed(
                rng.random() * region.width,
                rng.random() * region.height,
                rng.uniform(0.0, 2 * math.pi),
                rng.random() * particles.lifetime,
                rng.random(),
            )
            for _ in range(particles.count)
        )

    @property
    def protected_mask(self) -> tuple[tuple[bool, ...], ...]:
        """Return a read-only map showing cells protected from every effect."""
        return self._protected

    def _particle_positions(self, timestamp: float) -> dict[tuple[int, int], ParticleConfig]:
        config = self.config.particles
        if not self._particle_seeds:
            return {}
        region = config.region or RectRegion(0, 0, self.width, self.height)
        positions: dict[tuple[int, int], ParticleConfig] = {}
        for particle in self._particle_seeds:
            age = (timestamp + particle.birth_offset) % config.lifetime
            travel = config.speed * age
            local_x = (
                particle.start_x + math.cos(particle.angle) * travel
            ) % region.width
            local_y = (
                particle.start_y + math.sin(particle.angle) * travel
            ) % region.height
            x = region.x + int(round(local_x)) % region.width
            y = region.y + int(round(local_y)) % region.height
            if (
                not self._protected[y][x]
                and particle.visibility < self.strength_map[y][x]
            ):
                positions[(x, y)] = config
        return positions

    def _sweep_factor(self, x: int, y: int, timestamp: float) -> float:
        sweep = self.config.light_sweep
        if self._sweep_positions is None:
            return 1.0
        coordinate = self._sweep_positions[y][x]
        assert self._sweep_travel_range is not None
        center = (sweep.speed * timestamp) % self._sweep_travel_range - sweep.width
        distance = abs(coordinate - center)
        linear_falloff = max(0.0, 1.0 - distance / sweep.width)
        smooth_falloff = linear_falloff * linear_falloff * (3 - 2 * linear_falloff)
        return 1.0 + sweep.intensity * smooth_falloff

    def generate_frame(self, timestamp: float) -> AnimationFrame:
        """Generate a deterministic frame at elapsed time ``timestamp`` seconds."""
        if (
            not isinstance(timestamp, (int, float))
            or isinstance(timestamp, bool)
            or not math.isfinite(timestamp)
        ):
            raise ValueError("Timestamp must be a finite number.")

        wave = self.config.wave
        shimmer = self.config.shimmer
        rows: list[tuple[converter.RenderedCell, ...]] = []
        for y, base_row in enumerate(self._base):
            row: list[converter.RenderedCell] = []
            for x, base in enumerate(base_row):
                strength = self.strength_map[y][x]
                # Blank cells are deliberate empty background (glyph-only
                # rendering); animation must not populate them with wave or
                # shimmer glyphs.
                if (
                    strength == 0.0
                    or self._protected[y][x]
                    or base.character == " "
                ):
                    row.append(base.cell)
                    continue

                character = base.character
                if self._wave_phases is not None:
                    phase = self._wave_phases[y][x] - self._wave_angular_speed * timestamp
                    shift = wave.amplitude * math.sin(phase) * strength
                    density = min(
                        len(self.density_order) - 1,
                        max(0, round(base.density_index + shift)),
                    )
                    character = self.density_order[density]

                color_factor = 1.0
                shimmer_phase = self._shimmer_phases.get((x, y))
                if shimmer_phase is not None:
                    color_factor *= 1.0 + shimmer.amplitude * math.sin(
                        self._shimmer_angular_speed * timestamp + shimmer_phase
                    ) * strength
                if self._sweep_positions is not None:
                    color_factor *= 1.0 + (
                        self._sweep_factor(x, y, timestamp) - 1.0
                    ) * strength
                rgb = tuple(
                    min(255, max(0, round(channel * color_factor)))
                    for channel in base.rgb
                )
                if character == base.character and rgb == base.rgb:
                    row.append(base.cell)
                else:
                    row.append(
                        converter.RenderedCell(
                            character, *rgb, background=base.cell.background
                        )
                    )
            rows.append(tuple(row))

        for (x, y), particles in self._particle_positions(timestamp).items():
            row = list(rows[y])
            background = self._base[y][x].cell.background
            row[x] = converter.RenderedCell(
                particles.glyph, *particles.color, background=background
            )
            rows[y] = tuple(row)

        return AnimationFrame(timestamp, tuple(rows))


def _validate_charset(charset: str) -> str:
    """Validate the palette used to recover and update glyph density levels."""
    if (
        not isinstance(charset, str)
        or len(charset) < 2
        or len(set(charset)) != len(charset)
        or any(not character.isprintable() for character in charset)
    ):
        raise ValueError("Charset must contain at least two unique printable characters.")
    return charset


def _validate_density_order(
    charset: str,
    density_order: str | Sequence[str] | None,
) -> str:
    """Resolve the densest-to-lightest glyph ordering used by glyph waves."""
    if density_order is None:
        return charset
    if isinstance(density_order, str):
        order = density_order
    elif isinstance(density_order, Sequence) and not isinstance(
        density_order, (bytes, bytearray)
    ):
        characters = tuple(density_order)
        if any(not isinstance(character, str) or len(character) != 1 for character in characters):
            raise ValueError("Density order must contain single-character strings.")
        order = "".join(characters)
    else:
        raise ValueError("Density order must be a string or a sequence of characters.")
    if (
        len(order) < 2
        or len(set(order)) != len(order)
        or any(not character.isprintable() for character in order)
    ):
        raise ValueError("Density order must contain at least two unique printable characters.")
    if len(order) != len(charset) or set(order) != set(charset):
        raise ValueError("Density order must be a permutation of the configured charset.")
    return order


def density_order_from_coverage(
    charset: str,
    glyph_coverage: Mapping[str, float],
) -> str:
    """Order a charset from densest to lightest measured glyph coverage.

    Ties retain the original charset order so calibration is deterministic.
    """
    _validate_charset(charset)
    if not isinstance(glyph_coverage, Mapping):
        raise ValueError("Glyph coverage must map each charset character to a value.")
    entries: list[tuple[str, float]] = []
    for character in charset:
        if character not in glyph_coverage:
            raise ValueError(f"Glyph coverage is missing character {character!r}.")
        value = glyph_coverage[character]
        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(value)
            or not 0 <= value <= 1
        ):
            raise ValueError("Glyph coverage values must be finite numbers from 0 to 1.")
        entries.append((character, float(value)))
    entries.sort(key=lambda item: (-item[1], charset.index(item[0])))
    return "".join(character for character, _coverage in entries)


def _coerce_base(
    base_ascii: str | Sequence[str] | Sequence[Sequence[converter.RenderedCell]],
    density_order: str,
) -> tuple[tuple[_BaseCell, ...], ...]:
    """Convert a text or converter cell grid into immutable animation cells."""
    if isinstance(base_ascii, str):
        raw_rows: Sequence[str] = base_ascii.splitlines()
    elif isinstance(base_ascii, Sequence) and base_ascii and isinstance(base_ascii[0], str):
        if any(not isinstance(row, str) for row in base_ascii):
            raise ValueError("ASCII row input must contain only strings.")
        raw_rows = base_ascii  # type: ignore[assignment]
    else:
        cell_rows = tuple(tuple(row) for row in base_ascii)
        if not cell_rows or not cell_rows[0]:
            raise ValueError("Base ASCII image cannot be empty.")
        width = len(cell_rows[0])
        if any(len(row) != width for row in cell_rows):
            raise ValueError("Base ASCII cell rows must be rectangular.")
        result: list[tuple[_BaseCell, ...]] = []
        for row in cell_rows:
            base_row: list[_BaseCell] = []
            for cell in row:
                if not isinstance(cell, converter.RenderedCell):
                    raise ValueError("Cell input must contain converter.RenderedCell values.")
                try:
                    density_index = density_order.index(cell.character)
                except ValueError:
                    raise ValueError(
                        f"Base glyph {cell.character!r} is not in the configured charset."
                    ) from None
                base_row.append(_BaseCell(cell, density_index))
            result.append(tuple(base_row))
        return tuple(result)

    if not raw_rows or not raw_rows[0]:
        raise ValueError("Base ASCII image cannot be empty.")
    width = len(raw_rows[0])
    if any(len(row) != width for row in raw_rows):
        raise ValueError("Base ASCII rows must be rectangular.")

    rows: list[tuple[_BaseCell, ...]] = []
    for row in raw_rows:
        base_row = []
        for character in row:
            try:
                density_index = density_order.index(character)
            except ValueError:
                raise ValueError(
                    f"Base glyph {character!r} is not in the configured charset."
                ) from None
            gray = round(255 * density_index / (len(density_order) - 1))
            base_cell = converter.RenderedCell(character, gray, gray, gray)
            base_row.append(_BaseCell(base_cell, density_index))
        rows.append(tuple(base_row))
    return tuple(rows)
