"""Crash-safe, lossless pre-rendered video cache for wallpaper playback.

The cached media contains final RGB rasters, not ASCII cells. A cache hit can
therefore be decoded and displayed without importing or invoking the image
converter, glyph matcher, direction analyzer, or AI guidance worker.
"""

from __future__ import annotations

from contextlib import AbstractContextManager, contextmanager
from collections import deque
from dataclasses import asdict, dataclass, fields as dataclass_fields
import errno
from fractions import Fraction
from functools import lru_cache
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import time
import uuid
from typing import Any, Callable, Iterator, Mapping

from PIL import Image

from render_presets import RenderPreset
from video_source import VideoSource, VideoSourceError


# The raster cache is a fixed 1920x1080 centered-contain canvas. Wallpaper
# display output is contained inside the active monitor viewport at playback
# time, so a different monitor resolution or aspect ratio is letterboxed /
# scaled without distortion and the cache identity stays monitor-independent.
# Changing the raster resolution requires bumping CACHE_ALGORITHM_VERSION.
PRE_RENDER_RESOLUTION = (1920, 1080)
# Bumped whenever matcher / direction / guidance output changes cached pixels.
# v4: ink-only glyphs are fitted against the actual canvas, not an unpainted
# local estimate. Older caches must never alias the corrected output.
CACHE_ALGORITHM_VERSION = "wallpaper-ascii-raster-v4"
GLYPH_MATCHER_VERSION = "font-atlas-pixel-and-direction-v4"
# RGB H.264 at CRF 0 is lossless. It preserves rendered pixels while using
# inter-frame compression, which is smaller and faster than PNG-in-AVI.
VIDEO_ENCODER = "libx264rgb"
VIDEO_CODEC = "h264"
VIDEO_CONTAINER = "matroska"
VIDEO_PIXEL_FORMAT = "rgb24"
VIDEO_SUFFIX = ".mkv"
_CACHE_NAME = re.compile(r"^[a-f0-9]{64}\.(?:avi|mkv)$")
_TEMPORARY_NAME = re.compile(r"^[a-f0-9]{64}\.tmp-[^/]+$")
_CACHE_LOCK_TIMEOUT_SECONDS = 15.0
_CACHE_LOCK_POLL_SECONDS = 0.1


class VideoCacheError(RuntimeError):
    """A persistent pre-rendered video could not be created or validated."""


class VideoEncoderUnavailableError(VideoCacheError):
    """The lossless H.264 RGB encoder needed to build a cache is unavailable."""


@lru_cache(maxsize=1)
def probe_video_encoder() -> tuple[bool, str]:
    """Return (available, reason) for the lossless H.264 RGB encoder."""
    try:
        import av  # noqa: F401
    except ImportError:
        return False, "PyAV is not installed"
    try:
        from av.codec import Codec

        codec = Codec(VIDEO_ENCODER, "w")
    except Exception as error:
        return False, f"{VIDEO_ENCODER} is not available in this PyAV/FFmpeg build ({error})"
    if codec is None or getattr(codec, "name", None) != VIDEO_ENCODER:
        return False, f"{VIDEO_ENCODER} is not available in this PyAV/FFmpeg build"
    return True, ""


def ensure_video_encoder_available() -> None:
    """Raise a clear error when the cache encoder cannot be used."""
    available, reason = probe_video_encoder()
    if not available:
        raise VideoEncoderUnavailableError(
            f"Lossless H.264 RGB cache encoding requires {VIDEO_ENCODER}: {reason}. "
            "Use --live to render without the persistent cache."
        )


def _fsync_directory(directory: Path) -> None:
    directory_fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def _cleanup_temporary_files(directory: Path) -> None:
    """Remove crashed generations' temporary files while holding the lock."""
    try:
        candidates = list(directory.iterdir())
    except OSError:
        return
    for candidate in candidates:
        if _TEMPORARY_NAME.fullmatch(candidate.name) and candidate.is_file():
            try:
                candidate.unlink()
            except OSError:
                pass


def _sanitized_ai_metrics(value: Any) -> dict[str, Any]:
    """Keep only well-formed legacy AI metrics instead of copying blindly."""
    if not isinstance(value, Mapping):
        return {}
    sanitized: dict[str, Any] = {}
    enabled = value.get("enabled")
    if isinstance(enabled, bool):
        sanitized["enabled"] = enabled
    for key in ("requests", "updates_applied"):
        count = value.get(key)
        if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
            sanitized[key] = count
    inference = value.get("inference_seconds")
    if (
        isinstance(inference, (int, float))
        and not isinstance(inference, bool)
        and math.isfinite(inference)
        and inference >= 0
    ):
        sanitized["inference_seconds"] = float(inference)
    latency = value.get("latency_ms")
    if isinstance(latency, list):
        values = [
            float(item)
            for item in latency
            if isinstance(item, (int, float))
            and not isinstance(item, bool)
            and math.isfinite(item)
            and item >= 0
        ]
        if len(values) == len(latency):
            sanitized["latency_ms"] = values
    return sanitized


@dataclass(frozen=True, slots=True)
class CacheIdentity:
    source_path: Path
    source_sha256: str
    settings: dict[str, Any]
    key: str
    source_directory: Path


@dataclass(frozen=True, slots=True)
class CacheEntry:
    video_path: Path
    metadata_path: Path
    metadata: dict[str, Any]


