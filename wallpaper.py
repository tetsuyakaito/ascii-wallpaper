"""Display an image or video through a compositor-native desktop surface.

Examples:
  python wallpaper.py samples/img1.jpg --width 160
  python wallpaper.py samples/vid1.mp4 --width 160 --loop

Stop from the launching terminal with Ctrl+C. Wallpaper surfaces do not take
keyboard focus, so Escape remains available to the foreground application.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import signal
import sys

import converter
from ai_guidance import GuidedImageFrameSource, make_guidance_worker
from animation import AnimationEngine
from preview import _animation_engine
from renderer import RealtimePreview, RendererConfig
from wallpaper_display import WallpaperDisplayError, WallpaperRenderer


VIDEO_SUFFIXES = {
    ".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".mpeg", ".mpg",
}


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Input image or video")
    parser.add_argument("--width", type=int, default=120, help="ASCII output columns")
    parser.add_argument("--fps", type=int, choices=(30, 60), default=60)
    parser.add_argument("--font-size", type=int, default=16)
    parser.add_argument("--font-path", type=Path)
    parser.add_argument(
        "--color-mode", choices=("monochrome", "truecolor", "256color"),
        default="truecolor",
    )
    parser.add_argument("--background", type=preview_rgb, default=(0, 0, 0))
    parser.add_argument("--loop", action="store_true", help="Loop video input")
    parser.add_argument("--speed", type=float, default=1.0, help="Video playback speed")
    parser.add_argument(
        "--no-ai-guidance", action="store_true",
        help="Disable optional Gemini scene analysis even when GEMINI_API_KEY is set",
    )
    return parser


def preview_rgb(value: str) -> tuple[int, int, int]:
    try:
        channels = tuple(int(channel.strip()) for channel in value.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError(
            "background must be three comma-separated integers"
        ) from None
    if len(channels) != 3 or any(channel < 0 or channel > 255 for channel in channels):
        raise argparse.ArgumentTypeError("background channels must be between 0 and 255")
    return channels  # type: ignore[return-value]


def main(argv: list[str] | None = None) -> int:
    parser = make_parser()
    args = parser.parse_args(argv)
    if args.width < 1:
        parser.error("--width must be a positive integer")
    if args.font_size < 1:
        parser.error("--font-size must be a positive integer")
    if args.speed <= 0:
        parser.error("--speed must be greater than zero")

    renderer = None
    guidance_worker = None
    previous_handlers = {}
    stop_requested = False
    try:
        renderer = WallpaperRenderer(
            RendererConfig(
                font_size=args.font_size,
                font_path=args.font_path,
                background_color=args.background,
                color_mode=args.color_mode,
            )
        )
        print(f"Wallpaper backend: {renderer.backend}. Stop with Ctrl+C.", flush=True)

        def request_stop(_signum, _frame) -> None:
            nonlocal stop_requested
            stop_requested = True
            if renderer is not None:
                renderer.request_stop()

        for signum in (signal.SIGINT, signal.SIGTERM):
            previous_handlers[signum] = signal.signal(signum, request_stop)
        glyph_coverage = renderer.calibrate_glyph_coverage(converter.DEFAULT_CHARSET)
        guidance_worker = make_guidance_worker(disabled=args.no_ai_guidance)
        glyph_profiles = (
            renderer.calibrate_video_glyph_profiles()
            if guidance_worker is not None else None
        )
        if guidance_worker is not None:
            print(
                "Gemini scene guidance is enabled; sampled image/video frames "
                "will be sent to Google. Use --no-ai-guidance to disable it.",
                file=sys.stderr,
                flush=True,
            )
        aspect = converter.calculate_character_aspect_ratio(*renderer.cell_metrics)
        if args.source.suffix.lower() in VIDEO_SUFFIXES:
            from video_playback import VideoPlayback
            from video_source import VideoSource

            with VideoSource(args.source) as source:
                stats = VideoPlayback(
                    source,
                    renderer,
                    output_width=args.width,
                    char_aspect_ratio=aspect,
                    glyph_coverage=glyph_coverage,
                    speed=args.speed,
                    loop=args.loop,
                    color_reconstruction=False,
                    glyph_profiles=glyph_profiles,
                    guidance_worker=guidance_worker,
                ).run()
        else:
            engine: AnimationEngine = _animation_engine(
                args.source,
                args.width,
                char_aspect_ratio=aspect,
                glyph_coverage=glyph_coverage,
            )
            frame_source = engine
            if guidance_worker is not None:
                source_image = converter.load_image(args.source)
                guidance_worker.submit(source_image, 0)
                frame_source = GuidedImageFrameSource(
                    source_image,
                    engine,
                    guidance_worker,
                    output_width=args.width,
                    char_aspect_ratio=aspect,
                    glyph_coverage=glyph_coverage,
                    glyph_profiles=glyph_profiles or {},
                )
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
    except (OSError, RuntimeError, ValueError, WallpaperDisplayError) as error:
        parser.error(str(error))
    finally:
        if guidance_worker is not None:
            guidance_worker.close()
        for signum, previous_handler in previous_handlers.items():
            signal.signal(signum, previous_handler)
        if renderer is not None:
            renderer.close()


if __name__ == "__main__":
    raise SystemExit(main())
