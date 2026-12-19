"""Focused validation and rasterization tests for scene guidance."""

from __future__ import annotations

import math

import pytest
from PIL import Image

from scene_guidance import (
    GuidanceGrid,
    SceneGuidance,
    SceneRegion,
    guidance_to_grid,
    parse_guidance,
    warp_guidance_grid,
)


def _region(**changes):
    values = {
        "region_id": "subject",
        "category": "person",
        "layer": "foreground",
        "polygon": ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)),
        "importance": 0.8,
        "detail_priority": 0.5,
        "suggested_scale": 1.0,
        "glyph_family": "auto",
        "confidence": 1.0,
    }
    values.update(changes)
    return SceneRegion(**values)


def test_direct_scene_region_and_guidance_validation_rejects_bad_types() -> None:
    valid = _region()
    assert SceneGuidance((64, 32), (valid,), "label").regions == (valid,)

    invalid_regions = [
        dict(region_id=""),
        dict(region_id=123),
        dict(region_id=["unhashable"]),
        dict(category=""),
        dict(category=None),
        dict(layer=["foreground"]),
        dict(layer="unknown"),
        dict(glyph_family={"auto"}),
        dict(glyph_family="random"),
        dict(polygon="abc"),
        dict(polygon=((0.0, 0.0), (1.0, 0.0))),
        dict(polygon=((0.0, 0.0), (1.0, 0.0), (1.0, 1.0, 0.0))),
        dict(polygon=((0.0, 0.0), (1.0, 0.0), "ab")),
        dict(polygon=((0.0, 0.0), (1.0, 0.0), (True, 1.0))),
        dict(polygon=((0.0, 0.0), (1.0, 0.0), (math.nan, 1.0))),
        dict(polygon=((0.0, 0.0), (1.0, 0.0), (1.5, 1.0))),
        dict(importance=True),
        dict(importance="0.5"),
        dict(importance=math.inf),
        dict(detail_priority=-0.1),
        dict(confidence=None),
        dict(suggested_scale=True),
        dict(suggested_scale=math.nan),
        dict(suggested_scale=0.4),
        dict(suggested_scale=2.1),
    ]
    for overrides in invalid_regions:
        with pytest.raises(ValueError):
            _region(**overrides)

    for source_size in ((64,), (64, 32, 1), (True, 32), (0, 32), "64x32", None):
        with pytest.raises(ValueError):
            SceneGuidance(source_size, (valid,))
    for regions in ("abc", [object()], [valid, valid]):
        with pytest.raises(ValueError):
            SceneGuidance((64, 32), regions)
    with pytest.raises(ValueError):
        SceneGuidance((64, 32), (valid,), 42)
    with pytest.raises(ValueError):
        SceneGuidance((64, 32), (valid,), "x" * 81)


def test_parse_guidance_still_builds_validated_regions() -> None:
    guidance = parse_guidance(
        {
            "scene_label": "subject",
            "regions": [{
                "id": "r1",
                "category": "person",
                "layer": "foreground",
                "polygon": [[100, 100], [900, 100], [900, 900], [100, 900]],
                "importance": 0.9,
                "detail_priority": 0.8,
                "suggested_scale": 0.75,
                "glyph_family": "directional",
                "confidence": 0.9,
            }],
        },
        (64, 32),
    )
    assert guidance.source_size == (64, 32)
    assert isinstance(guidance.regions[0], SceneRegion)
    assert guidance.regions[0].polygon[0] == pytest.approx((0.1, 0.1))


def test_suggested_scale_below_one_increases_detail_emphasis() -> None:
    def detail_for(scale):
        guidance = SceneGuidance(
            (64, 32),
            (_region(suggested_scale=scale),),
        )
        return guidance_to_grid(guidance, 4, 4).detail[1][1]

    finer = detail_for(0.5)
    neutral = detail_for(1.0)
    coarser = detail_for(2.0)
    assert finer > neutral > coarser > 0
    assert finer == pytest.approx(neutral * 2.0)
    assert coarser == pytest.approx(neutral * 0.5)


