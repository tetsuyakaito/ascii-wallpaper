# Persistent pre-rendered video playback

Video wallpaper mode converts each source frame once, stores the finished
raster at the selected display size as lossless RGB H.264 in Matroska, and
reuses it on later launches with matching settings. Image wallpaper mode
and `preview.py` do not use the video cache.

## Use

```sh
.venv/bin/python wallpaper.py samples/vid1.mp4
.venv/bin/python wallpaper.py samples/vid1.mp4 --render-size 1920x1080
.venv/bin/python wallpaper.py samples/vid1.mp4 --quality balanced
.venv/bin/python wallpaper.py samples/vid1.mp4 --quality detailed --graphics-glyphs
.venv/bin/python wallpaper.py samples/vid1.mp4 --rebuild-cache
.venv/bin/python wallpaper.py samples/vid1.mp4 --live
.venv/bin/python wallpaper.py samples/vid1.mp4 --clear-cache
```

The first command builds the cache on a miss, then plays it through the
existing GTK X11/Wayland wallpaper surface. A later launch at the same size
reuses the file. On a 1920×1200 laptop the default target is 1920×1200. Switching from
1920×1080 builds a separate variant; it does not delete your old cache.
Default `--fit cover` center-crops each input before converting it to ASCII,
then fills the output raster without stretching. It builds a new variant on
first use. Explicit `--fit contain` keeps the whole source, retains the
old cache identity, and can reuse an earlier cache if the target size and
other render settings match. No old variant is deleted.

`--rebuild-cache` makes a fresh version; `--live` bypasses the cache and uses
the existing cell-frame playback path; `--clear-cache` removes generated
entries for that source. `--width`, `--font-size`, `--font-path`, `--color-mode`,
`--background`, `--quality`, `--graphics-glyphs`, and `--background-fill`
still apply. A matching prior `--text-only` cache is reusable with the default
palette. Video loops by
default; `--no-loop` plays once. Playback `--speed` and looping do not change
raster pixels and therefore do not create duplicate cache entries.

Cache files live under
`$XDG_CACHE_HOME/ascii-wallpaper/pre-rendered/`, or
`~/.cache/ascii-wallpaper/pre-rendered/` when `XDG_CACHE_HOME` is unset. Each
source path gets its own directory. A content SHA-256, font hash, output
dimensions and grid, font and glyph settings, selected preset, per-cell background
fill mode (`--glyph-only` or default), color and background, fit mode,
algorithm versions (including the matcher version), optional flow backend, and
AI mode/model form the cache identity. Source hashing is chunked. A changed
source at the same path or a relevant render setting creates a different cache
key. Cache version v4 fixes ink-only matching against the actual canvas.
Older entries do not alias v4 output, so the first launch rebuilds the variant.

## Faster optional first build

Pass `--quick-build` to use each cell's average color and a calibrated printable
ASCII density lookup. It keeps the same display-sized canvas, font grid, lossless
cache validation, and source frame timestamps. It skips shape/edge matching and
optical flow, which trades fine detail and temporal smoothness for speed. It never
fills cell backgrounds. `--width`, font and color options, and preset tone
controls still apply. Quick builds don't require NumPy or OpenCV; `--live`,
`--clear-cache`, `--graphics-glyphs`, `--background-fill`, and `--ai-guidance`
cannot be combined with it. The cache key distinguishes quick builds without
changing the normal cache identity.

`--sharp-build` is a middle option: it uses a vetted shortlist of printable
glyph masks to retain edges and fine shapes, fits foreground color, and
favors the prior glyph when two choices are close. It requires NumPy, not
OpenCV, and has the same flag restrictions as Quick. Like Quick it keeps
the source timestamps, frame count, and target raster size.

## First render and cache playback

Dark, sparse videos can build faster without switching quality modes. The
renderer skips glyph scoring or ink fitting only where it has already found
an exact blank result. On Pillow 13.0.0 it also skips sharpening margins
that are entirely black. These shortcuts keep the normal cache key and its
existing cache entries. No extra flags or GPU dependencies are needed.

The first build is CPU-heavy because each frame is converted and scored against
the calibrated glyphs. NumPy is a normal runtime dependency for matching glyph
masks efficiently. An existing environment without it still reads a usable cache
without rebuilding; a cache miss warns before falling back to the much slower
Python matcher. Installing the current requirements enables the fast path.
Playback does not match glyph masks or depend on NumPy.

On a miss, the engine resolves the render preset (video defaults to
`balanced`), applies its optional auto-levels and unsharp enhancement, calibrates
the preset's glyph atlas once, decodes the source incrementally, runs
structure-tensor and optional optical-flow analysis, matches glyphs plus
per-cell background/foreground colors against the original frame, rasterizes
with the same Pygame font renderer, and encodes each finished RGB frame. With
`--glyph-only`, cell backgrounds are left transparent instead of painted; the
preset's glyph repertoire and enhancement still apply. The output grid is
calculated from the resolved render size and cell metrics; manual `--width`
still controls the number of ASCII columns. Source timestamps
are normalized to the first frame and written with a 1 ms Matroska time base.
Audio is omitted.

