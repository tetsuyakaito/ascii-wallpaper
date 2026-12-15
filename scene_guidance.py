"""Validated semantic hints that can steer, but never replace, ASCII rendering.

Guidance masks use normalized source-image coordinates.  Rasterized maps are
bounded to the output cell grid and contain only renderer-facing priorities;
model labels and text are retained as metadata rather than executable input.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Literal, Mapping

from PIL import Image, ImageDraw


MAX_REGIONS = 32
MAX_POLYGON_POINTS = 256
MAX_LABEL_LENGTH = 80
GlyphFamily = Literal["auto", "tonal", "directional", "texture", "edge", "simple"]
Layer = Literal["foreground", "midground", "background"]
_FAMILIES = {"auto", "tonal", "directional", "texture", "edge", "simple"}
_LAYERS = {"foreground", "midground", "background"}


@dataclass(frozen=True, slots=True)
class SceneRegion:
    region_id: str
    category: str
    layer: Layer
    polygon: tuple[tuple[float, float], ...]
    importance: float
    detail_priority: float
    suggested_scale: float
    glyph_family: GlyphFamily
    confidence: float


@dataclass(frozen=True, slots=True)
class SceneGuidance:
    """One frame's compact semantic regions, in normalized [0, 1] coordinates."""

    source_size: tuple[int, int]
    regions: tuple[SceneRegion, ...]
    scene_label: str = ""

    def __post_init__(self) -> None:
        width, height = self.source_size
        if any(not isinstance(v, int) or isinstance(v, bool) or v < 1 for v in (width, height)):
            raise ValueError("Guidance source dimensions must be positive integers.")
        if len(self.regions) > MAX_REGIONS:
            raise ValueError(f"Guidance may contain at most {MAX_REGIONS} regions.")
        if not isinstance(self.scene_label, str) or len(self.scene_label) > MAX_LABEL_LENGTH:
            raise ValueError("Scene label must be a short string.")
        identifiers: set[str] = set()
        for region in self.regions:
            if region.region_id in identifiers:
                raise ValueError("Region identifiers must be unique.")
            identifiers.add(region.region_id)
            if region.layer not in _LAYERS or region.glyph_family not in _FAMILIES:
                raise ValueError("Region layer or glyph family is not supported.")
            if not isinstance(region.category, str) or not 1 <= len(region.category) <= MAX_LABEL_LENGTH:
                raise ValueError("Region category must be a short nonempty string.")
            if not 3 <= len(region.polygon) <= MAX_POLYGON_POINTS:
                raise ValueError("Region polygons need 3 to 256 points.")
            for x, y in region.polygon:
                if not math.isfinite(x) or not math.isfinite(y) or not 0 <= x <= 1 or not 0 <= y <= 1:
                    raise ValueError("Polygon coordinates must be finite values from 0 to 1.")
            for value in (region.importance, region.detail_priority, region.confidence):
                if not math.isfinite(value) or not 0 <= value <= 1:
                    raise ValueError("Importance, detail priority, and confidence must be from 0 to 1.")
            if not math.isfinite(region.suggested_scale) or not 0.5 <= region.suggested_scale <= 2.0:
                raise ValueError("Suggested scale must be between 0.5 and 2.0.")


@dataclass(frozen=True, slots=True)
class GuidanceGrid:
    """Cell-sized, overlap-composited hints used by deterministic selection."""

    importance: tuple[tuple[float, ...], ...]
    detail: tuple[tuple[float, ...], ...]
    glyph_family: tuple[tuple[str, ...], ...]

    @property
    def width(self) -> int:
        return len(self.importance[0]) if self.importance else 0

    @property
    def height(self) -> int:
        return len(self.importance)


def parse_guidance(data: Mapping[str, Any], source_size: tuple[int, int]) -> SceneGuidance:
    """Validate provider JSON; coordinates are supplied as integers 0..1000."""
    if not isinstance(data, Mapping):
        raise ValueError("Guidance response must be a JSON object.")
    raw_regions = data.get("regions")
    if not isinstance(raw_regions, list) or len(raw_regions) > MAX_REGIONS:
        raise ValueError("Guidance response has an invalid regions list.")
    regions: list[SceneRegion] = []
    for index, raw in enumerate(raw_regions):
        if not isinstance(raw, Mapping):
            raise ValueError("Every guidance region must be an object.")
        polygon_raw = raw.get("polygon")
        if not isinstance(polygon_raw, list) or not 3 <= len(polygon_raw) <= MAX_POLYGON_POINTS:
            raise ValueError("Every region must contain a bounded polygon.")
        points: list[tuple[float, float]] = []
        for point in polygon_raw:
            if not isinstance(point, list) or len(point) != 2:
                raise ValueError("Polygon points must be [x, y] coordinate pairs.")
            x, y = point
            if any(not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v) or not 0 <= v <= 1000 for v in (x, y)):
                raise ValueError("Provider polygon coordinates must be from 0 to 1000.")
            points.append((float(x) / 1000, float(y) / 1000))
        region_id = raw.get("id", f"region-{index}")
        category = raw.get("category", "object")
        layer = raw.get("layer", "midground")
        family = raw.get("glyph_family", "auto")
        if not isinstance(region_id, str) or not 1 <= len(region_id) <= MAX_LABEL_LENGTH:
            raise ValueError("Region id must be a short nonempty string.")
        regions.append(SceneRegion(
            region_id=region_id,
            category=category,
            layer=layer,
            polygon=tuple(points),
            importance=_bounded_number(raw.get("importance", 0.5), "importance"),
            detail_priority=_bounded_number(raw.get("detail_priority", 0.5), "detail_priority"),
            suggested_scale=_scale_number(raw.get("suggested_scale", 1.0)),
            glyph_family=family,
            confidence=_bounded_number(raw.get("confidence", 0.5), "confidence"),
        ))
    return SceneGuidance(source_size, tuple(regions), data.get("scene_label", ""))


