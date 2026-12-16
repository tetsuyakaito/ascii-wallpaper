# ASCII Wallpaper Engine --- Agent Handover & Project Safety Brief

**Prepared:** 13 December 2026\
**Purpose:** Give a new AI coding agent enough context to understand the
project, inspect it safely, and continue development without damaging
working code.\
**Project path reported by the user:** `~/ascii-wallpaper`\
**Platform:** Arch Linux\
**Primary language:** Python\
**Known libraries:** Pillow, Pygame, pytest\
**Audio:** Explicitly out of scope. The user does NOT want audio
support, and audio has NOT been implemented.

------------------------------------------------------------------------

## 0. Critical instructions for the next agent

Read this document completely before doing anything.

### The user's most important requirements

1.  **Do not break, overwrite, refactor, or "clean up" working code just
    because you think it can be improved.**
2.  Start with a read-only inspection of the repository.
3.  Do not assume that planned work was implemented. Verify the actual
    files and code.
4.  Do not modify any source files, configuration, dependencies, tests,
    generated output, or Git state until the user explicitly asks for
    implementation or approves a proposed change.
5.  Never run destructive commands such as `git reset --hard`,
    `git clean -fd`, mass deletion, or broad automated rewrites.
6.  Do not overwrite user-generated previews, sample files, reports, or
    uncommitted work.
7.  Preserve existing public APIs and CLI behaviour unless a change is
    explicitly approved.
8.  Keep image mode working while adding any new capability.
9.  Do not add audio. Do not install audio libraries. Do not add audio
    playback, audio synchronisation, audio controls, or audio-related
    tests.
10. Do not claim a feature works unless it has been run and verified in
    the current repository/environment.
11. Do not claim visual improvement without inspecting actual
    before/after rendered output.
12. Do not claim real-time performance without end-to-end measurements.
13. Explain proposed changes before applying them. Prefer small,
    isolated, reversible changes.

### Safe first response expected from the agent

The first task is to establish the repository's actual state, not to
start coding.

The agent should: - Confirm the project directory. - Inspect
`git status` if the project is a Git repository. Do not change Git
state. - List the project tree. - Read README and project documentation
if present. - Read the relevant source modules and tests. - Identify
current dependencies and Python environment. - Identify untracked and
modified files. - Report which planned features are actually present. -
Report any mismatch between this handover and the repository. - Stop and
ask before changing anything.

Suggested read-only commands:

``` bash
cd ~/ascii-wallpaper
pwd
git status --short --branch 2>/dev/null || true
find . -maxdepth 3 -type f -not -path './.git/*' | sort
python --version
python -m pip list
```

These commands are for inspection. Do not run installation or update
commands during the initial audit.

------------------------------------------------------------------------

## 1. Project vision

The project is a Python-based **ASCII Wallpaper Engine for Linux**.

It converts normal images and, in the planned video mode, video frames
into coloured ASCII artwork. The long-term goal is a visually attractive
live desktop wallpaper, not merely terminal ASCII output.

The desired output should: - Preserve the subject and composition of the
source. - Keep the image immediately recognisable. - Represent
brightness using well-calibrated glyph density. - Preserve colour and
contrast as faithfully as possible. - Respect the real aspect ratio of
the selected font and cells. - Render smoothly at a practical frame
rate. - Avoid unnecessary CPU/RAM work. - Support subtle artificial
motion for static images only. - Preserve natural source motion for
videos without adding artificial effects. - Eventually integrate with
the user's Linux desktop/compositor.

### Core visual principle

**Recognisability and fidelity are more important than adding effects or
chasing a headline FPS number.**

For static images, the desired result is similar to a living photograph:
important details remain stable while selected low-salience regions move
subtly.

For video, the video itself already contains motion. The ASCII engine
should reproduce that motion frame by frame. Do not apply the
static-image animation engine to video.

------------------------------------------------------------------------

## 2. User's design decisions

These are explicit project decisions, not optional suggestions:

### Two separate pipelines

**Static image mode:**

``` text
Image file
   |
   v
Image conversion to ASCII cells (once)
   |
   v
Static-image AnimationEngine
   |
   v
Shared renderer
```

**Video mode:**

``` text
Video file
   |
   v
Incremental video frame decoding
   |
   v
Convert each decoded frame to ASCII cells
   |
   v
Shared renderer
```

Video mode must NOT call `AnimationEngine`. No waves, shimmer,
particles, light sweeps, glyph perturbations, or other artificial motion
should be added to video frames.

### Audio is explicitly excluded

The user has stated: - They do not want audio. - Audio has not been
implemented. - Do not implement it. - Do not include audio in the
roadmap, architecture, CLI, dependency list, tests, or future
suggestions unless the user changes this decision.

The video feature is **silent video playback**. Video decoding and frame
presentation only.

### No premature GUI

The current goal is to build and validate the engine. A settings GUI is
not the current priority. A simple Pygame preview window is acceptable
because it is the rendering output, not a full settings interface.

### Keep modules separate

Do not tightly couple: - Image conversion - Static-image animation -
Video decoding - Video playback scheduling - Rendering - Desktop
wallpaper integration

------------------------------------------------------------------------

## 3. Development history and reported implementation

The project was developed incrementally. The following is the history
reported in the conversation. It is not a substitute for inspecting the
current repository.

### Stage A --- `converter.py`: image-to-ASCII conversion

The first core module was `converter.py`, using Pillow.

Reported functionality: - Image loading. - Grayscale conversion. -
Luminance calculation. - Image resizing. - Character aspect-ratio
correction. - Brightness, contrast and gamma adjustments. -
Brightness-to-character mapping. - ASCII output generation. - Saving
output.

Luminance formula:

\[ Y = 0.299R + 0.587G + 0.114B \]

The original default charset was reported as:

``` python
DEFAULT_CHARSET = "@#%*+=-:. "
```

The original mapping assumes a dense-to-light glyph order. A later
visual audit found this assumption is not valid for the actual preview
font; see Section 6.

### Stage B --- colour conversion and structured cells

The converter was later extended to support: - Monochrome. - 24-bit RGB
true colour. - xterm 256-colour mode.

The project reportedly has two important interfaces:

-   `convert_to_ascii()` --- plain text glyph output.
-   `convert_to_cells()` --- structured cell output containing glyph and
    RGB information.