First generation only uses cloud guidance when `--ai-guidance` is passed,
`GEMINI_API_KEY` is configured, and OpenCV is available. Guidance runs asynchronously and
does not hold up conversion. The model and enabled/disabled mode are part of
the key. `--no-ai-guidance` forces a normal-renderer cache. A cache hit never
creates an AI worker or requests guidance. AI guidance is not required.

The complete output is written to a same-directory temporary file. Before
promotion, the engine stream-decodes it, checks frame count and dimensions,
compares a running RGB digest against every rasterized input frame, and checks
each timestamp (the validator refuses a maximum error above 0.51 ms). Only
then does it atomically rename the media and write complete metadata. A file
lock prevents concurrent duplicate generation. A competing command shows a
wait message and times out after 15 seconds; Ctrl+C cancels the wait. During
a build, Ctrl+C closes PyAV and removes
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

The cache now uses `libx264rgb` at CRF 0 in Matroska (`.mkv`). This is lossless
RGB: it avoids chroma subsampling and every decoded raster pixel matches the
frame sent to the encoder. Matroska retained the tested variable timestamps
with 0 ms maximum error.

This comparison uses the first 90 actual 1920×1080 cached frames from
`samples/vid1.mp4`; encode timing includes reading the old cache. All formats
produced exact pixels and 0 ms maximum timestamp error.

| Storage | Size for 90 frames | Encode throughput | Decode throughput |
| --- | ---: | ---: | ---: |
| Lossless H.264 RGB/MKV | 20,873,928 bytes | 40.8 FPS | 287.8 FPS |
| FFV1/MKV | 175,754,014 bytes | 34.9 FPS | 119.4 FPS |
| PNG/AVI | 148,486,610 bytes | 10.1 FPS | 57.0 FPS |
| PNG sequence | 133,296,167 bytes | 15.7 FPS | 85.1 FPS |

On these rendered frames, H.264 RGB is about 86% smaller than PNG/AVI and
encodes about four times faster. This replaces the earlier 648,590,158-byte
(618.5 MiB) PNG/AVI cache format. A full replacement cache has not yet been
built, so its total size is not claimed here; compression varies with content.

A separate 30-frame first-generation comparison used the same source excerpt,
automatic 190×56 grid, font, colors, and 1920×1080 target. It measured 14.53 s
and 49,404,392 bytes before optimization, versus 10.24 s and 11,342,207 bytes
after optimization: about 30% faster and 77% smaller for that excerpt. Color
fitting fell from 2.34 s to 1.17 s, encoding from 2.68 s to 0.20 s, and full
output validation from 0.79 s to 0.39 s. The generated rasters were pixel
identical (mean absolute RGB difference 0.0, matching SHA-256); the lossless
cache decodes byte-exactly to those rasters.

Glyph matching remains the largest stage at 4.87 s for that 30-frame excerpt.
An explicit `--width 700` on this Full HD display creates roughly 13.6 times
the cells of the automatic 190×56 grid and can make matching much slower.
The 1920×1080 size reported here is the benchmark target.

The repeatable benchmark is:

```sh
.venv/bin/python benchmarks/benchmark_video_cache.py
.venv/bin/python benchmarks/benchmark_video_cache.py \
  --compare-cache ~/.cache/ascii-wallpaper/pre-rendered/<source>/<key>.mkv \
  --json /tmp/ascii-wallpaper-codec-comparison.json
.venv/bin/python benchmarks/benchmark_video_cache.py \
  --source samples/vid1.mp4 --persist-cache --quality balanced \
  --json /tmp/ascii-wallpaper-video-benchmark.json
```

`--quality`/`--glyph-only` select the preset and background-fill mode for real
source cache generation; the default is `balanced` for video. `--source-frames
30` creates a temporary lossless excerpt to measure a shorter full-resolution
generation and memory sample. `--source-only` skips the synthetic codec
comparison. JSON and CSV output are supported; generated codec files and
temporary caches are removed when each benchmark finishes.
The commands above write reports to `/tmp` so they do not overwrite the
recorded reports under `output/video_cache/`; pass `--json`/`--csv` under
`output/` only when intentionally regenerating those tracked samples.

## Measurements on `samples/vid1.mp4`

The measurements in this section were recorded with the earlier ASCII-only
atlas, no per-cell background fill, and cache v2 or older. They remain
historical baselines; the current video default (`balanced`, which adds
extended glyphs and background fitting) has different glyph-matching and
raster-encoding costs. Re-run the benchmark commands below for current-preset
numbers instead of assuming these values still apply.