@dataclass(frozen=True, slots=True)
class CacheBuildStats:
    frames: int
    elapsed_seconds: float
    decode_seconds: float
    conversion_seconds: float
    direction_seconds: float
    glyph_matching_seconds: float
    color_reconstruction_seconds: float
    rasterization_seconds: float
    encoding_seconds: float
    validation_seconds: float
    output_bytes: int
    timestamp_error_max_seconds: float
    ai_requests: int
    ai_guidance_updates: int
    ai_inference_seconds: float


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def sha256_file(path: str | Path, *, chunk_size: int = 1024 * 1024) -> str:
    """Hash a file incrementally so source video size does not affect RAM use."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        while chunk := source.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def _default_cache_root() -> Path:
    configured = os.environ.get("XDG_CACHE_HOME")
    base = Path(configured).expanduser() if configured else Path.home() / ".cache"
    return base / "ascii-wallpaper" / "pre-rendered"


class PreRenderedVideoCache:
    """Manage cache identity, validation, locking, and safe cache clearing."""

    def __init__(self, root: str | Path | None = None) -> None:
        self.root = Path(root).expanduser() if root is not None else _default_cache_root()

    def identify(
        self, source_path: str | Path, settings: Mapping[str, Any]
    ) -> CacheIdentity:
        source = Path(source_path).expanduser().resolve()
        if not source.is_file():
            raise FileNotFoundError(f"Video does not exist or is not a file: {source}")
        source_digest = sha256_file(source)
        canonical_settings = json.loads(_canonical_bytes(dict(settings)))
        source_key = hashlib.sha256(os.fsencode(str(source))).hexdigest()[:32]
        key = hashlib.sha256(_canonical_bytes({
            "source_sha256": source_digest,
            "settings": canonical_settings,
        })).hexdigest()
        return CacheIdentity(
            source,
            source_digest,
            canonical_settings,
            key,
            self.root / source_key,
        )

    def locked(self, identity: CacheIdentity) -> AbstractContextManager[None]:
        return self._locked_source(identity.source_directory, identity.source_path)

    @contextmanager
    def _locked_source(self, directory: Path, source: Path) -> Iterator[None]:
        # Different widths/settings share a lock: cleanup and --clear-cache
        # touch multiple entries at once. Never unlink the lock file itself.
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / ".cache.lock").open("a+b") as lock_file:
            deadline = None
            while True:
                try:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as error:
                    if error.errno not in (errno.EACCES, errno.EAGAIN):
                        raise
                    now = time.monotonic()
                    if deadline is None:
                        deadline = now + _CACHE_LOCK_TIMEOUT_SECONDS
                        print(
                            f"Waiting for the video cache lock for {source.name!r}. "
                            "Another process is using this cache. Press Ctrl+C to cancel.",
                            file=sys.stderr,
                            flush=True,
                        )
                    remaining = deadline - now
                    if remaining <= 0:
                        raise VideoCacheError(
                            f"The video cache for {source.name!r} is still locked after "
                            f"{_CACHE_LOCK_TIMEOUT_SECONDS:g}s. Let the other wallpaper "
                            "command finish or stop it, then retry."
                        ) from None
                    time.sleep(min(_CACHE_LOCK_POLL_SECONDS, remaining))
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def paths(self, identity: CacheIdentity) -> tuple[Path, Path]:
        return (
            identity.source_directory / f"{identity.key}{VIDEO_SUFFIX}",
            identity.source_directory / f"{identity.key}.json",
        )

    def lookup(self, identity: CacheIdentity) -> CacheEntry | None:
        """Validate a committed entry while holding the source cache lock."""
        if not identity.source_directory.exists():
            return None
        with self.locked(identity):
            return self._lookup_unlocked(identity)

    def _lookup_unlocked(self, identity: CacheIdentity) -> CacheEntry | None:
        video_path, metadata_path = self.paths(identity)
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            stat = video_path.stat()
            if (
                metadata.get("complete") is not True
                or metadata.get("cache_key") != identity.key
                or metadata.get("source_sha256") != identity.source_sha256
                or metadata.get("settings") != identity.settings
                or metadata.get("output_bytes") != stat.st_size
                or metadata.get("output_mtime_ns") != stat.st_mtime_ns
            ):
                return None
            import av

            container = av.open(str(video_path), mode="r")
            try:
                streams = container.streams.video
                if not streams:
                    return None
                stream = streams[0]
                expected = tuple(metadata.get("output_resolution", ()))
                actual = (int(stream.codec_context.width), int(stream.codec_context.height))
                if (
                    actual != expected
                    or getattr(stream.codec_context, "name", None) != VIDEO_CODEC
                ):
                    return None
                first = next(container.decode(stream), None)
                if first is None or (first.width, first.height) != actual:
                    return None
            finally:
                container.close()
            return CacheEntry(video_path, metadata_path, metadata)
        except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
            return None
        except Exception:
            # Invalid/truncated codec data makes this a cache miss. A new
            # generation is written beside it and promoted only after checks.
            return None

    def open_cached_source(self, identity: CacheIdentity, entry: CacheEntry | None = None):
        """Revalidate and open a cache entry for playback without a clear race."""
        with self.locked(identity):
            fresh = self._lookup_unlocked(identity)
            if fresh is None:
                raise VideoCacheError(
                    "The cached video disappeared or changed before playback could start."
                )
            try:
                from video_source import VideoSource

                return VideoSource(fresh.video_path)
            except Exception as error:
                raise VideoCacheError(f"Could not open cached video: {error}") from error

    def find_legacy_lossless_entry(self, identity: CacheIdentity) -> CacheEntry | None:
        """Find an exact-settings PNG/AVI cache that can be losslessly repacked."""
        if not identity.source_directory.is_dir():
            return None
        with self.locked(identity):
            return self._find_legacy_lossless_entry_unlocked(identity)

    def _find_legacy_lossless_entry_unlocked(
        self, identity: CacheIdentity
    ) -> CacheEntry | None:
        current_settings = dict(identity.settings)
        current_settings.pop("video", None)
        expected_legacy_video = {
            "container": "avi",
            "codec": "png",
            "pixel_format": "rgb24",
            "audio": False,
        }
        for metadata_path in identity.source_directory.glob("*.json"):
            if not re.fullmatch(r"[a-f0-9]{64}\.json", metadata_path.name):
                continue
            try:
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                old_settings = dict(metadata.get("settings", {}))
                old_video_settings = old_settings.pop("video", None)
                video_path = metadata_path.with_suffix(".avi")
                stat = video_path.stat()
                if (
                    metadata.get("complete") is not True
                    or metadata.get("cache_key") != metadata_path.stem
                    or metadata.get("source_path") != str(identity.source_path)
                    or metadata.get("source_sha256") != identity.source_sha256
                    or old_settings != current_settings
                    or old_video_settings != expected_legacy_video
                    or metadata.get("output_bytes") != stat.st_size
                    or metadata.get("output_mtime_ns") != stat.st_mtime_ns
                    or tuple(metadata.get("output_resolution", ()))
                    != tuple(identity.settings.get("output_resolution", ()))
                ):
                    continue
                import av

                container = av.open(str(video_path), mode="r")
                try:
                    streams = container.streams.video
                    if not streams:
                        continue
                    stream = streams[0]
                    if (
                        getattr(stream.codec_context, "name", None) != "png"
                        or (int(stream.codec_context.width), int(stream.codec_context.height))
                        != tuple(metadata["output_resolution"])
                        or next(container.decode(stream), None) is None
                    ):
                        continue
                finally:
                    container.close()
                return CacheEntry(video_path, metadata_path, metadata)
            except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
                continue
            except Exception:
                continue
        return None

    def clear_source(self, source_path: str | Path) -> tuple[int, int]:
        """Remove only this application's generated entries for one source."""
        source = Path(source_path).expanduser().resolve()
        source_key = hashlib.sha256(os.fsencode(str(source))).hexdigest()[:32]
        source_directory = self.root / source_key
        if not source_directory.exists():
            return 0, 0
        removed, removed_bytes = 0, 0
        with self._locked_source(source_directory, source):
            for candidate in source_directory.iterdir():
                if candidate.name == ".cache.lock":
                    continue
                owned_entry = (
                    _CACHE_NAME.fullmatch(candidate.name)
                    or re.fullmatch(r"[a-f0-9]{64}\.json", candidate.name)
                    or _TEMPORARY_NAME.fullmatch(candidate.name)
                )
                if not owned_entry or not candidate.is_file():
                    continue
                try:
                    removed_bytes += candidate.stat().st_size
                    candidate.unlink()
                    removed += 1
                except FileNotFoundError:
                    pass
            _fsync_directory(source_directory)
        return removed, removed_bytes