The structured cell interface is important for the renderer and
animation engine because plain strings lose colour and cell metadata.

Do not change the data structure or public API until the current
implementation and callers have been inspected.

### Stage C --- converter tests and benchmark

Reported files: - `tests/test_converter.py` -
`benchmarks/benchmark_converter.py`

The benchmark was designed to cover several image sizes, including
320×240, 1280×720, 1920×1080, 2560×1440 and 3840×2160, and different
ASCII widths.

Previously reported measurements at 3840×2160 and width 240:

  Operation                      Reported median
  ---------------------------- -----------------
  Image loading                          26.5 ms
  Resizing                               45.0 ms
  Grayscale                               1.8 ms
  Character mapping                      12.8 ms
  Colour cell conversion                134.3 ms
  Full monochrome conversion             92.3 ms
  Full colour conversion                135.7 ms

These are historical measurements from the user's environment and are
not guaranteed to reproduce.

### Stage D --- `animation.py`: static image animation

Reported functionality: - Wave effect. - Shimmer effect. - Particle
effect. - Light sweep. - Animation strength maps. - Protected regions. -
Deterministic frame generation based on timestamps. - Reuse of unchanged
cells.

The intended model is to convert a static image once, preserve a base
cell representation, and generate altered frames without re-running the
complete image converter every frame.

Reported supporting files: - `tests/test_animation.py` -
`demo_animation.py` - `benchmarks/benchmark_animation.py`

A historical benchmark on a 120×60 grid reported approximately: - Median
frame generation: 24.35 ms. - Average frame generation: 24.51 ms. -
Observed generation rate: about 41 FPS.

This was animation generation only, not full Pygame rendering or desktop
wallpaper performance.

### Stage E --- `renderer.py` and `preview.py`: real-time preview

Reported implementation: - `renderer.py` - `preview.py` -
`tests/test_renderer.py` - `benchmarks/benchmark_renderer.py`

The renderer was described as consuming cell frames through a small
frame interface, independent of the converter and animation modules.

Reported features: - Pygame rendering. - RGB and xterm 256-colour
modes. - Background colour. - Bounded LRU glyph cache. - Window
resizing. - Fullscreen. - Escape-to-close. - Optional performance
overlay. - Monotonic frame scheduling. - Generation-time and
rendering-time measurements. - Actual FPS and missed-frame tracking.

Reported preview usage:

``` bash
python preview.py samples/img1.jpg
```

Reported options: - `--width` - `--fps` - `--fullscreen` -
`--font-size` - `--color-mode` - `--resolution` - Background colour
option

Exact option names and current behaviour must be checked in the actual
CLI help output and source.

### Stage F --- tests

A later implementation report stated:

``` text
pytest -q
113 passed
```

Treat this as a historical reported result. Re-run the tests only after
read-only inspection and only when it is safe to do so. Do not install
or upgrade packages without permission.

------------------------------------------------------------------------

## 4. Current known repository structure (reported, verify)

The following files/directories have been mentioned:

``` text
ascii-wallpaper/
├── converter.py
├── animation.py
├── renderer.py
├── preview.py
├── demo_animation.py
├── tests/
│   ├── test_converter.py
│   ├── test_animation.py
│   └── test_renderer.py
├── benchmarks/
│   ├── benchmark_converter.py
│   ├── benchmark_animation.py
│   └── benchmark_renderer.py
├── samples/
│   ├── img1.jpg
│   └── img2.jpg
└── output/
    └── animation_preview.gif   # reported historical generated output
```

Other directories/files may exist. Do not create or delete anything just
to match this example tree.

A visual audit report was requested at:

``` text
docs/visual_quality_audit.md
```

A Phase 1 visual-regression output directory was proposed:

``` text
output/visual_phase1/
```

The existence of either must be verified. The audit report itself was
pasted into the conversation, but that does not prove the report file
exists in the repository.

------------------------------------------------------------------------

## 5. Historical performance measurements

### Animation generation benchmark

A historical benchmark used a 120×60 grid: - Median around 24.35 ms. -
Average around 24.51 ms. - About 41 FPS for generation alone.

### Real-time Pygame preview benchmark

A later audit measured two sample images at a target of 30 FPS:

  -------------------------------------------------------------------------------
  Sample                 Grid   Generation    Rendering Achieved FPS      Dropped
                                       avg          avg                    frames
  -------------- ------------ ------------ ------------ ------------ ------------
  Dog                   80×40     10.45 ms     14.21 ms         29.9            1
  (`img1.jpg`)                                                       

  Cat                   80×87     22.83 ms     28.96 ms         15.0           36
  (`img2.jpg`)                                                       
  -------------------------------------------------------------------------------

The cat's measured generation plus rendering time was approximately
51.79 ms, above the 33.33 ms budget for 30 FPS.

### Larger animation grids

Another benchmark report stated: - 120×60: \~19 ms. - 160×90: \~36 ms. -
240×135: \~85 ms.

These were generation measurements using animation effects and excluded
rendering. Do not conflate them with video conversion performance.

### Important interpretation

The performance problem is real, especially for larger grids and
portrait samples. However: - Do not assume the same timings on a
different machine. - Do not assume video performance from animation
benchmarks. - Measure decoding, conversion and rendering separately for
video. - Measure the complete pipeline and dropped frames before
claiming playback FPS.

------------------------------------------------------------------------

## 6. Visual-quality audit findings

The user was dissatisfied with the visual output, so a read-only audit
was performed using two checked-in sample images.

### Audit method

The reported audit: - Ran `preview.py` on `samples/img1.jpg` and
`samples/img2.jpg` at width 80 and target 30 FPS. - Observed continuous
previews for about three seconds. - Generated real Pygame cell renders
at animation times 0 and 4 seconds. - Generated 24-frame GIF previews. -
Compared contact sheets with original images. - Compared dithering
off/on for the dog sample. - Measured RGB values, grid dimensions, glyph
changes and rendered glyph coverage. - Used
`/usr/share/fonts/TTF/DejaVuSansMono.ttf` at 16 px. - Reported that the
display environment changed the requested 1280×720 window to 1222×1456,
so window/FPS measurements were environment-dependent.

### Summary

Both subjects remained recognisable: - Dog at 80×40 cells. - Cat at
80×87 cells.

The strongest demonstrated visual defect was the default charset density
ordering.

