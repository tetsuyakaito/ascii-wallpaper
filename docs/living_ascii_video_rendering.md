# Living-ASCII-inspired video rendering

## Video-only data flow

```text
PyAV frame + PTS
  -> existing converter (current brightness/RGB cell data)
  -> low-resolution luminance structure tensor
  -> calibrated directional glyph choice
  -> optional flow-warped prior glyph, accepted only if its current score is close
  -> coverage-aware cell foreground/background solve
  -> existing Pygame renderer
```

This is confined to video playback. `VideoFrameAnalyzer` is instantiated per
`VideoPlayback`, keeps only a low-resolution previous grayscale frame and a
character grid, and is reset when playback restarts. Flow selects a previous
glyph at the source location corresponding to the current cell; it never
translates or deforms pixels. Source frame PTS scheduling and overdue-frame
drops remain in `video_playback.py`. Image mode continues through
`AnimationEngine` with the pre-existing wave, shimmer, particle, and light-sweep
behavior.

## Adapted algorithms

`video_analysis.py` downsamples to a bounded 320-pixel analysis width and
96,000 pixels maximum. It smooths luminance, computes image gradients and a
smoothed structure tensor, then averages tensor terms per ASCII cell. The
texture tangent is represented by a doubled-angle vector, so opposite stroke
directions reinforce rather than cancel. Coherence gates directional glyphs;
flat or ambiguous cells retain the converter's calibrated brightness glyph.
No frame-relative percentile scaling is used.

The renderer measures each candidate glyph's ink coverage and tensor
orientation using its active Pygame font, size, and antialias setting. Video
selection uses brightness, one of eight orientation bins, coherence, and
measured glyph density. A bounded 4,096-entry choice cache avoids repeating
candidate scoring. If optical flow finds a reliable correspondence, the prior
glyph is retained only when its current-frame score is within a small margin of
the best candidate.

Colour reconstruction uses the measured font coverage `f`. Given target cell
colour `T`, the renderer uses a slightly brighter foreground `F` and computes
the per-cell background `B = (T - fF) / (1 - f)`, clamped to the RGB range.
This makes the rendered cell's area average track the source colour while
keeping actual source colours in the foreground. Space/near-zero coverage
cells use the target as their cell background. The Pygame renderer quantizes
both colours in 256-colour mode; monochrome mode retains its existing
foreground behaviour and does not draw per-cell colour backgrounds.

## Optional optical flow

OpenCV Farneback flow runs on a maximum 192-pixel-wide grayscale image. It
maps current cell locations back into the previous cell grid. A histogram
change check rejects likely cuts; per-cell photometric residual and flow bounds
reject unreliable correspondences. Rejected flow falls back to the current
frame's direction-aware choice. OpenCV and NumPy are optional; install them
with:

```sh
.venv/bin/python -m pip install -r requirements-optical-flow.txt
# or, with the project metadata extra:
# .venv/bin/python -m pip install -e ".[flow]"
```

Without OpenCV, direction analysis still runs using Pillow and Python and
optical-flow stabilization is skipped. That fallback is functional but slower.
The optional OpenCV wheel is a large native dependency (about 62 MB for the
audited Linux x86-64 wheel), so it is not included in `requirements.txt`.

## Usage and verification

Existing video CLI arguments continue to work:

```sh
.venv/bin/python preview.py samples/vid1.mp4 --width 80 --color-mode truecolor
.venv/bin/python benchmarks/compare_video_rendering.py samples/vid1.mp4 --frame 30 --width 80
.venv/bin/python benchmarks/benchmark_video.py samples/vid1.mp4 --width 80 --frames 30
.venv/bin/python -m pytest -q
```