def make_render_settings(
    *,
    source_size: tuple[int, int],
    grid_size: tuple[int, int],
    output_resolution: tuple[int, int],
    font_path: str | Path,
    font_size: int,
    antialias: bool,
    cell_size: tuple[int, int],
    charset: str,
    color_mode: str,
    background_color: tuple[int, int, int],
    monochrome_color: tuple[int, int, int],
    char_aspect_ratio: float,
    width_override: int | None,
    ai_guidance_enabled: bool = False,
    ai_model: str | None = None,
    render_preset: RenderPreset | None = None,
) -> dict[str, Any]:
    """Build the complete, stable set of options that affect cached pixels.

    ``charset`` is preserved exactly as supplied by the caller; the preset
    metadata records the quality profile's own charset and background-fill
    decision so quality variants (including ``--glyph-only``) get distinct
    cache identities.
    """
    font_file = Path(font_path).resolve()
    try:
        import cv2

        flow_backend = f"opencv-{cv2.__version__}"
    except ImportError:
        flow_backend = "no-opencv"
    return {
        "algorithm_version": CACHE_ALGORITHM_VERSION,
        "source_dimensions": list(source_size),
        "output_resolution": list(output_resolution),
        "output_grid": list(grid_size),
        "width_override": width_override,
        "font": {
            "path": str(font_file),
            "sha256": sha256_file(font_file),
            "size": font_size,
            "antialias": antialias,
            "cell_size": list(cell_size),
        },
        "glyphs": {
            "charset": charset,
            "matcher": GLYPH_MATCHER_VERSION,
        },
        "color": {
            "mode": color_mode,
            "background": list(background_color),
            "monochrome_foreground": list(monochrome_color),
            "reconstruction": False,
        },
        "geometry": {
            "char_aspect_ratio": char_aspect_ratio,
            "fit": "centered-contain",
            "crop": False,
        },
        "render": (
            render_preset.as_metadata() if render_preset is not None else None
        ),
        "direction": {"enabled": True, "algorithm": "structure-tensor-v1"},
        "temporal_stability": {
            "enabled": True,
            "flow_backend": flow_backend,
            "algorithm": "farneback-cell-warp-v1",
        },
        # Cache playback never makes remote API calls. First render may opt in
        # to Gemini; its identity is explicit so guided output never aliases
        # a non-AI cache.
        "ai_guidance": (
            {
                "enabled": True,
                "provider": "gemini",
                "model": ai_model,
                "analysis_version": "scene-guidance-v1",
            }
            if ai_guidance_enabled else False
        ),
        "video": {
            "container": VIDEO_CONTAINER,
            "codec": VIDEO_CODEC,
            "encoder": VIDEO_ENCODER,
            "pixel_format": VIDEO_PIXEL_FORMAT,
            "encoder_options": {"crf": "0", "preset": "ultrafast"},
            "audio": False,
        },
    }


def _render_preset_from_settings(
    settings: Mapping[str, Any],
) -> RenderPreset | None:
    """Reconstruct the render preset recorded in a cache identity, if valid."""
    metadata = settings.get("render")
    if not isinstance(metadata, Mapping):
        return None
    field_names = tuple(field.name for field in dataclass_fields(RenderPreset))
    if any(name not in metadata for name in field_names):
        return None
    try:
        preset = RenderPreset(**{name: metadata[name] for name in field_names})
    except (TypeError, ValueError):
        return None
    if (
        not isinstance(preset.name, str)
        or not isinstance(preset.charset, str)
        or not preset.charset
        or not isinstance(preset.background_fill, bool)
    ):
        return None
    return preset


def _atomic_write_json(path: Path, value: Mapping[str, Any]) -> None:
    temporary = path.with_name(f"{path.stem}.tmp-{os.getpid()}-{uuid.uuid4().hex}.json")
    try:
        with temporary.open("x", encoding="utf-8") as target:
            json.dump(value, target, sort_keys=True, indent=2)
            target.write("\n")
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)