### Finding 1 --- Glyph density order is wrong for the actual font

Measured ink coverage for DejaVu Sans Mono 16 px:

  ---------------------------------------------------------------------------------
  Glyph         `@`    `#`    `%`    `*`    `+`    `=`    `-`    `:`    `.`   space
  ---------- ------ ------ ------ ------ ------ ------ ------ ------ ------ -------
  Coverage     .511   .337   .374   .189   .111   .095   .026   .063   .032    .000

  ---------------------------------------------------------------------------------

The sequence is not monotonic. For example: - `%` is denser than `#`. -
`:` is denser than `-` and `.`.

The converter currently assumes a monotonic density sequence and uses
evenly spaced character-index intervals. This causes inconsistent tonal
transitions.

**Proposed correction, not confirmed implemented:** measure actual glyph
coverage using the selected font and rasterisation configuration, order
glyphs by measured coverage, and map brightness to measured density. Do
not hardcode the measured numbers as universal values.

### Finding 2 --- Black glyphs on black background

For the cat sample: - 6,960 cells total. - 4,038 mapped to `@`. - 3,516
cells were exact RGB black `(0, 0, 0)`.

The renderer background was black, so these glyphs were invisible but
still rendered.

**Proposed correction, not confirmed implemented:** skip drawing when
foreground equals background, without removing or altering the
underlying cell data. Test RGB and 256-colour modes and non-black
backgrounds.

### Finding 3 --- Font aspect ratio

Converter assumption: 0.5 character width/height ratio.

Measured DejaVu Sans Mono font cell: 10×19 px, ratio approximately
0.526.

**Proposed correction, not confirmed implemented:** derive cell aspect
ratio from font metrics when available, without making `converter.py`
depend on Pygame. Preserve a fallback for contexts without font metrics.

### Finding 4 --- Portrait preview scale

The 80×87 cat grid was fitted into a 1280×720 requested preview,
resulting in cells approximately 4×8 pixels. Fine facial features became
small.

**Proposed correction:** choose ASCII width and font size together, and
evaluate at intended display dimensions. Do not distort the image merely
to fill the window.

### Finding 5 --- Colour accuracy caveat

The audit reported exact cell RGB matches with the resized source
pixels: - Dog: 0 mismatches across 3,200 cells. - Cat: 0 mismatches
across 6,960 cells.

However, exact RGB values in cell data do not guarantee perceptual
colour fidelity in the final raster. Glyph coverage and background
colour affect the area-averaged visible result.

**Proposed correction:** validate actual rendered pixels, not just cell
RGB values.

### Finding 6 --- Static animation changes too many glyphs

Between time 0 and 4 seconds: - Dog: 1,700/3,200 glyphs changed (53%). -
Cat: 3,154/6,960 glyphs changed (45%).

The subjects remained recognisable, but too much texture changed for a
subtle living-image effect.

The preview reportedly used global animation strength 0.75 and did not
supply a subject-aware strength map or protected regions.

**Proposed correction:** protect high-salience areas and concentrate
motion in background/low-salience regions. Do not hardcode one rectangle
for every image. A later editable mask or subject-aware method may be
appropriate.

### Finding 7 --- Test coverage gap

Existing tests reportedly cover formulas, mapping endpoints, colour,
deterministic animation and renderer behaviour with a fake Pygame
backend. They do not necessarily test: - Actual font glyph-density
monotonicity. - Whether sample renders resemble the source. - Subject
protection in the live preview. - Full visual regression.

Tests passing does not prove the artwork looks good.

------------------------------------------------------------------------

## 7. Proposed visual-quality Phase 1 (implementation status unknown)

A detailed Codex task was prepared, but there is no confirmed report
that it has been implemented.

Scope: 1. Font-calibrated glyph density. 2. Skip drawing glyphs whose
foreground colour matches the background. 3. Font-derived character
aspect ratio. 4. Preserve converter API compatibility. 5. Add tests for
calibration, mapping, duplicates, caching, background matching and
aspect ratios. 6. Generate real before/after renders for `img1.jpg` and
`img2.jpg`. 7. Save visual regression outputs under
`output/visual_phase1/`. 8. Update `docs/visual_quality_audit.md` with
actual implementation results.

Do not assume this phase is complete. Inspect the source and Git status.

------------------------------------------------------------------------

## 8. Video support --- planned, not confirmed implemented

The user asked to make the existing engine work with video, then
clarified that video needs no artificial animation because it is already
animated.

### Correct video pipeline

``` text
Video file
   |
   v
Incremental video decoder
   |
   v
Decoded source frame + timestamp
   |
   v
Resize and ASCII conversion for that frame
   |
   v
Existing shared renderer
```

Do not use `AnimationEngine` in video mode.

### Proposed modules

`video_source.py`: - Open video. - Extract metadata: width, height, FPS,
duration. - Decode frames incrementally. - Preserve frame timestamps. -
Convert decoded frames into Pillow images or compatible input. - Release
decoder resources cleanly. - Handle unsupported/corrupt media
gracefully.

`video_playback.py`: - Consume decoded frames. - Convert each frame
using the existing converter. - Schedule display using source timestamps
and a monotonic clock. - Handle variable frame rates when timestamps are
available. - Support pause, resume, restart and looping. - Avoid
unbounded buffering. - Drop obsolete frames when processing falls behind
instead of accumulating latency. - Keep playback scheduling separate
from renderer implementation.

### Video formats

The target is common formats such as MP4, MKV and WebM, depending on the
chosen maintained decoder and installed codecs. Do not promise universal
format support before testing.

### CLI target

Keep current image invocation working:

``` bash
python preview.py samples/img1.jpg
```

Add video invocation:

``` bash
python preview.py samples/vid1.mp4
```

Potential video options include: - ASCII width/resolution. -
Fullscreen. - Font size. - Colour mode. - Looping. - Playback speed. -
Muting is NOT needed because there is no audio feature; do not add it.

### Video performance requirements

Measure: - Decode time. - ASCII conversion time. - Rendering time. -
Total frame processing time. - Achieved FPS. - Dropped frames. - Memory
use. - Playback latency.

Never load an entire video into RAM. Keep queues bounded. When
conversion is too slow, deliberately discard stale frames rather than
letting playback lag further and further behind.

### Video test requirements

