# AI-assisted adaptive ASCII rendering

## Enablement and privacy

AI assistance is optional and does not add a Python package to the normal
requirements. When `GEMINI_API_KEY` is present in the process environment, both
`preview.py` and `wallpaper.py` enable scene guidance automatically. The app
prints a notice because sampled image/video frames are sent to Google's Gemini
API. Pass `--no-ai-guidance` to keep the source local even when the key is set.
Without a key, the existing deterministic path runs normally.

The default model is `gemini-3.5-flash-lite` (a blank `GEMINI_MODEL` also falls
back to the default); set `GEMINI_MODEL` to another vision model enabled for
the API project. The live comparison checks recorded
below explicitly overrode the model to `gemini-3.8-flash` through
`GEMINI_MODEL`; they were not run with the default model. Availability and
quotas depend on the model and project, so check the active limits in AI
Studio. The request uses the standard-library HTTPS client, an application/json
response schema, a 12-second request timeout, and a 512-pixel maximum analysis
image dimension. The key is read from the environment and sent in the HTTP
header; it is not written to the repository or included in error messages.

```sh
# With GEMINI_API_KEY already set in your environment:
.venv/bin/python preview.py samples/vid1.mp4 --width 80
.venv/bin/python preview.py samples/vid1.mp4 --width 80 --quality balanced --glyph-only
.venv/bin/python preview.py samples/vid1.mp4 --width 80 --no-ai-guidance
.venv/bin/python wallpaper.py samples/img1.jpg --width 120 --quality detailed
```

The first command illustrates an already-exported environment variable; do not
put a real key in shell history or source control.

Render presets and AI guidance are complementary. `--quality` selects the
glyph repertoire, deterministic auto-levels/unsharp enhancement, and matcher
tuning; ink-only rendering is the default and `--background-fill` opts into
painted cell backgrounds. Gemini guidance only biases glyph choice and detail
within that configured repertoire; it cannot override the preset or enable
background fill. The selected preset and background-fill mode are part of the
persistent video cache identity, so an AI-guided cache built under one preset
is not reused by another.