def repack_legacy_cache(
    cache: PreRenderedVideoCache,
    identity: CacheIdentity,
    legacy: CacheEntry,
) -> tuple[CacheEntry, CacheBuildStats, bool]:
    """Losslessly upgrade an identical PNG/AVI cache without ASCII rerendering.

    The decoded legacy pixels, frame count, and timestamps are checked against
    the legacy metadata before promotion. The old raster and metadata are
    removed only after the new MKV has been fully decoded, pixel/timestamp
    checked, and atomically committed.
    """
    try:
        import av
    except ImportError as error:
        raise VideoEncoderUnavailableError(
            "PyAV with libx264rgb is required to repack the cache."
        ) from error

    video_path, metadata_path = cache.paths(identity)
    temporary_path = identity.source_directory / (
        f"{identity.key}.tmp-{os.getpid()}-{uuid.uuid4().hex}{VIDEO_SUFFIX}"
    )
    started = time.perf_counter()
    decode_seconds = encoding_seconds = validation_seconds = 0.0
    frame_count = 0
    max_timestamp_error = 0.0
    first_timestamp: float | None = None
    last_pts = -1
    timestamp_digest = hashlib.sha256()
    raster_digest = hashlib.sha256()
    container = None

    with cache.locked(identity):
        existing = cache._lookup_unlocked(identity)
        if existing is not None:
            empty = CacheBuildStats(
                0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
                existing.video_path.stat().st_size, 0, 0, 0, 0,
            )
            return existing, empty, True
        ensure_video_encoder_available()
        _cleanup_temporary_files(identity.source_directory)
        video_committed = False
        succeeded = False
        try:
            expected_resolution = tuple(identity.settings["output_resolution"])
            if not legacy.video_path.is_file() or not legacy.metadata_path.is_file():
                raise VideoCacheError("The old raster cache disappeared before repacking.")
            legacy_metadata = legacy.metadata
            if (
                legacy_metadata.get("source_path") != str(identity.source_path)
                or legacy_metadata.get("source_sha256") != identity.source_sha256
            ):
                raise VideoCacheError(
                    "Legacy cache metadata does not match the requested source."
                )
            if tuple(legacy_metadata.get("output_resolution", ())) != expected_resolution:
                raise VideoCacheError(
                    "Legacy cache resolution does not match the render settings."
                )
            expected_rgb_digest = legacy_metadata.get("rendered_rgb_sha256")
            if (
                not isinstance(expected_rgb_digest, str)
                or not re.fullmatch(r"[a-f0-9]{64}", expected_rgb_digest)
            ):
                raise VideoCacheError(
                    "Legacy cache metadata is missing a valid rendered RGB digest."
                )
            expected_frame_count = legacy_metadata.get("output_frame_count")
            if (
                not isinstance(expected_frame_count, int)
                or isinstance(expected_frame_count, bool)
                or expected_frame_count < 1
            ):
                raise VideoCacheError(
                    "Legacy cache metadata is missing a valid frame count."
                )
            legacy_timestamp_error = legacy_metadata.get("timestamp_error_max_seconds")
            if (
                not isinstance(legacy_timestamp_error, (int, float))
                or isinstance(legacy_timestamp_error, bool)
                or not math.isfinite(legacy_timestamp_error)
                or not 0 <= legacy_timestamp_error <= 0.00051
            ):
                raise VideoCacheError(
                    "Legacy cache timing metadata is invalid; refusing to promote it."
                )
            legacy_timestamp_error = float(legacy_timestamp_error)
            legacy_origin = legacy_metadata.get("timestamp_origin")
            if legacy_origin is not None and (
                not isinstance(legacy_origin, (int, float))
                or isinstance(legacy_origin, bool)
                or not math.isfinite(legacy_origin)
            ):
                raise VideoCacheError("Legacy cache timestamp origin metadata is invalid.")
            legacy_duration = legacy_metadata.get("output_duration")
            if legacy_duration is not None and (
                not isinstance(legacy_duration, (int, float))
                or isinstance(legacy_duration, bool)
                or not math.isfinite(legacy_duration)
                or legacy_duration < 0
            ):
                raise VideoCacheError("Legacy cache duration metadata is invalid.")
            expected_timestamp_digest = legacy_metadata.get(
                "source_presentation_timestamps_sha256"
            )
            if expected_timestamp_digest is not None and (
                not isinstance(expected_timestamp_digest, str)
                or not re.fullmatch(r"[a-f0-9]{64}", expected_timestamp_digest)
            ):
                raise VideoCacheError("Legacy cache timestamp digest metadata is invalid.")
            legacy_source = legacy_metadata.get("source", {})
            if not isinstance(legacy_source, dict):
                legacy_source = {}
            old_ai = _sanitized_ai_metrics(
                legacy_metadata.get("ai_guidance_metrics")
            )

            container = av.open(str(temporary_path), mode="w", format=VIDEO_CONTAINER)
            stream = container.add_stream(VIDEO_ENCODER, rate=1000)
            stream.codec_context.width, stream.codec_context.height = expected_resolution
            stream.codec_context.pix_fmt = VIDEO_PIXEL_FORMAT
            stream.codec_context.options = {"crf": "0", "preset": "ultrafast"}
            stream.time_base = Fraction(1, 1000)

            with VideoSource(legacy.video_path) as source:
                for source_frame in source:
                    decoded_at = time.perf_counter()
                    if first_timestamp is None:
                        first_timestamp = source_frame.timestamp
                    relative = source_frame.timestamp - first_timestamp
                    if not math.isfinite(relative) or relative < 0:
                        raise VideoCacheError("Legacy cache timestamps move backwards.")
                    pts = round(relative * 1000)
                    if pts <= last_pts:
                        raise VideoCacheError(
                            "Legacy cache timestamps cannot be represented at 1 ms precision."
                        )
                    max_timestamp_error = max(
                        max_timestamp_error, abs(pts / 1000 - relative)
                    )
                    timestamp_digest.update(f"{relative:.9f}\n".encode("ascii"))
                    image = source_frame.image.convert("RGB")
                    if image.size != expected_resolution:
                        raise VideoCacheError("Legacy cache frame dimensions do not match settings.")
                    raster_digest.update(image.tobytes())
                    frame_count += 1
                    if frame_count > expected_frame_count:
                        raise VideoCacheError(
                            "Legacy cache contains more frames than its metadata declares."
                        )
                    decode_seconds += time.perf_counter() - decoded_at

                    encode_started = time.perf_counter()
                    encoded = av.VideoFrame.from_image(image)
                    encoded.pts = pts
                    encoded.time_base = Fraction(1, 1000)
                    for packet in stream.encode(encoded):
                        container.mux(packet)
                    encoding_seconds += time.perf_counter() - encode_started
                    last_pts = pts
            if not frame_count or first_timestamp is None:
                raise VideoCacheError("Legacy raster cache has no decodable frames.")
            if frame_count != expected_frame_count:
                raise VideoCacheError(
                    f"Legacy cache frame count {frame_count} does not match metadata "
                    f"frame count {expected_frame_count}."
                )
            if raster_digest.hexdigest() != expected_rgb_digest:
                raise VideoCacheError(
                    "Legacy cache decoded RGB pixels do not match its metadata digest."
                )
            # Legacy AVI timestamps were quantized to 1 ms, while the stored
            # source digest describes full-precision source timestamps. They
            # are not comparable byte-for-byte; timing is validated through
            # monotonic 1 ms spacing, frame count, that digest's presence,
            # and the legacy timestamp_error_max_seconds bound below.
            max_timestamp_error = max(max_timestamp_error, legacy_timestamp_error)

            encode_started = time.perf_counter()
            for packet in stream.encode():
                container.mux(packet)
            encoding_seconds += time.perf_counter() - encode_started
            container.close()
            container = None

            validation_started = time.perf_counter()
            output_digest = hashlib.sha256()
            validation_count = 0
            with VideoSource(legacy.video_path) as source, VideoSource(temporary_path) as output:
                source_origin = output_origin = None
                while True:
                    try:
                        source_frame = next(source)
                    except StopIteration:
                        source_frame = None
                    try:
                        output_frame = next(output)
                    except StopIteration:
                        output_frame = None
                    if source_frame is None or output_frame is None:
                        if source_frame is not output_frame:
                            raise VideoCacheError("Repacked cache frame count changed.")
                        break
                    if source_origin is None:
                        source_origin = source_frame.timestamp
                        output_origin = output_frame.timestamp
                    source_pixels = source_frame.image.convert("RGB").tobytes()
                    output_pixels = output_frame.image.convert("RGB").tobytes()
                    if source_pixels != output_pixels:
                        raise VideoCacheError("Repacked cache changed rendered RGB pixels.")
                    output_digest.update(output_pixels)
                    max_timestamp_error = max(
                        max_timestamp_error,
                        abs(
                            (output_frame.timestamp - output_origin)
                            - (source_frame.timestamp - source_origin)
                        ),
                    )
                    validation_count += 1
            validation_seconds = time.perf_counter() - validation_started
            if validation_count != frame_count:
                raise VideoCacheError("Repacked cache validation frame count changed.")
            if output_digest.hexdigest() != raster_digest.hexdigest():
                raise VideoCacheError("Repacked cache RGB digest does not match the old raster.")
            if max_timestamp_error > 0.00051:
                raise VideoCacheError("Repacked cache timestamp error exceeds 0.51 ms.")
            if sha256_file(identity.source_path) != identity.source_sha256:
                raise VideoCacheError("Source video changed while its cache was being repacked.")

            with temporary_path.open("rb") as output_file:
                os.fsync(output_file.fileno())
            os.replace(temporary_path, video_path)
            video_committed = True
            _fsync_directory(identity.source_directory)
            stat = video_path.stat()
            metrics = CacheBuildStats(
                frames=frame_count,
                elapsed_seconds=time.perf_counter() - started,
                decode_seconds=decode_seconds,
                conversion_seconds=0,
                direction_seconds=0,
                glyph_matching_seconds=0,
                color_reconstruction_seconds=0,
                rasterization_seconds=0,
                encoding_seconds=encoding_seconds,
                validation_seconds=validation_seconds,
                output_bytes=stat.st_size,
                timestamp_error_max_seconds=max_timestamp_error,
                ai_requests=int(old_ai.get("requests", 0) or 0),
                ai_guidance_updates=int(old_ai.get("updates_applied", 0) or 0),
                ai_inference_seconds=float(old_ai.get("inference_seconds", 0.0) or 0.0),
            )
            metadata = {
                "complete": True,
                "cache_key": identity.key,
                "source_path": str(identity.source_path),
                "source_sha256": identity.source_sha256,
                "source": legacy_source,
                "settings": identity.settings,
                "output_resolution": list(expected_resolution),
                "output_container": VIDEO_CONTAINER,
                "output_codec": VIDEO_CODEC,
                "output_encoder": VIDEO_ENCODER,
                "output_pixel_format": VIDEO_PIXEL_FORMAT,
                "output_audio": False,
                "output_duration": (
                    float(legacy_duration) if legacy_duration is not None else None
                ),
                "output_frame_count": frame_count,
                "timestamp_origin": (
                    float(legacy_origin)
                    if legacy_origin is not None
                    else first_timestamp
                ),
                "timestamp_time_base": [1, 1000],
                "source_presentation_timestamps_sha256": (
                    expected_timestamp_digest or timestamp_digest.hexdigest()
                ),
                "timestamp_error_max_seconds": max_timestamp_error,
                "ai_guidance_metrics": old_ai,
                "rendered_rgb_sha256": raster_digest.hexdigest(),
                "output_sha256": sha256_file(video_path),
                "output_bytes": stat.st_size,
                "output_mtime_ns": stat.st_mtime_ns,
                "migrated_from_cache_key": legacy_metadata.get("cache_key"),
                "migrated_from_format": "png/avi",
                "build_metrics": asdict(metrics),
            }
            _atomic_write_json(metadata_path, metadata)
            entry = cache._lookup_unlocked(identity)
            if entry is None:
                raise VideoCacheError("Repacked cache failed its post-commit lookup.")

            # The equivalent new entry is now committed and pixel-verified.
            # Remove only its obsolete source-format pair to reclaim disk.
            try:
                legacy.video_path.unlink(missing_ok=True)
                legacy.metadata_path.unlink(missing_ok=True)
            except OSError:
                pass
            succeeded = True
            return entry, metrics, False
        except VideoCacheError:
            raise
        except Exception as error:
            raise VideoCacheError(f"Could not repack the old raster cache: {error}") from error
        finally:
            if container is not None:
                try:
                    container.close()
                except Exception:
                    pass
            temporary_path.unlink(missing_ok=True)
            if not succeeded:
                metadata_path.unlink(missing_ok=True)
                if video_committed:
                    video_path.unlink(missing_ok=True)
                try:
                    _fsync_directory(identity.source_directory)
                except OSError:
                    pass


