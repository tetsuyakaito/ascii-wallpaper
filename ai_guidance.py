"""Optional Gemini scene analysis and a bounded latest-request worker.

The feature has no required AI SDK dependency: it uses the standard-library
HTTP client and is constructed only when ``GEMINI_API_KEY`` is available and
AI has not been disabled. All requests are time-limited and run off the render
thread. Image bytes sent to Gemini are resized to a small JPEG first.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, replace
import io
import json
import math
import os
from threading import Condition, Thread
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from PIL import Image

from scene_guidance import SceneGuidance, parse_guidance


DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
MAX_ANALYSIS_SIDE = 512
MAX_RESPONSE_BYTES = 256_000
API_TIMEOUT_SECONDS = 12.0


class GuidanceError(RuntimeError):
    """An optional AI request failed or returned invalid guidance."""


def _is_finite_number(value: object) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


@dataclass(frozen=True, slots=True)
class GuidanceResult:
    request_id: int
    frame_index: int
    guidance: SceneGuidance | None
    elapsed_ms: float
    error: str | None = None


def scene_signature(image: Image.Image) -> bytes:
    """A cheap fixed-size signature for rejecting guidance from another scene."""
    rgb = image if image.mode == "RGB" else image.convert("RGB")
    thumbnail = rgb.resize((16, 16), Image.Resampling.BILINEAR)
    return thumbnail.tobytes()


def signature_difference(first: bytes, second: bytes) -> float:
    if len(first) != 16 * 16 * 3 or len(second) != 16 * 16 * 3:
        return 255.0
    return sum(abs(a - b) for a, b in zip(first, second)) / len(first)


def _response_schema() -> dict[str, Any]:
    number = {"type": "number"}
    point = {"type": "array", "items": number}
    region = {
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "category": {"type": "string"},
            "layer": {"type": "string", "enum": ["foreground", "midground", "background"]},
            "polygon": {"type": "array", "items": point},
            "importance": {"type": "number", "minimum": 0, "maximum": 1},
            "detail_priority": {"type": "number", "minimum": 0, "maximum": 1},
            "suggested_scale": {"type": "number", "minimum": 0.5, "maximum": 2},
            "glyph_family": {
                "type": "string",
                "enum": ["auto", "tonal", "directional", "texture", "edge", "simple"],
            },
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        },
        "required": [
            "id", "category", "layer", "polygon", "importance", "detail_priority",
            "suggested_scale", "glyph_family", "confidence",
        ],
    }
    return {
        "type": "object",
        "properties": {
            "scene_label": {"type": "string"},
            "regions": {"type": "array", "items": region},
        },
        "required": ["scene_label", "regions"],
    }


class GeminiGuidanceProvider:
    """Call Gemini for compact subject masks and rendering priorities."""

    def __init__(
        self,
        api_key: str,
        *,
        model: str = DEFAULT_GEMINI_MODEL,
        timeout: float = API_TIMEOUT_SECONDS,
        opener: Callable[..., Any] = urlopen,
    ) -> None:
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("Gemini API key must be a nonempty string.")
        if not isinstance(model, str):
            raise ValueError("Gemini model must be a nonempty model identifier.")
        model = model.strip()
        if not model:
            model = DEFAULT_GEMINI_MODEL
        if any(ch.isspace() for ch in model):
            raise ValueError("Gemini model must be a nonempty model identifier.")
        if not _is_finite_number(timeout) or timeout <= 0:
            raise ValueError("AI request timeout must be a finite positive number.")
        self._api_key = api_key.strip()
        self.model = model
        self.timeout = float(timeout)
        self._opener = opener

    @staticmethod
    def _small_jpeg(image: Image.Image) -> bytes:
        rgb = image.convert("RGB")
        rgb.thumbnail((MAX_ANALYSIS_SIDE, MAX_ANALYSIS_SIDE), Image.Resampling.LANCZOS)
        output = io.BytesIO()
        rgb.save(output, format="JPEG", quality=82, optimize=True)
        return output.getvalue()

    def analyze(self, image: Image.Image) -> SceneGuidance:
        if not isinstance(image, Image.Image):
            raise ValueError("Gemini guidance expects a Pillow image.")
        source_size = image.size
        jpeg = self._small_jpeg(image)
        prompt = (
            "Analyze this image for an ASCII renderer. Return at most 24 overlapping "
            "important regions, including people/faces when visible, important objects, "
            "silhouettes, and visually meaningful foreground or background areas. "
            "Each polygon is a coarse object mask in [x,y] coordinates normalized to "
            "0..1000 and must follow visible boundaries. Use foreground, midground, or "
            "background. Scores are 0..1. Use high detail for faces, fine texture, and "
            "important edges; low detail for smooth or unimportant regions. Suggested "
            "scale is only a hint from 0.5 (finer) to 2 (coarser); do not request "
            "decorative glyphs. Use glyph_family auto, tonal, directional, texture, "
            "edge, or simple. Confidence must reflect uncertainty. Do not return code, "
            "an ASCII image, or prose outside the JSON object. Keep scene_label to a "
            "short phrase of at most 80 characters. Empty regions is valid."
        )
        request_data = {
            "contents": [{"parts": [
                {"text": prompt},
                {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(jpeg).decode("ascii")}},
            ]}],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
                "responseJsonSchema": _response_schema(),
                "maxOutputTokens": 4096,
            },
        }
        endpoint = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{quote(self.model, safe='')}:generateContent"
        )
        request = Request(
            endpoint,
            data=json.dumps(request_data, separators=(",", ":")).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": self._api_key,
            },
            method="POST",
        )
        try:
            with self._opener(request, timeout=self.timeout) as response:
                payload = response.read(MAX_RESPONSE_BYTES + 1)
            if len(payload) > MAX_RESPONSE_BYTES:
                raise GuidanceError("Gemini response exceeded the 256 KB safety limit.")
            decoded = json.loads(payload)
            text = decoded["candidates"][0]["content"]["parts"][0]["text"]
            if not isinstance(text, str) or len(text) > MAX_RESPONSE_BYTES:
                raise ValueError("response text is missing or too large")
            data = json.loads(text)
            # The scene label is display metadata only. Some model responses
            # provide a sentence instead of a compact label; discard that field
            # while retaining strict validation of all renderer guidance.
            if isinstance(data, dict):
                scene_label = data.get("scene_label", "")
                if not isinstance(scene_label, str) or len(scene_label) > 80:
                    data["scene_label"] = ""
            return parse_guidance(data, source_size)
        except HTTPError as error:
            # Never include the request URL in errors: it can contain the API key.
            try:
                detail = error.read(1024).decode("utf-8", "replace")
            except OSError:
                detail = ""
            for secret in (self._api_key, quote(self._api_key, safe="")):
                detail = detail.replace(secret, "[redacted]")
            raise GuidanceError(f"Gemini request failed with HTTP {error.code}: {detail[:500]}") from None
        except (URLError, TimeoutError, OSError) as error:
            reason = getattr(error, "reason", error)
            if isinstance(error, TimeoutError) or isinstance(reason, TimeoutError):
                raise GuidanceError(
                    f"Gemini request failed: {type(error).__name__} "
                    f"(timed out after {self.timeout:g} seconds)"
                ) from None
            raise GuidanceError(f"Gemini request failed: {type(error).__name__}") from None
        except (KeyError, IndexError, TypeError, json.JSONDecodeError, ValueError) as error:
            raise GuidanceError(f"Gemini returned invalid scene guidance: {error}") from None


class LatestGuidanceWorker:
    """One daemon worker with one replaceable queued request and one result."""

    def __init__(self, provider: Any) -> None:
        self.provider = provider
        self._condition = Condition()
        self._pending: tuple[int, int, tuple[int, int], Image.Image] | None = None
        self._result: GuidanceResult | None = None
        self._next_request_id = 0
        self._closed = False
        self._in_flight = False
        self.skipped_obsolete = 0
        self.completed = 0
        self._thread = Thread(target=self._run, name="ascii-ai-guidance", daemon=True)
        self._thread.start()

    def submit(self, image: Image.Image, frame_index: int) -> int:
        if not isinstance(image, Image.Image):
            raise ValueError("AI analysis input must be a Pillow image.")
        if not isinstance(frame_index, int) or isinstance(frame_index, bool) or frame_index < 0:
            raise ValueError("AI analysis frame index must be nonnegative.")
        # Snapshot a bounded image so the worker never retains a decoded frame.
        source_size = image.size
        snapshot = image.convert("RGB")
        snapshot.thumbnail((MAX_ANALYSIS_SIDE, MAX_ANALYSIS_SIDE), Image.Resampling.BILINEAR)
        with self._condition:
            if self._closed:
                raise RuntimeError("AI guidance worker is closed.")
            self._next_request_id += 1
            request_id = self._next_request_id
            if self._pending is not None:
                self.skipped_obsolete += 1
            self._pending = (request_id, frame_index, source_size, snapshot)
            self._condition.notify()
            return request_id

    def take_latest(self) -> GuidanceResult | None:
        with self._condition:
            result, self._result = self._result, None
            return result

    @property
    def busy(self) -> bool:
        with self._condition:
            return self._in_flight or self._pending is not None

    def _run(self) -> None:
        while True:
            with self._condition:
                while self._pending is None and not self._closed:
                    self._condition.wait()
                if self._closed:
                    return
                request_id, frame_index, source_size, image = self._pending
                self._pending = None
                self._in_flight = True
            started = time.perf_counter()
            try:
                guidance = self.provider.analyze(image)
                if guidance.source_size != source_size:
                    guidance = replace(guidance, source_size=source_size)
                result = GuidanceResult(
                    request_id, frame_index, guidance,
                    (time.perf_counter() - started) * 1000,
                )
            except Exception as error:
                result = GuidanceResult(
                    request_id, frame_index, None,
                    (time.perf_counter() - started) * 1000,
                    f"{type(error).__name__}: {error}",
                )
            finally:
                image = None  # type: ignore[assignment]
            with self._condition:
                self._in_flight = False
                self.completed += 1
                # A newer request supersedes an in-flight response as well as
                # a queued one, preventing stale masks from replacing fresh data.
                if not self._closed and request_id == self._next_request_id:
                    self._result = result
                else:
                    self.skipped_obsolete += 1
                self._condition.notify_all()

    def close(self, join_timeout: float = 0.25) -> None:
        """Cancel queued work, clear pending/result references, and stop.

        The worker thread is a daemon and an in-flight provider request cannot
        be interrupted; ``close()`` waits at most ``join_timeout`` seconds for
        it. Any late result from an in-flight request is discarded once closed.
        """
        if not _is_finite_number(join_timeout):
            raise ValueError("Worker join timeout must be a finite number.")
        with self._condition:
            if self._closed:
                return
            self._closed = True
            self._pending = None
            self._result = None
            self._condition.notify_all()
        self._thread.join(max(0.0, float(join_timeout)))


class GuidedImageFrameSource:
    """Apply late-arriving scene guidance without delaying static-image playback."""

    def __init__(
        self,
        image: Image.Image,
        base_engine: Any,
        worker: LatestGuidanceWorker,
        *,
        output_width: int,
        char_aspect_ratio: float,
        glyph_coverage: dict[str, float],
        glyph_profiles: dict[str, Any],
    ) -> None:
        self.image = image
        self.engine = base_engine
        self.worker = worker
        self.output_width = output_width
        self.char_aspect_ratio = char_aspect_ratio
        self.glyph_coverage = glyph_coverage
        self.glyph_profiles = glyph_profiles
        self.guidance_applied = False
        self.last_error: str | None = None

    def _apply(self, result: GuidanceResult) -> None:
        if result.error:
            self.last_error = result.error
            return
        if result.guidance is None:
            return
        from scene_guidance import guidance_to_grid

        guidance_grid = guidance_to_grid(
            result.guidance, self.engine.width, self.engine.height
        )
        # Salient subject masks reduce image-only animation strength in those
        # cells. Other animation configuration, timing and seed remain intact.
        strength_map = tuple(
            tuple(max(0.0, 1.0 - value) for value in row)
            for row in guidance_grid.importance
        )
        # Reuse the already-converted immutable base cells instead of running
        # the image through a differently calibrated analyzer/charset.
        self.engine = self.engine.with_strength_map(strength_map)
        self.guidance_applied = True
        # The source image is no longer needed once guidance is rasterized.
        self.image = None

    def generate_frame(self, timestamp: float):
        result = self.worker.take_latest()
        if result is not None:
            try:
                self._apply(result)
            except Exception as error:
                self.last_error = f"{type(error).__name__}: {error}"
        return self.engine.generate_frame(timestamp)


def make_guidance_worker(*, disabled: bool = False) -> LatestGuidanceWorker | None:
    """Enable automatically for a configured key; no key means normal render."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if disabled or not api_key:
        return None
    model = os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL
    provider = GeminiGuidanceProvider(api_key, model=model)
    return LatestGuidanceWorker(provider)


__all__ = [
    "DEFAULT_GEMINI_MODEL", "GeminiGuidanceProvider", "GuidanceError",
    "GuidanceResult", "LatestGuidanceWorker", "make_guidance_worker",
    "GuidedImageFrameSource", "scene_signature", "signature_difference",
]
