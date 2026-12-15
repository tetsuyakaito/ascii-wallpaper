from __future__ import annotations

import json
import os
from threading import Event
import time

import pytest
from PIL import Image

import converter
from ai_guidance import (
    DEFAULT_GEMINI_MODEL,
    GeminiGuidanceProvider,
    GuidanceError,
    GuidanceResult,
    GuidedImageFrameSource,
    LatestGuidanceWorker,
    make_guidance_worker,
)
from animation import AnimationConfig, AnimationEngine, GlyphWaveConfig
from scene_guidance import SceneGuidance, SceneRegion, guidance_to_grid, parse_guidance


def _raw_region(**changes):
    result = {
        "id": "subject-1",
        "category": "person",
        "layer": "foreground",
        "polygon": [[150, 100], [850, 100], [850, 900], [150, 900]],
        "importance": 0.95,
        "detail_priority": 0.9,
        "suggested_scale": 0.75,
        "glyph_family": "directional",
        "confidence": 0.9,
    }
    result.update(changes)
    return result


def _guidance(region=None):
    return parse_guidance(
        {"scene_label": "person outdoors", "regions": [region or _raw_region()]},
        (64, 32),
    )


def test_guidance_validates_and_normalizes_provider_output() -> None:
    result = _guidance()
    subject = result.regions[0]
    assert result.source_size == (64, 32)
    assert result.scene_label == "person outdoors"
    assert subject.category == "person"
    assert subject.polygon[0] == pytest.approx((0.15, 0.1))
    assert subject.importance == pytest.approx(0.95)


@pytest.mark.parametrize(
    "region",
    [
        _raw_region(polygon=[[0, 0], [1000, 1000]]),
        _raw_region(confidence=1.5),
        _raw_region(importance=float("nan")),
        _raw_region(glyph_family="random-decoration"),
        _raw_region(layer="unknown"),
        _raw_region(suggested_scale=5),
    ],
)
def test_guidance_rejects_invalid_region_data(region) -> None:
    with pytest.raises(ValueError):
        _guidance(region)


def test_guidance_rejects_invalid_root_size_and_duplicate_ids() -> None:
    with pytest.raises(ValueError):
        parse_guidance({"regions": "not a list"}, (64, 32))
    with pytest.raises(ValueError, match="unique"):
        parse_guidance(
            {"regions": [_raw_region(), _raw_region()]},
            (64, 32),
        )


def test_mask_resizing_uses_normalized_coordinates_and_suppresses_low_confidence() -> None:
    accepted = _guidance()
    rejected = _guidance(_raw_region(confidence=0.1))
    grid = guidance_to_grid(accepted, 8, 4)
    empty = guidance_to_grid(rejected, 8, 4)
    assert grid.width == 8 and grid.height == 4
    assert grid.importance[1][3] > 0.7
    assert grid.detail[1][3] > 0.5
    assert grid.importance[0][0] == 0
    assert all(value == 0 for row in empty.importance for value in row)


def test_overlapping_regions_composite_priority_without_erasing_masks() -> None:
    first = _raw_region(id="face", polygon=[[250, 150], [750, 150], [750, 750], [250, 750]], importance=1, detail_priority=1)
    second = _raw_region(id="body", polygon=[[100, 100], [900, 100], [900, 950], [100, 950]], importance=0.6, detail_priority=0.3)
    grid = guidance_to_grid(parse_guidance({"regions": [first, second]}, (64, 32)), 8, 4)
    assert grid.importance[1][3] == pytest.approx(0.9)
    assert grid.detail[1][3] > grid.detail[0][1]
    assert grid.importance[0][0] > 0


def test_gemini_provider_sends_small_image_and_parses_structured_response() -> None:
    response_body = json.dumps({
        "candidates": [{"content": {"parts": [{
            "text": json.dumps({"scene_label": "test", "regions": [_raw_region()]})
        }]}}]
    }).encode()
    captured = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self, limit):
            assert limit > len(response_body)
            return response_body

    def opener(request, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        return Response()

    provider = GeminiGuidanceProvider("dummy-key", opener=opener)
    guidance = provider.analyze(Image.new("RGB", (1200, 700), "red"))
    payload = json.loads(captured["request"].data)
    assert captured["timeout"] > 0
    assert captured["request"].get_header("X-goog-api-key") == "dummy-key"
    assert payload["generationConfig"]["responseMimeType"] == "application/json"
    assert payload["generationConfig"]["responseJsonSchema"]["properties"]["regions"]["type"] == "array"
    assert guidance.source_size == (1200, 700)
    assert provider.model == DEFAULT_GEMINI_MODEL


def test_provider_reports_bad_model_json_without_exposing_api_key() -> None:
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self, _limit):
            return b"{}"

    provider = GeminiGuidanceProvider("secret", opener=lambda *_args, **_kwargs: Response())
    with pytest.raises(GuidanceError) as error:
        provider.analyze(Image.new("RGB", (4, 4)))
    assert "secret" not in str(error.value)