def _validate_encoded_video(
    temporary_path: Path,
    source_path: Path,
    expected_resolution: tuple[int, int],
    expected_frame_count: int,
    expected_raster_sha256: str,
    first_source_timestamp: float,
) -> tuple[str, float]:
    """Stream-decode the output and verify exact raster and timing fidelity."""
    try:
        import av
    except ImportError as error:
        raise VideoCacheError(
            "PyAV with libx264rgb is required for lossless video caching."
        ) from error

    output_digest = hashlib.sha256()
    count = 0
    max_timestamp_error = 0.0
    with VideoSource(source_path) as source:
        try:
            container = av.open(str(temporary_path), mode="r")
        except Exception as error:
            raise VideoCacheError(f"Generated lossless video cannot be opened: {error}") from error
        try:
            streams = container.streams.video
            if not streams:
                raise VideoCacheError("Generated file has no video stream.")
            stream = streams[0]
            codec_name = getattr(stream.codec_context, "name", None)
            if codec_name != VIDEO_CODEC:
                raise VideoCacheError(
                    f"Generated codec is {codec_name!r}; required lossless H.264 RGB."
                )
            dimensions = (int(stream.codec_context.width), int(stream.codec_context.height))
            if dimensions != expected_resolution:
                raise VideoCacheError(
                    f"Generated dimensions are {dimensions}; expected {expected_resolution}."
                )
            decoded = iter(container.decode(stream))
            while True:
                try:
                    source_frame = next(source)
                except StopIteration:
                    source_frame = None
                try:
                    raster_frame = next(decoded)
                except StopIteration:
                    raster_frame = None
                if source_frame is None or raster_frame is None:
                    if source_frame is not raster_frame:
                        raise VideoCacheError("Generated frame count differs from source.")
                    break
                image = raster_frame.to_image().convert("RGB")
                if image.size != expected_resolution:
                    raise VideoCacheError("Decoded cache frame has incorrect dimensions.")
                output_digest.update(image.tobytes())
                expected_time = source_frame.timestamp - first_source_timestamp
                actual_time = raster_frame.time
                if actual_time is None:
                    raise VideoCacheError("Generated frame is missing its presentation timestamp.")
                max_timestamp_error = max(
                    max_timestamp_error, abs(float(actual_time) - expected_time)
                )
                count += 1
        except VideoCacheError:
            raise
        except Exception as error:
            raise VideoCacheError(f"Generated lossless video failed validation: {error}") from error
        finally:
            container.close()
    if count != expected_frame_count:
        raise VideoCacheError(
            f"Generated frame count is {count}; expected {expected_frame_count}."
        )
    if output_digest.hexdigest() != expected_raster_sha256:
        raise VideoCacheError("Decoded video pixels differ from the rendered RGB frames.")
    if max_timestamp_error > 0.00051:
        raise VideoCacheError(
            "Matroska timestamp precision exceeded 0.51 ms; refusing to cache altered timing."
        )
    return VIDEO_CODEC, max_timestamp_error


