# Native Full HD ASCII wallpaper quality

Wallpaper mode now selects its grid automatically from the active display
geometry, source dimensions, and the active Pygame font's measured cell size.
With DejaVu Sans Mono 16 px (10×19 cells) on a 1920×1080 display, a 16:9
video uses 190×56 cells. The portrait pink-cat sample uses 49×56 cells so the
full image remains visible without cropping or stretching. Pass `--width N` to
override the automatic column count.

The wallpaper-only glyph atlas rasterizes printable ASCII (codepoints 32–126)
with the selected font and antialias setting. Unsupported and identical masks
are removed, and remaining glyphs are ordered by measured ink coverage. Image
wallpapers use pixel-matched base cells before entering the existing
`AnimationEngine`; video frames use the same matcher after the existing
direction/flow analysis and go directly to the renderer. Video never uses
`AnimationEngine`. The matcher uses font-mask RGB error, local orientation and
texture; it ranks masks at half-cell resolution, then fits the selected glyph's
foreground color from the full-resolution cell. Cell backgrounds remain
transparent to the configured wallpaper background.

Atlas and vector-ready mask data are cached by font file, font size,
antialiasing, cell size, and candidate set. NumPy accelerates candidate
scoring when it is installed; a Pillow/Python fallback remains available.
NumPy was already present in the measured virtualenv and was not added to core
requirements. The fallback is functionally supported but is substantially
slower for a full-screen grid.

## Usage

```sh
.venv/bin/python wallpaper.py samples/img2.jpg
.venv/bin/python wallpaper.py samples/vid1.mp4            # loops by default
.venv/bin/python wallpaper.py samples/vid1.mp4 --no-loop   # play once
.venv/bin/python wallpaper.py samples/vid1.mp4 --width 80
```

The preview command and its default width remain unchanged (`preview.py`
video looping stays opt-in with `--loop`). Wallpaper mode uses the automatic
grid by default, supports manual `--width`, and contain-fits the rendered frame
so the source aspect ratio is preserved. Explicit widths larger than the
screen are honored and use the renderer's existing fit scale. Video wallpaper
also accepts `--fps`, `--font-size`, `--font-path`, `--color-mode`,
`--background`, `--speed`, and the cache flags `--rebuild-cache`, `--live`,
and `--clear-cache`; optional Gemini guidance follows `GEMINI_API_KEY` and can
be disabled with `--no-ai-guidance`. See
[`persistent_video_cache.md`](persistent_video_cache.md) for cache behavior.

## Visual comparison

Recreate the same-font 80-column and automatic-grid renders without replacing
existing outputs:

```sh
.venv/bin/python benchmarks/compare_wallpaper_quality.py samples/img2.jpg
```

The comparison script refuses to overwrite files already in its output
directory and writes to a `wallpaper_1080p_quality_run` directory inside
`output/` by default, so the recorded files below are not replaced. The
recorded sample used `samples/img2.jpg` (1179×2556),
DejaVu Sans Mono 16 px, a black background, truecolor, and a 1920×1080 target.
The previous render used 80×91 cells; the automatic render used 49×56 cells.
Mean absolute RGB error against the contained source panel was 6.96 for the
previous output and 6.25 for the updated output (about a 10.2% reduction).
The output files are under `output/wallpaper_1080p_quality/after_optimizations/`:

- `original_image.jpg` and `original_fhd_panel.png`
- `previous_80_ascii.png`
- `updated_auto_fhd_ascii.png`
- `side_by_side.png`
- `comparison_metrics.txt`

This is one still-image comparison. The renderer output was inspected; the cat
silhouette, face, fur and whiskers remain recognizable, with more local fur
texture than the 80-column result. RGB error is a pixel metric, not a complete
measure of perceived quality. The comparison used the project's actual Pygame
font and cell renderer on a 1920×1080 software surface; it did not launch the
GTK wallpaper surface in a live desktop session.

## Video benchmark

Run the reproducible three-mode benchmark at 1920×1080:

```sh
.venv/bin/python benchmarks/benchmark_wallpaper_video_fhd.py samples/vid1.mp4 --frames 30 \
  --json /tmp/ascii-wallpaper-video-benchmark.json \
  --csv /tmp/ascii-wallpaper-video-benchmark.csv
```

It compares legacy 80-column rendering, Living-ASCII-enhanced 80-column
rendering, and the automatic 190×56 glyph-atlas mode. It warms each mode,
decodes incrementally, times conversion/direction/flow/glyph matching/color
reconstruction/rendering and playback, and reports frame drops, latency, CPU
time and process peak RSS. Memory is measured in an isolated child process for
each mode. The benchmark uses Pygame software rendering and does not time GTK
pixbuf transfer or compositor presentation. GPU utilization is not sampled.

On this environment, `samples/vid1.mp4` (736×414, 30 FPS), 30 frames per mode,
DejaVu Sans Mono 16 px measured:

| Mode | Grid | FPS | Dropped | Decode ms | Conversion ms | Direction ms | Flow ms | Glyph match ms | Color fit ms | Render ms | Total processing ms | Latency ms | CPU (% of one core) | Peak RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Legacy | 80×24 | 30.42 | 0 | 1.27 | 10.06 | 0.00 | 0.00 | 0.00 | 0.00 | 4.52 | 14.58 | 16.06 | 44.1% | 112.0 |
| Enhanced | 80×24 | 30.01 | 1 | 1.38 | 11.93 | 8.51 | 3.18 | 0.00 | 2.55 | 4.53 | 28.15 | 32.55 | 229.9% | 145.9 |
| Native grid + atlas | 190×56 | 2.65 | 298 | 0.61 | 283.59 | 41.38 | 3.52 | 148.35 | 89.08 | 24.95 | 353.44 | 387.06 | 793.6% | 202.2 |

The automatic native-resolution path improves still-image fidelity but does
not sustain real-time 30 FPS video on the measured machine. Glyph matching
and its selected-color fit are the largest added costs, followed by direction
analysis and rendering. CPU percentages use summed process CPU time, so values
above 100% mean multiple CPU threads were active.
The player retains timestamp scheduling and drops overdue frames, so it does
not accumulate a growing frame queue; visible motion is consequently choppy at
this width. The manual width override provides a quality/performance choice.
No resolution reduction is applied silently.

The recorded benchmark outputs are saved as
`output/wallpaper_1080p_quality/video_benchmark_30frames.json` and
`output/wallpaper_1080p_quality/video_benchmark_30frames.csv`; the command
above writes to `/tmp` so it does not overwrite those tracked reports.
These are measurements from this environment only, not general performance
claims.
