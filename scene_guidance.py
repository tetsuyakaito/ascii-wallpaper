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


def _is_finite_number(value: Any) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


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

    def __post_init__(self) -> None:
        if not isinstance(self.region_id, str) or not 1 <= len(self.region_id) <= MAX_LABEL_LENGTH:
            raise ValueError("Region id must be a short nonempty string.")
        if not isinstance(self.category, str) or not 1 <= len(self.category) <= MAX_LABEL_LENGTH:
            raise ValueError("Region category must be a short nonempty string.")
        if not isinstance(self.layer, str) or self.layer not in _LAYERS:
            raise ValueError("Region layer is not supported.")
        if not isinstance(self.glyph_family, str) or self.glyph_family not in _FAMILIES:
            raise ValueError("Region glyph family is not supported.")
        if not isinstance(self.polygon, (tuple, list)) or not (
            3 <= len(self.polygon) <= MAX_POLYGON_POINTS
        ):
            raise ValueError("Region polygons need 3 to 256 points.")
        for point in self.polygon:
            if not isinstance(point, (tuple, list)) or len(point) != 2:
                raise ValueError("Polygon points must be coordinate pairs.")
            x, y = point
            if (
                not _is_finite_number(x)
                or not _is_finite_number(y)
                or not 0 <= x <= 1
                or not 0 <= y <= 1
            ):
                raise ValueError("Polygon coordinates must be finite values from 0 to 1.")
        for name, value in (
            ("Importance", self.importance),
            ("Detail priority", self.detail_priority),
            ("Confidence", self.confidence),
        ):
            if not _is_finite_number(value) or not 0 <= value <= 1:
                raise ValueError(
                    f"{name} must be a finite number from 0 to 1."
                )
        if not _is_finite_number(self.suggested_scale) or not 0.5 <= self.suggested_scale <= 2.0:
            raise ValueError("Suggested scale must be between 0.5 and 2.0.")


@dataclass(frozen=True, slots=True)
class SceneGuidance:
    """One frame's compact semantic regions, in normalized [0, 1] coordinates."""

    source_size: tuple[int, int]
    regions: tuple[SceneRegion, ...]
    scene_label: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.source_size, (tuple, list)) or len(self.source_size) != 2:
            raise ValueError("Guidance source dimensions must be two positive integers.")
        width, height = self.source_size
        if any(
            not isinstance(v, int) or isinstance(v, bool) or v < 1
            for v in (width, height)
        ):
            raise ValueError("Guidance source dimensions must be positive integers.")
        if not isinstance(self.regions, (tuple, list)):
            raise ValueError("Guidance regions must be a sequence of SceneRegion values.")
        if len(self.regions) > MAX_REGIONS:
            raise ValueError(f"Guidance may contain at most {MAX_REGIONS} regions.")
        if not isinstance(self.scene_label, str) or len(self.scene_label) > MAX_LABEL_LENGTH:
            raise ValueError("Scene label must be a short string.")
        identifiers: set[str] = set()
        for region in self.regions:
            if not isinstance(region, SceneRegion):
                raise ValueError("Guidance regions must contain SceneRegion values.")
            if region.region_id in identifiers:
                raise ValueError("Region identifiers must be unique.")
            identifiers.add(region.region_id)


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
            if any(
                not _is_finite_number(v) or not 0 <= v <= 1000
                for v in (x, y)
            ):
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
    if not _is_finite_number(value) or not 0 <= value <= 1:
        raise ValueError(f"{name} must be a finite value from 0 to 1.")
    return float(value)


def _scale_number(value: Any) -> float:
    if not _is_finite_number(value) or not 0.5 <= value <= 2:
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
    if (
        not _is_finite_number(confidence_threshold)
        or not 0 <= confidence_threshold <= 1
    ):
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
        bbox = coverage.getbbox()
        if bbox is None:
            continue
        left, top, right, bottom = bbox
        values = coverage.tobytes()
        # A finer suggested scale (< 1) increases detail emphasis; a coarser
        # hint (> 1) decreases it, centered on the neutral scale of 1.
        scale_hint = 1.0 / region.suggested_scale
        priority = region.importance * region.confidence
        detail_value = (
            region.detail_priority * priority * scale_hint * layer_detail[region.layer]
        )
        for y in range(top, bottom):
            offset = y * grid_width
            importance_row = importance[y]
            detail_row = detail[y]
            families_row = families[y]
            family_score_row = family_score[y]
            for x in range(left, right):
                alpha = values[offset + x]
                if alpha == 0:
                    continue
                weight = alpha / 255.0
                priority_value = priority * weight
                if priority_value > importance_row[x]:
                    importance_row[x] = priority_value
                blended_detail = detail_value * weight
                if blended_detail > detail_row[x]:
                    detail_row[x] = blended_detail
                if blended_detail > family_score_row[x]:
                    family_score_row[x] = blended_detail
                    families_row[x] = region.glyph_family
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
    flow_array = np.asarray(flow, dtype=np.float32)
    flow_height, flow_width = flow_array.shape[:2]
    y_coordinates = np.arange(height, dtype=np.float64)
    x_coordinates = np.arange(width, dtype=np.float64)
    flow_y = np.clip(
        np.rint((y_coordinates + 0.5) * flow_height / height - 0.5),
        0,
        flow_height - 1,
    ).astype(np.intp)
    flow_x = np.clip(
        np.rint((x_coordinates + 0.5) * flow_width / width - 0.5),
        0,
        flow_width - 1,
    ).astype(np.intp)
    sampled_flow = flow_array[flow_y[:, None], flow_x[None, :]]
    dx = sampled_flow[..., 0].astype(np.float64)
    dy = sampled_flow[..., 1].astype(np.float64)
    map_x = np.clip(
        x_coordinates[None, :] + dx * width / flow_width, 0, width - 1
    ).astype(np.float32)
    map_y = np.clip(
        y_coordinates[:, None] + dy * height / flow_height, 0, height - 1
    ).astype(np.float32)
    importance = cv2.remap(np.asarray(grid.importance, dtype=np.float32), map_x, map_y, cv2.INTER_LINEAR)
    detail = cv2.remap(np.asarray(grid.detail, dtype=np.float32), map_x, map_y, cv2.INTER_LINEAR)
    nearest_x = np.clip(np.rint(map_x).astype(np.int32), 0, width - 1)
    nearest_y = np.clip(np.rint(map_y).astype(np.int32), 0, height - 1)
    family_source = np.asarray(grid.glyph_family, dtype=object)
    family_rows = family_source[nearest_y, nearest_x].astype(str).tolist()
    family = tuple(tuple(row) for row in family_rows)
    return GuidanceGrid(
        tuple(tuple(float(v) for v in row) for row in importance),
        tuple(tuple(float(v) for v in row) for row in detail),
        family,
    )


__all__ = [
    "GlyphFamily", "GuidanceGrid", "Layer", "SceneGuidance", "SceneRegion",
    "guidance_to_grid", "parse_guidance", "warp_guidance_grid",
]
