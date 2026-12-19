"""Font-calibrated ASCII glyph atlases and per-cell pixel reconstruction.

The wallpaper path opts into this module. Existing converter and preview calls
continue to use their brightness-mapped character palette unless an atlas is
explicitly supplied.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math
import time
from typing import Any, Callable, Sequence

from PIL import Image, ImageFilter

import converter
from render_presets import (
    RenderPreset,
    braille_alpha_mask,
    enhance_image,
    is_braille_character,
)
from scene_guidance import GuidanceGrid


PRINTABLE_ASCII = "".join(chr(codepoint) for codepoint in range(32, 127))
_LUMA_WEIGHTS = (0.299, 0.587, 0.114)
# Bumped whenever matcher output changes so pre-rendered caches cannot reuse
# pixels produced by an older scoring model.
MATCHER_ALGORITHM_VERSION = "font-atlas-pixel-and-direction-v4"
_DETAIL_GUIDANCE_WEIGHT = 0.03
_FAMILY_GUIDANCE_WEIGHT = 0.05
_GUIDANCE_FAMILIES = ("directional", "texture", "edge", "simple", "tonal")
# 3x3 median over the cell-mean grid for the robust per-cell background
# estimate. Median (rather than a wide blur) borrows the dominant surrounding
# sky/body color without pulling neighbouring cells into flat regions.
_BACKGROUND_MEDIAN_SIZE = 3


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
    each glyph. Braille patterns are synthesized from Unicode dot geometry
    rather than the font, so a font that lacks Braille coverage still yields
    up to 256 distinct dot masks. Unsupported characters and exact duplicate
    masks are omitted; a blank space remains a valid candidate.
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
    charset_order = {character: index for index, character in enumerate(charset)}
    metrics = getattr(font, "metrics", None)
    for character in charset:
        if is_braille_character(character):
            # Braille is synthesized from Unicode dot geometry: many terminal
            # fonts expose the codepoints but rasterize one missing-glyph mask
            # for all 256 patterns, which would collapse detail to a single
            # duplicate candidate.
            rendered_size = (cell_width, cell_height)
            glyph_alpha = braille_alpha_mask(character, cell_width, cell_height)
        else:
            if callable(metrics):
                try:
                    character_metrics = metrics(character)
                except (TypeError, ValueError):
                    continue
                if character_metrics is None or not character_metrics or any(
                    item is None for item in character_metrics
                ):
                    continue

            try:
                surface = font.render(character, antialias, (255, 255, 255))
            except Exception:
                # Some backends raise for glyphs the selected font cannot map.
                if character == " ":
                    raise
                continue
            original_width, original_height = surface.get_size()
            if original_width < 1 or original_height < 1:
                if character != " ":
                    continue
                rendered_size = (1, 1)
                glyph_alpha = bytes(cell_width * cell_height)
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
    entries.sort(key=lambda entry: (-entry.coverage, charset_order[entry.character]))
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


def _estimate_background_grid(
    target: Image.Image,
    width: int,
    height: int,
    median_size: int = _BACKGROUND_MEDIAN_SIZE,
) -> Image.Image:
    """Estimate one user-visible background RGB per output cell.

    Box-downsampling first keeps each background a real image color (no
    synthetic midtones). A median over the cell means then approximates the
    dominant surrounding sky/body for cells crossed by silhouette or hair
    edges, so the glyph foreground can encode the local shape instead of
    averaging both sides into the cell background. The window is preset
    controlled: a wider window keeps small bright/dark features (hair spikes,
    rocks) as foreground glyphs instead of absorbing them into their own
    background, while a flat region still resolves to its exact own color.
    """
    if (
        not isinstance(median_size, int)
        or isinstance(median_size, bool)
        or median_size < 1
        or median_size % 2 == 0
    ):
        raise ValueError("Background median size must be a positive odd integer.")
    cell_means = target.resize((width, height), Image.Resampling.BOX)
    return cell_means.filter(ImageFilter.MedianFilter(median_size))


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
    preset: RenderPreset | None = None,
    background_fill: bool | None = None,
) -> tuple[list[list[converter.RenderedCell]], float]:
    """Match each source cell against actual glyph masks and solve its ink RGB.

    Every candidate is compared from its measured font raster at half-cell
    resolution to reduce full-HD per-frame work; the selected foreground RGB
    is then fitted against the full-resolution cell pixels. Scores combine
    normalized RGB error, local direction, and edge texture. Pixel error is
    dominant. Near-ties may use a deterministic neighbour tie-break;
    flow-selected prior glyphs survive only while their score stays close to
    the current best.

    ``preset`` opts into tone/local-contrast enhancement and per-cell
    background fill. Filled cells carry a real source-derived background RGB,
    so flat bright regions can select a blank glyph instead of the densest
    available glyph. With fill disabled the legacy fixed background is kept
    and a luminance-aware coverage penalty prevents every dark cell from
    collapsing onto the densest glyph. Omitting both keywords preserves the
    legacy transparent-background behavior.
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
    if preset is not None and not isinstance(preset, RenderPreset):
        raise ValueError("Render preset must be a RenderPreset or None.")
    if background_fill is not None and not isinstance(background_fill, bool):
        raise ValueError("Background fill must be a boolean or None.")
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
    if preset is not None:
        target = enhance_image(target, preset)

    # Explicit keyword overrides win; otherwise the preset decides. Monochrome
    # rendering draws one fixed foreground and ignores cell backgrounds, so it
    # keeps the legacy fixed background path.
    legacy = preset is None and background_fill is None
    paint_background = False
    assist_background = False
    if legacy:
        coverage_tiebreak = 0.0
        density_penalty = 0.0
        detail_weight = 1.0
    elif preset is not None:
        # Score glyphs against the same background the renderer will paint.
        # An unpainted local estimate can wrongly make a blank glyph look exact.
        paint_background = (
            preset.background_fill if background_fill is None else background_fill
        )
        assist_background = paint_background
        coverage_tiebreak = preset.coverage_tiebreak
        density_penalty = 0.0
        detail_weight = preset.detail_weight
    else:
        paint_background = bool(background_fill)
        assist_background = paint_background
        coverage_tiebreak = 0.0005 if assist_background else 0.0
        density_penalty = 0.0 if assist_background else 0.02
        detail_weight = 1.0
    if color_mode == "monochrome":
        paint_background = False
        assist_background = False
        coverage_tiebreak = 0.0
        if not legacy:
            density_penalty = preset.density_penalty if preset is not None else 0.02

    background_median = (
        preset.background_median if preset is not None else _BACKGROUND_MEDIAN_SIZE
    )
    started = time.perf_counter()
    background_image = (
        _estimate_background_grid(target, width, height, background_median)
        if assist_background else None
    )
    matcher_options = dict(
        fill_background=assist_background,
        paint_background=paint_background,
        background_image=background_image,
        coverage_tiebreak=coverage_tiebreak,
        density_penalty=density_penalty,
        detail_weight=detail_weight,
    )
    try:
        import numpy as np
    except ImportError:
        result = _match_without_numpy(
            target, cells, atlas, background_color, color_mode, monochrome_color,
            quantize_rgb, directions, preferred_characters, prior_characters,
            diversity_tolerance, temporal_tolerance, guidance_grid,
            **matcher_options,
        )
    else:
        numpy_timing: dict[str, float] = {}
        result = _match_with_numpy(
            target, cells, atlas, np, background_color, color_mode,
            monochrome_color, quantize_rgb, directions,
            preferred_characters, prior_characters,
            diversity_tolerance, temporal_tolerance, numpy_timing, guidance_grid,
            **matcher_options,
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
    *,
    fill_background: bool = False,
    paint_background: bool = True,
    background_image: Image.Image | None = None,
    coverage_tiebreak: float = 0.0,
    density_penalty: float = 0.0,
    detail_weight: float = 1.0,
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
        masks_full, _masks, masks_transposed, denominators, full_denominators,
        glyph_angles, glyph_coherence, glyph_texture, glyph_coverage,
    ) = _cached_numpy_atlas_arrays(atlas, metric_width, metric_height)
    glyph_count = len(entries)
    background_array = np.asarray(background, dtype=np.float32)
    if fill_background:
        if background_image is None:
            raise ValueError("Background fill requires an estimated background grid.")
        background_grid = np.asarray(background_image, dtype=np.float32)
    else:
        background_grid = None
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
    luma_weights = np.asarray(_LUMA_WEIGHTS, dtype=np.float32)
    # A zero-energy probe has a zero dot at every cell: use 1 as its
    # divisor instead of allocating a masked divide output on every row.
    # For atlas bytes the smallest nonzero alpha squared is (1/255)^2,
    # well above the denominator threshold.
    safe_denominators = np.where(denominators > 1e-8, denominators, 1.0)
    blank_index = entry_indices.get(" ")
    blank_cell = converter.RenderedCell(" ", *background)
    # A cell whose metric pixels exactly equal its fixed canvas has zero
    # RGB error for every glyph: no ink can improve it. The blank is the
    # unique best match only if other masks have a positive texture cost
    # and no external guidance/density preference can change the result.
    can_skip_blank = (
        color_mode == "truecolor" and background == (0, 0, 0)
        and not fill_background and not paint_background and guidance_grid is None and density_penalty == 0.0 and coverage_tiebreak >= 0.0
        and blank_index is not None and denominators[blank_index] == 0.0
        and full_denominators[blank_index] == 0.0
        and glyph_texture[blank_index] == 0.0 and glyph_coherence[blank_index] == 0.0
        and glyph_coverage[blank_index] == 0.0
        # A conservative gap also makes float approximations of cosine
        # irrelevant to the unique blank winner.
        and np.all(np.delete(glyph_texture, blank_index) >= 1e-5)
        and np.all(np.abs(glyph_angles) <= math.pi * 2) and np.isfinite(glyph_texture).all()
        and np.all((glyph_coherence >= 0) & (glyph_coherence <= 1))
        and np.all((glyph_coverage >= 0) & (glyph_coverage <= 1))
    )
    metric_pixels = np.asarray(metric_target)
    full_pixels = None
    for y in range(height):
        strip = metric_pixels[y * metric_height:(y + 1) * metric_height]
        patches = strip.astype(np.float32).reshape(
            metric_height, width, metric_width, 3
        ).transpose(1, 0, 2, 3).reshape(width, pixel_count, 3)
        if background_grid is not None:
            row_background = background_grid[y]
        else:
            row_background = np.broadcast_to(background_array, (width, 3))
        difference = patches - row_background[:, None, :]
        direction_angles = direction_confidence = None
        if directions is not None:
            direction_angles = np.asarray(
                [float(cell.angle) for cell in directions[y]], dtype=np.float32
            )
            direction_confidence = np.asarray(
                [float(cell.coherence) for cell in directions[y]], dtype=np.float32
            )
        score_background = row_background
        scored_columns = None
        if can_skip_blank and (
            direction_angles is None or (
                np.isfinite(direction_angles).all() and np.isfinite(direction_confidence).all()
                and np.all(np.abs(direction_angles) <= math.pi * 2)
                and np.all((direction_confidence >= 0) & (direction_confidence <= 1))
            )
        ):
            active = np.any(difference != 0, axis=(1, 2))
            if not active.any():
                output.append([blank_cell] * width)
                continue
            if not active.all():
                scored_columns = np.flatnonzero(active)
        # Keep the same full-row multiplication shape on partly blank rows.
        # Different shapes can route to different BLAS kernels and round a
        # close glyph tie differently. The expensive scores and ink fitting
        # below still skip the proven blank cells.
        dot = (
            difference.transpose(0, 2, 1).reshape(width * 3, pixel_count)
            @ masks_transposed
        ).reshape(width, 3, glyph_count).transpose(0, 2, 1)
        luma = patches @ luma_weights
        if scored_columns is not None:
            dot = dot[scored_columns]
            difference = difference[scored_columns]
            luma = luma[scored_columns]
            score_background = row_background[scored_columns]
            if direction_angles is not None:
                direction_angles = direction_angles[scored_columns]
                direction_confidence = direction_confidence[scored_columns]
        score_width = len(difference)
        squared_difference = (difference * difference).sum(axis=(1, 2))

        if color_mode == "monochrome":
            mono_adjustment = np.asarray(monochrome, dtype=np.float32)[None, :] - score_background
            scores = (
                squared_difference[:, None]
                - 2.0 * np.einsum("ngc,nc->ng", dot, mono_adjustment)
                + denominators[None, :]
                * np.einsum("nc,nc->n", mono_adjustment, mono_adjustment)[:, None]
            )
        else:
            fitted = dot / safe_denominators[None, :, None]
            np.clip(
                fitted, -score_background[:, None, :],
                255.0 - score_background[:, None, :], out=fitted,
            )
            scores = (
                squared_difference[:, None]
                - 2.0 * np.einsum("ngc,ngc->ng", dot, fitted)
                + denominators[None, :] * np.einsum("ngc,ngc->ng", fitted, fitted)
            )

        cell_luma = np.mean(luma, axis=1) / 255.0
        luma = luma.reshape(score_width, metric_height, metric_width)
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
        if coverage_tiebreak > 0.0:
            # Filled backgrounds already reproduce flat cells exactly; this
            # tiny cost resolves those ties toward the sparsest (blank) glyph.
            scores += coverage_tiebreak * glyph_coverage[None, :]
        if density_penalty > 0.0:
            # Glyph-only mode: ink is painted on the configured background.
            # Keep the chosen coverage near the cell's luminance so bright
            # cells use dense blocks/Braille and dark cells use sparse glyphs;
            # without this constraint the free foreground fit prefers noisy
            # dense shapes (vertical block stripes) in flat regions.
            target_coverage = np.clip(cell_luma, 0.0, 1.0)
            scores += density_penalty * np.abs(
                glyph_coverage[None, :] - target_coverage[:, None]
            )
        scores += 0.025 * coherence[:, None] * glyph_coherence[None, :] * angle_error
        scores += 0.012 * np.abs(target_texture[:, None] - glyph_texture[None, :])
        if direction_angles is not None:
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
                (_DETAIL_GUIDANCE_WEIGHT * detail_weight * weights)[:, None]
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
                (_FAMILY_GUIDANCE_WEIGHT * detail_weight * weights)[:, None]
                * family_penalty_rows
            )

        # The initial minima are independent. Find them in one NumPy call;
        # preserve the original left-to-right tie-breaks below.
        winning_indices = scores.argmin(axis=1).tolist()
        if scored_columns is None:
            positions = range(width)
        else:
            positions = [-1] * width
            for score_index, column in enumerate(scored_columns.tolist()):
                positions[column] = score_index
        selected_indices: list[int] = []
        previous_character = None
        for x, position in enumerate(positions):
            best_index = blank_index if position == -1 else winning_indices[position]
            selected_index = best_index

            # A blank winner may not be replaced by a neighbor or prior.
            if entries[best_index].character == " ":
                selected_indices.append(selected_index)
                previous_character = " "
                continue
            row_scores = scores[position]
            best_score = float(row_scores[best_index])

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
            final_indices = np.asarray(selected_indices)
            fitted_denominators = full_denominators[final_indices]
            ink_columns = np.flatnonzero(fitted_denominators > 1e-8)
            if len(ink_columns):
                if full_pixels is None:
                    full_pixels = np.asarray(target)
                full_strip = full_pixels[y * cell_height:(y + 1) * cell_height]
                full_patches = full_strip.reshape(
                    cell_height, width, cell_width, 3
                ).transpose(1, 0, 2, 3)
                selected_masks = masks_full[final_indices[ink_columns]]
                full_background = row_background[ink_columns]
                full_difference = (
                    full_patches[ink_columns].reshape(-1, full_pixel_count, 3)
                    - full_background[:, None, :]
                )
                full_dot = (
                    full_difference * selected_masks[:, :, None]
                ).sum(axis=1)
                fitted_adjustments = (
                    full_dot.astype(np.float64)
                    / fitted_denominators[ink_columns, None].astype(np.float64)
                )
                fitted = np.rint(
                    np.clip(full_background + fitted_adjustments, 0.0, 255.0)
                ).astype(np.uint8)
                fitted_colors = row_background.astype(np.uint8)
                fitted_colors[ink_columns] = fitted
                fitted_colors = fitted_colors.tolist()
            else:
                fitted_colors = row_background.astype(np.uint8).tolist()
            color_reconstruction_seconds += time.perf_counter() - color_started

        row_output: list[converter.RenderedCell] = []
        for x, selected_index in enumerate(selected_indices):
            entry = entries[selected_index]
            if fitted_colors is None:
                foreground = monochrome
            else:
                fitted_color = tuple(fitted_colors[x])
                foreground = (
                    quantize_rgb(fitted_color)
                    if color_mode == "256color" and quantize_rgb is not None
                    else fitted_color
                )
            cell_background = (
                tuple(int(channel) for channel in row_background[x])
                if paint_background else None
            )
            row_output.append(converter.RenderedCell(
                entry.character, foreground[0], foreground[1], foreground[2],
                cell_background,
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
    masks_transposed = np.ascontiguousarray(masks.T)
    denominators = (masks * masks).sum(axis=1)
    full_denominators = (masks_full * masks_full).sum(axis=1)
    glyph_angles = np.asarray([entry.orientation for entry in atlas.entries], dtype=np.float32)
    glyph_coherence = np.asarray([entry.coherence for entry in atlas.entries], dtype=np.float32)
    glyph_texture = np.asarray([entry.texture for entry in atlas.entries], dtype=np.float32)
    glyph_coverage = np.asarray([entry.coverage for entry in atlas.entries], dtype=np.float32)
    for array in (
        masks_full, masks, masks_transposed, denominators, full_denominators,
        glyph_angles, glyph_coherence, glyph_texture, glyph_coverage,
    ):
        array.setflags(write=False)
    return (
        masks_full, masks, masks_transposed, denominators, full_denominators,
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
    *,
    fill_background: bool = False,
    paint_background: bool = True,
    background_image: Image.Image | None = None,
    coverage_tiebreak: float = 0.0,
    density_penalty: float = 0.0,
    detail_weight: float = 1.0,
) -> list[list[converter.RenderedCell]]:
    """Dependency-free correctness fallback; NumPy is recommended for 1080p."""
    width, height = len(cells[0]), len(cells)
    cell_width, cell_height = atlas.cell_size
    if fill_background and background_image is None:
        raise ValueError("Background fill requires an estimated background grid.")
    output: list[list[converter.RenderedCell]] = []
    patch_denominator = max(1, cell_width * cell_height * 3 * 255 * 255)
    for y in range(height):
        row: list[converter.RenderedCell] = []
        for x in range(width):
            patch = list(target.crop((
                x * cell_width, y * cell_height,
                (x + 1) * cell_width, (y + 1) * cell_height,
            )).get_flattened_data())
            lumas = [
                (pixel[0] * _LUMA_WEIGHTS[0] + pixel[1] * _LUMA_WEIGHTS[1]
                 + pixel[2] * _LUMA_WEIGHTS[2]) / 255.0
                for pixel in patch
            ]
            _angle, _coherence, patch_texture = _measure_mask(
                lumas, cell_width, cell_height
            )
            cell_luma = sum(lumas) / len(lumas)
            cell_background = (
                tuple(int(channel) for channel in background_image.getpixel((x, y)))
                if fill_background else background
            )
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
                        delta = pixel[channel] - cell_background[channel]
                        dot[channel] += alpha * delta
                        squared += delta * delta
                if color_mode == "monochrome":
                    adjustment = [
                        monochrome[c] - cell_background[c] for c in range(3)
                    ]
                    error = (
                        squared
                        - 2 * sum(dot[c] * adjustment[c] for c in range(3))
                        + denominator * sum(v * v for v in adjustment)
                    )
                    foreground = monochrome
                else:
                    if denominator > 1e-8:
                        adjustment = [
                            max(-cell_background[c],
                                min(255 - cell_background[c], dot[c] / denominator))
                            for c in range(3)
                        ]
                    else:
                        adjustment = [0.0, 0.0, 0.0]
                    error = (
                        squared
                        - 2 * sum(dot[c] * adjustment[c] for c in range(3))
                        + denominator * sum(v * v for v in adjustment)
                    )
                    foreground = tuple(
                        max(0, min(255, round(cell_background[c] + adjustment[c])))
                        for c in range(3)
                    )
                    if color_mode == "256color" and quantize_rgb is not None:
                        foreground = quantize_rgb(foreground)
                score = error / patch_denominator
                if coverage_tiebreak > 0.0:
                    score += coverage_tiebreak * entry.coverage
                if density_penalty > 0.0:
                    score += (
                        density_penalty
                        * (1.0 - max(0.0, min(1.0, cell_luma)))
                        * entry.coverage
                    )
                if directions is not None:
                    local = directions[y][x]
                    angle_error = 0.5 * (
                        1.0 - math.cos(2.0 * (local.angle - entry.orientation))
                    )
                    score += 0.018 * local.coherence * entry.coherence * angle_error
                score += 0.012 * abs(entry.texture - patch_texture)
                if guidance_weight > 0.0:
                    score += guidance_weight * detail_weight * (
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
            # Preserve clean blank cells in filled flat regions.
            if selected[1].character != " ":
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
            row.append(converter.RenderedCell(
                entry.character, foreground[0], foreground[1], foreground[2],
                cell_background if paint_background else None,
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