The source is 736×414, 30 FPS, and 13.1 seconds. With DejaVu Sans Mono 16 px,
the automatic output grid was 190×56 cells. The original PNG/AVI cache build
was a historical baseline: it processed 393 frames in 179.8 seconds including
glyph calibration, full RGB/timing validation, and metadata. Stage measurements
were:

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

The historical cache's maximum timestamp error was 0.333 ms. Its decoder-only
measurement read all 393 frames in 8.06 seconds (48.8 FPS). The current H.264
RGB cache measured 287.8 FPS decoding 90 actual frames in the codec comparison.
Both numbers exclude GTK presentation and compositor latency; they are decoder
throughput measurements, not claims about desktop display FPS.

A separate 30-frame excerpt from the same source measured 10.24 seconds for the
optimized 1920×1080 first-render path, including calibration. Its sampled peak
RSS was 353,619,968 bytes (337.4 MiB), with bounded frame processing. A separate
historical PNG/AVI excerpt took 14.53 seconds and peaked at 244,592,640 bytes
(233.3 MiB). Peak RSS increased in the measured optimized run; cache generation
still holds only the current source frame and raster frame rather than the
whole video.

For context, the prior warmed live-render benchmark of the same source at this
grid measured 2.65 FPS, 298 dropped frames over the 30-frame comparison run,
and 387 ms mean playback latency. A cache hit removes conversion from repeat
launches. First-time glyph matching remains the largest generation cost. The
cache format changed from `.avi` to `.mkv`. Old AVI caches are not converted at
startup; on a miss, wallpaper regenerates from the source. Older entries do
not alias v4 output and stay on disk until cleared. `--rebuild-cache` performs
a fresh raster render
(a failed forced rebuild preserves the previous valid cache). No display
resolution is silently reduced.

## Visual verification

The original first frame, previous PNG cache, and optimized matcher output were
generated from the same source, font, 190×56 grid, colors, and 1920×1080 target.
The old/new raster comparison is pixel-identical (mean absolute RGB difference
0.0); the side-by-side is under
`output/video_cache/optimization/first_frame_before_after_final.png`. The new
H.264 cache was separately verified pixel-exact against the optimized rasters.

Files are under `output/video_cache/visual/`:

- `source_first_frame.png`
- `live_first_frame.png`
- `cached_first_frame.png`
- `source_and_ascii.png`
- `live_vs_cached.png`
- `comparison.json`

The optimization reports are under `output/video_cache/optimization/`:
`render_before.json`, `render_after.json`, `render_comparison.json`, and
`codec_comparison.json` (the actual-cache codec comparison report).

The complete measured reports are `output/video_cache/codec_comparison.json`,
`output/video_cache/codec_comparison.csv`,
`output/video_cache/vid1_benchmark.json`,
`output/video_cache/vid1_cache_hit_benchmark.json`,
`output/video_cache/actual_cache_codec_comparison_final.json`, and
`output/video_cache/fhd_generation_memory_30_frames.json`.

## Limitations

- The old PNG/AVI sample cache was approximately 618.5 MiB for 13.1 seconds.
  `--clear-cache` removes old AVI entries for the source as well as current MKV
  entries. H.264 caches were 86% smaller in the historical 90-frame codec
  comparison; longer-clip size varies with rendered content.
- Glyph matching remains CPU-intensive, especially with manual widths well
  above the automatic display-derived grid. `detailed` adds up to 256 Braille
  candidates and per-cell background fitting; cache generation can therefore
  take noticeably longer than the historical ASCII-only measurements.
- Extended Unicode glyphs are limited to characters the selected font can
  rasterize distinctly. Braille patterns are synthesized from dot geometry, so
  they remain available with fonts that lack Braille coverage.
- Ink-only rendering is the default. `--background-fill` produces a separate
  cache identity with painted per-cell backgrounds and more color detail, so it
  requires its own cache build.
- Cache decode throughput excludes GTK pixbuf presentation and compositor
  scheduling; display FPS and latency were not measured in a live desktop.
- Matroska stores timestamps at millisecond precision. Sources with timestamps that
  collide after millisecond rounding are rejected instead of silently altered.
- AI guidance is optional and only runs during an AI-enabled cache build; cache
  playback never calls Gemini.
- Lossless H.264 RGB, FFV1, PNG/AVI, and PNG sequence performance varies with
  source raster detail, color entropy, CPU, and storage.
- Building this cache format requires a PyAV/FFmpeg build that provides
  `libx264rgb`. On a build without that encoder, the persistent cache path
  reports the codec error or falls back to live playback; use `--live` or a
  PyAV/FFmpeg build with `libx264rgb` enabled.
- The cache raster matches the selected startup size. If the viewport changes, it fits the running
  raster uniformly (cropped for cover, whole frame for contain). Restart to
  reframe for the new native size; no rebuild interrupts playback.
