"""Timestamp-driven video playback, conversion, and renderer orchestration.

Video frames contain their own motion. This module deliberately does not import
or call AnimationEngine; it converts each decoded frame once and sends its
cells straight to the supplied renderer.
"""

from __future__ import annotations

import math
import sys
import time
from collections import deque
from dataclasses import dataclass, replace
from typing import Any, Callable, Mapping

from PIL import Image

import converter
from render_presets import RenderPreset
from video_source import VideoFrame, VideoSource, VideoSourceError
from video_analysis import GlyphProfile, VideoFrameAnalyzer
from ai_guidance import LatestGuidanceWorker, scene_signature, signature_difference
from scene_guidance import SceneGuidance


@dataclass(frozen=True, slots=True)
class VideoPlaybackFrame:
    timestamp: float
    cells: tuple[tuple[converter.RenderedCell, ...], ...]

    @property
    def width(self) -> int:
        return len(self.cells[0]) if self.cells else 0

    @property
    def height(self) -> int:
        return len(self.cells)


@dataclass(frozen=True, slots=True)
class VideoPlaybackSnapshot:
    actual_fps: float
    decoding_ms: float
    conversion_ms: float
    rendering_ms: float
    processing_ms: float
    playback_latency_ms: float
    frames_rendered: int
    dropped_frames: int
    direction_analysis_ms: float = 0.0
    optical_flow_ms: float = 0.0
    ai_inference_ms: float = 0.0
    ai_requests: int = 0
    ai_guidance_updates: int = 0
    ai_guidance_enabled: bool = False
    glyph_matching_ms: float = 0.0
    color_reconstruction_ms: float = 0.0


