"""Timestamp-driven video playback, conversion, and renderer orchestration.

Video frames contain their own motion. This module deliberately does not import
or call AnimationEngine; it converts each decoded frame once and sends its
cells straight to the supplied renderer.
"""

from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Mapping

import converter
from video_source import VideoFrame, VideoSource, VideoSourceError
from video_analysis import GlyphProfile, VideoFrameAnalyzer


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
        if glyph_profiles is None:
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
            convert_frame=convert_frame,
        )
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
        )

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
            while pending is not None and (
                max_frames is None or rendered_this_run < max_frames
            ):
                if not self.renderer.process_events():
                    break
                if self._commands():
                    pending = self._next_frame()
                    if pending is None:
                        break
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
                self._conversion_times.append(self.analyzer.conversion_ms / 1000.0)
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
        return self._snapshot()
