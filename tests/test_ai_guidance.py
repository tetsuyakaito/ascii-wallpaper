from __future__ import annotations

import io
import json
import math
import os
from threading import Event
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote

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


@pytest.mark.parametrize(
    "timeout",
    [0, -0.5, float("nan"), float("inf"), float("-inf"), "12", True, None],
)
def test_provider_rejects_invalid_or_nonfinite_timeout(timeout) -> None:
    with pytest.raises(ValueError, match="timeout"):
        GeminiGuidanceProvider("dummy-key", timeout=timeout)


def test_provider_blank_model_falls_back_to_default() -> None:
    provider = GeminiGuidanceProvider("dummy-key", model="   ")
    assert provider.model == DEFAULT_GEMINI_MODEL
    trimmed = GeminiGuidanceProvider("dummy-key", model="  custom-model  ")
    assert trimmed.model == "custom-model"
    with pytest.raises(ValueError, match="model"):
        GeminiGuidanceProvider("dummy-key", model="bad model")
    with pytest.raises(ValueError, match="model"):
        GeminiGuidanceProvider("dummy-key", model=123)


def test_blank_gemini_model_environment_falls_back_to_default(monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "provided-key")
    monkeypatch.setenv("GEMINI_MODEL", "   ")
    worker = make_guidance_worker()
    assert worker is not None
    try:
        assert worker.provider.model == DEFAULT_GEMINI_MODEL
    finally:
        worker.close()

    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    worker = make_guidance_worker()
    assert worker is not None
    try:
        assert worker.provider.model == DEFAULT_GEMINI_MODEL
    finally:
        worker.close()


def test_provider_http_error_redacts_api_key_from_body_and_url() -> None:
    secret = "sk-test+secret/with=chars"
    body = (
        f"denied for {secret} encoded={quote(secret, safe='')} "
        + "x" * 1200
    ).encode()
    error = HTTPError(
        f"https://example.invalid/?key={quote(secret, safe='')}",
        403,
        "Forbidden",
        {},
        io.BytesIO(body),
    )

    def opener(_request, timeout):
        assert timeout > 0
        raise error

    provider = GeminiGuidanceProvider(secret, opener=opener)
    with pytest.raises(GuidanceError) as raised:
        provider.analyze(Image.new("RGB", (8, 8)))
    message = str(raised.value)
    assert "HTTP 403" in message
    assert secret not in message
    assert quote(secret, safe="") not in message
    assert "[redacted]" in message


def test_provider_timeout_raises_guidance_error_without_secrets() -> None:
    secret = "dummy-secret"

    def opener(_request, timeout):
        raise TimeoutError("socket timed out")

    provider = GeminiGuidanceProvider(secret, timeout=1.5, opener=opener)
    with pytest.raises(GuidanceError) as raised:
        provider.analyze(Image.new("RGB", (8, 8)))
    message = str(raised.value)
    assert "timed out" in message
    assert secret not in message

    def url_opener(_request, timeout):
        raise URLError(TimeoutError("timed out"))

    with pytest.raises(GuidanceError, match="timed out"):
        GeminiGuidanceProvider(secret, opener=url_opener).analyze(
            Image.new("RGB", (8, 8))
        )


def test_worker_close_clears_pending_and_discards_in_flight_result() -> None:
    started = Event()
    release = Event()

    class Provider:
        def analyze(self, _image):
            started.set()
            assert release.wait(2)
            return _guidance()

    worker = LatestGuidanceWorker(Provider())
    try:
        worker.submit(Image.new("RGB", (8, 8), (1, 0, 0)), 0)
        assert started.wait(2)
        worker.submit(Image.new("RGB", (8, 8), (2, 0, 0)), 1)
        worker.close(join_timeout=0.01)
        assert worker._closed
        assert worker._pending is None
        assert worker._result is None
        assert worker.take_latest() is None
        with pytest.raises(RuntimeError, match="closed"):
            worker.submit(Image.new("RGB", (8, 8)), 2)
        release.set()
        worker._thread.join(2)
        assert not worker._thread.is_alive()
        assert worker._result is None
        assert worker.take_latest() is None
    finally:
        release.set()
        worker.close()


def test_worker_close_clears_completed_result() -> None:
    class Provider:
        def analyze(self, _image):
            return _guidance()

    worker = LatestGuidanceWorker(Provider())
    try:
        worker.submit(Image.new("RGB", (8, 8)), 0)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and worker.completed == 0:
            time.sleep(0.005)
        assert worker.completed == 1
        assert worker._result is not None
        worker.close()
        assert worker._result is None
        assert worker.take_latest() is None
    finally:
        worker.close()


