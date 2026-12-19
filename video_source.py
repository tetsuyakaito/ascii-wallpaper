"""Incremental video decoding through PyAV/FFmpeg.

The current frame can be returned as a Pillow image or packed RGB. Frame PTS values
are retained as seconds; the source never accumulates decoded frames.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from PIL import Image


class VideoSourceError(ValueError):
    """Unsupported, corrupt, or undecodable video input."""


@dataclass(frozen=True, slots=True)
class VideoMetadata:
    width: int
    height: int
    frame_rate: float | None
    duration: float | None
    start_time: float
    codec: str | None


@dataclass(frozen=True, slots=True)
class VideoFrame:
    image: Image.Image
    timestamp: float
    index: int
    timestamp_estimated: bool = False


@dataclass(frozen=True, slots=True)
class RasterVideoFrame:
    pixels: bytes
    width: int
    height: int
    row_stride: int
    timestamp: float


class VideoSource:
    """A context-managed, single-pass, incremental video frame source."""

    def __init__(self, path: str | Path, *, av_module: Any | None = None) -> None:
        self.path = Path(path)
        if not self.path.exists():
            raise FileNotFoundError(f"Video does not exist: {self.path}")
        if not self.path.is_file():
            raise VideoSourceError(f"Video path is not a file: {self.path}")
        if av_module is None:
            try:
                import av as av_module
            except ImportError as error:
                raise RuntimeError(
                    "PyAV is required for video input; install dependencies from requirements.txt."
                ) from error
        self._av = av_module
        self._container: Any | None = None
        self._stream: Any | None = None
        self._decoder: Iterator[Any] | None = None
        self._closed = False
        self._index = 0
        try:
            self._open()
        except Exception as error:
            self.close()
            if isinstance(error, (FileNotFoundError, VideoSourceError)):
                raise
            raise VideoSourceError(f"Could not open or decode video {self.path}: {error}") from error

    def _open(self) -> None:
        container = self._av.open(str(self.path), mode="r")
        self._container = container
        try:
            streams = container.streams.video
            if not streams:
                raise VideoSourceError(f"No video stream found in {self.path}.")
            stream = streams[0]
            self._stream = stream
            context = stream.codec_context
            width, height = int(context.width or 0), int(context.height or 0)
            if width < 1 or height < 1:
                raise VideoSourceError(
                    f"Video stream has invalid dimensions: {width}x{height}."
                )

            rate = stream.average_rate or stream.base_rate or stream.guessed_rate
            frame_rate = float(rate) if rate is not None and float(rate) > 0 else None
            if stream.duration is not None and stream.time_base is not None:
                duration = float(stream.duration * stream.time_base)
            elif container.duration is not None:
                duration = float(container.duration / self._av.time_base)
            else:
                duration = None
            start_time = (
                float(stream.start_time * stream.time_base)
                if stream.start_time is not None and stream.time_base is not None
                else 0.0
            )
            self._decoder = iter(container.decode(stream))
            self._index = 0
            self.metadata = VideoMetadata(
                width, height, frame_rate, duration, start_time,
                getattr(context, "name", None),
            )
            self._closed = False
        except Exception:
            # A failure part-way through opening must not leak the container
            # or stream references assigned above.
            try:
                self._close_resources()
            except Exception:
                pass
            raise

    def __iter__(self) -> VideoSource:
        return self

    def _read_frame(self) -> tuple[Any, float, bool]:
        if self._closed or self._decoder is None or self._stream is None:
            raise StopIteration
        try:
            decoded = next(self._decoder)
        except StopIteration:
            raise
        except Exception as error:
            raise VideoSourceError(f"Decode failed for {self.path}: {error}") from error

        estimated = False
        frame_time_base = getattr(decoded, "time_base", None) or self._stream.time_base
        pts = getattr(decoded, "pts", None)
        if pts is not None and frame_time_base is not None:
            timestamp = float(pts * frame_time_base)
        else:
            decoded_time = getattr(decoded, "time", None)
            if decoded_time is not None:
                timestamp = float(decoded_time)
            elif self.metadata.frame_rate:
                timestamp = self.metadata.start_time + self._index / self.metadata.frame_rate
                estimated = True
            else:
                raise VideoSourceError(
                    f"Frame {self._index} in {self.path} has no presentation timestamp."
                )
        return decoded, timestamp, estimated

    def __next__(self) -> VideoFrame:
        decoded, timestamp, estimated = self._read_frame()
        try:
            image = decoded.to_image()
            if image.mode != "RGB":
                image = image.convert("RGB")
        except Exception as error:
            raise VideoSourceError(
                f"Could not convert decoded frame {self._index} to RGB: {error}"
            ) from error
        frame = VideoFrame(image, timestamp, self._index, estimated)
        self._index += 1
        return frame

    def next_raster_frame(self) -> RasterVideoFrame:
        """Decode directly to RGB bytes for a stride-aware display, without Pillow."""
        decoded, timestamp, _estimated = self._read_frame()
        try:
            rgb = decoded.reformat(format="rgb24")
            plane = rgb.planes[0]
            frame = RasterVideoFrame(
                bytes(plane), rgb.width, rgb.height, plane.line_size, timestamp
            )
        except Exception as error:
            raise VideoSourceError(
                f"Could not convert decoded frame {self._index} to RGB: {error}"
            ) from error
        self._index += 1
        return frame

    def _close_resources(self) -> None:
        stream = self._stream
        self._decoder = None
        self._stream = None
        if stream is not None:
            close_stream = getattr(stream, "close", None)
            if callable(close_stream):
                try:
                    close_stream()
                except Exception:
                    pass
        container = self._container
        self._container = None
        if container is not None:
            container.close()

    def restart(self) -> None:
        """Reopen the container and reset decoding to the first frame."""
        self._closed = True
        self._close_resources()
        try:
            self._open()
        except Exception as error:
            self.close()
            if isinstance(error, VideoSourceError):
                raise
            raise VideoSourceError(f"Could not restart video {self.path}: {error}") from error

    def close(self) -> None:
        self._closed = True
        self._close_resources()

    def __enter__(self) -> VideoSource:
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()
