"""Batched directional glyph matching for opt-in sharp video cache builds."""

from __future__ import annotations

import math
from typing import Any

from PIL import Image

from converter import RenderedCell
from glyph_matching import GlyphAtlas, _cached_numpy_atlas_arrays
from render_presets import RenderPreset, enhance_image


_MAX_BATCH_CELLS = 1536
_SHORTLIST_SIZE = 8
_LUMA_WEIGHTS = (0.299, 0.587, 0.114)


def _as_cell_patches(image: Image.Image, grid_width: int, cell_size: tuple[int, int], np: Any):
    """Pack the RGB pixels of one strip into independent glyph cells."""
    cell_width, cell_height = cell_size
    rgb = np.asarray(image, dtype=np.float32)
    rows = rgb.shape[0] // cell_height
    return (
        rgb.reshape(rows, cell_height, grid_width, cell_width, 3)
        .transpose(0, 2, 1, 3, 4)
        .reshape(rows * grid_width, cell_height * cell_width, 3)
    )


def _texture_direction(luma, width: int, height: int, np: Any):
    luminance = luma.reshape(-1, height, width)
    gx, gy = np.zeros_like(luminance), np.zeros_like(luminance)
    gx[:, :, 0] = luminance[:, :, 1] - luminance[:, :, 0]
    gx[:, :, -1] = luminance[:, :, -1] - luminance[:, :, -2]
    gx[:, :, 1:-1] = (luminance[:, :, 2:] - luminance[:, :, :-2]) * 0.5
    gy[:, 0, :] = luminance[:, 1, :] - luminance[:, 0, :]
    gy[:, -1, :] = luminance[:, -1, :] - luminance[:, -2, :]
    gy[:, 1:-1, :] = (luminance[:, 2:, :] - luminance[:, :-2, :]) * 0.5
    xx = np.mean(gx * gx, axis=(1, 2))
    yy = np.mean(gy * gy, axis=(1, 2))
    xy = np.mean(gx * gy, axis=(1, 2))
    trace = xx + yy
    coherence = np.divide(
        np.hypot(xx - yy, 2.0 * xy), trace,
        out=np.zeros_like(trace), where=trace > 1e-8,
    )
    angle = (0.5 * np.arctan2(2.0 * xy, xx - yy) + math.pi / 2.0) % math.pi
    texture = np.minimum(1, np.mean(np.hypot(gx, gy), axis=(1, 2)) / 255.0)
    return angle, coherence, texture


