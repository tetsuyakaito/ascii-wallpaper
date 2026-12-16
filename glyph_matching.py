"""Font-calibrated ASCII glyph atlases and per-cell pixel reconstruction.

The wallpaper path opts into this module. Existing converter and preview calls
continue to use their brightness-mapped character palette unless an atlas is
explicitly supplied.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache
import math
import time
from typing import Any, Callable, Sequence

from PIL import Image

import converter
from scene_guidance import GuidanceGrid


PRINTABLE_ASCII = "".join(chr(codepoint) for codepoint in range(32, 127))
_LUMA_WEIGHTS = (0.299, 0.587, 0.114)
# Bumped whenever matcher output changes so pre-rendered caches cannot reuse
# pixels produced by an older scoring model.
MATCHER_ALGORITHM_VERSION = "font-atlas-pixel-and-direction-v2"
_DETAIL_GUIDANCE_WEIGHT = 0.03
_FAMILY_GUIDANCE_WEIGHT = 0.05
_GUIDANCE_FAMILIES = ("directional", "texture", "edge", "simple", "tonal")


@dataclass(frozen=True, slots=True)
class GlyphAtlasEntry:
    """One measured printable glyph on the actual renderer cell canvas."""

    character: str
    alpha_mask: bytes
    coverage: float
    orientation: float
    coherence: float
    texture: float
    row_density: tuple[float, ...]
    column_density: tuple[float, ...]
    rendered_size: tuple[int, int]


@dataclass(frozen=True, slots=True)
class GlyphAtlas:
    """Immutable calibration reusable for every frame using one font setup."""

    entries: tuple[GlyphAtlasEntry, ...]
    cell_size: tuple[int, int]
    font_path: str
    font_size: int
    antialias: bool

    @property
    def charset(self) -> str:
        return "".join(entry.character for entry in self.entries)

    @property
    def coverage(self) -> dict[str, float]:
        return {entry.character: entry.coverage for entry in self.entries}


def calibrate_glyph_atlas(
    font: Any,
    *,
    cell_size: tuple[int, int],
    font_path: str,
    font_size: int,
    antialias: bool = True,
    charset: str = PRINTABLE_ASCII,
    smoothscale: Callable[[Any, tuple[int, int]], Any] | None = None,
) -> GlyphAtlas:
    """Rasterize supported candidates and keep distinct useful ink masks.

    Raster surfaces are centered exactly as the wallpaper renderer centers
    each glyph. Unsupported characters and exact duplicate masks are omitted;
    a blank space remains a valid candidate.
    """
    if not isinstance(charset, str) or not charset:
        raise ValueError("Glyph atlas charset must be a nonempty string.")
    if len(set(charset)) != len(charset) or any(not c.isprintable() for c in charset):
        raise ValueError("Glyph atlas charset must contain unique printable characters.")
    if (
        not isinstance(cell_size, tuple)
        or len(cell_size) != 2
        or any(not isinstance(n, int) or isinstance(n, bool) or n < 1 for n in cell_size)
    ):
        raise ValueError("Glyph atlas cell size must contain positive integers.")

    cell_width, cell_height = cell_size
    entries: list[GlyphAtlasEntry] = []
    seen_masks: set[bytes] = set()
    metrics = getattr(font, "metrics", None)
    for character in charset:
        if callable(metrics):
            try:
                character_metrics = metrics(character)
            except (TypeError, ValueError):
                continue
            if character_metrics is None or not character_metrics or any(
                item is None for item in character_metrics
            ):
                continue

        surface = font.render(character, antialias, (255, 255, 255))
        original_width, original_height = surface.get_size()
        if original_width < 1 or original_height < 1:
            if character != " ":
                continue
            rendered_size = (1, 1)
            glyph_alpha = b"\x00"
        else:
            scale = min(1.0, cell_width / original_width, cell_height / original_height)
            if scale < 0.999 and smoothscale is not None:
                target_size = (
                    max(1, round(original_width * scale)),
                    max(1, round(original_height * scale)),
                )
                surface = smoothscale(surface, target_size)
            glyph_width, glyph_height = surface.get_size()
            rendered_size = (glyph_width, glyph_height)
            canvas = bytearray(cell_width * cell_height)
            offset_x = (cell_width - glyph_width) // 2
            offset_y = (cell_height - glyph_height) // 2
            for gy in range(glyph_height):
                y = gy + offset_y
                if not 0 <= y < cell_height:
                    continue
                for gx in range(glyph_width):
                    x = gx + offset_x
                    if 0 <= x < cell_width:
                        canvas[y * cell_width + x] = surface.get_at((gx, gy)).a
            glyph_alpha = bytes(canvas)

        if character != " " and not any(glyph_alpha):
            continue
        if glyph_alpha in seen_masks:
            continue
        seen_masks.add(glyph_alpha)
        values = tuple(value / 255.0 for value in glyph_alpha)
        orientation, coherence, texture = _measure_mask(values, cell_width, cell_height)
        rows = tuple(
            sum(values[y * cell_width:(y + 1) * cell_width]) / cell_width
            for y in range(cell_height)
        )
        columns = tuple(
            sum(values[y * cell_width + x] for y in range(cell_height)) / cell_height
            for x in range(cell_width)
        )
        entries.append(GlyphAtlasEntry(
            character=character,
            alpha_mask=glyph_alpha,
            coverage=sum(values) / len(values),
            orientation=orientation,
            coherence=coherence,
            texture=texture,
            row_density=rows,
            column_density=columns,
            rendered_size=rendered_size,
        ))

    if not entries or not any(entry.character == " " for entry in entries):
        raise ValueError("The selected font has no usable printable ASCII glyphs and space.")
    # Brightness-driven effects such as the existing image wave expect this
    # palette to move monotonically from dense ink to light ink.
    entries.sort(key=lambda entry: (-entry.coverage, charset.index(entry.character)))
    return GlyphAtlas(tuple(entries), cell_size, str(font_path), font_size, antialias)


def _guidance_weight(detail: Any, importance: Any) -> float:
    """Return a bounded blend weight from per-cell guidance priorities."""
    def clamp(value: Any) -> float:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return 0.0
        if not math.isfinite(number):
            return 0.0
        return min(1.0, max(0.0, number))

    return clamp(detail) * (0.5 + 0.5 * clamp(importance))


def _glyph_complexity(coverage: float, coherence: float, texture: float) -> float:
    return min(1.0, max(0.0, 0.3 * coverage + 0.35 * coherence + 0.35 * texture))


def _detail_penalty(coverage: float, coherence: float, texture: float) -> float:
    """High-detail regions penalise sparse, low-structure glyphs."""
    return 1.0 - _glyph_complexity(coverage, coherence, texture)


def _family_penalty(
    family: str,
    coverage: float,
    coherence: float,
    texture: float,
) -> float:
    """Lower is better for the requested glyph family; 0 means no bias."""
    if family == "directional":
        return 1.0 - coherence
    if family == "texture":
        return 1.0 - texture
    if family == "edge":
        return 1.0 - max(coherence, texture)
    if family == "simple":
        return 0.5 * texture + 0.5 * coherence
    if family == "tonal":
        coverage_error = min(1.0, abs(coverage - 0.4) / 0.4)
        return 0.5 * texture + 0.25 * coherence + 0.25 * coverage_error
    return 0.0


def match_image_cells(
    image: Image.Image,
    cells: Sequence[Sequence[converter.RenderedCell]],
    atlas: GlyphAtlas,
    *,
    background_color: tuple[int, int, int] = (0, 0, 0),
    color_mode: str = "truecolor",
    monochrome_color: tuple[int, int, int] = (230, 230, 230),
    quantize_rgb: Callable[[tuple[int, int, int]], tuple[int, int, int]] | None = None,
    directions: Sequence[Sequence[Any]] | None = None,
    preferred_characters: Sequence[Sequence[str]] | None = None,
    prior_characters: Sequence[Sequence[str | None]] | None = None,
    guidance_grid: GuidanceGrid | None = None,
    diversity_tolerance: float = 0.0005,
    temporal_tolerance: float = 0.003,
    timing: dict[str, float] | None = None,
) -> tuple[list[list[converter.RenderedCell]], float]:
    """Match each source cell against actual glyph masks and solve its ink RGB.

    Every candidate is compared from its measured font raster at half-cell
    resolution to reduce full-HD per-frame work; the selected foreground RGB
    is then fitted against the full-resolution cell pixels. Scores combine
    normalized RGB error, local direction, and edge texture. Pixel error is
    dominant. Near-ties may use a deterministic neighbour tie-break;
    flow-selected prior glyphs survive only while their score stays close to
    the current best. Cell backgrounds remain unset so blank areas stay
    transparent.
    """
    if not isinstance(image, Image.Image):
        raise ValueError("Glyph matching expects a Pillow image.")
    if not cells or not cells[0]:
        return [], 0.0
    width = len(cells[0])
    if any(len(row) != width for row in cells):
        raise ValueError("Glyph matching needs a rectangular cell grid.")
    height = len(cells)
    if not atlas.entries:
        raise ValueError("Glyph atlas must contain at least one calibrated glyph.")
    if atlas.cell_size[0] < 1 or atlas.cell_size[1] < 1:
        raise ValueError("Glyph atlas cell dimensions must be positive.")
    if color_mode not in ("monochrome", "truecolor", "256color"):
        raise ValueError("Color mode must be monochrome, truecolor, or 256color.")
    for name, color in (("Background", background_color), ("Monochrome", monochrome_color)):
        if not isinstance(color, tuple) or len(color) != 3 or any(
            not isinstance(channel, int) or isinstance(channel, bool)
            or not 0 <= channel <= 255
            for channel in color
        ):
            raise ValueError(f"{name} color must contain byte-valued RGB channels.")
    for name, tolerance in (
        ("Diversity", diversity_tolerance), ("Temporal", temporal_tolerance)
    ):
        if not isinstance(tolerance, (int, float)) or isinstance(tolerance, bool) or not math.isfinite(tolerance) or tolerance < 0:
            raise ValueError(f"{name} tolerance must be finite and nonnegative.")
    for name, grid in (("direction", directions), ("preferred glyph", preferred_characters), ("prior glyph", prior_characters)):
        if grid is not None and (len(grid) != height or any(len(row) != width for row in grid)):
            raise ValueError(f"{name.title()} grid dimensions must match the cell grid.")
    if guidance_grid is not None:
        for name, grid in (
            ("importance", guidance_grid.importance),
            ("detail", guidance_grid.detail),
            ("glyph family", guidance_grid.glyph_family),
        ):
            if len(grid) != height or any(len(row) != width for row in grid):
                raise ValueError(
                    f"Guidance {name} grid dimensions must match the cell grid."
                )

    cell_width, cell_height = atlas.cell_size
    target = image.convert("RGB").resize(
        (width * cell_width, height * cell_height), Image.Resampling.LANCZOS
    )
    started = time.perf_counter()
    try:
        import numpy as np
    except ImportError:
        result = _match_without_numpy(
            target, cells, atlas, background_color, color_mode, monochrome_color,
            quantize_rgb, directions, preferred_characters, prior_characters,
            diversity_tolerance, temporal_tolerance, guidance_grid,
        )
    else:
        numpy_timing: dict[str, float] = {}
        result = _match_with_numpy(
            target, cells, atlas, np, background_color, color_mode,
            monochrome_color, quantize_rgb, directions,
            preferred_characters, prior_characters,
            diversity_tolerance, temporal_tolerance, numpy_timing, guidance_grid,
        )
        if timing is not None:
            timing["color_reconstruction_ms"] = numpy_timing.get(
                "color_reconstruction_ms", 0.0
            )
    elapsed = (time.perf_counter() - started) * 1000
    if timing is not None:
        timing["total_ms"] = elapsed
        timing.setdefault("color_reconstruction_ms", 0.0)
    return result, elapsed


def _match_with_numpy(
    target: Image.Image,
    cells: Sequence[Sequence[converter.RenderedCell]],
    atlas: GlyphAtlas,
    np: Any,
    background: tuple[int, int, int],
    color_mode: str,
    monochrome: tuple[int, int, int],
    quantize_rgb: Callable[[tuple[int, int, int]], tuple[int, int, int]] | None,
    directions: Sequence[Sequence[Any]] | None,
    preferred: Sequence[Sequence[str]] | None,
    priors: Sequence[Sequence[str | None]] | None,
    diversity_tolerance: float,
    temporal_tolerance: float,
    timing: dict[str, float],
    guidance_grid: GuidanceGrid | None = None,
) -> list[list[converter.RenderedCell]]:
    width, height = len(cells[0]), len(cells)
    cell_width, cell_height = atlas.cell_size
    metric_width = max(2, (cell_width + 1) // 2)
    metric_height = max(2, (cell_height + 1) // 2)
    metric_target = target.resize(
        (width * metric_width, height * metric_height), Image.Resampling.LANCZOS
    )
    pixel_count = metric_width * metric_height
    full_pixel_count = cell_width * cell_height
    entries = atlas.entries
    (
        masks_full, masks, denominators, full_denominators,
        glyph_angles, glyph_coherence, glyph_texture, glyph_coverage,
    ) = _cached_numpy_atlas_arrays(atlas, metric_width, metric_height)
    glyph_count = len(entries)
    background_array = np.asarray(background, dtype=np.float32)
    low_adjustment = -background_array
    high_adjustment = 255.0 - background_array
    output: list[list[converter.RenderedCell]] = []
    score_scale = max(1.0, pixel_count * 3.0 * 255.0 * 255.0)
    entry_indices = {entry.character: index for index, entry in enumerate(entries)}
    color_reconstruction_seconds = 0.0
    guidance_family_penalties = None
    guidance_detail_penalties = None
    if guidance_grid is not None:
        guidance_detail_penalties = np.asarray([
            _detail_penalty(float(coverage), float(coherence), float(texture))
            for coverage, coherence, texture in zip(
                glyph_coverage, glyph_coherence, glyph_texture
            )
        ], dtype=np.float32)
        guidance_family_penalties = {
            family: np.asarray([
                _family_penalty(
                    family, float(coverage), float(coherence), float(texture)
                )
                for coverage, coherence, texture in zip(
                    glyph_coverage, glyph_coherence, glyph_texture
                )
            ], dtype=np.float32)
            for family in _GUIDANCE_FAMILIES
        }
    for y in range(height):
        strip = np.asarray(metric_target.crop((
            0, y * metric_height, width * metric_width, (y + 1) * metric_height
        )), dtype=np.float32)
        patches = strip.reshape(
            metric_height, width, metric_width, 3
        ).transpose(1, 0, 2, 3).reshape(width, pixel_count, 3)
        full_strip = np.asarray(target.crop((
            0, y * cell_height, width * cell_width, (y + 1) * cell_height
        )), dtype=np.float32)
        full_patches = full_strip.reshape(
            cell_height, width, cell_width, 3
        ).transpose(1, 0, 2, 3).reshape(width, full_pixel_count, 3)
        difference = patches - background_array
        dot = np.einsum("npc,gp->ngc", difference, masks, optimize=True)
        squared_difference = np.einsum("npc,npc->n", difference, difference, optimize=True)

        if color_mode == "monochrome":
            mono_adjustment = np.asarray(monochrome, dtype=np.float32) - background_array
            scores = (
                squared_difference[:, None]
                - 2.0 * np.einsum("ngc,c->ng", dot, mono_adjustment)
                + denominators[None, :] * float(mono_adjustment @ mono_adjustment)
            )
        else:
            fitted = np.divide(
                dot,
                denominators[None, :, None],
                out=np.zeros_like(dot),
                where=denominators[None, :, None] > 1e-8,
            )
            fitted = np.clip(fitted, low_adjustment, high_adjustment)
            scores = (
                squared_difference[:, None]
                - 2.0 * np.einsum("ngc,ngc->ng", dot, fitted)
                + denominators[None, :] * np.einsum("ngc,ngc->ng", fitted, fitted)
            )

        luma = patches @ np.asarray(_LUMA_WEIGHTS, dtype=np.float32)
        luma = luma.reshape(width, metric_height, metric_width)
        gx = np.zeros_like(luma)
        gy = np.zeros_like(luma)
        if metric_width > 1:
            gx[:, :, 0] = luma[:, :, 1] - luma[:, :, 0]
            gx[:, :, -1] = luma[:, :, -1] - luma[:, :, -2]
        if metric_width > 2:
            gx[:, :, 1:-1] = (luma[:, :, 2:] - luma[:, :, :-2]) * 0.5
        if metric_height > 1:
            gy[:, 0, :] = luma[:, 1, :] - luma[:, 0, :]
            gy[:, -1, :] = luma[:, -1, :] - luma[:, -2, :]
        if metric_height > 2:
            gy[:, 1:-1, :] = (luma[:, 2:, :] - luma[:, :-2, :]) * 0.5
        xx = np.mean(gx * gx, axis=(1, 2))
        yy = np.mean(gy * gy, axis=(1, 2))
        xy = np.mean(gx * gy, axis=(1, 2))
        trace = xx + yy
        coherence = np.divide(
            np.hypot(xx - yy, 2.0 * xy), trace,
            out=np.zeros_like(trace), where=trace > 1e-8,
        )
        target_angles = (0.5 * np.arctan2(2.0 * xy, xx - yy) + math.pi / 2.0) % math.pi
        target_texture = np.minimum(1.0, np.mean(np.hypot(gx, gy), axis=(1, 2)) / 255.0)
        angle_error = 0.5 * (1.0 - np.cos(2.0 * (target_angles[:, None] - glyph_angles[None, :])))
        # Keep pixel reconstruction dominant, while using local orientation
        # and texture to resolve candidates with similar pixel error.
        scores /= score_scale
        scores += 0.025 * coherence[:, None] * glyph_coherence[None, :] * angle_error
        scores += 0.012 * np.abs(target_texture[:, None] - glyph_texture[None, :])
        if directions is not None:
            direction_angles = np.asarray(
                [float(directions[y][x].angle) for x in range(width)], dtype=np.float32
            )
            direction_confidence = np.asarray(
                [float(directions[y][x].coherence) for x in range(width)], dtype=np.float32
            )
            direction_error = 0.5 * (
                1.0 - np.cos(2.0 * (direction_angles[:, None] - glyph_angles[None, :]))
            )
            scores += (
                0.018 * direction_confidence[:, None]
                * glyph_coherence[None, :] * direction_error
            )

        if guidance_grid is not None:
            assert guidance_detail_penalties is not None
            assert guidance_family_penalties is not None
            detail_values = np.nan_to_num(
                np.asarray(guidance_grid.detail[y], dtype=np.float32),
                nan=0.0, posinf=1.0, neginf=0.0,
            )
            importance_values = np.nan_to_num(
                np.asarray(guidance_grid.importance[y], dtype=np.float32),
                nan=0.0, posinf=1.0, neginf=0.0,
            )
            weights = np.clip(detail_values, 0.0, 1.0) * (
                0.5 + 0.5 * np.clip(importance_values, 0.0, 1.0)
            )
            scores += (
                (_DETAIL_GUIDANCE_WEIGHT * weights)[:, None]
                * guidance_detail_penalties[None, :]
            )
            family_penalty_rows = np.zeros((width, glyph_count), dtype=np.float32)
            by_family: dict[str, list[int]] = {}
            for x, family in enumerate(guidance_grid.glyph_family[y]):
                if family in guidance_family_penalties:
                    by_family.setdefault(family, []).append(x)
            for family, indices in by_family.items():
                family_penalty_rows[indices] = guidance_family_penalties[family]
            scores += (
                (_FAMILY_GUIDANCE_WEIGHT * weights)[:, None]
                * family_penalty_rows
            )

        selected_indices: list[int] = []
        previous_character = None
        for x in range(width):
            row_scores = scores[x]
            best_index = int(np.argmin(row_scores))
            best_score = float(row_scores[best_index])
            selected_index = best_index

            prior = priors[y][x] if priors is not None else None
            preferred_character = preferred[y][x] if preferred is not None else None
            for candidate in (prior, preferred_character):
                candidate_index = entry_indices.get(candidate) if candidate is not None else None
                if candidate_index is not None and float(row_scores[candidate_index]) <= best_score + temporal_tolerance:
                    selected_index = candidate_index
                    break

            neighbor_characters = {previous_character}
            if y > 0:
                neighbor_characters.add(output[y - 1][x].character)
            if entries[selected_index].character in neighbor_characters:
                alternatives = np.flatnonzero(row_scores <= best_score + diversity_tolerance)
                alternative = next(
                    (int(index) for index in alternatives
                     if entries[int(index)].character not in neighbor_characters),
                    None,
                )
                if alternative is not None:
                    selected_index = alternative

            selected_indices.append(selected_index)
            previous_character = entries[selected_index].character

        if color_mode == "monochrome":
            fitted_colors = None
        else:
            color_started = time.perf_counter()
            selected = selected_indices
            selected_masks = masks_full[selected]
            full_difference = full_patches - background_array
            full_dot = (
                full_difference * selected_masks[:, :, None]
            ).sum(axis=1)
            fitted_denominators = full_denominators[selected]
            fitted_adjustments = np.divide(
                full_dot.astype(np.float64),
                fitted_denominators[:, None].astype(np.float64),
                out=np.zeros_like(full_dot, dtype=np.float64),
                where=fitted_denominators[:, None] > 1e-8,
            )
            fitted_colors = np.rint(
                np.clip(background_array[None, :] + fitted_adjustments, 0.0, 255.0)
            ).astype(np.uint8)
            color_reconstruction_seconds += time.perf_counter() - color_started

        row_output: list[converter.RenderedCell] = []
        for x, selected_index in enumerate(selected_indices):
            entry = entries[selected_index]
            if fitted_colors is None:
                foreground = monochrome
            else:
                fitted_color = tuple(int(channel) for channel in fitted_colors[x])
                foreground = (
                    quantize_rgb(fitted_color)
                    if color_mode == "256color" and quantize_rgb is not None
                    else fitted_color
                )
            row_output.append(replace(
                cells[y][x], character=entry.character,
                red=foreground[0], green=foreground[1], blue=foreground[2],
                background=None,
            ))
        output.append(row_output)
    timing["color_reconstruction_ms"] = color_reconstruction_seconds * 1000
    return output


@lru_cache(maxsize=8)
def _cached_numpy_atlas_arrays(atlas: GlyphAtlas, width: int, height: int):
    """Cache vector-ready masks and metrics for this calibrated font atlas."""
    import numpy as np

    cell_width, cell_height = atlas.cell_size
    masks_full = np.asarray([
        np.frombuffer(entry.alpha_mask, dtype=np.uint8).astype(np.float32) / 255.0
        for entry in atlas.entries
    ], dtype=np.float32)
    masks = np.asarray([
        np.asarray(
            Image.frombytes("L", (cell_width, cell_height), entry.alpha_mask).resize(
                (width, height), Image.Resampling.LANCZOS
            ),
            dtype=np.float32,
        ).reshape(-1) / 255.0
        for entry in atlas.entries
    ], dtype=np.float32)
    denominators = (masks * masks).sum(axis=1)
    full_denominators = (masks_full * masks_full).sum(axis=1)
    glyph_angles = np.asarray([entry.orientation for entry in atlas.entries], dtype=np.float32)
    glyph_coherence = np.asarray([entry.coherence for entry in atlas.entries], dtype=np.float32)
    glyph_texture = np.asarray([entry.texture for entry in atlas.entries], dtype=np.float32)
    glyph_coverage = np.asarray([entry.coverage for entry in atlas.entries], dtype=np.float32)
    for array in (
        masks_full, masks, denominators, full_denominators,
        glyph_angles, glyph_coherence, glyph_texture, glyph_coverage,
    ):
        array.setflags(write=False)
    return (
        masks_full, masks, denominators, full_denominators,
        glyph_angles, glyph_coherence, glyph_texture, glyph_coverage,
    )


def _match_without_numpy(
    target: Image.Image,
    cells: Sequence[Sequence[converter.RenderedCell]],
    atlas: GlyphAtlas,
    background: tuple[int, int, int],
    color_mode: str,
    monochrome: tuple[int, int, int],
    quantize_rgb: Callable[[tuple[int, int, int]], tuple[int, int, int]] | None,
    directions: Sequence[Sequence[Any]] | None,
    preferred: Sequence[Sequence[str]] | None,
    priors: Sequence[Sequence[str | None]] | None,
    diversity_tolerance: float,
    temporal_tolerance: float,
    guidance_grid: GuidanceGrid | None = None,
) -> list[list[converter.RenderedCell]]:
    """Dependency-free correctness fallback; NumPy is recommended for 1080p."""
    width, height = len(cells[0]), len(cells)
    cell_width, cell_height = atlas.cell_size
    output: list[list[converter.RenderedCell]] = []
    for y in range(height):
        row: list[converter.RenderedCell] = []
        for x in range(width):
            patch = list(target.crop((
                x * cell_width, y * cell_height,
                (x + 1) * cell_width, (y + 1) * cell_height,
            )).get_flattened_data())
            patch_texture = _patch_texture(patch, cell_width, cell_height)
            guidance_weight = 0.0
            guidance_family = "auto"
            if guidance_grid is not None:
                guidance_weight = _guidance_weight(
                    guidance_grid.detail[y][x], guidance_grid.importance[y][x]
                )
                guidance_family = str(guidance_grid.glyph_family[y][x])
            scored = []
            for entry in atlas.entries:
                denominator = 0.0
                dot = [0.0, 0.0, 0.0]
                squared = 0.0
                for alpha_byte, pixel in zip(entry.alpha_mask, patch):
                    alpha = alpha_byte / 255.0
                    denominator += alpha * alpha
                    for channel in range(3):
                        delta = pixel[channel] - background[channel]
                        dot[channel] += alpha * delta
                        squared += delta * delta
                if color_mode == "monochrome":
                    adjustment = [monochrome[c] - background[c] for c in range(3)]
                    error = squared - 2 * sum(dot[c] * adjustment[c] for c in range(3)) + denominator * sum(v * v for v in adjustment)
                    foreground = monochrome
                else:
                    if denominator > 1e-8:
                        adjustment = [max(-background[c], min(255 - background[c], dot[c] / denominator)) for c in range(3)]
                    else:
                        adjustment = [0.0, 0.0, 0.0]
                    error = squared - 2 * sum(dot[c] * adjustment[c] for c in range(3)) + denominator * sum(v * v for v in adjustment)
                    foreground = tuple(max(0, min(255, round(background[c] + adjustment[c]))) for c in range(3))
                    if color_mode == "256color" and quantize_rgb is not None:
                        foreground = quantize_rgb(foreground)
                score = error / max(1, len(patch) * 3 * 255 * 255)
                if directions is not None:
                    local = directions[y][x]
                    angle_error = 0.5 * (
                        1.0 - math.cos(2.0 * (local.angle - entry.orientation))
                    )
                    score += 0.018 * local.coherence * entry.coherence * angle_error
                score += 0.012 * abs(entry.texture - patch_texture)
                if guidance_weight > 0.0:
                    score += guidance_weight * (
                        _DETAIL_GUIDANCE_WEIGHT * _detail_penalty(
                            entry.coverage, entry.coherence, entry.texture
                        )
                        + _FAMILY_GUIDANCE_WEIGHT * _family_penalty(
                            guidance_family, entry.coverage,
                            entry.coherence, entry.texture,
                        )
                    )
                scored.append((score, entry, foreground))
            scored.sort(key=lambda item: item[0])
            best_score = scored[0][0]
            selected = scored[0]
            choices = (
                (priors[y][x] if priors is not None else None),
                (preferred[y][x] if preferred is not None else None),
            )
            for character in choices:
                candidate = next((item for item in scored if item[1].character == character), None)
                if candidate is not None and candidate[0] <= best_score + temporal_tolerance:
                    selected = candidate
                    break
            neighbors = {row[x - 1].character if x else None,
                         output[y - 1][x].character if y else None}
            if selected[1].character in neighbors:
                selected = next((item for item in scored
                                 if item[1].character not in neighbors
                                 and item[0] <= best_score + diversity_tolerance), selected)
            _, entry, foreground = selected
            row.append(replace(
                cells[y][x], character=entry.character,
                red=foreground[0], green=foreground[1], blue=foreground[2],
                background=None,
            ))
        output.append(row)
    return output


def _patch_texture(pixels: Sequence[tuple[int, int, int]], width: int, height: int) -> float:
    luminance = [
        (pixel[0] * _LUMA_WEIGHTS[0] + pixel[1] * _LUMA_WEIGHTS[1] + pixel[2] * _LUMA_WEIGHTS[2]) / 255.0
        for pixel in pixels
    ]
    _angle, _coherence, texture = _measure_mask(luminance, width, height)
    return texture


def _measure_mask(values: Sequence[float], width: int, height: int) -> tuple[float, float, float]:
    xx = yy = xy = edge_energy = 0.0
    for y in range(height):
        for x in range(width):
            left = values[y * width + max(0, x - 1)]
            right = values[y * width + min(width - 1, x + 1)]
            top = values[max(0, y - 1) * width + x]
            bottom = values[min(height - 1, y + 1) * width + x]
            gx = (right - left) * 0.5
            gy = (bottom - top) * 0.5
            xx += gx * gx
            yy += gy * gy
            xy += gx * gy
            edge_energy += abs(gx) + abs(gy)
    trace = xx + yy
    if trace < 1e-8:
        return 0.0, 0.0, edge_energy / max(1, width * height * 2)
    orientation = (0.5 * math.atan2(-2.0 * xy, -(xx - yy))) % math.pi
    coherence = min(1.0, math.hypot(xx - yy, 2.0 * xy) / trace)
    return orientation, coherence, edge_energy / max(1, width * height * 2)


__all__ = [
    "GlyphAtlas", "GlyphAtlasEntry", "MATCHER_ALGORITHM_VERSION",
    "PRINTABLE_ASCII", "calibrate_glyph_atlas", "match_image_cells",
]
