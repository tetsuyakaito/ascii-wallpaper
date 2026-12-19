"""Low-resolution direction and optional temporal analysis for video frames.

The image pipeline remains brightness-only. This module is instantiated per
video playback session and can run without OpenCV; optical flow is an optional
stability aid, never a source of image motion.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import math
import time
from typing import Callable, Mapping, Sequence

from PIL import Image, ImageFilter

import converter
from render_presets import RenderPreset
from scene_guidance import GuidanceGrid, SceneGuidance, guidance_to_grid, warp_guidance_grid


VIDEO_DIRECTION_GLYPHS = "-|/\\_="
DEFAULT_ANALYSIS_WIDTH = 320
DEFAULT_ANALYSIS_PIXELS = 96_000


@dataclass(frozen=True, slots=True)
class GlyphProfile:
    character: str
    coverage: float
    orientation: float
    coherence: float


@dataclass(frozen=True, slots=True)
class DirectionCell:
    """Texture direction in image coordinates, modulo pi, with confidence."""

    angle: float
    coherence: float
    energy: float


def _blur_values(values: Sequence[float], size: tuple[int, int], radius: float, scale: float) -> list[float]:
    if scale <= 0:
        return [0.0] * len(values)
    encoded = bytes(max(0, min(255, round(127.5 + value * 127.5 / scale))) for value in values)
    field = Image.frombytes("L", size, encoded).filter(ImageFilter.GaussianBlur(radius))
    return [(value - 127.5) * scale / 127.5 for value in field.get_flattened_data()]


def _texture_direction(mask: Sequence[float], width: int, height: int) -> tuple[float, float]:
    """Measure a glyph's dominant stroke orientation from its rendered ink."""
    xx = yy = xy = 0.0
    for y in range(height):
        for x in range(width):
            left = mask[y * width + max(0, x - 1)]
            right = mask[y * width + min(width - 1, x + 1)]
            top = mask[max(0, y - 1) * width + x]
            bottom = mask[min(height - 1, y + 1) * width + x]
            gx, gy = (right - left) * 0.5, (bottom - top) * 0.5
            xx += gx * gx
            yy += gy * gy
            xy += gx * gy
    trace = xx + yy
    if trace < 1e-8:
        return 0.0, 0.0
    # Stroke tangent is perpendicular to the principal image gradient.
    orientation = (0.5 * math.atan2(-2.0 * xy, -(xx - yy))) % math.pi
    coherence = min(1.0, math.hypot(xx - yy, 2.0 * xy) / trace)
    return orientation, coherence


def calibrate_glyph_profiles(
    font: object,
    charset: str = converter.DEFAULT_CHARSET + VIDEO_DIRECTION_GLYPHS,
    *,
    cell_size: tuple[int, int] | None = None,
    antialias: bool = True,
) -> dict[str, GlyphProfile]:
    """Measure actual font ink coverage and orientation for each candidate."""
    if not isinstance(charset, str) or not charset:
        raise ValueError("Glyph calibration needs a nonempty character set.")
    profiles: dict[str, GlyphProfile] = {}
    for character in dict.fromkeys(charset):
        surface = font.render(character, antialias, (255, 255, 255))
        width, height = surface.get_size()
        if cell_size is not None:
            canvas = Image.new("F", cell_size, 0.0)
            mask = Image.new("F", (width, height))
            # Pygame alpha is the actual antialiased ink coverage.
            mask.putdata([surface.get_at((x, y)).a / 255.0 for y in range(height) for x in range(width)])
            xoff, yoff = (cell_size[0] - width) // 2, (cell_size[1] - height) // 2
            canvas.paste(mask, (xoff, yoff))
            mask_values = list(canvas.get_flattened_data())
            coverage = sum(mask_values) / (cell_size[0] * cell_size[1])
            orient, coherence = _texture_direction(mask_values, *cell_size)
        else:
            mask_values = [surface.get_at((x, y)).a / 255.0 for y in range(height) for x in range(width)]
            coverage = sum(mask_values) / (width * height)
            orient, coherence = _texture_direction(mask_values, width, height)
        profiles[character] = GlyphProfile(character, coverage, orient, coherence)
    return profiles


