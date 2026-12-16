# Video input support

Video preview uses a separate path from still images:

```text
video_source.VideoSource -> converter.convert_image_to_cells -> VideoPlayback -> Renderer
```

`AnimationEngine` remains on the still-image route only. Video receives no generated motion effects. The decoder exposes Pillow RGB frames one at a time, along with presentation timestamps in seconds. Playback uses those timestamps with `time.monotonic()`, retains at most one look-ahead decoded frame, and advances to the newest overdue frame if conversion/rendering falls behind.

## Dependency and supported formats

PyAV (`av==19.1.0`) binds the FFmpeg libraries. The available formats and codecs depend on the FFmpeg build bundled with or linked to PyAV and on the input file's codecs. MP4, MKV, WebM and other FFmpeg-supported containers are attempted; a file extension alone does not guarantee codec support. Unsupported or corrupt inputs produce a `VideoSourceError` with the decoder detail. Install dependencies with `python -m pip install -r requirements.txt`.

## Usage

```sh
.venv/bin/python preview.py samples/vid1.mp4 --width 120 --font-size 16 --color-mode truecolor
.venv/bin/python preview.py samples/vid3.mp4 --fullscreen --loop --speed 1.25
.venv/bin/python preview.py samples/img1.jpg --width 120
```

Video controls: Space or P pauses/resumes, R restarts, Escape exits. `--loop` loops video input; `--speed` scales timestamp scheduling. Existing image input still uses `AnimationEngine` and retains its existing behavior.

The playback API (`VideoPlayback`) accepts a `VideoSource`, an existing renderer, the ASCII output width, optional calibrated glyph coverage, playback speed, and looping. Its immutable `VideoPlaybackFrame` retains the source timestamp alongside the cell grid. The renderer only needs its existing `process_events`, `render_frame`, and `close` methods; optional `consume_control_commands` enables the Pygame controls.

## Tests and benchmark

Run `.venv/bin/python -m pytest -q` from the repository root (headless
environments can set `SDL_AUDIODRIVER=dummy SDL_VIDEODRIVER=dummy`). Video
tests create a small MPEG-4 fixture in a temporary directory and also use fake
timestamped sources and a simulated monotonic clock. They cover metadata,
decoding, restart, cleanup, irregular timestamps, behind-schedule frame drops,
pause/resume, looping, and bad input without depending on the sample videos.

Run `.venv/bin/python benchmarks/benchmark_video.py [VIDEO] --width 120 --frames 120`. It reports measured decode and conversion timings, end-to-end playback processing, rendering time, achieved FPS, dropped frames, playback latency, and Python traced peak memory. It can save one result as JSON (`--json path`) or CSV (`--csv path`). Decode and conversion-only samples are timed separately; end-to-end playback uses the actual renderer. `tracemalloc` does not include all native FFmpeg/Pygame allocations, so its value is not total process RSS.

## Measured sample

On this workspace's `samples/vid1.mp4` (720×408, 30 FPS in that historical
run; the current sample file is 736×414), a 30-frame playback benchmark at
ASCII width 80 measured 1.7 ms mean decode and 63.9 ms mean ASCII conversion in
isolated samples. The end-to-end run measured 7.21 FPS, 91 dropped frames,
149.5 ms mean playback latency, and 132.5 ms mean conversion-plus-rendering.
Python traced peak memory was 8.45 MiB; native FFmpeg/Pygame allocations are
excluded. This run did not sustain the source's 30 FPS. Renderer and display
environment affect the results; no real-time playback claim is made.

## Current limitations

- There is no audio decoding or synchronization; this implementation is video-only.
- Exact frame seeking is not exposed; restart reopens and decodes from the beginning.
- Timestamps fall back to average frame rate only when a decoded frame lacks PTS/time metadata.
- Decoder throughput, codec support, and native memory use vary with the FFmpeg build and source codec.
- Playback drops overdue frames to bound latency. Very expensive conversion/rendering can therefore reduce displayed FPS and omit source frames.
- The preview recognizes common video filename extensions (`.mp4`, `.mkv`, `.webm`, `.mov`, `.avi`, `.m4v`, `.mpeg`, `.mpg`); another container extension follows the image path unless added to the routing set.