Use generated synthetic video fixtures where possible. Tests should
cover: - Metadata. - Frame decoding. - Timestamp handling. - Variable
frame rate behaviour where supported. - Playback scheduling. -
Pause/resume. - Restart and loop. - Frame dropping. - Decoder cleanup. -
Corrupted/unsupported inputs. - Existing image mode remains unaffected.

No audio tests.

### Dependency selection

Do not blindly add a dependency. First inspect the installed packages
and system tools. Propose a maintained decoder based on compatibility
with Arch Linux, Python, Pillow and the project's needs. Explain
trade-offs and ask before installing packages or changing dependency
files.

------------------------------------------------------------------------

## 9. Static-image animation requirements

Static image animation remains separate from video.

Desired behaviour: - Subject should remain stable and recognisable. -
Eyes and fine facial details should be protected. - Silhouette and
important contours should not ripple. - Background may have stronger
movement. - Hair/clothing may have restrained motion where
appropriate. - Particles and light sweeps should be subtle. - The same
timestamp should produce the same frame if deterministic behaviour is
part of the current API.

Do not hardcode sample-specific protection rectangles as a universal
solution.

A future editable motion mask could let the user choose which areas
move. Automatic subject detection is a separate enhancement and should
not become a mandatory dependency for the first working version.

------------------------------------------------------------------------

## 10. Linux desktop integration --- later phase

The eventual goal is a live wallpaper, not just a preview window.

However, desktop integration has not been confirmed implemented.

Before implementing it: - Ask which desktop environment/compositor is
the current target. - Do not assume Niri based only on historical
usage. - Research the actual compositor's supported wallpaper/window
mechanisms. - Keep wallpaper lifecycle management separate from
image/video conversion. - Ensure fullscreen/window placement does not
break the preview renderer. - Test start, stop, restart, monitor changes
and resource cleanup.

Do not start this phase before the preview engine is stable.

------------------------------------------------------------------------

## 11. Recommended order of work

This is a recommended sequence, not a claim that these tasks are already
done.

1.  **Read-only repository audit.** Establish the real state, modified
    files, dependencies and test status.
2.  **Verify visual Phase 1 status.** If incomplete, present a small
    implementation plan and wait for approval.
3.  **Validate image visual quality.** Inspect actual before/after
    renders and font calibration.
4.  **Improve static-image animation.** Add subject-aware protection
    only after the conversion output is trustworthy.
5.  **Implement silent video decoding and playback.** Do not use
    `AnimationEngine`.
6.  **Benchmark the complete video pipeline.** Include decoding,
    conversion and rendering.
7.  **Optimise measured bottlenecks.** Avoid premature rewrites or
    switching renderer technology without evidence.
8.  **Integrate with the target Linux compositor.**
9.  **Build a settings interface only when the core engine is
    reliable.**

Audio is not a stage in this roadmap.

------------------------------------------------------------------------

## 12. Change-control protocol for future agents

Before any code change, provide the user with:

1.  What is currently implemented.
2.  What is missing or defective.
3.  Which exact files would change.
4.  Why each file needs to change.
5.  Whether public APIs or CLI behaviour are affected.
6.  Dependencies required and why.
7.  Tests to be added or run.
8.  How to reverse the change.

Prefer one small phase at a time. Do not combine visual redesign, video
decoding, renderer optimisation and desktop integration into one giant
patch.

After an approved change: - Show the changed file list. - Summarise
behaviour changes. - Run targeted tests, then the full test suite if
appropriate. - Report actual test output. - Generate visual regression
evidence when visuals change. - Benchmark the full relevant pipeline. -
Clearly state what was not tested. - Do not overwrite unrelated user
changes.

If the working tree contains modifications or untracked files, preserve
them. Do not reset, stash, discard or overwrite them without explicit
permission.

------------------------------------------------------------------------

## 13. Current facts versus unknowns

### Reported historical facts

-   Project is Python-based and located at `~/ascii-wallpaper`.
-   Converter, animation engine, Pygame renderer and preview CLI were
    implemented.
-   A report stated 113 tests passed.
-   Dog and cat sample images were used for visual audit.
-   The visual audit identified font-density, black-on-black, portrait
    geometry, subject-motion and performance issues.
-   Video support was requested and its architecture was specified.
-   User explicitly rejected audio support.

### Must be verified in the actual repository

-   Whether Phase 1 glyph calibration has been implemented.
-   Whether font-based aspect ratio is implemented.
-   Whether black-on-black drawing is skipped.
-   Whether the visual regression directory and audit report exist.
-   Whether the test count is still 113 or has changed.
-   Whether any video modules have been created.
-   Which video decoder, if any, has been selected.
-   Whether current CLI options differ from the historical report.
-   Whether the user has made uncommitted changes.
-   Which desktop environment/compositor is the current target.

### Never assume

-   Do not assume the last reported test count is current.
-   Do not assume a proposed feature exists.
-   Do not assume video playback is implemented.
-   Do not assume audio is wanted; it is explicitly not wanted.
-   Do not assume the old machine's benchmark numbers predict current
    performance.
-   Do not assume Niri is the current target environment.

------------------------------------------------------------------------

## 14. First task for the next agent

The next agent should perform **only a read-only repository audit**.

It should return: - Actual directory tree. - Git status and
modified/untracked files. - Current Python and dependency information. -
Current source module responsibilities. - Current tests and their
results, if safely runnable without installing/upgrading anything. -
Whether the visual Phase 1 changes exist. - Whether video support
exists. - Any mismatch with this handover. - A proposed next small step.

Then stop and ask the user before editing anything.

**Do not implement audio. Do not modify code during the first audit.**

------------------------------------------------------------------------

## 15. Living-ASCII-inspired video rendering (2026-12-13)

Implementation is on branch `feature/living-ascii-video-rendering` and adapts
ideas from upstream `yusen-dev/living-ascii` commit
`510bd644e88d37a40a0143e8c926ad989f60da32`.

The video-only path computes low-resolution structure tensors and doubled-angle
cell directions, chooses glyphs calibrated against the active Pygame font,
optionally stabilizes choices with low-resolution OpenCV Farneback optical
flow, and applies a measured-coverage per-cell colour solve. Flow is optional
and video state is isolated in `VideoFrameAnalyzer`; image mode and
`AnimationEngine` behavior remain as before. See
`docs/living_ascii_video_rendering.md` for algorithms, dependency setup,
measurements, visual comparisons, commands, and limitations. Upstream credit
and MIT license text are in `THIRD_PARTY_NOTICES.md`.