def build_pre_rendered_video(
    cache: PreRenderedVideoCache,
    identity: CacheIdentity,
    settings: Mapping[str, Any],
    renderer: Any,
    glyph_atlas: Any,
    render_preset: RenderPreset | None = None,
    *,
    guidance_worker: Any | None = None,
    force: bool = False,
    progress: Callable[[int, float, float | None], None] | None = None,
) -> tuple[CacheEntry, CacheBuildStats, bool]:
    """Render every source frame once and atomically commit the validated MKV.

    Returns (entry, stage metrics, cache_hit). Only one source frame, one ASCII
    grid, and one output raster are resident at a time.
    """
    try:
        import av
    except ImportError as error:
        raise VideoEncoderUnavailableError(
            "PyAV with libx264rgb is required for lossless video caching."
        ) from error

    output_resolution = tuple(settings["output_resolution"])
    output_width = int(settings["output_grid"][0])
    char_aspect = float(settings["geometry"]["char_aspect_ratio"])
    background = tuple(settings["color"]["background"])
    color_mode = str(settings["color"]["mode"])
    monochrome = tuple(settings["color"]["monochrome_foreground"])
    active_render_preset = (
        render_preset
        if render_preset is not None
        else _render_preset_from_settings(settings)
    )
    if glyph_atlas is not None:
        requested_chars = settings.get("glyphs", {}).get("charset")
        if isinstance(requested_chars, str) and (
            not set(glyph_atlas.charset) <= set(requested_chars)
        ):
            raise VideoCacheError(
                "The calibrated glyph atlas contains characters outside the cache identity."
            )
        expected_cell_size = settings.get("font", {}).get("cell_size")
        if expected_cell_size is not None and tuple(glyph_atlas.cell_size) != tuple(expected_cell_size):
            raise VideoCacheError(
                "The calibrated glyph atlas cell size does not match the cache identity."
            )
    video_path, metadata_path = cache.paths(identity)

    # A valid cache hit should not require the encoder or create a directory.
    if not force and identity.source_directory.exists():
        with cache.locked(identity):
            cached = cache._lookup_unlocked(identity)
            if cached is not None:
                empty = CacheBuildStats(
                    0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
                    cached.video_path.stat().st_size, 0, 0, 0, 0,
                )
                return cached, empty, True
    ensure_video_encoder_available()

    with cache.locked(identity):
        cached = None if force else cache._lookup_unlocked(identity)
        if cached is not None:
            empty = CacheBuildStats(
                0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
                cached.video_path.stat().st_size, 0, 0, 0, 0,
            )
            return cached, empty, True
        _cleanup_temporary_files(identity.source_directory)

        temporary_path = identity.source_directory / (
            f"{identity.key}.tmp-{os.getpid()}-{uuid.uuid4().hex}{VIDEO_SUFFIX}"
        )
        container = None
        started = time.perf_counter()
        decode_seconds = conversion_seconds = direction_seconds = 0.0
        glyph_seconds = color_seconds = raster_seconds = encoding_seconds = 0.0
        frame_count = 0
        max_timestamp_error = 0.0
        raster_digest = hashlib.sha256()
        timestamp_digest = hashlib.sha256()
        first_timestamp: float | None = None
        last_pts = -1
        source_info: dict[str, Any] = {}
        ai_request_count = ai_guidance_updates = 0
        ai_inference_seconds = 0.0
        ai_request_signature: bytes | None = None
        ai_request_id: int | None = None
        ai_guidance_signature: bytes | None = None
        ai_result_stale = False
        ai_last_submit = -float("inf")
        ai_latencies: deque[float] = deque(maxlen=60)
        try:
            from renderer import rgb_to_xterm256
            from video_analysis import VideoFrameAnalyzer
            if guidance_worker is not None:
                from ai_guidance import scene_signature, signature_difference

            with VideoSource(identity.source_path) as source:
                metadata = source.metadata
                if (metadata.width, metadata.height) != tuple(settings["source_dimensions"]):
                    raise VideoCacheError("Source dimensions changed after cache identity was created.")
                source_info = {
                    "dimensions": [metadata.width, metadata.height],
                    "frame_rate": metadata.frame_rate,
                    "duration": metadata.duration,
                    "start_time": metadata.start_time,
                    "codec": metadata.codec,
                }
                container = av.open(str(temporary_path), mode="w", format=VIDEO_CONTAINER)
                # Millisecond PTS preserve variable source frame timing. RGB
                # lossless H.264 avoids chroma subsampling and preserves pixels.
                stream = container.add_stream(VIDEO_ENCODER, rate=1000)
                stream.codec_context.width = output_resolution[0]
                stream.codec_context.height = output_resolution[1]
                stream.codec_context.pix_fmt = VIDEO_PIXEL_FORMAT
                stream.codec_context.options = {"crf": "0", "preset": "ultrafast"}
                stream.time_base = Fraction(1, 1000)
                analyzer = VideoFrameAnalyzer(
                    output_width=output_width,
                    char_aspect_ratio=char_aspect,
                    # The full atlas can omit unsupported or duplicate glyphs,
                    # while the converter's legacy brightness palette requires
                    # every default character. Final per-cell selection below
                    # uses the calibrated atlas, so keep this first-pass map on
                    # the converter's compatible built-in palette.
                    glyph_coverage=None,
                    temporal_stability=True,
                    directional_rendering=True,
                    color_reconstruction=bool(settings["color"]["reconstruction"]),
                    glyph_atlas=glyph_atlas,
                    background_color=background,
                    color_mode=color_mode,
                    monochrome_color=monochrome,
                    quantize_rgb=rgb_to_xterm256,
                    render_preset=active_render_preset,
                )
                active_guidance_worker = (
                    guidance_worker if analyzer.flow_backend is not None else None
                )
                if guidance_worker is not None and active_guidance_worker is None:
                    print(
                        "AI scene guidance needs the existing OpenCV optical-flow support; "
                        "continuing with the non-AI cache renderer.",
                        file=sys.stderr,
                    )

                def submit_guidance(image: Image.Image, frame_index: int, *, force: bool = False) -> None:
                    nonlocal ai_request_count, ai_request_signature, ai_request_id, ai_last_submit
                    worker = active_guidance_worker
                    if worker is None:
                        return
                    signature = scene_signature(image)
                    if not force and ai_guidance_signature is not None:
                        if signature_difference(signature, ai_guidance_signature) < 22:
                            return
                        if time.monotonic() - ai_last_submit < 5.0:
                            return
                    if worker.busy and not force:
                        return
                    ai_request_id = worker.submit(image, frame_index)
                    ai_request_signature = signature
                    ai_last_submit = time.monotonic()
                    ai_request_count += 1

                while True:
                    decode_started = time.perf_counter()
                    try:
                        source_frame = next(source)
                    except StopIteration:
                        decode_seconds += time.perf_counter() - decode_started
                        break
                    decode_seconds += time.perf_counter() - decode_started
                    if first_timestamp is None:
                        first_timestamp = source_frame.timestamp
                    relative_timestamp = source_frame.timestamp - first_timestamp
                    if relative_timestamp < 0:
                        raise VideoCacheError("Source presentation timestamps moved backwards.")
                    pts = round(relative_timestamp * 1000)
                    if pts <= last_pts:
                        raise VideoCacheError(
                            "Source timestamps are too close or non-monotonic for the "
                            "millisecond time base; refusing to alter playback timing."
                        )
                    timestamp_error = abs(pts / 1000 - relative_timestamp)
                    max_timestamp_error = max(max_timestamp_error, timestamp_error)
                    timestamp_digest.update(f"{relative_timestamp:.9f}\n".encode("ascii"))

                    current_signature = (
                        scene_signature(source_frame.image)
                        if active_guidance_worker is not None else b""
                    )
                    if frame_count == 0 and active_guidance_worker is not None:
                        submit_guidance(source_frame.image, source_frame.index, force=True)

                    cells = analyzer.convert(source_frame.image)
                    conversion_seconds += analyzer.conversion_ms / 1000
                    direction_seconds += max(0.0, analyzer.analysis_ms) / 1000
                    glyph_seconds += analyzer.glyph_matching_ms / 1000
                    color_seconds += analyzer.color_reconstruction_ms / 1000

                    if active_guidance_worker is not None:
                        result = active_guidance_worker.take_latest()
                        if result is not None:
                            ai_inference_seconds += result.elapsed_ms / 1000
                            ai_latencies.append(result.elapsed_ms)
                            if result.error:
                                print(
                                    f"AI scene analysis failed ({result.error}); "
                                    "continuing with cached normal-renderer output.",
                                    file=sys.stderr,
                                )
                            elif (
                                result.guidance is not None
                                and result.request_id == ai_request_id
                                and ai_request_signature is not None
                            ):
                                if signature_difference(
                                    ai_request_signature, current_signature
                                ) > 48:
                                    ai_result_stale = True
                                else:
                                    # Guidance starts at the next frame; the
                                    # current decoded pixels always render first.
                                    analyzer.set_guidance(result.guidance)
                                    ai_guidance_signature = ai_request_signature
                                    ai_guidance_updates += 1
                                    ai_result_stale = False
                        if analyzer.last_scene_cut:
                            analyzer.set_guidance(None)
                            ai_guidance_signature = None
                            ai_result_stale = False
                            submit_guidance(
                                source_frame.image, source_frame.index, force=True
                            )
                        elif ai_result_stale:
                            ai_result_stale = False
                            submit_guidance(
                                source_frame.image, source_frame.index, force=True
                            )
                        elif (
                            ai_guidance_signature is not None
                            and signature_difference(
                                current_signature, ai_guidance_signature
                            ) >= 22
                        ):
                            submit_guidance(source_frame.image, source_frame.index)

                    from video_playback import VideoPlaybackFrame

                    playback_frame = VideoPlaybackFrame(
                        source_frame.timestamp,
                        tuple(tuple(row) for row in cells),
                    )
                    render_started = time.perf_counter()
                    raster = renderer.rasterize_frame(playback_frame, output_resolution)
                    if raster.mode != "RGB" or raster.size != output_resolution:
                        raise VideoCacheError(
                            "Renderer did not produce an RGB raster at the requested output size."
                        )
                    raster_bytes = raster.tobytes()
                    raster_seconds += time.perf_counter() - render_started
                    raster_digest.update(raster_bytes)

                    encode_started = time.perf_counter()
                    encoded_frame = av.VideoFrame.from_image(raster)
                    encoded_frame.pts = pts
                    encoded_frame.time_base = Fraction(1, 1000)
                    for packet in stream.encode(encoded_frame):
                        container.mux(packet)
                    encoding_seconds += time.perf_counter() - encode_started
                    frame_count += 1
                    last_pts = pts
                    if progress is not None:
                        progress(frame_count, time.perf_counter() - started, metadata.duration)

                if frame_count == 0 or first_timestamp is None:
                    raise VideoCacheError("Source video has no decodable frames.")
                flush_started = time.perf_counter()
                for packet in stream.encode():
                    container.mux(packet)
                encoding_seconds += time.perf_counter() - flush_started
                container.close()
                container = None

            if sha256_file(identity.source_path) != identity.source_sha256:
                raise VideoCacheError("Source video changed while the cache was being generated.")

            validation_started = time.perf_counter()
            codec, validated_timestamp_error = _validate_encoded_video(
                temporary_path,
                identity.source_path,
                output_resolution,
                frame_count,
                raster_digest.hexdigest(),
                first_timestamp,
            )
            validation_seconds = time.perf_counter() - validation_started
            max_timestamp_error = max(max_timestamp_error, validated_timestamp_error)

            with temporary_path.open("rb") as output_file:
                os.fsync(output_file.fileno())
            # Preserve any existing valid cache pair (for --rebuild-cache)
            # until the new video and metadata are both committed. Hard links
            # are cheap and keep the old inode available for rollback.
            backup_paths: list[tuple[Path, Path]] = []
            backup_tag = f"bak-{os.getpid()}-{uuid.uuid4().hex}"
            for original in (video_path, metadata_path):
                if original.exists():
                    backup = original.with_name(f"{original.name}.{backup_tag}")
                    os.link(original, backup)
                    backup_paths.append((backup, original))
            try:
                os.replace(temporary_path, video_path)
                _fsync_directory(identity.source_directory)
                stat = video_path.stat()
                elapsed = time.perf_counter() - started
                stats = CacheBuildStats(
                    frames=frame_count,
                    elapsed_seconds=elapsed,
                    decode_seconds=decode_seconds,
                    conversion_seconds=conversion_seconds,
                    direction_seconds=direction_seconds,
                    glyph_matching_seconds=glyph_seconds,
                    color_reconstruction_seconds=color_seconds,
                    rasterization_seconds=raster_seconds,
                    encoding_seconds=encoding_seconds,
                    validation_seconds=validation_seconds,
                    output_bytes=stat.st_size,
                    timestamp_error_max_seconds=max_timestamp_error,
                    ai_requests=ai_request_count,
                    ai_guidance_updates=ai_guidance_updates,
                    ai_inference_seconds=ai_inference_seconds,
                )
                metadata_value = {
                    "complete": True,
                    "cache_key": identity.key,
                    "source_path": str(identity.source_path),
                    "source_sha256": identity.source_sha256,
                    "source": source_info,
                    "settings": identity.settings,
                    "output_resolution": list(output_resolution),
                    "output_container": VIDEO_CONTAINER,
                    "output_codec": codec,
                    "output_encoder": VIDEO_ENCODER,
                    "output_pixel_format": VIDEO_PIXEL_FORMAT,
                    "output_audio": False,
                    "output_duration": source_info.get("duration"),
                    "output_frame_count": frame_count,
                    "timestamp_origin": first_timestamp,
                    "timestamp_time_base": [1, 1000],
                    "source_presentation_timestamps_sha256": timestamp_digest.hexdigest(),
                    "timestamp_error_max_seconds": max_timestamp_error,
                    "ai_guidance_metrics": {
                        "enabled": active_guidance_worker is not None,
                        "requests": ai_request_count,
                        "updates_applied": ai_guidance_updates,
                        "inference_seconds": ai_inference_seconds,
                        "latency_ms": list(ai_latencies),
                    },
                    "rendered_rgb_sha256": raster_digest.hexdigest(),
                    "output_sha256": sha256_file(video_path),
                    "output_bytes": stat.st_size,
                    "output_mtime_ns": stat.st_mtime_ns,
                    "build_metrics": asdict(stats),
                }
                _atomic_write_json(metadata_path, metadata_value)
            except BaseException:
                # Remove any partially committed new files, then restore the
                # previous cache pair that was hard-linked above.
                for original in (video_path, metadata_path):
                    original.unlink(missing_ok=True)
                for backup, original in reversed(backup_paths):
                    if backup.exists():
                        os.replace(backup, original)
                try:
                    _fsync_directory(identity.source_directory)
                except OSError:
                    pass
                raise
            else:
                for backup, _original in backup_paths:
                    backup.unlink(missing_ok=True)
                try:
                    _fsync_directory(identity.source_directory)
                except OSError:
                    pass
            return CacheEntry(video_path, metadata_path, metadata_value), stats, False
        except KeyboardInterrupt:
            raise
        except VideoCacheError:
            raise
        except Exception as error:
            raise VideoCacheError(f"Could not build the pre-rendered video cache: {error}") from error
        finally:
            if container is not None:
                try:
                    container.close()
                except Exception:
                    pass
            temporary_path.unlink(missing_ok=True)


__all__ = [
    "CACHE_ALGORITHM_VERSION",
    "GLYPH_MATCHER_VERSION",
    "CacheBuildStats",
    "CacheEntry",
    "CacheIdentity",
    "PRE_RENDER_RESOLUTION",
    "PreRenderedVideoCache",
    "VIDEO_CODEC",
    "VIDEO_CONTAINER",
    "VIDEO_ENCODER",
    "VIDEO_PIXEL_FORMAT",
    "VIDEO_SUFFIX",
    "VideoCacheError",
    "VideoEncoderUnavailableError",
    "build_pre_rendered_video",
    "ensure_video_encoder_available",
    "make_render_settings",
    "probe_video_encoder",
    "repack_legacy_cache",
    "sha256_file",
]