def analyze_directions(
    image: Image.Image,
    grid_width: int,
    grid_height: int,
    *,
    max_width: int = DEFAULT_ANALYSIS_WIDTH,
    max_pixels: int = DEFAULT_ANALYSIS_PIXELS,
) -> tuple[tuple[tuple[DirectionCell, ...], ...], Image.Image]:
    """Build low-resolution structure-tensor cells without per-frame grading.

    Raw Rec.709 luminance is used. No frame-relative normalization is applied,
    so exposure changes do not rescale the direction map unpredictably.
    """
    if grid_width < 1 or grid_height < 1 or max_width < 8 or max_pixels < 64:
        raise ValueError("Analysis and grid dimensions must be positive and usable.")
    scale = min(
        1.0,
        max_width / image.width,
        math.sqrt(max_pixels / (image.width * image.height)),
    )
    analysis_width = max(8, round(image.width * scale))
    analysis_height = max(8, round(image.height * scale))
    rgb = image.convert("RGB").resize(
        (analysis_width, analysis_height), Image.Resampling.BILINEAR
    )
    backend = _load_flow_backend()
    if backend is not None:
        _, np = backend
        raw = np.asarray(rgb, dtype=np.uint8)
        luminance_bytes = np.rint(
            raw[:, :, 0] * 0.2126 + raw[:, :, 1] * 0.7152 + raw[:, :, 2] * 0.0722
        ).astype(np.uint8)
        gray = Image.fromarray(luminance_bytes)
        return _analyze_directions_vectorized(gray, grid_width, grid_height, backend), gray
    # The dependency-free path uses Pillow's native luma conversion and filters.
    gray = image.convert("L").resize(
        (analysis_width, analysis_height), Image.Resampling.BILINEAR
    )
    luminance_bytes = gray.tobytes()
    luminance = [value / 255.0 for value in luminance_bytes]
    # Light pre-smoothing suppresses compression noise while preserving fine
    # directional texture. Tensor terms are smoothed before cell aggregation.
    fine = [value / 255.0 for value in gray.filter(ImageFilter.GaussianBlur(0.8)).get_flattened_data()]
    jxx = [0.0] * (analysis_width * analysis_height)
    jyy = [0.0] * len(jxx)
    jxy = [0.0] * len(jxx)
    for y in range(1, analysis_height - 1):
        row = y * analysis_width
        for x in range(1, analysis_width - 1):
            index = row + x
            gx = (fine[index + 1] - fine[index - 1]) * 0.5
            gy = (fine[index + analysis_width] - fine[index - analysis_width]) * 0.5
            jxx[index], jyy[index], jxy[index] = gx * gx, gy * gy, gx * gy
    tensor_scale = max(
        max(jxx, default=0.0), max(jyy, default=0.0),
        max((abs(value) for value in jxy), default=0.0),
    )
    smooth_fields = [
        _blur_values(values, gray.size, 1.0, tensor_scale)
        for values in (jxx, jyy, jxy)
    ]
    sums = [[0.0, 0.0, 0.0, 0] for _ in range(grid_width * grid_height)]
    for y in range(analysis_height):
        cell_y = min(grid_height - 1, y * grid_height // analysis_height)
        row = y * analysis_width
        for x in range(analysis_width):
            cell_x = min(grid_width - 1, x * grid_width // analysis_width)
            aggregate = sums[cell_y * grid_width + cell_x]
            index = row + x
            aggregate[0] += smooth_fields[0][index]
            aggregate[1] += smooth_fields[1][index]
            aggregate[2] += smooth_fields[2][index]
            aggregate[3] += 1
    cells: list[tuple[DirectionCell, ...]] = []
    for y in range(grid_height):
        row_cells = []
        for x in range(grid_width):
            xx, yy, xy, count = sums[y * grid_width + x]
            trace = xx + yy
            if trace < max(1, count) * 1e-7:
                row_cells.append(DirectionCell(0.0, 0.0, 0.0))
                continue
            angle = (0.5 * math.atan2(-2.0 * xy, -(xx - yy))) % math.pi
            coherence = min(1.0, math.hypot(xx - yy, 2.0 * xy) / trace)
            row_cells.append(DirectionCell(angle, coherence, trace / max(1, count)))
        cells.append(tuple(row_cells))
    return tuple(cells), gray


def _analyze_directions_vectorized(
    gray: Image.Image,
    grid_width: int,
    grid_height: int,
    backend,
) -> tuple[tuple[DirectionCell, ...], ...]:
    """OpenCV/NumPy implementation of the same coarse structure-tensor math."""
    cv2, np = backend
    luminance = np.asarray(gray, dtype=np.float32) / 255.0
    fine = cv2.GaussianBlur(luminance, (0, 0), 0.8)
    gx = cv2.Sobel(fine, cv2.CV_32F, 1, 0, ksize=3, scale=1 / 8)
    gy = cv2.Sobel(fine, cv2.CV_32F, 0, 1, ksize=3, scale=1 / 8)
    xx = cv2.GaussianBlur(gx * gx, (0, 0), 1.0)
    yy = cv2.GaussianBlur(gy * gy, (0, 0), 1.0)
    xy = cv2.GaussianBlur(gx * gy, (0, 0), 1.0)
    size = (grid_width, grid_height)
    xx = cv2.resize(xx, size, interpolation=cv2.INTER_AREA)
    yy = cv2.resize(yy, size, interpolation=cv2.INTER_AREA)
    xy = cv2.resize(xy, size, interpolation=cv2.INTER_AREA)
    trace = xx + yy
    coherence = np.divide(
        np.hypot(xx - yy, 2 * xy), trace,
        out=np.zeros_like(trace), where=trace > 1e-7,
    )
    angles = np.mod(0.5 * np.arctan2(-2 * xy, -(xx - yy)), math.pi)
    rows = []
    for y in range(grid_height):
        row = []
        for x in range(grid_width):
            energy = float(trace[y, x])
            row.append(
                DirectionCell(
                    float(angles[y, x]) if energy > 1e-7 else 0.0,
                    min(1.0, float(coherence[y, x])) if energy > 1e-7 else 0.0,
                    energy,
                )
            )
        rows.append(tuple(row))
    return tuple(rows)


def _load_flow_backend():
    try:
        import cv2
        import numpy as np
    except ImportError:
        return None
    return cv2, np


class VideoFrameAnalyzer:
    """Convert frames with direction-aware glyphs and optional flow stability."""

    def __init__(
        self,
        *,
        output_width: int,
        char_aspect_ratio: float,
        glyph_profiles: Mapping[str, GlyphProfile] | None = None,
        glyph_coverage: Mapping[str, float] | None = None,
        temporal_stability: bool = True,
        directional_rendering: bool = True,
        color_reconstruction: bool = True,
        glyph_atlas=None,
        background_color: tuple[int, int, int] = (0, 0, 0),
        color_mode: str = "truecolor",
        monochrome_color: tuple[int, int, int] = (230, 230, 230),
        quantize_rgb: Callable[[tuple[int, int, int]], tuple[int, int, int]] | None = None,
        flow_backend=None,
        convert_frame: Callable[..., list[list[converter.RenderedCell]]] = converter.convert_image_to_cells,
        render_preset: RenderPreset | None = None,
    ) -> None:
        self.output_width = output_width
        self.char_aspect_ratio = char_aspect_ratio
        self.glyph_profiles = dict(glyph_profiles or {})
        self._directional_profiles = tuple(
            profile for profile in self.glyph_profiles.values()
            if profile.character in VIDEO_DIRECTION_GLYPHS and profile.coherence >= 0.10
        )
        density_values = [profile.coverage for profile in self.glyph_profiles.values()]
        self._density_high = max(density_values, default=0.0)
        self._density_low = min(density_values, default=0.0)
        self._choice_cache: dict[
            tuple[int, str, int, int, int, str], tuple[str, float, dict[str, float]]
        ] = {}
        self.glyph_coverage = glyph_coverage
        self.temporal_stability = temporal_stability
        self.directional_rendering = directional_rendering
        self.color_reconstruction = color_reconstruction
        self.glyph_atlas = glyph_atlas
        self.background_color = background_color
        self.color_mode = color_mode
        self.monochrome_color = monochrome_color
        self.quantize_rgb = quantize_rgb
        self.render_preset = render_preset
        self.background_fill = (
            render_preset.background_fill if render_preset is not None else None
        )
        self.flow_backend = flow_backend if flow_backend is not None else (
            _load_flow_backend() if temporal_stability else None
        )
        self.convert_frame = convert_frame
        self._previous_gray: Image.Image | None = None
        self._previous_characters: tuple[tuple[str, ...], ...] | None = None
        self._guidance_grid: GuidanceGrid | None = None
        self._last_flow = None
        self.analysis_ms = 0.0
        self.optical_flow_ms = 0.0
        self.conversion_ms = 0.0
        self.glyph_matching_ms = 0.0
        self.color_reconstruction_ms = 0.0
        self.last_scene_cut = False

    def reset(self) -> None:
        self._previous_gray = None
        self._previous_characters = None
        self._guidance_grid = None
        self._last_flow = None
        self.last_scene_cut = False

    def set_guidance(self, guidance: SceneGuidance | None) -> None:
        """Replace the current semantic map after validating its cell dimensions."""
        if guidance is None:
            self._guidance_grid = None
            return
        self._guidance_grid = guidance_to_grid(guidance, self.output_width, max(1, round(
            self.output_width * guidance.source_size[1] / guidance.source_size[0]
            * self.char_aspect_ratio
        )))

    def set_guidance_grid(self, grid: GuidanceGrid | None) -> None:
        """Install an already-rasterized map whose dimensions match this output."""
        if grid is not None and (grid.width != self.output_width or grid.height < 1):
            raise ValueError("Guidance grid width must match the analyzer output width.")
        self._guidance_grid = grid

    def _current_guidance_grid(self, width: int, height: int) -> GuidanceGrid | None:
        """Return the active guidance map only when it matches the cell grid."""
        guidance = self._guidance_grid
        if guidance is not None and (guidance.width != width or guidance.height != height):
            return None
        return guidance

    def _flow_warp(self, current_gray: Image.Image, width: int, height: int):
        self.optical_flow_ms = 0.0
        self._last_flow = None
        if not self.temporal_stability or self.flow_backend is None or self._previous_gray is None:
            return None
        cv2, np = self.flow_backend
        if current_gray.size != self._previous_gray.size:
            self.reset()
            return None
        flow_width = min(192, current_gray.width)
        if flow_width < current_gray.width:
            flow_height = max(8, round(current_gray.height * flow_width / current_gray.width))
            current_gray = current_gray.resize((flow_width, flow_height), Image.Resampling.BILINEAR)
            previous_gray = self._previous_gray.resize((flow_width, flow_height), Image.Resampling.BILINEAR)
        else:
            previous_gray = self._previous_gray
        current = np.asarray(current_gray, dtype=np.uint8)
        previous = np.asarray(previous_gray, dtype=np.uint8)
        difference = np.abs(current.astype(np.int16) - previous.astype(np.int16))
        mean_difference = float(difference.mean())
        current_hist = np.bincount((current.ravel() >> 4), minlength=16).astype(np.float32)
        previous_hist = np.bincount((previous.ravel() >> 4), minlength=16).astype(np.float32)
        histogram_change = float(np.abs(current_hist - previous_hist).sum() / (2 * current.size))
        self.last_scene_cut = mean_difference > 42 and histogram_change > 0.45
        if self.last_scene_cut:
            self._guidance_grid = None
            return None
        started = time.perf_counter()
        # Current-to-previous flow samples the previous glyph at the source
        # location corresponding to each current cell.
        flow = cv2.calcOpticalFlowFarneback(
            current, previous, None, 0.5, 4, 21, 5, 7, 1.5, 0
        )
        self._last_flow = flow
        self.optical_flow_ms = (time.perf_counter() - started) * 1000
        warped: list[list[str | None]] = [[None] * width for _ in range(height)]
        old = self._previous_characters
        assert old is not None
        ah, aw = current.shape
        for y in range(height):
            py = min(ah - 1, round((y + 0.5) * ah / height - 0.5))
            for x in range(width):
                px = min(aw - 1, round((x + 0.5) * aw / width - 0.5))
                dx, dy = flow[py, px]
                if not math.isfinite(float(dx)) or not math.isfinite(float(dy)):
                    continue
                if math.hypot(float(dx), float(dy)) > max(aw, ah) * 0.35:
                    continue
                old_x_px, old_y_px = round(px + float(dx)), round(py + float(dy))
                if not (0 <= old_x_px < aw and 0 <= old_y_px < ah):
                    continue
                if abs(int(current[py, px]) - int(previous[old_y_px, old_x_px])) > 38:
                    continue
                old_x = round((old_x_px + 0.5) * width / aw - 0.5)
                old_y = round((old_y_px + 0.5) * height / ah - 0.5)
                if 0 <= old_x < width and 0 <= old_y < height:
                    warped[y][x] = old[old_y][old_x]
        if self._guidance_grid is not None:
            self._guidance_grid = warp_guidance_grid(
                self._guidance_grid, flow, self.flow_backend
            )
        return warped

    def _choose_character(
        self,
        cell: converter.RenderedCell,
        direction: DirectionCell,
        prior: str | None,
        detail_priority: float | None = None,
        glyph_family: str = "auto",
    ) -> str:
        profiles = self.glyph_profiles
        default = cell.character
        directional = self._directional_profiles
        guided = detail_priority is not None
        detail = 1.0 if detail_priority is None else detail_priority
        if guided and (glyph_family in ("simple", "tonal") or detail < 0.12):
            return default
        minimum_coherence = max(0.08, 0.16 - 0.08 * detail) if guided else 0.16
        if not directional or direction.coherence < minimum_coherence:
            return default
        luma = converter.calculate_luminance((cell.red, cell.green, cell.blue))
        if not profiles or self._density_high - self._density_low <= 1e-8:
            return default
        brightness_bin = min(255, max(0, round(luma)))
        angle_bin = round((direction.angle % math.pi) * 8 / math.pi) % 8
        coherence_bin = min(4, max(0, round(direction.coherence * 4)))
        detail_bin = min(4, max(0, round(detail * 4))) if guided else 4
        detail = detail_bin / 4.0 if guided else 1.0
        family_key = glyph_family if guided else "auto"
        key = (brightness_bin, default, angle_bin, coherence_bin, detail_bin, family_key)
        cached = self._choice_cache.get(key)
        if cached is None:
            target = self._density_high + (
                self._density_low - self._density_high
            ) * (brightness_bin / 255.0)
            scale = self._density_high - self._density_low
            theta = (angle_bin * math.pi / 8) % math.pi
            coherence = coherence_bin / 4.0
            scores = {}
            for character, profile in profiles.items():
                density_error = abs(profile.coverage - target) / scale
                if character in VIDEO_DIRECTION_GLYPHS:
                    angle_error = (1.0 - math.cos(2.0 * (profile.orientation - theta))) * 0.5
                    density_error += 0.55 * coherence * angle_error * (
                        0.5 + 0.5 * detail if guided else 1.0
                    )
                scores[character] = density_error
            chosen = default
            chosen_score = scores.get(default, 1.0)
            for profile in directional:
                candidate_score = scores[profile.character]
                required_gain = (
                    0.025 * (1.25 - 0.75 * detail) if guided else 0.025
                )
                if candidate_score < chosen_score - required_gain:
                    chosen, chosen_score = profile.character, candidate_score
            cached = (chosen, chosen_score, scores)
            if len(self._choice_cache) >= 4096:
                self._choice_cache.pop(next(iter(self._choice_cache)))
            self._choice_cache[key] = cached
        chosen, chosen_score, scores = cached
        if prior in scores and scores[prior] <= chosen_score + 0.035:
            chosen = prior
        return chosen

    def _solve_colors(
        self, cell: converter.RenderedCell, character: str
    ) -> tuple[tuple[int, int, int], tuple[int, int, int] | None]:
        if not self.color_reconstruction:
            return self._solve_colors_values(cell, character)
        started = time.perf_counter()
        try:
            return self._solve_colors_values(cell, character)
        finally:
            self.color_reconstruction_ms += (time.perf_counter() - started) * 1000

    def _solve_colors_values(
        self, cell: converter.RenderedCell, character: str
    ) -> tuple[tuple[int, int, int], tuple[int, int, int] | None]:
        profile = self.glyph_profiles.get(character)
        if not self.color_reconstruction or profile is None:
            return (cell.red, cell.green, cell.blue), None
        coverage = min(0.98, max(0.0, profile.coverage))
        target = (cell.red, cell.green, cell.blue)
        if coverage < 0.01:
            return target, target
        if coverage > 0.97:
            return target, None
        gain = min(1.4, 0.98 / coverage)
        foreground = tuple(max(0, min(255, round(channel * gain))) for channel in target)
        background = tuple(
            max(0, min(255, round((channel - coverage * ink) / (1.0 - coverage))))
            for channel, ink in zip(target, foreground)
        )
        return foreground, background

    def convert(self, image: Image.Image) -> list[list[converter.RenderedCell]]:
        conversion_started = time.perf_counter()
        # When the calibrated matcher is active without directional profile
        # preferences, the full matcher owns final glyph selection and color
        # fitting. Keep the brightness grid for its existing tie preference,
        # but skip a duplicate directional choice/color pass below.
        direct_atlas_match = self.glyph_atlas is not None and not self.glyph_profiles
        if self.glyph_atlas is not None:
            # Seed the first-pass cells from the same calibrated palette the
            # matcher uses, so preferred-glyph tie-breaks cannot bias output
            # back toward ASCII in extended/Braille modes.
            cells = self.convert_frame(
                image,
                output_width=self.output_width,
                char_aspect_ratio=self.char_aspect_ratio,
                charset=self.glyph_atlas.charset,
                glyph_coverage=self.glyph_atlas.coverage,
            )
        else:
            cells = self.convert_frame(
                image,
                output_width=self.output_width,
                char_aspect_ratio=self.char_aspect_ratio,
                glyph_coverage=self.glyph_coverage,
            )
        self.conversion_ms = (time.perf_counter() - conversion_started) * 1000
        self.glyph_matching_ms = 0.0
        self.color_reconstruction_ms = 0.0
        if not self.directional_rendering and self.glyph_atlas is None:
            self.analysis_ms = 0.0
            self.optical_flow_ms = 0.0
            return cells
        width, height = (len(cells[0]), len(cells)) if cells and cells[0] else (0, 0)
        directions = None
        current_gray = None
        warped = None
        guidance: GuidanceGrid | None = None
        if not self.directional_rendering:
            self.analysis_ms = 0.0
            self.optical_flow_ms = 0.0
            output = cells
            guidance = self._current_guidance_grid(width, height)
        else:
            started = time.perf_counter()
            directions, current_gray = analyze_directions(image, width, height)
            self.analysis_ms = (time.perf_counter() - started) * 1000
            warped = self._flow_warp(current_gray, width, height)
            guidance = self._current_guidance_grid(width, height)
            started = time.perf_counter()
            if direct_atlas_match:
                output = cells
            else:
                output: list[list[converter.RenderedCell]] = []
                for y, row in enumerate(cells):
                    rendered_row = []
                    for x, cell in enumerate(row):
                        prior = warped[y][x] if warped is not None else None
                        if guidance is None:
                            character = self._choose_character(cell, directions[y][x], prior)
                        else:
                            character = self._choose_character(
                                cell, directions[y][x], prior,
                                guidance.detail[y][x], guidance.glyph_family[y][x],
                            )
                        foreground, background = self._solve_colors(cell, character)
                        rendered_row.append(replace(
                            cell, character=character, red=foreground[0],
                            green=foreground[1], blue=foreground[2], background=background,
                        ))
                    output.append(rendered_row)
            row_processing_ms = (time.perf_counter() - started) * 1000
            self.analysis_ms += max(0.0, row_processing_ms - self.color_reconstruction_ms)

        if self.glyph_atlas is not None:
            from glyph_matching import match_image_cells

            preferred = [[cell.character for cell in row] for row in output]
            started = time.perf_counter()
            matching_timing: dict[str, float] = {}
            # Preserve the historical matcher call for callers that do not
            # opt into a quality preset; only new preset-aware callers need
            # the enhancement/background-fill keywords.
            preset_options = (
                {
                    "preset": self.render_preset,
                    "background_fill": self.background_fill,
                }
                if self.render_preset is not None else {}
            )
            output, self.glyph_matching_ms = match_image_cells(
                image,
                output,
                self.glyph_atlas,
                background_color=self.background_color,
                color_mode=self.color_mode,
                monochrome_color=self.monochrome_color,
                quantize_rgb=self.quantize_rgb,
                directions=directions,
                preferred_characters=preferred,
                prior_characters=warped,
                guidance_grid=guidance,
                **preset_options,
                timing=matching_timing,
            )
            matching_total_ms = max(
                self.glyph_matching_ms, (time.perf_counter() - started) * 1000
            )
            matcher_color_ms = min(
                matching_total_ms,
                matching_timing.get("color_reconstruction_ms", 0.0),
            )
            self.glyph_matching_ms = max(
                0.0, matching_total_ms - matcher_color_ms
            )
            self.color_reconstruction_ms += matcher_color_ms

        if current_gray is not None:
            self._previous_gray = current_gray
        self._previous_characters = tuple(
            tuple(cell.character for cell in row) for row in output
        )
        return output