class VideoPlayback:
    """Stream video frames to a cell renderer using source presentation times."""

    def __init__(
        self,
        source: VideoSource,
        renderer: Any,
        *,
        output_width: int,
        char_aspect_ratio: float = converter.DEFAULT_CHAR_ASPECT_RATIO,
        glyph_coverage: Mapping[str, float] | None = None,
        speed: float = 1.0,
        loop: bool = False,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
        convert_frame: Callable[..., list[list[converter.RenderedCell]]] = converter.convert_image_to_cells,
        max_catch_up_frames: int = 120,
        temporal_stability: bool = True,
        directional_rendering: bool = True,
        color_reconstruction: bool = True,
        glyph_profiles: Mapping[str, GlyphProfile] | None = None,
        guidance_worker: LatestGuidanceWorker | None = None,
        glyph_atlas=None,
        background_color: tuple[int, int, int] = (0, 0, 0),
        color_mode: str = "truecolor",
        monochrome_color: tuple[int, int, int] = (230, 230, 230),
        quantize_rgb=None,
        render_preset: RenderPreset | None = None,
        frame_transform: Callable[[Image.Image], Image.Image] | None = None,
    ) -> None:
        if not isinstance(output_width, int) or isinstance(output_width, bool) or output_width < 1:
            raise ValueError("Output width must be a positive integer.")
        if not math.isfinite(speed) or speed <= 0:
            raise ValueError("Playback speed must be finite and greater than zero.")
        if not isinstance(max_catch_up_frames, int) or max_catch_up_frames < 1:
            raise ValueError("Catch-up limit must be a positive integer.")
        self.source = source
        self.renderer = renderer
        self.output_width = output_width
        self.char_aspect_ratio = char_aspect_ratio
        self.glyph_coverage = glyph_coverage
        self.speed = speed
        self.loop = loop
        self._clock = clock
        self._sleeper = sleeper
        self._convert_frame = convert_frame
        self._frame_transform = frame_transform
        self.render_preset = render_preset
        if glyph_atlas is not None:
            # The calibrated glyph atlas owns final glyph selection and color
            # fitting. Directional profiles would force the legacy per-cell
            # choose/color pass and disable the direct-atlas matcher path.
            glyph_profiles = None
        elif glyph_profiles is None:
            calibrate = getattr(renderer, "calibrate_video_glyph_profiles", None)
            glyph_profiles = calibrate() if calibrate is not None else None
        if glyph_coverage is None and glyph_profiles:
            glyph_coverage = {
                character: profile.coverage
                for character, profile in glyph_profiles.items()
                if character in converter.DEFAULT_CHARSET
            }
        self.analyzer = VideoFrameAnalyzer(
            output_width=output_width,
            char_aspect_ratio=char_aspect_ratio,
            glyph_profiles=glyph_profiles,
            glyph_coverage=glyph_coverage,
            temporal_stability=temporal_stability,
            directional_rendering=directional_rendering,
            color_reconstruction=color_reconstruction,
            glyph_atlas=glyph_atlas,
            background_color=background_color,
            color_mode=color_mode,
            monochrome_color=monochrome_color,
            quantize_rgb=quantize_rgb,
            convert_frame=convert_frame,
            render_preset=render_preset,
        )
        self.guidance_worker = guidance_worker
        self.ai_guidance_enabled = bool(
            guidance_worker is not None and self.analyzer.flow_backend is not None
        )
        if guidance_worker is not None and not self.ai_guidance_enabled:
            print(
                "AI video guidance needs the existing OpenCV optical-flow support; "
                "continuing with the normal video renderer.",
                file=sys.stderr,
            )
        self._ai_signatures: dict[int, bytes] = {}
        self._ai_last_signature: bytes | None = None
        self._ai_last_submit = -float("inf")
        self._ai_request_count = 0
        self._ai_update_count = 0
        self._ai_inference_times: deque[float] = deque(maxlen=60)
        self._ai_result_stale = False
        self.max_catch_up_frames = max_catch_up_frames
        self.paused = False
        self._paused_at: float | None = None
        self._origin: float | None = None
        self._first_timestamp: float | None = None
        self._loop_offset = 0.0
        self._loop_duration = source.metadata.duration or 0.0
        self._last_timestamp: float | None = None
        self._decode_times: deque[float] = deque(maxlen=60)
        self._conversion_times: deque[float] = deque(maxlen=60)
        self._render_times: deque[float] = deque(maxlen=60)
        self._processing_times: deque[float] = deque(maxlen=60)
        self._analysis_times: deque[float] = deque(maxlen=60)
        self._flow_times: deque[float] = deque(maxlen=60)
        self._glyph_matching_times: deque[float] = deque(maxlen=60)
        self._color_reconstruction_times: deque[float] = deque(maxlen=60)
        self._latencies: deque[float] = deque(maxlen=60)
        self.frames_rendered = 0
        self.dropped_frames = 0
        self._completed_at: deque[float] = deque(maxlen=60)

    def pause(self) -> None:
        if not self.paused:
            self.paused = True
            self._paused_at = self._clock()

    def resume(self) -> None:
        if self.paused:
            now = self._clock()
            if self._origin is not None and self._paused_at is not None:
                self._origin += now - self._paused_at
            self.paused = False
            self._paused_at = None

    def restart(self) -> None:
        self.source.restart()
        self.analyzer.reset()
        self._ai_signatures.clear()
        self._ai_last_signature = None
        self._ai_last_submit = -float("inf")
        self._ai_result_stale = False
        self._origin = self._clock()
        self._first_timestamp = None
        self._loop_offset = 0.0
        self._last_timestamp = None
        self.paused = False
        self._paused_at = None

    def _deadline(self, timestamp: float) -> float:
        if self._origin is None or self._first_timestamp is None:
            raise RuntimeError("Playback clock has not been initialized.")
        relative = self._loop_offset + timestamp - self._first_timestamp
        return self._origin + relative / self.speed

    def _decode_next(self) -> VideoFrame | None:
        started = self._clock()
        try:
            frame = next(self.source)
            if self._frame_transform is not None:
                frame = replace(frame, image=self._frame_transform(frame.image))
        except StopIteration:
            frame = None
        finally:
            self._decode_times.append(max(0.0, self._clock() - started))
        if frame is not None:
            self._last_timestamp = frame.timestamp
            if self._first_timestamp is None:
                self._first_timestamp = frame.timestamp
        return frame

    def _loop_source(self) -> VideoFrame | None:
        if not self.loop:
            return None
        if self._first_timestamp is None:
            return None
        if self._loop_duration <= 0:
            end = self._last_timestamp or self._first_timestamp
            rate = self.source.metadata.frame_rate or 30.0
            self._loop_duration = max(1.0 / rate, end - self._first_timestamp + 1.0 / rate)
        self.source.restart()
        self._loop_offset += self._loop_duration
        return self._decode_next()

    def _next_frame(self) -> VideoFrame | None:
        frame = self._decode_next()
        return self._loop_source() if frame is None else frame

    def _commands(self) -> bool:
        restarted = False
        consume = getattr(self.renderer, "consume_control_commands", None)
        if consume is None:
            return restarted
        for command in consume():
            if command == "toggle_pause":
                self.resume() if self.paused else self.pause()
            elif command == "restart":
                self.restart()
                restarted = True
        return restarted

    def _snapshot(self) -> VideoPlaybackSnapshot:
        mean = lambda values: sum(values) / len(values) if values else 0.0
        fps = 0.0
        if len(self._completed_at) > 1:
            elapsed = self._completed_at[-1] - self._completed_at[0]
            if elapsed > 0:
                fps = (len(self._completed_at) - 1) / elapsed
        return VideoPlaybackSnapshot(
            fps,
            mean(self._decode_times) * 1000,
            mean(self._conversion_times) * 1000,
            mean(self._render_times) * 1000,
            mean(self._processing_times) * 1000,
            mean(self._latencies) * 1000,
            self.frames_rendered,
            self.dropped_frames,
            mean(self._analysis_times),
            mean(self._flow_times),
            mean(self._ai_inference_times),
            self._ai_request_count,
            self._ai_update_count,
            self.ai_guidance_enabled,
            mean(self._glyph_matching_times),
            mean(self._color_reconstruction_times),
        )

    def _submit_guidance(self, image, frame_index: int, *, force: bool = False) -> None:
        worker = self.guidance_worker
        if not self.ai_guidance_enabled or worker is None:
            return
        signature = scene_signature(image)
        if not force and self._ai_last_signature is not None:
            if signature_difference(signature, self._ai_last_signature) < 22:
                return
            if self._clock() - self._ai_last_submit < 5.0:
                return
        if worker.busy and not force:
            return
        request_id = worker.submit(image, frame_index)
        self._ai_signatures = {request_id: signature}
        self._ai_last_submit = self._clock()
        self._ai_request_count += 1

    def _poll_guidance(self, current_signature: bytes) -> SceneGuidance | None:
        worker = self.guidance_worker
        if not self.ai_guidance_enabled or worker is None:
            return None
        result = worker.take_latest()
        if result is None:
            return None
        self._ai_inference_times.append(result.elapsed_ms)
        request_signature = self._ai_signatures.pop(result.request_id, None)
        if result.error:
            print(
                f"AI scene analysis failed ({result.error}); continuing without new guidance.",
                file=sys.stderr,
            )
            return None
        if result.guidance is None or request_signature is None:
            return None
        if signature_difference(request_signature, current_signature) > 48:
            # The request finished after the scene changed. Never attach its
            # masks to a different shot; the caller may submit a fresh frame.
            self._ai_result_stale = True
            return None
        self._ai_last_signature = current_signature
        self._ai_update_count += 1
        return result.guidance

    def run(self, max_frames: int | None = None) -> VideoPlaybackSnapshot:
        """Play until EOF/window close, or an optional rendered-frame limit."""
        if max_frames is not None and (
            not isinstance(max_frames, int) or isinstance(max_frames, bool) or max_frames < 1
        ):
            raise ValueError("Maximum frame count must be positive or None.")
        if self._origin is None:
            self._origin = self._clock()
        rendered_this_run = 0
        try:
            pending = self._next_frame()
            if pending is None:
                raise VideoSourceError(f"Video contains no decodable frames: {self.source.path}")
            self._submit_guidance(pending.image, pending.index, force=True)
            while pending is not None and (
                max_frames is None or rendered_this_run < max_frames
            ):
                if not self.renderer.process_events():
                    break
                if self._commands():
                    pending = self._next_frame()
                    if pending is None:
                        break
                    # Restart clears the old AI scene signature; request fresh
                    # guidance for the restarted first frame.
                    self._submit_guidance(pending.image, pending.index, force=True)
                    continue
                if self.paused:
                    self._sleeper(0.01)
                    continue

                deadline = self._deadline(pending.timestamp)
                now = self._clock()
                if deadline > now:
                    self._sleeper(min(deadline - now, 0.01))
                    continue

                # Drop stale due frames and render the newest one. Keep only
                # one future frame; the cap prevents decode catch-up monopolizing
                # the window when the decoder itself cannot sustain the source.
                selected = pending
                pending = self._next_frame()
                skipped = 0
                while (
                    pending is not None
                    and self._deadline(pending.timestamp) <= self._clock()
                    and skipped < self.max_catch_up_frames
                ):
                    selected = pending
                    self.dropped_frames += 1
                    skipped += 1
                    pending = self._next_frame()

                cells = self.analyzer.convert(selected.image)
                current_signature = (
                    scene_signature(selected.image) if self.ai_guidance_enabled else b""
                )
                completed_guidance = self._poll_guidance(current_signature)
                if self.analyzer.last_scene_cut:
                    self.analyzer.set_guidance(None)
                    self._ai_last_signature = None
                    self._submit_guidance(selected.image, selected.index, force=True)
                elif self._ai_result_stale:
                    self._ai_result_stale = False
                    self._submit_guidance(selected.image, selected.index, force=True)
                elif completed_guidance is not None:
                    # Apply after the current conversion so the supplied mask
                    # becomes the tracking anchor for the following frame.
                    self.analyzer.set_guidance(completed_guidance)
                elif self._ai_last_signature is not None and signature_difference(
                    current_signature, self._ai_last_signature
                ) >= 22:
                    self._submit_guidance(selected.image, selected.index)
                self._glyph_matching_times.append(self.analyzer.glyph_matching_ms)
                self._color_reconstruction_times.append(
                    self.analyzer.color_reconstruction_ms
                )
                self._conversion_times.append(
                    (
                        self.analyzer.conversion_ms
                        + self.analyzer.glyph_matching_ms
                        + self.analyzer.color_reconstruction_ms
                    ) / 1000.0
                )
                self._analysis_times.append(self.analyzer.analysis_ms)
                self._flow_times.append(self.analyzer.optical_flow_ms)
                rendered = VideoPlaybackFrame(
                    selected.timestamp, tuple(tuple(row) for row in cells)
                )
                started = self._clock()
                self.renderer.render_frame(rendered, None)
                completed = self._clock()
                self._render_times.append(max(0.0, completed - started))
                self._processing_times.append(
                    max(0.0, self._conversion_times[-1]
                        + self._analysis_times[-1] / 1000.0
                        + self._flow_times[-1] / 1000.0 + self._render_times[-1])
                )
                self._latencies.append(max(0.0, completed - self._deadline(selected.timestamp)))
                self._completed_at.append(completed)
                self.frames_rendered += 1
                rendered_this_run += 1
        finally:
            self.source.close()
            self.renderer.close()
            if self.guidance_worker is not None:
                self.guidance_worker.close()
        return self._snapshot()