The comparison command writes the decoded source frame, baseline output,
Living-ASCII output, and side-by-side image to a `living_ascii_video_run`
directory inside `output/` by default (use `--output` to choose another
directory), leaving the recorded outputs under `output/living_ascii_video/`
untouched. Both outputs use the same frame, font, dimensions, background, and
colour mode.
The benchmark reports decode, conversion, direction, flow, render, total
processing, latency, FPS, dropped frames, CPU, process peak RSS, and Python
traced memory. Python allocation tracing runs separately from timed playback
because it materially changes frame timings. GPU utilization is sampled with
`nvidia-smi` where available; it is `None` when that tool is unavailable.

## Measurements in this workspace

Using `samples/vid1.mp4` (720×408, 30 FPS), width 80, 30 requested output
frames, truecolor, and the Pygame dummy display:

| Measurement | Existing conversion/render path | Direction + flow + colour solve |
|---|---:|---:|
| Achieved FPS | 29.30 | 13.20 |
| Dropped source frames | 1 | 38 |
| Mean playback latency | 44.1 ms | 90.6 ms |
| Converter time | 20.2 ms isolated | 20.2 ms isolated |
| Direction analysis | — | 27.0 ms |
| Optical flow | — | 7.5 ms |
| Rendering | 12.5 ms | 11.8 ms |
| Conversion + analysis + flow + render | — | 67.0 ms |
| Process CPU |  — | 324% (multi-core process usage) |
| Peak process RSS | — | 182.6 MiB |
| Python traced peak | — | 8.5 MiB |

The enhanced run improves cell colour reconstruction but runs below the
source's 30 FPS and drops frames. Its latency stayed bounded by dropping
overdue frames. The 324% CPU reading reflects multiple native/OpenCV worker
threads. `nvidia-smi` reported 0% during its two point samples; this is not a
continuous GPU-utilization measurement. Process RSS includes Pygame, FFmpeg,
OpenCV, and other native allocations and has a high-water mark.

A second scaling run used the historical `vid2` sample (736×414; not
present in the current `samples/` directory), width 120, and 15 requested
frames. Baseline measured 16.18 FPS, 12 drops, and 75.1 ms latency; the
enhanced path measured 6.98 FPS, 47 drops, and 157.3 ms latency. Direction
analysis averaged 52.0 ms, flow 7.1 ms, conversion 41.6 ms, and rendering
23.1 ms. Peak process RSS was 330.5 MiB and Python traced peak was 9.2 MiB.
The result shows that increased grid size is still expensive in this
CPU/Pygame renderer.

For the decoded frame 30 (PTS 1.000 s), 80×24 cells at 10×19 font metrics,
the screenshot comparison's mean absolute RGB error against the resized source
was 142.9 for the prior black-background glyph rendering and 11.7 for the
coverage-aware truecolor solve (16.8 in 256-colour mode). The saved images are in
`output/living_ascii_video/vid1/`. This metric measures image colour agreement,
not semantic recognition; the contact sheet should be inspected alongside it.

The audit-history measurement (7.21 FPS, 91 drops, 149.5 ms latency) was
collected with `tracemalloc` active during playback. The current benchmark
measures timed playback without allocation tracing, so the comparable result
is its same-run baseline above. Do not compare those FPS values as a direct
speedup.

## Attribution and limitations

The analysis adapts algorithmic ideas from Living-ASCII's `maps.js` and
`ascii.js` at upstream commit
`510bd644e88d37a40a0143e8c926ad989f60da32`. The Three.js/WebGL renderer,
strand field, synthetic wind, relighting, and animated post effects were not
ported. Attribution and the upstream MIT license are in
[`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md).

- Farneback flow can be unreliable on repetitive texture, large jumps,
  occlusion, and low-contrast footage; these cases use current-frame glyphs.
- The scene-cut test is a luminance histogram heuristic, not a semantic cut
  detector.
- Per-cell background fills improve colour matching but add one rectangle draw
  per cell. This was retained because the same-frame comparison showed a large
  colour error reduction.
- Dense detail is still limited by the selected font and ASCII grid. Faces,
  smoke, water, and fine fur have not all been visually evaluated in this
  implementation phase.
- Very high output widths increase conversion and rendering cost. The current
  sample result does not sustain 30 FPS at width 80 with all enhancements on.