def test_bounding_box_rasterization_preserves_region_values_and_overlaps() -> None:
    from PIL import ImageDraw

    corner = _region(
        polygon=((0.0, 0.0), (0.25, 0.0), (0.25, 0.25), (0.0, 0.25)),
        importance=1.0,
        detail_priority=1.0,
        layer="foreground",
        glyph_family="edge",
        confidence=1.0,
    )
    overlap = _region(
        region_id="other",
        polygon=((0.0, 0.0), (0.25, 0.0), (0.25, 0.5), (0.0, 0.5)),
        importance=0.5,
        detail_priority=0.4,
        layer="midground",
        glyph_family="texture",
        confidence=1.0,
    )
    grid = guidance_to_grid(SceneGuidance((64, 32), (corner, overlap)), 8, 4)

    # Full-grid scalar reference matching the original implementation.
    width, height = 8, 4
    scale = 4
    size = (width * scale, height * scale)
    importance = [[0.0] * width for _ in range(height)]
    detail = [[0.0] * width for _ in range(height)]
    families = [["auto"] * width for _ in range(height)]
    family_score = [[-1.0] * width for _ in range(height)]
    layer_detail = {"foreground": 1.0, "midground": 0.9, "background": 0.75}
    for region in (corner, overlap):
        mask = Image.new("L", size, 0)
        points = [
            (round(x * (size[0] - 1)), round(y * (size[1] - 1)))
            for x, y in region.polygon
        ]
        ImageDraw.Draw(mask).polygon(points, fill=255)
        coverage = mask.resize((width, height), Image.Resampling.BOX)
        values = list(coverage.get_flattened_data())
        scale_hint = 1.0 / region.suggested_scale
        priority = region.importance * region.confidence
        detail_value = (
            region.detail_priority * priority * scale_hint * layer_detail[region.layer]
        )
        for index, alpha in enumerate(values):
            if alpha == 0:
                continue
            y, x = divmod(index, width)
            weight = alpha / 255.0
            importance[y][x] = max(importance[y][x], priority * weight)
            blended = detail_value * weight
            if blended > detail[y][x]:
                detail[y][x] = blended
            if blended > family_score[y][x]:
                family_score[y][x] = blended
                families[y][x] = region.glyph_family
    for y in range(height):
        assert grid.importance[y] == pytest.approx(tuple(importance[y]))
        assert grid.detail[y] == pytest.approx(tuple(detail[y]))
    assert grid.glyph_family == tuple(tuple(row) for row in families)
    assert grid.importance[0][0] == pytest.approx(1.0)
    assert grid.glyph_family[0][0] == "edge"
    assert grid.importance[3][7] == 0.0
    assert grid.glyph_family[3][7] == "auto"


@pytest.mark.parametrize("threshold", [float("nan"), -0.1, 1.1, True, "0.5"])
def test_guidance_to_grid_validates_confidence_threshold(threshold) -> None:
    with pytest.raises(ValueError, match="Confidence threshold"):
        guidance_to_grid(SceneGuidance((8, 8), ()), 4, 4, confidence_threshold=threshold)


def test_vectorized_warp_matches_scalar_reference_mapping() -> None:
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")

    width, height = 5, 3
    importance = [[float(y * width + x) for x in range(width)] for y in range(height)]
    detail = [[float(100 + y * width + x) for x in range(width)] for y in range(height)]
    families = [[f"f{y}-{x}" for x in range(width)] for y in range(height)]
    grid = GuidanceGrid(
        tuple(tuple(row) for row in importance),
        tuple(tuple(row) for row in detail),
        tuple(tuple(row) for row in families),
    )
    flow = np.zeros((7, 11, 2), dtype=np.float32)
    for fy in range(7):
        for fx in range(11):
            flow[fy, fx] = ((fx - 5) * 0.4, (fy - 3) * 0.2)

    warped = warp_guidance_grid(grid, flow, (cv2, np))

    # Reference implementation mirroring the old per-cell scalar mapping.
    map_x = np.empty((height, width), dtype=np.float32)
    map_y = np.empty((height, width), dtype=np.float32)
    flow_height, flow_width = flow.shape[:2]
    for y in range(height):
        fy = min(flow_height - 1, round((y + 0.5) * flow_height / height - 0.5))
        for x in range(width):
            fx = min(flow_width - 1, round((x + 0.5) * flow_width / width - 0.5))
            dx, dy = flow[fy, fx]
            map_x[y, x] = min(width - 1, max(0, x + float(dx) * width / flow_width))
            map_y[y, x] = min(height - 1, max(0, y + float(dy) * height / flow_height))
    expected_importance = cv2.remap(
        np.asarray(importance, dtype=np.float32), map_x, map_y, cv2.INTER_LINEAR
    )
    expected_detail = cv2.remap(
        np.asarray(detail, dtype=np.float32), map_x, map_y, cv2.INTER_LINEAR
    )
    nearest_x = np.clip(np.rint(map_x).astype(np.int32), 0, width - 1)
    nearest_y = np.clip(np.rint(map_y).astype(np.int32), 0, height - 1)
    assert np.allclose(np.asarray(warped.importance), expected_importance)
    assert np.allclose(np.asarray(warped.detail), expected_detail)
    for y in range(height):
        for x in range(width):
            assert warped.glyph_family[y][x] == families[nearest_y[y, x]][nearest_x[y, x]]

    zero_flow = np.zeros_like(flow)
    identity = warp_guidance_grid(grid, zero_flow, (cv2, np))
    assert np.allclose(np.asarray(identity.importance), np.asarray(importance))
    assert np.allclose(np.asarray(identity.detail), np.asarray(detail))
    assert identity.glyph_family == grid.glyph_family