Optional flow dependency is in `requirements-optical-flow.txt`; it is not part
of core `requirements.txt`. Without OpenCV, Pillow/Python direction analysis
remains available and optical-flow stabilization is skipped.

Same-frame comparison for `samples/vid1.mp4`, frame 30 (PTS 1.0s), 80×24 cells,
truecolor, measured mean absolute RGB error 142.9 (prior renderer) versus 11.7
(Living-ASCII colour solve); 256-colour mode measured 16.8. Truecolor and
palette comparisons are saved at `output/living_ascii_video/vid1/` and
`output/living_ascii_video/vid1_256/`.

The full project test suite passed with 153 tests after this phase.

The timed benchmark at 720×408, width 80, 30 frames measured 13.20 FPS with
the enhanced path (38 dropped frames, 90.6ms mean latency); the same-run
existing-path baseline measured 29.30 FPS (1 drop, 44.1ms latency). Direction
analysis averaged 27.0ms, flow 7.5ms, rendering 11.8ms, and full frame
processing 67.0ms. Peak RSS was 182.6 MiB and Python traced memory was 8.5 MiB.
At width 120 on the historical `vid2` sample (736×414; not present in the
current `samples/` directory), 15 requested frames measured 6.98 FPS, 47 drops,
and 157.3ms latency; direction analysis averaged 52.0ms.
Python allocation tracing runs outside timed playback. Re-run
`python benchmarks/benchmark_video.py samples/vid1.mp4 --width 80 --frames 30`
after code or dependency changes; do not compare that baseline directly with
the older traced run documented in `docs/video_support.md`.

------------------------------------------------------------------------

## 16. Minimal Linux wallpaper display mode (2026-12-13)

Implementation is on branch `feature/linux-wallpaper-display`. Use the
dedicated `wallpaper.py` command, leaving `preview.py` behavior unchanged:

```sh
source .venv/bin/activate
python wallpaper.py samples/img1.jpg
python wallpaper.py samples/vid1.mp4 --width 80 --loop
```

Ctrl+C in the launching terminal stops the wallpaper cleanly. The background
surface is keyboard and pointer input transparent. Wayland uses GTK Layer
Shell's bottom layer so the ASCII wallpaper overlays the compositor wallpaper
while remaining below normal windows. It refuses to start if the compositor
does not support `wlr-layer-shell`; it does not substitute fullscreen preview. X11 uses
a borderless GTK desktop-type window with EWMH keep-below and sticky hints.
GTK 3 and PyGObject are optional host integration requirements; GTK Layer Shell
is additionally required on Wayland. Core `requirements.txt` is unchanged.
Wallpaper output is automatically sized from display/font/source geometry and
contain-fitted with centered, aspect-preserving scaling; the full source
remains visible without cropping. (Earlier cover scaling was removed in the
Full HD quality phase; see Section 18.)
Wallpaper video colors foreground glyph ink only and leaves the rest of each
cell transparent to the configured background. The existing preview keeps its
prior per-cell color reconstruction behavior.

The current Niri 26.04 Wayland session was exercised. `niri msg layers` listed
namespace `ascii-wallpaper` under Bottom; a desktop screenshot showed the
ASCII image, and a temporary Kitty window accepted input while wallpaper mode
was active. A video run at width 80 on the 1707×1067 logical output rendered
142 frames at 5.3 FPS and dropped 670 overdue frames in about 27 seconds
(measured during the earlier cover-scaled phase). See
`docs/linux_wallpaper_mode.md` for support details and limits. The X11 path and
other compositors were not available for live testing in this session.

Video wallpaper loops by default (`--no-loop` plays once), and supports
`--rebuild-cache`, `--live`, `--clear-cache`, and `--no-ai-guidance`; see
Section 19 and `docs/persistent_video_cache.md`.

------------------------------------------------------------------------

## 17. Optional AI-assisted adaptive rendering (2026-12-15)

Implementation is on branch `feature/ai-assisted-adaptive-rendering`.
`GEMINI_API_KEY` enables the optional Gemini provider automatically, per the
user's preference; `--no-ai-guidance` disables it. When enabled, sampled frames
are sent to Google's API and the CLI prints a notice. With no key, normal image,
video, and wallpaper behavior remains in use. The provider uses Python's
standard-library HTTPS client; core requirements are unchanged. The model is
overridable with `GEMINI_MODEL`, default `gemini-3.5-flash-lite` (the live
checks below explicitly used `gemini-3.8-flash`, not the default).

`scene_guidance.py` validates compact region metadata and rasterizes overlapping
normalized polygons to output-cell importance/detail maps. `ai_guidance.py`
contains the Gemini structured-output client, a one-worker latest-request queue,
and a static-image source adapter. Video uses the existing optical-flow field to
warp guidance and the existing scene-cut checks; it does not use
`AnimationEngine`. If the API fails, the response is stale, or video lacks the
existing flow dependency, rendering continues without AI guidance. Still-image
analysis is asynchronous and guided subject regions reduce animation strength
only after a valid result arrives; the existing animation clock/configuration
is kept.

Tests are in `tests/test_ai_guidance.py` and additions to `tests/test_video.py`.
The full suite passed with **186 tests**. Before/after renders using local,
hand-labelled fixture masks are under `output/ai_assisted_adaptive/`; these test
how guidance affects the renderer and do not establish Gemini segmentation
quality. On
`vid1.mp4` frame 30 and the historical `vid2` sample's frame 30 (outputs remain
under `output/ai_assisted_adaptive/vid2_frame0030/`; the sample itself is not in
the current `samples/` directory), fixture guidance changed 318/1,920 and
185/1,920 glyphs and lowered measured mean RGB error from 11.731 to 11.587 and
11.982 to 11.822, respectively. On the two still samples the measured RGB error
did not change.

