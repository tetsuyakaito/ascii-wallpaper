"""Display an image or video through a compositor-native desktop surface.

Examples:
  python wallpaper.py samples/img1.jpg --width 160
  python wallpaper.py samples/vid1.mp4 --width 160

Stop from the launching terminal with Ctrl+C. Wallpaper surfaces do not take
keyboard focus, so Escape remains available to the foreground application.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping
import math
import os
from pathlib import Path
import signal
import sys

import converter
from ai_guidance import DEFAULT_GEMINI_MODEL, GuidedImageFrameSource, make_guidance_worker
from animation import AnimationEngine
from cli_utils import VIDEO_SUFFIXES, parse_resolution, parse_rgb as preview_rgb
from preview import build_animation_engine
from render_presets import QUALITY_CHOICES, RenderPreset, resolve_quality
from renderer import RealtimePreview, RendererConfig, rgb_to_xterm256
from wallpaper_display import WallpaperDisplayError, WallpaperRenderer
from wallpaper_quality import (
    calculate_wallpaper_grid,
    cover_source_image,
    cover_source_size,
)
from video_cache import (
    PreRenderedVideoCache,
    VideoCacheError,
    VideoEncoderUnavailableError,
    build_pre_rendered_video,
    make_render_settings,
)


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Input image or video")
    parser.add_argument(
        "--width", type=int, default=None,
        help="ASCII output columns (default: fit the active display using font metrics)",
    )
    parser.add_argument(
        "--fps", type=int, choices=(30, 60), default=60,
        help="Target frame rate for still-image animation (video follows source timestamps).",
    )
    parser.add_argument(
        "--render-size", type=parse_resolution, metavar="WIDTHxHEIGHT",
        help="Raster target in pixels (default: detect the wallpaper monitor at launch).",
    )
    parser.add_argument(
        "--fit", choices=("cover", "contain"), default="cover",
        help="Fill the screen by cropping centered edges (default), or show the whole source.",
    )
    parser.add_argument("--font-size", type=int, default=16)
    parser.add_argument("--font-path", type=Path)
    parser.add_argument(
        "--quality",
        choices=QUALITY_CHOICES,
        default=None,
        help=(
            "Render quality preset. Defaults to detailed for images and balanced "
            "for video. All presets use printable ASCII unless --graphics-glyphs is set."
        ),
    )
    parser.add_argument(
        "--glyph-only", action="store_true", help=argparse.SUPPRESS,
    )
    render_style = parser.add_mutually_exclusive_group()
    render_style.add_argument(
        "--text-only", action="store_true", help=argparse.SUPPRESS,
    )
    render_style.add_argument(
        "--graphics-glyphs", action="store_true",
        help="Opt in to Unicode blocks/shades (balanced) or add Braille (detailed).",
    )
    parser.add_argument(
        "--background-fill",
        action="store_true",
        help="Opt in to painting fitted per-cell background rectangles.",
    )
    parser.add_argument(
        "--color-mode", choices=("monochrome", "truecolor", "256color"),
        default="truecolor",
    )
    parser.add_argument("--background", type=preview_rgb, default=(0, 0, 0))
    looping = parser.add_mutually_exclusive_group()
    looping.add_argument(
        "--loop", dest="loop", action="store_true",
        help="Loop video input (default)",
    )
    looping.add_argument(
        "--no-loop", dest="loop", action="store_false",
        help="Play video input once and exit",
    )
    parser.set_defaults(loop=True)
    parser.add_argument("--speed", type=float, default=1.0, help="Video playback speed")
    cache_options = parser.add_mutually_exclusive_group()
    cache_options.add_argument(
        "--rebuild-cache", action="store_true",
        help="Regenerate the lossless pre-rendered video cache before playback",
    )
    cache_options.add_argument(
        "--live", action="store_true",
        help="Bypass persistent caching and use the existing live video renderer",
    )
    cache_options.add_argument(
        "--clear-cache", action="store_true",
        help="Remove generated video cache entries for this source and exit",
    )
    build_methods = parser.add_mutually_exclusive_group()
    build_methods.add_argument(
        "--quick-build", action="store_true",
        help="Build a faster video cache with simpler printable ASCII; no shape matching.",
    )
    build_methods.add_argument(
        "--sharp-build", action="store_true",
        help="Build faster while keeping local edges and shaping printable ASCII.",
    )
    ai_mode = parser.add_mutually_exclusive_group()
    ai_mode.add_argument(
        "--ai-guidance", action="store_true",
        help="Opt in to sending sampled frames to Gemini (requires GEMINI_API_KEY).",
    )
    ai_mode.add_argument(
        "--no-ai-guidance", action="store_true",
        help="Keep Gemini scene analysis off (the default).",
    )
    return parser


def _coverage_for_charset(glyph_atlas, charset: str) -> dict[str, float] | None:
    """Return atlas coverage only when it covers every required charset glyph.

    Calibrated atlases for the extended and Braille presets can omit
    unsupported or duplicate glyphs. Passing a partial coverage map to a
    converter/analyzer that expects ``charset`` would raise "Glyph coverage is
    missing character ...", so fall back to the existing uncalibrated
    brightness ordering when any required glyph is absent. The legacy default
    palette remains available whenever the larger preset atlas includes it.
    """
    coverage = getattr(glyph_atlas, "coverage", None)
    if not charset or not isinstance(coverage, Mapping):
        return None
    if all(character in coverage for character in charset):
        return dict(coverage)
    return None


def main(argv: list[str] | None = None) -> int:
    parser = make_parser()
    args = parser.parse_args(argv)
    if args.width is not None and args.width < 1:
        parser.error("--width must be a positive integer")
    if args.font_size < 1:
        parser.error("--font-size must be a positive integer")
    if args.speed <= 0:
        parser.error("--speed must be greater than zero")
    is_video = args.source.suffix.lower() in VIDEO_SUFFIXES
    if (args.rebuild_cache or args.live or args.clear_cache) and not is_video:
        parser.error("--rebuild-cache, --live, and --clear-cache apply to video inputs")
    if args.quick_build or args.sharp_build:
        build_option = "--sharp-build" if args.sharp_build else "--quick-build"
        if not is_video or args.live or args.clear_cache:
            parser.error(
                f"{build_option} requires cached video, not an image, --live, or --clear-cache"
            )
        if args.graphics_glyphs or args.background_fill or args.ai_guidance:
            parser.error(
                f"{build_option} cannot be combined with --graphics-glyphs, "
                "--background-fill, or --ai-guidance"
            )
    try:
        preset = resolve_quality(
            args.quality,
            is_video=is_video,
            glyph_only=args.glyph_only,
            background_fill=args.background_fill,
            text_only=args.text_only,
            graphics_glyphs=args.graphics_glyphs,
        )
    except ValueError as error:
        parser.error(str(error))
    if args.clear_cache:
        try:
            removed, removed_bytes = PreRenderedVideoCache().clear_source(args.source)
        except KeyboardInterrupt:
            return 130
        except (OSError, VideoCacheError) as error:
            parser.error(str(error))
        print(
            f"Removed {removed} cached file(s), {removed_bytes / (1024 * 1024):.2f} MiB.",
            flush=True,
        )
        return 0

    renderer = None
    guidance_worker = None
    previous_handlers = {}
    stop_requested = False
    cache_build_active = False
    try:
        renderer = WallpaperRenderer(
            RendererConfig(
                font_size=args.font_size,
                font_path=args.font_path,
                background_color=args.background,
                color_mode=args.color_mode,
            ),
            render_size=args.render_size,
            fit=args.fit,
        )
        print(f"Wallpaper backend: {renderer.backend}. Stop with Ctrl+C.", flush=True)
        width, height = renderer.render_size
        print(
            f"Render target: {width}×{height} px ({renderer.render_size_source}); "
            f"fit: {args.fit}.",
            flush=True,
        )
        print(
            f"Render quality: {preset.name} "
            f"(glyph set: {preset.glyph_set}; "
            f"background fill: {'on' if preset.background_fill else 'off'}).",
            flush=True,
        )

        if args.quick_build:
            print(
                "Quick build: simpler text detail; original frame count and timing.",
                flush=True,
            )
        elif args.sharp_build:
            print(
                "Sharp build: edge-aware text; original frame count and timing.",
                flush=True,
            )

        def request_stop(_signum, _frame) -> None:
            nonlocal stop_requested
            stop_requested = True
            if renderer is not None:
                renderer.request_stop()
            if cache_build_active:
                # Interrupt both cache lock waits and active generation. The
                # cache builder closes PyAV and cleans up its temporary file.
                raise KeyboardInterrupt

        for signum in (signal.SIGINT, signal.SIGTERM):
            previous_handlers[signum] = signal.signal(signum, request_stop)

        # Default video mode checks the persistent final-raster cache before
        # font atlas calibration, video analysis, or AI worker creation. A hit
        # only decodes and presents the stored lossless frames.
        if is_video and not args.live:
            def set_cache_build_active(active: bool) -> None:
                nonlocal cache_build_active
                cache_build_active = active

            set_cache_build_active(True)
            try:
                stats = _run_cached_video(
                    args, renderer, set_cache_build_active, preset
                )
            except VideoEncoderUnavailableError as error:
                if args.quick_build or args.sharp_build:
                    raise
                print(
                    f"{error} Falling back to live video playback.",
                    file=sys.stderr,
                    flush=True,
                )
            else:
                print(
                    f"Wallpaper ended after {stats.frames_rendered} frames: "
                    f"{stats.actual_fps:.1f} FPS, {stats.dropped_frames} dropped frames."
                )
                return 130 if stop_requested else 0
            finally:
                set_cache_build_active(False)

        glyph_atlas = renderer.calibrate_glyph_atlas(preset.charset)
        # One atlas can omit unsupported/duplicate glyphs. Extended and Braille
        # atlases normally contain the legacy default palette; the helper still
        # returns None whenever any glyph required by a caller is absent.
        image_glyph_coverage = _coverage_for_charset(glyph_atlas, glyph_atlas.charset)
        video_glyph_coverage = _coverage_for_charset(
            glyph_atlas, converter.DEFAULT_CHARSET
        )
        print(
            f"Font-calibrated {preset.glyph_set} atlas: "
            f"{len(glyph_atlas.entries)} glyphs; "
            f"cell {glyph_atlas.cell_size[0]}×{glyph_atlas.cell_size[1]} px.",
            flush=True,
        )
        guidance_worker = make_guidance_worker(disabled=not args.ai_guidance)
        if guidance_worker is not None:
            print(
                "Gemini scene guidance is enabled; sampled image/video frames "
                "will be sent to Google. Use --no-ai-guidance to disable it.",
                file=sys.stderr,
                flush=True,
            )
        aspect = converter.calculate_character_aspect_ratio(*renderer.cell_metrics)
        if is_video:
            from video_playback import VideoPlayback
            from video_source import VideoSource

            with VideoSource(args.source) as source:
                source_size = (source.metadata.width, source.metadata.height)
                target_size = renderer.render_size
                if args.fit == "cover":
                    source_size = cover_source_size(source_size, target_size)
                output_width, output_height = calculate_wallpaper_grid(
                    source_size,
                    target_size,
                    renderer.cell_metrics,
                    width_override=args.width,
                )
                print(f"ASCII grid: {output_width}×{output_height} cells.", flush=True)
                stats = VideoPlayback(
                    source,
                    renderer,
                    output_width=output_width,
                    char_aspect_ratio=aspect,
                    glyph_coverage=video_glyph_coverage,
                    speed=args.speed,
                    loop=args.loop,
                    color_reconstruction=False,
                    glyph_profiles=None,
                    guidance_worker=guidance_worker,
                    glyph_atlas=glyph_atlas,
                    render_preset=preset,
                    background_color=args.background,
                    color_mode=args.color_mode,
                    monochrome_color=renderer.config.monochrome_color,
                    quantize_rgb=rgb_to_xterm256,
                    frame_transform=(
                        (lambda image: cover_source_image(image, target_size))
                        if args.fit == "cover" else None
                    ),
                ).run()
        else:
            source_image = converter.load_image(args.source)
            if args.fit == "cover":
                source_image = cover_source_image(source_image, renderer.render_size)
            output_width, output_height = calculate_wallpaper_grid(
                source_image.size,
                renderer.render_size,
                renderer.cell_metrics,
                width_override=args.width,
            )
            print(f"ASCII grid: {output_width}×{output_height} cells.", flush=True)
            engine: AnimationEngine = build_animation_engine(
                args.source,
                output_width,
                char_aspect_ratio=aspect,
                glyph_coverage=image_glyph_coverage,
                charset=glyph_atlas.charset,
                glyph_atlas=glyph_atlas,
                render_preset=preset,
                source_image=source_image,
                background_color=args.background,
                color_mode=args.color_mode,
                monochrome_color=renderer.config.monochrome_color,
                quantize_rgb=rgb_to_xterm256,
            )
            frame_source = engine
            if guidance_worker is not None:
                guidance_worker.submit(source_image, 0)
                frame_source = GuidedImageFrameSource(
                    source_image,
                    engine,
                    guidance_worker,
                    output_width=output_width,
                    char_aspect_ratio=aspect,
                    glyph_coverage=image_glyph_coverage,
                    glyph_profiles={},
                )
            del source_image
            stats = RealtimePreview(frame_source, renderer, target_fps=args.fps).run()
            if guidance_worker is not None and frame_source.last_error:
                print(
                    f"AI scene analysis failed ({frame_source.last_error}); "
                    "continuing with the normal renderer.",
                    file=sys.stderr,
                )
        print(
            f"Wallpaper ended after {stats.frames_rendered} frames: "
            f"{stats.actual_fps:.1f} FPS, "
            f"{getattr(stats, 'dropped_frames', 0)} dropped frames."
        )
        return 130 if stop_requested else 0
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError, ValueError, WallpaperDisplayError, VideoCacheError) as error:
        parser.error(str(error))
    finally:
        if guidance_worker is not None:
            guidance_worker.close()
        for signum, previous_handler in previous_handlers.items():
            signal.signal(signum, previous_handler)
        if renderer is not None:
            renderer.close()


def _run_cached_video(
    args: argparse.Namespace,
    renderer: WallpaperRenderer,
    set_cache_build_active=lambda _active: None,
    preset: RenderPreset | None = None,
):
    """Resolve, build if needed, and play the raster-video cache."""
    from cached_video_playback import CachedVideoPlayback
    from video_source import VideoSource

    if preset is None:
        # Direct callers and older namespaces still get the video default.
        preset = resolve_quality(
            getattr(args, "quality", None),
            is_video=True,
            glyph_only=bool(getattr(args, "glyph_only", False)),
            background_fill=bool(getattr(args, "background_fill", False)),
            text_only=bool(getattr(args, "text_only", False)),
            graphics_glyphs=bool(getattr(args, "graphics_glyphs", False)),
        )
    cache = PreRenderedVideoCache()
    quick_build = bool(getattr(args, "quick_build", False))
    sharp_build = bool(getattr(args, "sharp_build", False))
    char_aspect = converter.calculate_character_aspect_ratio(*renderer.cell_metrics)
    with VideoSource(args.source) as source:
        source_size = (source.metadata.width, source.metadata.height)
        source_width, source_height = source_size
        source_duration = source.metadata.duration
        source_frame_rate = source.metadata.frame_rate
    if (
        not isinstance(source_duration, (int, float))
        or isinstance(source_duration, bool)
        or not math.isfinite(source_duration)
        or source_duration <= 0
    ):
        source_duration = None
    if (
        not isinstance(source_frame_rate, (int, float))
        or isinstance(source_frame_rate, bool)
        or not math.isfinite(source_frame_rate)
        or source_frame_rate <= 0
    ):
        source_frame_rate = None
    resolution = renderer.render_size
    fit = getattr(args, "fit", "contain")
    grid_source_size = (
        cover_source_size(source_size, resolution) if fit == "cover" else source_size
    )
    grid = calculate_wallpaper_grid(
        grid_source_size,
        resolution,
        renderer.cell_metrics,
        width_override=args.width,
    )
    settings = make_render_settings(
        source_size=source_size,
        grid_size=grid,
        output_resolution=resolution,
        font_path=renderer.font_path,
        font_size=renderer.config.font_size,
        antialias=renderer.config.antialias,
        cell_size=renderer.cell_metrics,
        charset=preset.charset,
        color_mode=args.color_mode,
        background_color=args.background,
        monochrome_color=renderer.config.monochrome_color,
        char_aspect_ratio=char_aspect,
        width_override=args.width,
        ai_guidance_enabled=_cache_ai_enabled(args),
        ai_model=_cache_ai_model(args),
        render_preset=preset,
        quick_build=quick_build,
        **({"sharp_build": True} if sharp_build else {}),
        **({"fit": fit} if fit == "cover" else {}),
    )
    identity = cache.identify(args.source, settings)
    entry = None if args.rebuild_cache else cache.lookup(identity)
    if entry is None:
        if not (quick_build or sharp_build):
            try:
                import numpy  # noqa: F401
            except ImportError:
                print(
                    "NumPy is unavailable. This cache build will use the much slower "
                    "Python matcher. To enable the fast path, stop with Ctrl+C and "
                    "run: .venv/bin/python -m pip install -r requirements.txt",
                    file=sys.stderr,
                    flush=True,
                )
        print(
            f"Pre-rendering {source_width}×{source_height} video "
            f"to {resolution[0]}×{resolution[1]} "
            f"({grid[0]}×{grid[1]} ASCII cells), lossless H.264 RGB/MKV. "
            + (
                "Gemini guidance will be sampled asynchronously for this build."
                if settings["ai_guidance"] else
                "AI guidance is disabled for this build."
            ),
            flush=True,
        )
        try:
            atlas = renderer.calibrate_glyph_atlas(preset.charset)
            print(
                f"Calibrated {len(atlas.entries)} {preset.glyph_set} glyphs with "
                f"{renderer.font_path} ({renderer.config.font_size}px); "
                f"background fill: "
                f"{'on' if preset.background_fill else 'off'}.",
                flush=True,
            )
            guidance_worker = (
                None if (quick_build or sharp_build) else
                make_guidance_worker(disabled=not bool(settings["ai_guidance"]))
            )
            if guidance_worker is not None:
                print(
                    "Gemini scene guidance is enabled for this one-time cache build; "
                    "subsequent playback makes no API requests.",
                    file=sys.stderr,
                    flush=True,
                )
            last_report = 0

            def progress(frames: int, elapsed: float, _duration: float | None) -> None:
                nonlocal last_report
                if frames == 1 or frames - last_report >= 30:
                    print(
                        f"Cache generation: {frames} frames, {elapsed:.1f}s elapsed",
                        flush=True,
                    )
                    last_report = frames

            entry, build_stats, was_hit = build_pre_rendered_video(
                cache,
                identity,
                settings,
                renderer,
                atlas,
                render_preset=preset,
                guidance_worker=guidance_worker,
                force=args.rebuild_cache,
                progress=progress,
            )
        finally:
            if "guidance_worker" in locals() and guidance_worker is not None:
                guidance_worker.close()
        if not was_hit:
            print(
                f"Cache ready: {build_stats.frames} frames in "
                f"{build_stats.elapsed_seconds:.1f}s; "
                f"{build_stats.output_bytes / (1024 * 1024):.1f} MiB. "
                f"Conversion {build_stats.conversion_seconds:.1f}s, "
                f"direction {build_stats.direction_seconds:.1f}s, "
                f"glyph matching {build_stats.glyph_matching_seconds:.1f}s, "
                f"color {build_stats.color_reconstruction_seconds:.1f}s, "
                f"raster {build_stats.rasterization_seconds:.1f}s, "
                f"encode {build_stats.encoding_seconds:.1f}s, "
                f"validation {build_stats.validation_seconds:.1f}s.",
                flush=True,
            )
    else:
        print(
            f"Using pre-rendered cache {entry.video_path} "
            f"({entry.metadata['output_frame_count']} frames, "
            f"{entry.metadata['output_bytes'] / (1024 * 1024):.1f} MiB).",
            flush=True,
        )

    open_cached_source = getattr(cache, "open_cached_source", None)
    if open_cached_source is not None:
        cached_source = open_cached_source(identity, entry)
    else:
        cached_source = VideoSource(entry.video_path)
    set_cache_build_active(False)
    return CachedVideoPlayback(
        cached_source,
        renderer,
        speed=args.speed,
        loop=args.loop,
        duration=source_duration,
        frame_rate=source_frame_rate,
    ).run()


def _cache_ai_enabled(args: argparse.Namespace) -> bool:
    """Allow cloud guidance only after an explicit request with dependencies."""
    if not getattr(args, "ai_guidance", False) or not os.environ.get("GEMINI_API_KEY", "").strip():
        return False
    try:
        import cv2  # noqa: F401
    except ImportError:
        return False
    return True


def _cache_ai_model(args: argparse.Namespace) -> str | None:
    if not _cache_ai_enabled(args):
        return None
    return os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL


if __name__ == "__main__":
    raise SystemExit(main())