def _bounded_number(value: Any, name: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or not 0 <= value <= 1:
        raise ValueError(f"{name} must be a finite value from 0 to 1.")
    return float(value)


def _scale_number(value: Any) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or not 0.5 <= value <= 2:
        raise ValueError("suggested_scale must be a finite value from 0.5 to 2.")
    return float(value)


def guidance_to_grid(
    guidance: SceneGuidance,
    grid_width: int,
    grid_height: int,
    *,
    confidence_threshold: float = 0.35,
) -> GuidanceGrid:
    """Rasterize soft region masks, preserving overlaps by max priority.

    Four-times cell resolution followed by area downsampling retains useful
    boundaries without allocating a source-resolution semantic mask.
    """
    if any(not isinstance(value, int) or isinstance(value, bool) or value < 1 for value in (grid_width, grid_height)):
        raise ValueError("Guidance grid dimensions must be positive integers.")
    if not math.isfinite(confidence_threshold) or not 0 <= confidence_threshold <= 1:
        raise ValueError("Confidence threshold must be between 0 and 1.")
    scale = 4
    size = (grid_width * scale, grid_height * scale)
    importance = [[0.0] * grid_width for _ in range(grid_height)]
    detail = [[0.0] * grid_width for _ in range(grid_height)]
    families = [["auto"] * grid_width for _ in range(grid_height)]
    family_score = [[-1.0] * grid_width for _ in range(grid_height)]
    layer_detail = {"foreground": 1.0, "midground": 0.9, "background": 0.75}
    for region in guidance.regions:
        if region.confidence < confidence_threshold:
            continue
        mask = Image.new("L", size, 0)
        points = [(round(x * (size[0] - 1)), round(y * (size[1] - 1))) for x, y in region.polygon]
        ImageDraw.Draw(mask).polygon(points, fill=255)
        coverage = mask.resize((grid_width, grid_height), Image.Resampling.BOX)
        values = list(coverage.get_flattened_data())
        scale_hint = min(1.0, 1.0 / region.suggested_scale)
        priority = region.importance * region.confidence
        detail_value = (
            region.detail_priority * priority * scale_hint * layer_detail[region.layer]
        )
        for index, alpha in enumerate(values):
            if alpha == 0:
                continue
            y, x = divmod(index, grid_width)
            weight = alpha / 255.0
            importance[y][x] = max(importance[y][x], priority * weight)
            blended_detail = detail_value * weight
            if blended_detail > detail[y][x]:
                detail[y][x] = blended_detail
            if blended_detail > family_score[y][x]:
                family_score[y][x] = blended_detail
                families[y][x] = region.glyph_family
    return GuidanceGrid(
        tuple(tuple(row) for row in importance),
        tuple(tuple(row) for row in detail),
        tuple(tuple(row) for row in families),
    )


def warp_guidance_grid(
    grid: GuidanceGrid,
    flow: Any,
    flow_backend: tuple[Any, Any],
) -> GuidanceGrid:
    """Warp a previous cell map with an already-computed current-to-previous flow."""
    cv2, np = flow_backend
    height, width = grid.height, grid.width
    if not width or not height:
        return grid
    flow_height, flow_width = flow.shape[:2]
    map_x = np.empty((height, width), dtype=np.float32)
    map_y = np.empty((height, width), dtype=np.float32)
    for y in range(height):
        fy = min(flow_height - 1, round((y + 0.5) * flow_height / height - 0.5))
        for x in range(width):
            fx = min(flow_width - 1, round((x + 0.5) * flow_width / width - 0.5))
            dx, dy = flow[fy, fx]
            map_x[y, x] = min(width - 1, max(0, x + float(dx) * width / flow_width))
            map_y[y, x] = min(height - 1, max(0, y + float(dy) * height / flow_height))
    importance = cv2.remap(np.asarray(grid.importance, dtype=np.float32), map_x, map_y, cv2.INTER_LINEAR)
    detail = cv2.remap(np.asarray(grid.detail, dtype=np.float32), map_x, map_y, cv2.INTER_LINEAR)
    nearest_x = np.clip(np.rint(map_x).astype(np.int32), 0, width - 1)
    nearest_y = np.clip(np.rint(map_y).astype(np.int32), 0, height - 1)
    family_source = np.asarray(grid.glyph_family, dtype=object)
    family = tuple(tuple(str(family_source[nearest_y[y, x], nearest_x[y, x]]) for x in range(width)) for y in range(height))
    return GuidanceGrid(
        tuple(tuple(float(v) for v in row) for row in importance),
        tuple(tuple(float(v) for v in row) for row in detail),
        family,
    )


__all__ = [
    "GlyphFamily", "GuidanceGrid", "Layer", "SceneGuidance", "SceneRegion",
    "guidance_to_grid", "parse_guidance", "warp_guidance_grid",
]