def test_provider_discards_only_an_overlong_nonrendering_scene_label() -> None:
    body = json.dumps({
        "candidates": [{"content": {"parts": [{
            "text": json.dumps({
                "scene_label": "a verbose label " * 12,
                "regions": [_raw_region()],
            })
        }]}}]
    }).encode()

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self, _limit):
            return body

    result = GeminiGuidanceProvider("dummy-key", opener=lambda *_args, **_kwargs: Response()).analyze(
        Image.new("RGB", (64, 32), "blue")
    )
    assert result.scene_label == ""
    assert len(result.regions) == 1


def test_guidance_is_opt_in_by_key_presence_and_can_be_disabled(monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert make_guidance_worker() is None
    monkeypatch.setenv("GEMINI_API_KEY", "provided-key")
    worker = make_guidance_worker()
    assert worker is not None
    worker.close()
    assert make_guidance_worker(disabled=True) is None


def test_cli_exposes_explicit_ai_opt_out() -> None:
    from preview import make_parser as preview_parser
    from wallpaper import make_parser as wallpaper_parser

    assert preview_parser().parse_args(["samples/img1.jpg", "--no-ai-guidance"]).no_ai_guidance
    assert wallpaper_parser().parse_args(["samples/img1.jpg", "--no-ai-guidance"]).no_ai_guidance


def test_scene_signature_notices_color_content_changes() -> None:
    from ai_guidance import scene_signature, signature_difference

    red = scene_signature(Image.new("RGB", (32, 16), (200, 0, 0)))
    green = scene_signature(Image.new("RGB", (32, 16), (0, 100, 0)))
    assert len(red) == len(green) == 16 * 16 * 3
    assert signature_difference(red, green) > 30


def test_latest_worker_coalesces_pending_work_and_discards_obsolete_result() -> None:
    started = Event()
    release = Event()
    calls = []

    class Provider:
        def analyze(self, image):
            calls.append(image.getpixel((0, 0))[0])
            if len(calls) == 1:
                started.set()
                assert release.wait(2)
            return _guidance()

    worker = LatestGuidanceWorker(Provider())
    try:
        worker.submit(Image.new("RGB", (8, 8), (1, 0, 0)), 10)
        assert started.wait(2)
        worker.submit(Image.new("RGB", (8, 8), (2, 0, 0)), 11)
        worker.submit(Image.new("RGB", (8, 8), (3, 0, 0)), 12)
        release.set()
        deadline = time.monotonic() + 2
        result = None
        while time.monotonic() < deadline and result is None:
            result = worker.take_latest()
            time.sleep(0.005)
        assert result is not None
        assert result.frame_index == 12
        assert calls == [1, 3]
        assert worker.skipped_obsolete >= 2
    finally:
        release.set()
        worker.close()


def test_worker_records_provider_failure_as_fallback_result() -> None:
    class Broken:
        def analyze(self, _image):
            raise RuntimeError("offline")

    worker = LatestGuidanceWorker(Broken())
    try:
        worker.submit(Image.new("RGB", (8, 8)), 0)
        deadline = time.monotonic() + 2
        result = None
        while time.monotonic() < deadline and result is None:
            result = worker.take_latest()
            time.sleep(0.005)
        assert result is not None
        assert result.guidance is None
        assert "offline" in result.error
    finally:
        worker.close()


def test_static_guidance_protects_salient_subject_and_keeps_animation_config() -> None:
    class ReadyWorker:
        def take_latest(self):
            return GuidanceResult(1, 0, _guidance(), 3.0)

    base = [[converter.RenderedCell(".", 100, 100, 100) for _ in range(8)] for _ in range(4)]
    config = AnimationConfig(wave=GlyphWaveConfig(enabled=True, amplitude=0.5))
    engine = AnimationEngine(base, config)
    source = GuidedImageFrameSource(
        Image.new("RGB", (64, 32), (100, 100, 100)), engine, ReadyWorker(),
        output_width=8, char_aspect_ratio=0.5, glyph_coverage={}, glyph_profiles={},
    )
    frame = source.generate_frame(0.25)
    assert source.guidance_applied
    assert source.engine.config.wave == config.wave
    assert source.engine.config.strength_map[1][3] < 0.5
    assert frame.timestamp == pytest.approx(0.25)
