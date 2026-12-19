"""Timestamp-paced playback of already-rasterized wallpaper video frames.

This module intentionally imports neither the converter nor the direction,
glyph-matching, color-solving, animation, or AI analysis modules.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
import time
from typing import Any, Callable

from video_source import RasterVideoFrame, VideoFrame, VideoSource, VideoSourceError


@dataclass(frozen=True, slots=True)
class CachedPlaybackStats:
    actual_fps: float
    decoding_ms: float
    displaying_ms: float
    playback_latency_ms: float
    frames_rendered: int
    dropped_frames: int


def _is_finite_number(value: object) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


class CachedVideoPlayback:
    """Decode cached rasters incrementally and present them on the wallpaper."""

    def __init__(
        self,
        source: VideoSource,
        renderer: Any,
        *,
        speed: float = 1.0,
        loop: bool = False,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
        max_catch_up_frames: int = 120,
        duration: float | None = None,
        frame_rate: float | None = None,
    ) -> None:
        if not _is_finite_number(speed) or speed <= 0:
            raise ValueError("Playback speed must be finite and greater than zero.")
        if (
            not isinstance(max_catch_up_frames, int)
            or isinstance(max_catch_up_frames, bool)
            or max_catch_up_frames < 1
        ):
            raise ValueError("Catch-up limit must be a positive integer.")

        def _validate_explicit(value, name: str) -> float | None:
            if value is None:
                return None
            if not _is_finite_number(value) or value <= 0:
                raise ValueError(f"{name} must be finite and greater than zero.")
            return float(value)

        explicit_duration = _validate_explicit(duration, "Playback duration")
        explicit_frame_rate = _validate_explicit(frame_rate, "Frame rate")
        source_metadata = getattr(source, "metadata", None)
        source_duration = getattr(source_metadata, "duration", None)
        source_frame_rate = getattr(source_metadata, "frame_rate", None)
        # Unknown/missing duration is represented by 0.0 and derived from
        # timestamps on first loop; explicit values must be finite and positive.
        if explicit_duration is not None:
            loop_duration = explicit_duration
        elif _is_finite_number(source_duration) and source_duration > 0:
            loop_duration = float(source_duration)
        else:
            loop_duration = 0.0
        if explicit_frame_rate is not None:
            resolved_frame_rate = explicit_frame_rate
        elif _is_finite_number(source_frame_rate) and source_frame_rate > 0:
            resolved_frame_rate = float(source_frame_rate)
        else:
            resolved_frame_rate = 30.0

        self.source = source
        self.renderer = renderer
        self.speed = float(speed)
        self.loop = loop
        self.max_catch_up_frames = max_catch_up_frames
        self._clock = clock
        self._sleeper = sleeper
        decode_raster = getattr(source, "next_raster_frame", None)
        render_raster = getattr(renderer, "render_rgb_raster", None)
        self._render_rgb_raster = (
            render_raster if callable(decode_raster) and callable(render_raster) else None
        )
        self._decoder = decode_raster if self._render_rgb_raster else lambda: next(self.source)
        self.paused = False
        self._paused_at: float | None = None
        self._origin: float | None = None
        self._first_timestamp: float | None = None
        self._last_timestamp: float | None = None
        self._loop_offset = 0.0
        self._loop_duration = loop_duration
        self._frame_rate = resolved_frame_rate
        self._decode_times: deque[float] = deque(maxlen=120)
        self._display_times: deque[float] = deque(maxlen=120)
        self._latencies: deque[float] = deque(maxlen=120)
        self._completed_at: deque[float] = deque(maxlen=120)
        self.frames_rendered = 0
        self.dropped_frames = 0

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
        self._origin = self._clock()
        self._first_timestamp = None
        self._last_timestamp = None
        self._loop_offset = 0.0
        self.paused = False
        self._paused_at = None

    def _decode_next(self) -> VideoFrame | RasterVideoFrame | None:
        started = self._clock()
        try:
            frame = self._decoder()
        except StopIteration:
            frame = None
        finally:
            self._decode_times.append(max(0.0, self._clock() - started))
        if frame is not None:
            if self._first_timestamp is None:
                self._first_timestamp = frame.timestamp
            self._last_timestamp = frame.timestamp
        return frame

    def _loop_source(self) -> VideoFrame | RasterVideoFrame | None:
        if not self.loop or self._first_timestamp is None:
            return None
        if self._loop_duration <= 0:
            end = self._last_timestamp or self._first_timestamp
            rate = self._frame_rate
            self._loop_duration = max(1 / rate, end - self._first_timestamp + 1 / rate)
        self.source.restart()
        self._loop_offset += self._loop_duration
        return self._decode_next()

    def _next_frame(self) -> VideoFrame | RasterVideoFrame | None:
        frame = self._decode_next()
        return self._loop_source() if frame is None else frame

    def _deadline(self, timestamp: float) -> float:
        if self._origin is None or self._first_timestamp is None:
            raise RuntimeError("Cached video playback clock is not initialized.")
        relative = self._loop_offset + timestamp - self._first_timestamp
        return self._origin + relative / self.speed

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

    @staticmethod
    def _mean(values: deque[float]) -> float:
        return sum(values) / len(values) if values else 0.0

    def snapshot(self) -> CachedPlaybackStats:
        fps = 0.0
        if len(self._completed_at) > 1:
            elapsed = self._completed_at[-1] - self._completed_at[0]
            if elapsed > 0:
                fps = (len(self._completed_at) - 1) / elapsed
        return CachedPlaybackStats(
            fps,
            self._mean(self._decode_times) * 1000,
            self._mean(self._display_times) * 1000,
            self._mean(self._latencies) * 1000,
            self.frames_rendered,
            self.dropped_frames,
        )

    def run(self, max_frames: int | None = None) -> CachedPlaybackStats:
        if max_frames is not None and (
            not isinstance(max_frames, int)
            or isinstance(max_frames, bool)
            or max_frames < 1
        ):
            raise ValueError("Maximum frame count must be positive or None.")
        local_count = 0
        try:
            pending = self._next_frame()
            if pending is None:
                raise VideoSourceError("Cached video contains no decodable frames.")
            # Opening/prerolling the decoder can take a frame interval or more.
            # Start the media clock only after the first frame is available.
            if self._origin is None:
                self._origin = self._clock()
            while pending is not None and (max_frames is None or local_count < max_frames):
                if not self.renderer.process_events():
                    break
                if self._commands():
                    pending = self._next_frame()
                    if pending is None:
                        break
                    self._origin = self._clock()
                    continue
                if self.paused:
                    self._sleeper(0.01)
                    continue
                deadline = self._deadline(pending.timestamp)
                now = self._clock()
                if deadline > now:
                    self._sleeper(min(deadline - now, 0.01))
                    continue

                selected = pending
                pending = self._next_frame()
                skipped = 0
                while (
                    pending is not None
                    and self._deadline(pending.timestamp) <= self._clock()
                    and skipped < self.max_catch_up_frames
                ):
                    selected = pending
                    pending = self._next_frame()
                    self.dropped_frames += 1
                    skipped += 1

                displayed_at = self._clock()
                if isinstance(selected, RasterVideoFrame):
                    self._render_rgb_raster(
                        selected.pixels, selected.width, selected.height, selected.row_stride
                    )
                else:
                    self.renderer.render_raster_image(selected.image)
                completed = self._clock()
                self._display_times.append(max(0.0, completed - displayed_at))
                self._latencies.append(max(0.0, completed - self._deadline(selected.timestamp)))
                self._completed_at.append(completed)
                self.frames_rendered += 1
                local_count += 1
        finally:
            self.source.close()
            self.renderer.close()
        return self.snapshot()


__all__ = ["CachedPlaybackStats", "CachedVideoPlayback"]