def test_guided_image_source_updates_strength_map_and_preserves_base_cells() -> None:
    class ReadyWorker:
        def take_latest(self):
            return GuidanceResult(1, 0, _guidance(), 3.0)

    base = [
        [converter.RenderedCell(".", 10 + x, 20 + y, 30) for x in range(8)]
        for y in range(4)
    ]
    engine = AnimationEngine(base, AnimationConfig())
    source = GuidedImageFrameSource(
        Image.new("RGB", (64, 32), (100, 100, 100)), engine, ReadyWorker(),
        output_width=8, char_aspect_ratio=0.5,
        glyph_coverage={".": 0.1}, glyph_profiles={},
    )
    frame = source.generate_frame(0.0)
    assert source.guidance_applied
    assert source.last_error is None
    assert source.image is None
    assert source.engine is not engine
    assert source.engine.width == engine.width == 8
    assert source.engine.height == engine.height == 4
    assert source.engine.charset == engine.charset
    assert source.engine.density_order == engine.density_order
    assert source.engine._base == engine._base
    assert frame.width == 8 and frame.height == 4
    assert frame.cells == engine.generate_frame(0.0).cells
    # Salient subject cells get reduced animation strength; outer cells keep it.
    assert 0 < source.engine.strength_map[1][3] < 0.5
    assert source.engine.strength_map[0][0] == pytest.approx(1.0)
    assert source.engine.strength_map[0][0] > source.engine.strength_map[1][3]


def test_preview_guided_source_tolerates_directional_profiles_charset_mismatch(tmp_path) -> None:
    from PIL import ImageDraw
    from preview import _animation_engine
    from video_analysis import GlyphProfile

    image_path = tmp_path / "stripes.png"
    image = Image.new("RGB", (64, 32), (0, 0, 0))
    draw = ImageDraw.Draw(image)
    for x in range(0, 64, 2):
        draw.line((x, 0, x, 31), fill=(240, 240, 240), width=1)
    image.save(image_path)

    # Calibration is intentionally non-monotonic relative to charset order.
    glyph_coverage = {
        "@": 0.95, "#": 0.80, "%": 0.35, "*": 0.55, "+": 0.25,
        "=": 0.15, "-": 0.10, ":": 0.06, ".": 0.02, " ": 0.0,
    }
    engine = _animation_engine(
        image_path,
        output_width=8,
        char_aspect_ratio=0.5,
        glyph_coverage=glyph_coverage,
    )
    assert engine.charset == converter.DEFAULT_CHARSET
    assert engine.density_order == "".join(
        sorted(converter.DEFAULT_CHARSET, key=lambda ch: (-glyph_coverage[ch], converter.DEFAULT_CHARSET.index(ch)))
    )
    profiles = {
        character: GlyphProfile(character, coverage, angle, coherence)
        for character, coverage, angle, coherence in (
            ("|", 0.25, 0.0, 0.95),
            ("/", 0.25, math.pi / 4, 0.95),
            ("\\", 0.25, -math.pi / 4, 0.95),
            ("_", 0.25, math.pi / 2, 0.95),
            ("-", 0.10, math.pi / 2, 0.90),
            ("=", 0.15, math.pi / 2, 0.90),
        )
    }

    class ReadyWorker:
        def take_latest(self):
            guidance = parse_guidance(
                {"regions": [_raw_region(glyph_family="directional")]},
                (64, 32),
            )
            return GuidanceResult(1, 0, guidance, 2.0)

    base_cells = engine._base
    source = GuidedImageFrameSource(
        image,
        engine,
        ReadyWorker(),
        output_width=8,
        char_aspect_ratio=0.5,
        glyph_coverage=glyph_coverage,
        glyph_profiles=profiles,
    )
    frame = source.generate_frame(0.5)
    assert source.guidance_applied
    assert source.last_error is None
    assert source.image is None
    assert source.engine.width == engine.width and source.engine.height == engine.height
    assert source.engine.charset == converter.DEFAULT_CHARSET
    assert source.engine._base is base_cells
    assert frame.width == engine.width and frame.height == engine.height
    assert source.engine.strength_map[1][3] < source.engine.strength_map[0][0]


def test_cli_guidance_requires_explicit_opt_in_even_with_key(monkeypatch) -> None:
    import sys
    from types import SimpleNamespace
    import wallpaper
    import preview

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setitem(sys.modules, "cv2", SimpleNamespace())
    for get_parser in (preview.make_parser, wallpaper.make_parser):
        parser = get_parser()
        default = parser.parse_args(["samples/vid1.mp4"])
        local = parser.parse_args(["samples/vid1.mp4", "--no-ai-guidance"])
        enabled = parser.parse_args(["samples/vid1.mp4", "--ai-guidance"])
        assert not wallpaper._cache_ai_enabled(default)
        assert not wallpaper._cache_ai_enabled(local)
        assert wallpaper._cache_ai_enabled(enabled)
        with pytest.raises(SystemExit):
            parser.parse_args(["samples/vid1.mp4", "--ai-guidance", "--no-ai-guidance"])