Gemini image input and structured JSON output are described in Google's
[image understanding](https://ai.google.dev/gemini-api/docs/image-understanding)
and [structured output](https://ai.google.dev/gemini-api/docs/structured-output)
guides. Model access and quotas can change; see [active rate limits](https://ai.google.dev/gemini-api/docs/rate-limits).

## Data flow

```text
Still image                         Video
  -> normal cell conversion           -> incremental decode + PTS
  -> display/animate immediately      -> normal enhanced cell conversion
  -> bounded AI worker (one image)    -> bounded AI worker (sampled frames)
  -> guided base cells when ready    -> existing optical flow warps the mask
  -> existing AnimationEngine        -> existing renderer; no AnimationEngine
```

`scene_guidance.py` defines provider-independent `SceneGuidance` and
`SceneRegion` records. Gemini returns a bounded list of regions with category,
foreground/midground/background layer, normalized polygon, importance, detail
priority, suggested scale, glyph family, and confidence. Application
validation rejects malformed values, duplicate IDs, unsupported labels,
out-of-range coordinates, excessive regions, and invalid polygons before any
rendering code receives them.

The polygon coordinates are normalized to the source frame and rasterized at
four samples per output cell, then downsampled. Overlaps are preserved and
composited by maximum confidence-weighted importance/detail instead of forcing
the scene into three disjoint rectangles. Low-confidence regions are ignored.
Foreground gets a higher detail weight than midground and background. No model
output can supply executable code or a complete ASCII frame.

The deterministic renderer still chooses every character. Guided cells use
current brightness, calibrated glyph coverage, structure-tensor orientation,
coherence, and an allowed glyph family. `simple` and `tonal` regions retain the
existing brightness choice. High-detail regions are more willing to use an
orientation-matched calibrated glyph. The scale suggestion modestly adjusts
detail weighting; it does not resize cells. The existing RGB/256-color and
coverage reconstruction paths remain in charge of colour.

For still images, the first animation frame is not delayed. If analysis
finishes, the source image is converted once with the guidance, important
regions receive lower animation strength, and a replacement `AnimationEngine`
uses the same animation configuration and original timestamps. If analysis
fails, the initial engine remains active.

For video, the worker starts from a representative decoded frame. A single
daemon worker holds at most one active and one replaceable pending request; new
pending requests supersede older ones, and obsolete in-flight responses are
discarded. Small RGB scene signatures reject results that belong to a different
shot. The existing OpenCV optical-flow field warps the cell guidance from frame
to frame; no additional motion estimator is introduced. Scene cuts invalidate
old masks and trigger fresh analysis. Changed scenes can be sampled again after
a cooldown. Video continues with the latest valid map or the existing renderer
while Gemini is working. If OpenCV flow support is unavailable, AI video
guidance is skipped and the normal video renderer continues.

## Failure and performance behavior

Missing keys, missing model access, malformed output, quota/network errors, and
timeouts do not stop playback. Errors are reported and the deterministic path
continues. Requests are not retried in a tight loop. The worker is daemonized,
and shutdown waits only briefly so an API delay cannot hold the desktop open.
Inference/request wall time includes image preparation, network round trip, and
response validation; it is not Gemini's server-only compute time.

Use the ordinary benchmark for the two deterministic modes, then the fixture
mode to isolate local guidance/map-warp overhead without an API key:

```sh
.venv/bin/python benchmarks/benchmark_video.py samples/vid1.mp4 --width 80 --frames 30
.venv/bin/python benchmarks/benchmark_video.py samples/vid1.mp4 --width 80 --frames 30 --fixture-ai-guidance
```

For a live Gemini benchmark, which sends sample frames to the API:

```sh
.venv/bin/python benchmarks/benchmark_video.py samples/vid1.mp4 --width 80 --frames 120 --ai-guidance
```

The benchmark records decode, conversion, direction, flow, render, playback
latency, dropped frames, CPU, process RSS high-water mark, GPU sample when
available, Python-traced memory, API request time, and applied-guidance count.
Fixture mode measures local rendering overhead only; it does not estimate live
Gemini latency, availability, quota, or server cost.

One measured run on this checkout used `samples/vid1.mp4` (720×408, 30 FPS in
that historical run; the current sample file is 736×414), ASCII width 80, and
30 frames. Baseline measured 30.47 FPS, zero drops, and 15.0 ms mean playback
latency. The enhanced direction/flow renderer measured
29.71 FPS, one drop, and 38.2 ms mean latency. Fixture-guided rendering
measured 28.52 FPS, one drop, 47.7 ms mean latency, 28.0 ms mean
conversion/analysis/flow/render time, and 85.2% process CPU. Its deterministic
local provider took 0.09 ms; this is **not** Gemini inference latency. The
reported 334.9 MiB process RSS is the process high-water mark after sequential
benchmark modes, not incremental AI memory. Python-traced peak was 8.97 MiB.
The available NVIDIA sample reported 0% utilization and 27 MiB of 8151 MiB
global VRAM in use; these system-wide snapshots cannot attribute memory to this
process. This short run is evidence for this input and machine only; it does
not establish sustained wallpaper performance.

## Visual comparison

Generate same-source baseline, enhanced, and guidance-directed renderings:

```sh
.venv/bin/python benchmarks/compare_ai_guidance.py --width 80 --frame 30
```

This default uses clearly identified hand-labelled fixture masks, existing
files from `samples/` (`img1.jpg`, `img2.jpg`, `vid1.mp4`, `vid3.mp4`), and
makes no network request; the historical `vid2` sample is not present in the
current `samples/` directory. Use `--live-gemini` only when you want to upload
those frames for a real model comparison. The script writes a new run to an
`ai_assisted_adaptive_run` directory inside `output/` by default so the
recorded `output/ai_assisted_adaptive/` files are not overwritten; pass
`--output` to choose another directory. Outputs and measurements from the
recorded run are in `output/ai_assisted_adaptive/`.

On this checkout, the fixture comparison used `img1.jpg`, `img2.jpg`, and frame
30 (PTS 1.0 s) from `vid1.mp4` and the historical `vid2` sample (whose visual
outputs remain under `output/ai_assisted_adaptive/vid2_frame0030/`). The
existing enhanced renderer
already has much lower rendered RGB error than the old baseline. Fixture
guidance changed 114/3,360 and 6/7,280 glyphs on the still samples, with no
change in measured mean RGB error. It changed 318/1,920 and 185/1,920 glyphs on
the video samples; measured mean RGB error changed from 11.731 to 11.587 and
from 11.982 to 11.822. These small changes validate that spatial guidance
affects deterministic choices; they do **not** prove Gemini's masks improve
recognizability. Fixture metrics are separate from the live model check below.

After a user supplied an API key, one live `gemini-3.8-flash` check analyzed
`samples/img1.jpg` and returned three regions. Its output is at
`output/ai_assisted_live/img1/comparison.png`. At width 80, guidance changed
414 glyphs; mean RGB error shifted from 10.747 for the enhanced output to
10.575 for the guided output. Visual inspection showed a small change around
the subject, not a decisive quality improvement. This is one still image and
does not validate general segmentation quality.

A live video benchmark then attempted one sampled frame from `vid1.mp4`
(720×408, width 80, 120 rendered frames) with `gemini-3.8-flash`. The request
returned HTTP 503 after 4.03 seconds, so no guidance was applied. That run
measured 22.27 FPS, 36 dropped frames, and 60.0 ms mean playback latency for
the guided-request path; same-run baseline was 30.03 FPS, zero drops, and
19.8 ms, while enhanced rendering was 22.86 FPS, 31 drops, and 58.2 ms. These
are one-run measurements, and the AI result represents a failed request path,
not successful guided video playback. The renderer continued without AI as
designed. Its JSON report is `output/ai_assisted_live/video_benchmark.json`.

For a video-only visual comparison, frame 30 at PTS 1.0 s from the current
`samples/vid1.mp4` (736×414) was rendered twice at width 80 and font size 16:
once through the normal enhanced path with AI disabled, then with live
`gemini-3.8-flash` guidance. Gemini returned three regions and changed 194
glyphs. Mean RGB error moved from 11.982 without guidance to 11.805 with it
(about 1.5% lower). Inspection showed a subtle glyph change, not a clear
recognizability improvement. The inspected side-by-side is
`output/video_wallpaper_ai_comparison/no_ai_vs_gemini.png`; separate run outputs
and JSON metrics are in its `no_ai/` and `with_ai/` directories.

The video playback benchmark was also run separately with AI disabled and with
AI enabled, both at width 80 for 300 frames. The no-AI enhanced path measured
30.00 FPS, 5 dropped frames, and 41.3 ms mean latency. The AI-enabled run
measured 21.41 FPS, 133 drops, and 61.3 ms latency, but Gemini returned HTTP
503 after about 8 seconds and applied zero guidance updates. Therefore those
playback measurements describe the failed-request fallback path, not successful
AI-guided playback; the successful visual comparison above is one representative
video frame. Reports are `playback_no_ai_300.json` and
`playback_with_ai_extended.json` in `output/video_wallpaper_ai_comparison/`.

## Current limits

- Regions are polygon masks rather than pixel-perfect segmentations; small
  facial details may need denser local masks from a model or another provider.
- Overlapping masks are accepted and weighted, but the current cell renderer
  does not do true per-object depth compositing.
- Variable-size glyph cells are not implemented because they would disrupt the
  fixed grid and require a larger renderer change.
- A video with substantial movement can make an inference response stale; the
  result is dropped and playback continues until a newer analysis is available.
- The live provider's quota and general mask quality across different videos
  were not established by these single-sample checks.
- Static-image animation behavior is unchanged unless guidance is applied;
  guided regions then receive reduced animation strength to keep subjects
  stable.
