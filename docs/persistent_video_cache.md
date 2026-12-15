# Persistent pre-rendered video playback

Video wallpaper mode now converts each source frame once, stores the finished
1920×1080 raster video in the user's cache, and reuses it on later launches.
Image wallpaper mode and `preview.py` retain their existing paths.

## Use

```sh
.venv/bin/python wallpaper.py samples/vid1.mp4
.venv/bin/python wallpaper.py samples/vid1.mp4 --rebuild-cache
.venv/bin/python wallpaper.py samples/vid1.mp4 --live
.venv/bin/python wallpaper.py samples/vid1.mp4 --clear-cache
```

The first command builds the cache on a miss, then plays it through the
existing GTK X11/Wayland wallpaper surface. A later launch reuses the file.
`--rebuild-cache` makes a fresh version; `--live` bypasses the cache and uses
the existing cell-frame playback path; `--clear-cache` removes generated
entries for that source. `--width`, `--font-size`, `--font-path`, `--color-mode`
and `--background` still apply. Video loops by default; `--no-loop` plays once.
Playback `--speed` and looping do not change raster pixels and therefore do not
create duplicate cache entries.

Cache files live under
`$XDG_CACHE_HOME/ascii-wallpaper/pre-rendered/`, or
`~/.cache/ascii-wallpaper/pre-rendered/` when `XDG_CACHE_HOME` is unset. Each
source path gets its own directory. A content SHA-256, font hash, output grid,
font and glyph settings, color and background, fit mode, algorithm versions,
optional flow backend, and AI mode/model form the cache identity. Source
hashing is chunked. A changed source at the same path or a relevant render
setting creates a different cache key.

## First render and cache playback

On a miss, the engine calibrates the printable ASCII glyph atlas once, decodes
the source incrementally, runs the existing converter, structure-tensor and
optional optical-flow analysis, matches glyphs and colors, rasterizes with the
same Pygame font renderer, and encodes each finished RGB frame. The output
grid is calculated for 1920×1080; manual `--width` remains available. Source
timestamps are normalized to the first frame and written with a 1 ms AVI time
base. Audio is omitted.

With `GEMINI_API_KEY` set, and OpenCV available, first generation follows the
project's existing automatic Gemini opt-in. Guidance runs asynchronously and
does not hold up conversion. The model and enabled/disabled mode are part of
the key. `--no-ai-guidance` forces a normal-renderer cache. A cache hit never
creates an AI worker or requests guidance. AI guidance is not required.

The complete output is written to a same-directory temporary file. Before
promotion, the engine stream-decodes it, checks frame count and dimensions,
compares a running RGB digest against every rasterized input frame, and checks
each timestamp (the validator refuses a maximum error above 0.51 ms). Only
then does it atomically rename the media and write complete metadata. A file
lock prevents concurrent duplicate generation. Ctrl+C closes PyAV and removes
the current process's temporary output. A failed or partial file is never
treated as complete.

Cache hits verify metadata, source/config identity, output size and modification
time, codec and dimensions, and that the first frame decodes. They do not
rerun conversion, glyph calibration/matching, direction analysis, color
reconstruction, or AI. Playback uses a separate incremental decoder, source
timestamps, monotonic scheduling, a one-frame working buffer, and the existing
wallpaper renderer's raster-image presentation method. It retains looping,
speed, pause/restart controls, and late-frame dropping. It never invokes
`AnimationEngine` or adds motion.

## Format selection

PyAV 19.1.0 on this machine supports FFV1 in Matroska (`bgr0`), PNG in AVI
(`rgb24`), and PNG image files. Lossless round-trips were measured; no H.264 or
H.265 fallback is used.

The table below uses the first 90 actual 1920×1080 raster frames generated
from `samples/vid1.mp4`. Every format reproduced the RGB pixels exactly and
kept timestamps with 0 ms maximum error. Encoding time includes reading the
existing cache frames. PNG sequence output includes a JSON-lines timestamp
manifest.

| Storage | Size for 90 frames | Encode throughput | Decode throughput | Notes |
| --- | ---: | ---: | ---: | --- |
| FFV1/MKV | 175,754,014 bytes | 36.6 FPS | 125.1 FPS | Fast, one file, larger output |
| PNG/AVI | 148,486,610 bytes | 10.3 FPS | 58.9 FPS | One file, VFR PTS, selected |
| PNG sequence | 133,296,167 bytes | 15.9 FPS | 86.2 FPS | Smallest here, but many files and separate timestamp manifest |