class SharpVideoConverter:
    """Match real stroke masks, quickly shortlisting by their grayscale fit.

    Unlike a per-cell density ramp, the projected luminance compares where
    ink lands. Re-score a bounded set of masks with RGB, local orientation,
    and texture, then fit the selected ink to the full-resolution RGB cell.
    """

    def __init__(
        self,
        grid_size: tuple[int, int],
        atlas: GlyphAtlas,
        preset: RenderPreset | None,
        background: tuple[int, int, int],
        color_mode: str,
        monochrome: tuple[int, int, int],
    ) -> None:
        try:
            import numpy as np
        except ImportError as error:
            raise ValueError(
                "--sharp-build needs NumPy. Run .venv/bin/python -m pip install -r requirements.txt."
            ) from error
        self.np = np
        self.size = grid_size
        self.cell_size = atlas.cell_size
        self.metric_size = tuple(max(2, (size + 1) // 2) for size in self.cell_size)
        self.preset = preset
        self.background = np.asarray(background, dtype=np.float32)
        self.monochrome = (
            np.asarray(monochrome, dtype=np.float32) if color_mode == "monochrome" else None
        )
        self.luma_weights = np.asarray(_LUMA_WEIGHTS, dtype=np.float32)
        self.bg_luma = float(self.luma_weights @ self.background)
        self.mono_delta = self.monochrome - self.background if self.monochrome is not None else None
        self.characters = tuple(entry.character for entry in atlas.entries)
        if " " not in self.characters or len(self.characters) < 2:
            raise ValueError("The selected font has no usable ink glyphs for --sharp-build.")
        self.blank = self.characters.index(" ")
        self.blank_cell = RenderedCell(" ", *background)
        (
            self.full_masks, self.masks, self.masks_transposed, self.energy, self.full_energy,
            self.angles, self.coherence, self.texture, self.coverage,
        ) = _cached_numpy_atlas_arrays(atlas, *self.metric_size)
        self.energy_positive = np.maximum(self.energy, 1e-8)
        self.full_energy_positive = np.maximum(self.full_energy, 1e-8)
        self._prior: Any = None
        self._prior_luma: Any = None

    def _choose(self, patches, previous, previous_luma):
        np = self.np
        metric_width, metric_height = self.metric_size
        difference = patches - self.background
        luma_difference = difference @ self.luma_weights
        mean = luma_difference.mean(axis=1)
        # Uniform black/solid-background cells cannot reveal any ink.
        active = np.any(np.abs(difference) > 2, axis=(1, 2))
        selected = np.full(len(difference), self.blank, dtype=np.intp)
        if not active.any():
            return selected, mean
        differences = difference[active]
        luma = luma_difference[active]
        gray_dot = luma @ self.masks_transposed
        if self.mono_delta is None:
            gray_ink = np.clip(gray_dot / self.energy_positive, -self.bg_luma, 255 - self.bg_luma)
        else:
            gray_ink = float(self.mono_delta @ self.luma_weights)
        gray_score = -2 * gray_dot * gray_ink + self.energy * gray_ink * gray_ink
        shortlist = min(_SHORTLIST_SIZE, len(self.characters))
        candidates = np.argpartition(gray_score, shortlist - 1, axis=1)[:, :shortlist]
        # Include the blank and cast a vote for temporal continuity only if
        # the current scene still fits the prior glyph at that same cell.
        if previous is None:
            old = np.full((len(candidates), 1), self.blank, dtype=np.intp)
        else:
            old = previous[active, None]
        candidates = np.sort(
            np.concatenate((candidates, old, np.full_like(old, self.blank)), axis=1), axis=1
        )
        masks = self.masks[candidates]
        energy = self.energy[candidates]
        dot = np.einsum("nkp,npc->nkc", masks, differences)
        if self.mono_delta is None:
            ink = np.clip(
                dot / np.maximum(1e-8, energy[:, :, None]),
                -self.background, 255 - self.background,
            )
        else:
            ink = np.broadcast_to(self.mono_delta, dot.shape)
        scores = (
            -2.0 * np.einsum("nkc,nkc->nk", dot, ink)
            + energy * np.einsum("nkc,nkc->nk", ink, ink)
        ) / (metric_width * metric_height * 3 * 255 ** 2)
        angle, coherence, texture = _texture_direction(luma, metric_width, metric_height, np)
        angle_error = 0.5 * (1.0 - np.cos(2.0 * (angle[:, None] - self.angles[candidates])))
        scores += 0.025 * coherence[:, None] * self.coherence[candidates] * angle_error
        scores += 0.012 * np.abs(texture[:, None] - self.texture[candidates])
        # Near-identical error has a stable glyph order; a small prior vote
        # cannot override a materially better spatial match.
        if previous is not None:
            steady = np.abs(mean[active] - previous_luma[active]) <= 8
            scores -= 0.0003 * (candidates == old) * steady[:, None]
        pick = scores.argmin(axis=1)
        selected[active] = candidates[np.arange(len(candidates)), pick]
        return selected, mean

    def convert(self, image: Image.Image) -> list[list[RenderedCell]]:
        np = self.np
        grid_width, grid_height = self.size
        cell_width, cell_height = self.cell_size
        metric_width, metric_height = self.metric_size
        if image.mode != "RGB":
            image = image.convert("RGB")
        target = enhance_image(image.resize(
            (grid_width * cell_width, grid_height * cell_height), Image.Resampling.LANCZOS
        ), self.preset)
        metric_target = target.resize(
            (grid_width * metric_width, grid_height * metric_height), Image.Resampling.LANCZOS
        )
        rows_per_batch = max(1, _MAX_BATCH_CELLS // grid_width)
        rows: list[list[RenderedCell]] = []
        prior, prior_luma = [], []
        for first in range(0, grid_height, rows_per_batch):
            stop = min(first + rows_per_batch, grid_height)
            start_index, stop_index = first * grid_width, stop * grid_width
            metric = metric_target.crop((
                0, first * metric_height, metric_target.width, stop * metric_height,
            ))
            patches = _as_cell_patches(metric, grid_width, self.metric_size, np)
            indices, mean = self._choose(
                patches,
                None if self._prior is None else self._prior[start_index:stop_index],
                None if self._prior_luma is None else self._prior_luma[start_index:stop_index],
            )
            prior.append(indices)
            prior_luma.append(mean)
            colors: Any = None
            if self.monochrome is None:
                full = target.crop((0, first * cell_height, target.width, stop * cell_height))
                full_patches = _as_cell_patches(full, grid_width, self.cell_size, np)
                dot = np.einsum("np,npc->nc", self.full_masks[indices], full_patches - self.background)
                colors = np.rint(np.clip(
                    self.background + dot / self.full_energy_positive[indices, None], 0, 255
                )).astype(np.uint8).tolist()
            else:
                mono = tuple(map(int, self.monochrome))
            batch = [
                self.blank_cell if glyph == self.blank else RenderedCell(
                    self.characters[glyph], *(colors[i] if colors is not None else mono),
                )
                for i, glyph in enumerate(indices.tolist())
            ]
            rows.extend(batch[i:i + grid_width] for i in range(0, len(batch), grid_width))
        self._prior = np.concatenate(prior)
        self._prior_luma = np.concatenate(prior_luma)
        return rows