The `--fixture-ai-guidance` video benchmark makes no network requests. The
latest 720×408, width-80, 30-frame run measured 30.47 FPS, zero drops, and
15.0ms latency for baseline; 29.71 FPS, one drop, and 38.2ms latency for the
enhanced renderer; and 28.52 FPS, one drop, 47.7ms latency, 28.0ms processing,
and 85.2% CPU for fixture guidance. Its 0.09ms provider timing is a local
fixture, not Gemini latency. Process RSS was a 334.9MiB high-water mark across
sequential modes, and Python-traced peak was 8.97MiB. The sampled NVIDIA GPU
reported 0% use and 27/8151MiB global VRAM; this is not process-attributed
usage. Run
`python benchmarks/benchmark_video.py samples/vid1.mp4 --width 80 --frames 30 --fixture-ai-guidance`
for a local repeat, or add `--ai-guidance` only when intentionally sending
frames to Gemini. See `docs/ai_assisted_adaptive_rendering.md` for behavior,
privacy, model setup, measured results, commands, and limitations.

A live single-image request using `gemini-3.8-flash` returned three regions for
`img1.jpg`; the render changed 414 glyphs and RGB error moved from 10.747 to
10.575 versus enhanced output. The comparison is
`output/ai_assisted_live/img1/comparison.png`; inspection showed a small visual
change, not a decisive improvement. The subsequent live video request returned
HTTP 503 after 4.03s and applied no guidance; its benchmark and fallback results
are recorded in `output/ai_assisted_live/video_benchmark.json`. Sampled frames
were transmitted for these live checks. The supplied key is not stored in the
repository; revoke/rotate it because it was shared in chat.

For the video-only follow-up, `vid1.mp4` frame 30 (PTS 1.0s; current input
736×414) was rendered at width 80/font size 16 with AI off, then with live
`gemini-3.8-flash` guidance. The model returned three regions and changed 194
glyphs; mean RGB error was 11.982 without guidance and 11.805 with it. Visual
inspection found subtle glyph changes, not a decisive recognizability gain.
The side-by-side is `output/video_wallpaper_ai_comparison/no_ai_vs_gemini.png`.

Separate 300-frame playback benchmarks measured 30.00 FPS, 5 drops, 41.3ms
latency without AI. The AI-enabled run measured 21.41 FPS, 133 drops, 61.3ms,
but the asynchronous Gemini request returned HTTP 503 after about 8 seconds and
applied zero guidance updates. This is the failed-request fallback path, not
successful AI-guided playback. Reports are
`output/video_wallpaper_ai_comparison/playback_no_ai_300.json` and
`output/video_wallpaper_ai_comparison/playback_with_ai_extended.json`.

------------------------------------------------------------------------

## 18. Native Full HD wallpaper quality (2026-12-15)

Implementation is on branch `feature/wallpaper-1080p-visual-quality`, based on
the verified `feature/ai-assisted-adaptive-rendering` branch. Wallpaper mode
now defaults to a display/font/source-aspect-derived grid; `--width` remains a
manual override. The preview command and its default width are unchanged.

`glyph_matching.py` rasterizes printable ASCII with the active font and
antialias setting, filters unsupported and duplicate masks, orders candidates
by measured coverage, and caches per-font atlases and NumPy-ready masks. Image
mode matches its base cells before passing them to the existing
`AnimationEngine`. Video mode ranks those same glyph masks after its existing
direction and optical-flow analysis; it sends matched cells directly to the
renderer and still does not use `AnimationEngine`. The matcher ranks all
candidate masks at half-cell resolution, then fits the chosen glyph's RGB
against the full-resolution cell. The configured cell background remains
transparent. `wallpaper_display.py` uses contain scaling, avoiding crop and
distortion when the cell grid and display differ slightly in aspect ratio.
No core dependency was added; NumPy acceleration is optional and the Pillow
fallback remains available.

The user selected `samples/img2.jpg` (pink cat) as the visual reference. With
DejaVu Sans Mono 16 px (10×19 cell metrics) on a 1920×1080 output, the previous
80×91 render and updated 49×56 render were compared with the same font,
background, truecolor mode, source and animation timestamp. Mean absolute RGB
error versus a contained source panel measured 6.96 before and 6.25 after
(about 10.2% lower). Inspected output remains recognizable and shows more
localized fur/face structure. Images and metrics are under
`output/wallpaper_1080p_quality/after_optimizations/`; the script is
`benchmarks/compare_wallpaper_quality.py`.

The warmed 30-frame `samples/vid1.mp4` benchmark at 1920×1080 measured 30.42 FPS
with 0 drops for legacy width 80, 30.01 FPS with 1 drop for Living-ASCII width
80, and 2.65 FPS with 298 drops for the automatic 190×56 glyph-atlas path.
For the automatic path, mean decode was 0.61 ms, conversion including matching
283.59 ms, direction analysis 41.38 ms, optical flow 3.52 ms, glyph matching
148.35 ms, foreground-color reconstruction 89.08 ms, rendering 24.95 ms, total
measured frame processing 353.44 ms, playback latency 387.06 ms, process CPU
use 793.6% of one core, and isolated-process peak RSS 202.2 MiB. CPU above 100%
reflects multiple active threads. It does not sustain real-time playback; glyph
matching, color fitting and direction analysis are the main bottlenecks. The
player preserves source timestamps and drops overdue frames rather than
buffering them. JSON/CSV results are in
`output/wallpaper_1080p_quality/video_benchmark_30frames.*`; repeat with
`benchmarks/benchmark_wallpaper_video_fhd.py`. GPU utilization was not sampled.

The full suite after this phase passed **201 tests**. See
`docs/wallpaper_1080p_quality.md` for usage, commands, visual files, exact
measurements, and limitations.

------------------------------------------------------------------------

## 19. Persistent pre-rendered video playback (2026-12-15)

Video inputs default to a persistent, lossless RGB H.264 Matroska cache;
`--rebuild-cache`, `--live`, and `--clear-cache` are available. Video playback
loops by default; `--no-loop` plays once. Static image playback remains on its
existing animation path. A cache hit decodes cached `.mkv` frames
incrementally, bypassing glyph calibration, conversion, direction analysis,
color fitting, and Gemini worker creation. Optional Gemini guidance is sampled
only during cache generation when the existing key-based opt-in is enabled.

Codec comparison on 90 actual 1920×1080 frames showed lossless H.264 RGB/MKV
at 20,873,928 bytes, versus PNG/AVI at 148,486,610 bytes. Both preserved RGB
pixels and source timestamps exactly; H.264 RGB was about 86% smaller and
encoded about four times faster. The new cache uses CRF 0 and `ultrafast`.