The full 393-frame cache is 648,590,158 bytes (about 618.5 MiB). PNG/AVI was
selected because it keeps a single timestamped video file, passed the same
lossless checks, and its complete cache decoded at 48.8 FPS on this machine,
above the 30 FPS source rate. PNG sequences were about 10% smaller for the
sampled frames, but create one file per frame and need a custom sequence
playback source. FFV1 was faster to encode/decode in the 90-frame actual-raster
comparison, but used about 18% more disk space than PNG/AVI. Format results
depend strongly on frame content.

The repeatable benchmark is:

```sh
.venv/bin/python benchmarks/benchmark_video_cache.py
.venv/bin/python benchmarks/benchmark_video_cache.py \
  --compare-cache ~/.cache/ascii-wallpaper/pre-rendered/<source>/<key>.avi \
  --json output/video_cache/codec_comparison.json
.venv/bin/python benchmarks/benchmark_video_cache.py \
  --source samples/vid1.mp4 --persist-cache \
  --json output/video_cache/video_benchmark.json
```

`--source-frames 30` creates a temporary lossless excerpt to measure a shorter
full-resolution generation and memory sample. `--source-only` skips the
synthetic codec comparison. JSON and CSV output are supported; generated
codec files and temporary caches are removed when each benchmark finishes.

## Measurements on `samples/vid1.mp4`

The source is 736×414, 30 FPS, and 13.1 seconds. With DejaVu Sans Mono 16 px,
the automatic output grid was 190×56 cells. The first complete cache build
processed 393 frames in 179.8 seconds including glyph calibration, RGB/timing
validation, and writing metadata. Stage measurements were:

| Stage | Total time |
| --- | ---: |
| Source decode | 0.46 s |
| Base conversion | 17.71 s |
| Direction analysis and cell processing | 10.65 s |
| Glyph matching | 58.55 s |
| Color fit | 29.26 s |
| Rasterization | 12.17 s |
| PNG encoding | 33.63 s |
| Full output validation | 8.62 s |

The maximum timestamp error was 0.333 ms. On the subsequent decoder-only
measurement, all 393 cached frames read in 8.06 seconds (48.8 FPS), using
9.48 seconds of process CPU time. Peak sampled RSS was 155,664,384 bytes
(148.4 MiB) for the cache-hit benchmark process, including the Pygame renderer
and decoder. This benchmark did not present frames through GTK or measure
compositor latency; it is a cache decode throughput measurement, not a claim
that the desktop displays 48.8 FPS.

A separate 30-frame excerpt from the same source measured the complete
1920×1080 first-render path at 13.75 seconds and a sampled process peak of
264,028,160 bytes (251.7 MiB), 200,478,720 bytes above its 63.5 MB baseline.
This excerpt measurement is the observed first-build memory peak; the complete
13.1-second run was not RSS-sampled at frame cadence.

For context, the prior warmed live-render benchmark of the same source at this
grid measured 2.65 FPS, 298 dropped frames over the 30-frame comparison run,
and 387 ms mean playback latency. The cache removes the expensive conversion
path on repeat launches. First-time generation remains expensive and the
measured cache is large; use `--clear-cache` to reclaim its space. No display
resolution is silently reduced.

## Visual verification

The original first frame, live Pygame raster, and decoded cache frame were
generated from the same source, font, 190×56 grid, color settings, and
1920×1080 target. The live and cache raster pixels matched exactly (mean RGB
difference 0). The side-by-side of source and ASCII shows the two figures and
weapon silhouette remain readable; the current renderer's repetitive dense
glyph texture is still present. This feature preserves the existing visual
output rather than improving glyph quality.

Files are under `output/video_cache/visual/`:

- `source_first_frame.png`
- `live_first_frame.png`
- `cached_first_frame.png`
- `source_and_ascii.png`
- `live_vs_cached.png`
- `comparison.json`

The complete measured reports are `output/video_cache/vid1_benchmark.json`,
`output/video_cache/vid1_cache_hit_benchmark.json`,
`output/video_cache/actual_cache_codec_comparison_final.json`, and
`output/video_cache/fhd_generation_memory_30_frames.json`.

## Limitations

- The actual sample cache is approximately 618.5 MiB for 13.1 seconds. Longer
  clips can use substantial disk space.
- First-time Full HD conversion took about three minutes on this machine.
- Cache decode throughput excludes GTK pixbuf presentation and compositor
  scheduling; display FPS and latency were not measured in a live desktop.
- AVI stores timestamps at millisecond precision. Sources with timestamps that
  collide after millisecond rounding are rejected instead of silently altered.
- AI guidance is optional and only runs during an AI-enabled cache build; cache
  playback never calls Gemini.
- PNG/AVI, FFV1, and PNG sequence performance varies with source raster detail,
  color entropy, CPU, and storage.
