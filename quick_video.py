"""Low-cost font-calibrated video cells for opt-in quick cache builds."""

from __future__ import annotations

from collections.abc import Sequence

from PIL import Image

from converter import RenderedCell
from glyph_matching import PRINTABLE_ASCII, GlyphAtlas, GlyphAtlasEntry
from render_presets import RenderPreset, enhance_image


class QuickVideoConverter:
    """Sample one RGB color per cell and choose ink by calibrated density.

    The standard matcher examines multiple pixels and stroke directions per
    cell. This approximation deliberately trades that work for simple,
    independently selected text glyphs on the configured solid background.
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
        self.size = grid_size
        self.preset = preset
        self.background = background
        self.black_background = background == (0, 0, 0)
        self.monochrome = monochrome if color_mode == "monochrome" else None
        ink = [
            entry for entry in atlas.entries
            if entry.character != " " and entry.character in PRINTABLE_ASCII
            and entry.coverage > 0
        ]
        if not ink:
            raise ValueError("The selected font has no usable ink glyphs for --quick-build.")
        maximum = max(entry.coverage for entry in ink)
        self._palette = [
            (" ", 0.0) if level <= 3 else self._entry(level, maximum, ink)
            for level in range(256)
        ]
        self._blank = RenderedCell(" ", *background)

    @staticmethod
    def _entry(level: int, maximum: float, ink: Sequence[GlyphAtlasEntry]) -> tuple[str, float]:
        # More contrast from the solid canvas means more ink, not less.
        target = maximum * (level / 255.0) ** 0.66
        entry = min(ink, key=lambda glyph: abs(glyph.coverage - target))
        # Give sparse antialiased ink enough brightness without making all
        # shadows white. Fitted truecolor surfaces remain solid-background.
        return entry.character, min(4.0, 1.0 / entry.coverage)

    def convert(self, image: Image.Image) -> list[list[RenderedCell]]:
        width = self.size[0]
        if image.mode != "RGB":
            image = image.convert("RGB")
        sampled = enhance_image(image.resize(self.size, Image.Resampling.BOX), self.preset)
        r0, g0, b0 = self.background
        rows: list[list[RenderedCell]] = []
        row: list[RenderedCell] = []
        for r, g, b in sampled.get_flattened_data():
            if self.black_background:
                dr, dg, db = r, g, b
                level = (77 * dr + 150 * dg + 29 * db + 128) >> 8
            else:
                dr, dg, db = r - r0, g - g0, b - b0
                level = (77 * abs(dr) + 150 * abs(dg) + 29 * abs(db) + 128) >> 8
            char, gain = self._palette[level]
            if char == " ":
                cell = self._blank
            elif self.monochrome is not None:
                cell = RenderedCell(char, *self.monochrome)
            elif self.black_background:
                cell = RenderedCell(
                    char, min(255, round(dr * gain)), min(255, round(dg * gain)),
                    min(255, round(db * gain)),
                )
            else:
                cell = RenderedCell(
                    char, max(0, min(255, round(r0 + dr * gain))),
                    max(0, min(255, round(g0 + dg * gain))),
                    max(0, min(255, round(b0 + db * gain))),
                )
            row.append(cell)
            if len(row) == width:
                rows.append(row)
                row = []
        return rows