The per-cell path now skips a redundant brightness/color conversion before
font-atlas matching, and selected-cell color fitting is vectorized. On the same
30-frame Full HD excerpt at the automatic 190×56 grid, generation fell from
14.53 s to 10.24 s (30% faster); output size fell from 49,404,392 to 11,342,207
bytes (77% smaller). The old and new generated raster pixels were identical.
The complete optimized 393-frame generation and cache size have not yet been
measured. Manual `--width 700` creates about 13.6× the automatic grid's cells
and remains much slower; omitting `--width` uses the active font/display grid.

An exact-settings PNG/AVI cache is repacked losslessly on the next normal launch
without re-running ASCII conversion; its old file is removed after validation.
Other prior per-width/color/AI variants remain until used or cleared. The
XDG cache may therefore retain variants for other settings; `--clear-cache`
removes completed entries for the selected source. Benchmarks and first-frame
comparison are under `output/video_cache/optimization/`; the actual-cache
codec comparison report is `output/video_cache/optimization/codec_comparison.json`.
See `docs/persistent_video_cache.md` for measurements and limitations.

------------------------------------------------------------------------

## 20. Packaging, tests, and known limitations / audit follow-ups (2026-12-16)

- Packaging/dev UX: `pyproject.toml` declares project metadata, a flat-module
  setuptools layout, `pythonpath = ["."]`/`testpaths = ["tests"]` pytest
  settings, basic Ruff settings, and optional `dev`/`flow` extras.
  `requirements-dev.txt` adds only `pytest`; `requirements.txt` remains the
  core dependency list (`pygame-ce`, `Pillow`, `av`, no audio). `.github/workflows/ci.yml`
  runs pytest on Python 3.14 with dummy SDL drivers. `run_preview.sh` and
  `run_preview.fish` now verify `pygame`, `PIL`, and `av`; the stray text at
  the end of the fish script was removed.
- Test counts: the counts in Sections 3, 15, 17, and 18 are historical
  per-phase snapshots. On 2026-12-16, before this audit wave, the baseline was
  214 passing tests with dummy SDL environment variables. After the audit
  fixes and regression tests, 325 tests pass without dummy SDL env vars. Run
  `.venv/bin/python -m pytest -q` from the repository root (headless runs can
  set `SDL_AUDIODRIVER=dummy SDL_VIDEODRIVER=dummy`).
- Missing historical sample: the `vid2` sample referenced by earlier
  measurements is not present in the current `samples/` directory; those
  results and saved outputs are preserved as historical records. Current
  tracked samples are `samples/9.mp4`, `samples/img1.jpg`, `samples/img2.jpg`,
  `samples/vid1.mp4`, `samples/vid3.mp4`, and `samples/vid7.mp4`; large local
  videos `samples/vid4.mp4`, `vid5.mp4`, `vid6.mp4`, and `vid8.mp4` remain on
  disk but are ignored/untracked. Benchmark comparison defaults point at
  existing tracked samples and fail clearly (or skip missing default
  candidates) rather than crashing on absent paths.
- Generated artifacts and repository size: `output/` (about 33 MiB of
  historical artifacts) and the large local sample videos are ignored and
  untracked from HEAD while files remain on disk; earlier commits retain the
  historical artifacts. Removing them from tracking does not shrink existing
  Git history unless history is rewritten. Large samples could alternatively
  be moved to external storage/Git LFS.
- Documentation paths: benchmark/comparison commands in docs write new reports
  to `/tmp` or a separate `output/` run directory by default so tracked
  historical reports are not overwritten. Earlier docs references to the old
  actual-cache comparison filename, the missing `vid2` sample, cover scaling,
  and non-existent video sample examples were corrected or labelled historical.
- Model default vs tested model: the code default is `gemini-3.5-flash-lite`;
  live checks documented in Section 17 overrode `GEMINI_MODEL` to
  `gemini-3.8-flash`. They validate the override path, not the default model.
  Default-model behavior against the live API remains unverified here.
- Environment limits: GTK Wayland/X11 wallpaper surfaces, compositor
  presentation latency, and live AI model quotas/quality were not exercisable
  headlessly; existing live observations are single-session/single-sample
  evidence. Audio remains explicitly excluded.

## 21. Audit fix wave (2026-12-16)

- Pygame initialization now starts only display/font subsystems, never audio;
  real-Pygame lifecycle tests pass without `SDL_AUDIODRIVER=dummy`, and the old
  shutdown hang is gone. Glyph surfaces are cached by glyph mask and tinted per
  color, with cached 256-color quantization; `PygameRenderer.render_frame_rgb`
  provides a public offscreen RGB capture path.
- AI guidance now affects the calibrated glyph matcher (`guidance_grid` detail
  and glyph-family bias in NumPy and fallback paths); guided static images
  reuse base cells through `AnimationEngine.with_config`/`with_strength_map`
  without re-converting or changing charset. Scene guidance rasterization/warp
  are vectorized/bbox-limited, density order uses measured coverage, and
  worker/model/timeout validation was hardened.
- Wallpaper live video takes the direct atlas path (no dead directional-profile
  pass), palette coverage mismatch and blank `GEMINI_MODEL` fallback are fixed,
  cache locking/atomic open/repack validation/encoder probe fallback were
  hardened, forced rebuild failures preserve the prior valid cache, and
  wallpaper display cleanup uses the public capture API.
- Packaging/docs/CI, `.gitignore`, and wrappers were cleaned up; generated
  `output/` and large sample videos are untracked local artifacts. See
  `pyproject.toml`, `requirements-dev.txt`, `.github/workflows/ci.yml`, and
  `docs/` for updated usage and limitations. Verification: 325 tests pass,
  `compileall`/`git diff --check` clean, and short FHD/cache benchmarks ran
  end-to-end.

------------------------------------------------------------------------

## 22. Detailed render presets, extended glyphs, and per-cell backgrounds (2026-12-16)

This wave adds `render_presets.py`, a deterministic quality-profile module shared
by preview, wallpaper, glyph matching, and persistent video-cache identity. It
does not replace the existing converter/AnimationEngine paths; it selects the
glyph repertoire, optional tone enhancement, matcher tuning, and per-cell
background behavior for the atlas matcher.

### Presets and CLI

- `fast`: printable ASCII, no auto-levels/unsharp enhancement.
- `balanced`: printable ASCII plus Unicode blocks/shades, box drawing, and
  geometric shapes; automatic levels plus moderate unsharp masking.
- `detailed`: the balanced repertoire plus all 256 Braille patterns;
  automatic levels plus stronger unsharp masking.
- `preview.py` and `wallpaper.py` both accept
  `--quality {fast,balanced,detailed}`, `--glyph-only`, and opt-in
  `--background-fill`.
- With no explicit `--quality`, still images default to `detailed` and video
  inputs default to `balanced`. `resolve_quality(quality, is_video=...,
  glyph_only=..., background_fill=...)` is the single validation/default path.
- Colored glyph ink on an empty cell background is the default.
  `--glyph-only` spells that default explicitly; `--background-fill` opts into
  painted per-cell rectangles.
- Braille characters are synthesized from Unicode dot geometry, so they work
  even with fonts (including DejaVu Sans Mono) that lack Braille coverage.
  Other extended glyphs that are unsupported or rasterize to identical masks
  are filtered during atlas calibration; no cross-font symbol substitution is
  attempted.

### Matcher and rendering behavior

- The atlas matcher fits a source-derived per-cell background color and a
  foreground/ink color, rather than fitting foreground only against the fixed
  background.
- Flat regions prefer a blank cell instead of a dense glyph, reducing
  unnecessary ink in skies, walls, and other smooth areas. The estimated
  background is used internally for glyph choice even when it is not painted.
- By default cell backgrounds remain empty; `--background-fill` opts into
  painting the fitted background rectangles beneath glyphs. Monochrome
  rendering keeps the fixed-background legacy path.
- `enhance_image` applies the preset's deterministic `ImageOps.autocontrast` and
  `ImageFilter.UnsharpMask` before matching. It changes rendered appearance, not
  the source file.
- Still-image animation propagates the fitted cell background through animated
  glyphs so the background does not blink or disappear during effects.
- The public integration points are `build_animation_engine(..., render_preset=...)`,
  `match_image_cells(..., preset=..., background_fill=...)`, and
  `VideoPlayback`/`VideoFrameAnalyzer(..., render_preset=...)`.

### Persistent cache and packaging

- `CACHE_ALGORITHM_VERSION` is now `wallpaper-ascii-raster-v3`; the matcher
  identity is `font-atlas-pixel-and-direction-v3`. Cache
  identity includes the selected preset metadata
  (including glyph set and background-fill mode) in addition to source hash,
  font, grid, color, fit, flow/AI settings, and algorithm versions.
- v2 and older caches do not alias v3 output. They are rebuilt from source (or
  migrated only where lossless repacking is valid); `--clear-cache` /
  `--rebuild-cache` remain available. Expect one build per preset/background-fill
  variant.
- `pyproject.toml` adds `render_presets` to the flat `py-modules` list. Core
  dependencies are unchanged: `pygame-ce`, `Pillow`, and `av`. Presets and
  enhancement use Pillow only; no new dependency was added.

### Documentation and benchmarks

- Updated `README.md`, `docs/wallpaper_1080p_quality.md`,
  `docs/linux_wallpaper_mode.md`, `docs/persistent_video_cache.md`, and
  `docs/ai_assisted_adaptive_rendering.md` with preset usage, dynamic-range and
  background-fill behavior, extended-glyph font filtering, video-performance
  guidance, and v3 cache rebuild notes. Historical measurements and sections
  1–21 above are preserved as historical baselines, not rewritten as current
  preset results.
- `benchmarks/compare_wallpaper_quality.py` now accepts `--quality` and
  `--glyph-only`, renders the automatic grid with `build_animation_engine` and
  `render_frame_rgb` (public APIs), reports preset/background-fill metadata, and
  uses `renderer.font_path` instead of a private attribute. The legacy 80-column
  panel remains an unpreset ASCII baseline for comparison.
- `benchmarks/benchmark_wallpaper_video_fhd.py` accepts `--quality`/`--glyph-only`
  for its automatic-atlas mode, passes the preset to `VideoPlayback` and
  `VideoFrameAnalyzer`, records preset metadata, and leaves legacy/enhanced
  80-column modes on their historical paths.
- `benchmarks/benchmark_video_cache.py` accepts `--quality`/`--glyph-only` for
  real-source cache generation, calibrates the preset atlas, includes preset
  metadata in `make_render_settings`, passes `render_preset` to
  `build_pre_rendered_video`, and reports the selected profile.
- Default benchmark/comparison outputs remain isolated under `output/` or
  `/tmp`; tracked historical reports are not overwritten.

### Limitations

- Extended Unicode blocks/box/geometric glyphs need font support and may be
  filtered. Braille patterns are synthesized from dot geometry and do not
  require font support. Glyph counts printed by the CLI reflect the calibrated
  atlas rather than the requested charset size.
- Detailed/Braille matching and per-cell background fitting are slower than the
  earlier ASCII-only path, especially for live video. Use `balanced`/`fast`, a
  smaller `--width`, or the persistent cache for smoother playback.
- Opt-in per-cell backgrounds increase raster color detail and can increase
  lossless cache size; the default is ink-only glyph rendering.
- Preset or background-fill changes require a new cache identity and therefore
  a rebuild.

### Verification

The baseline before this wave was 325 passing tests; after the preset/matcher/
Braille/renderer/cache integration, the suite passes **398 tests** without
dummy SDL environment variables. Run `.venv/bin/python -m pytest -q` for the
current checkout (headless runs may set `SDL_AUDIODRIVER=dummy
SDL_VIDEODRIVER=dummy`). `compileall` and `git diff --check` are clean, and
`pyproject.toml` registers `render_presets`.

The default output is colored glyph ink on an empty background. On the attached
700×611 bright-hair reference image at 160 columns, the old ASCII atlas produced
52.5% `@` glyphs; the detailed glyph-only preset produced 0% `@` with the hair
silhouette/spikes visible and no painted cell backgrounds (92.8% blank cells).
The optional `--background-fill` variant instead renders a colored low-frequency
background and measured mean absolute RGB error about 18.3 versus the source
(old ASCII atlas: about 121.6). Artifacts are in
`output/wallpaper_detail_quality/final/` (local, gitignored), including
`goku_detailed_glyph_only.png` and `source_vs_glyph_only.png`.
