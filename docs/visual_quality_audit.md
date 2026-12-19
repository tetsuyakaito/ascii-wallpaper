# ASCII Wallpaper Preview: Visual Quality Audit

**Date:** 2026-12-13  
**Scope:** Read-only audit of the converter, animation engine, Pygame renderer, preview CLI, GIF demo, tests, and the two checked-in sample images. No source code or animation settings were changed for this audit.

## Method

- Ran `preview.py` for `samples/img1.jpg` and `samples/img2.jpg` at `--width 80 --fps 30`. Each continuous preview was observed for about three seconds and stopped with a timeout.
- Generated real Pygame cell renders at animation times 0 and 4 seconds, plus 24-frame GIFs with `demo_animation.py`. Compared contact sheets with the original images. Also rendered dither-off and Floyd–Steinberg-on versions of the dog sample.
- Measured converter cell RGB against the converter's own resized source pixels, grid sizes, per-frame glyph changes, and rendered glyph coverage with the selected font, `/usr/share/fonts/TTF/DejaVuSansMono.ttf`, at 16 px.
- Timings below are observations from this machine and these samples. They are not predictions for other images or displays. The preview requested 1280×720, but the display environment reported an actual window size of 1222×1456; screenshots and FPS therefore reflect this environment.

## Summary

Both subjects remain recognizable in the generated output: the square dog is clear at 80×40 cells, and the portrait cat silhouette and face remain identifiable at 80×87 cells. Color values in the unanimated converter cells exactly match the resized source pixels (0 mismatches across 3,200 and 6,960 cells). The strongest demonstrated quality defect is the default charset's density order: it is not monotonic in the actual preview font, despite the mapper assuming it is. In the cat grid, 3,516 cells are exact-black `@` glyphs on the black window background and are invisible while still rendered.

Motion does not replace the image, but it changes a substantial portion of glyphs over time without protecting the subjects. Portrait rendering is especially expensive and small on screen: the 80×87 grid is scaled to about 4×8 px per cell in a 1280×720 window. In live runs, the dog preview reached 29.9 FPS; the cat preview reached 15.0 FPS against a 30 FPS target.

## Findings by quality area

### 1. Image recognisability — low severity (strength)

**Responsible code:** `converter.convert_to_cells` in `converter.py`; `PygameRenderer.render_frame` in `renderer.py`.

**Evidence:** In rendered Pygame captures, `img1.jpg` remains recognizably a dog, including the face and body contour. `img2.jpg` remains recognizable as a cat, though its eyes and muzzle are small at the tested 80-column width. At t=4 seconds, both subjects remain identifiable despite glyph changes.

**Correction / expected improvement:** Preserve the current one-cell-per-resized-pixel structure. The higher-priority corrections below target tonal fidelity, font coverage, and subject motion without needing to trade away the recognisable silhouette.

### 2. Character density and glyph selection — high severity

**Responsible code:** `DEFAULT_CHARSET`, `map_brightness_to_character`, and `_brightness_to_palette_index` in `converter.py`; the font choice in `_find_monospace_font` and glyph rasterization in `PygameRenderer._glyph_surface` in `renderer.py`.

**Evidence:** The mapper assumes a dense-to-light palette and assigns evenly spaced brightness intervals. With the actual DejaVu Sans Mono 16 px font, measured nontransparent glyph-pixel coverage was:

| Glyph | `@` | `#` | `%` | `*` | `+` | `=` | `-` | `:` | `.` | space |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Coverage | .511 | .337 | .374 | .189 | .111 | .095 | .026 | .063 | .032 | .000 |

The sequence is not monotonic: `%` is denser than `#`, and `:` is denser than `-` and `.`. The generated dog and cat grids use 10 and 8 unique glyphs respectively, but the test suite checks mapping endpoints and string output, not the actual font's rendered density sequence. In the sample captures, these reversals create local texture bands that do not consistently track source brightness.

**Recommended correction:** Measure glyph coverage for the selected font and order or calibrate the palette from those measured values. Map brightness to measured coverage levels instead of equal character-index intervals.

**Expected improvement:** More consistent light-to-dark shading, fewer inverted texture transitions, and better preservation of eyes, muzzle, and fur texture.

### 3. Aspect ratio and output dimensions — medium severity

**Responsible code:** `calculate_output_dimensions` and `resize_image` in `converter.py`; cell sizing and fit scaling in `PygameRenderer.render_frame` in `renderer.py`.

**Evidence:** The converter assumes a character width-to-height ratio of 0.5. The selected renderer font measures 10×19 px per cell, ratio 0.526. For the square dog, the rendered cell grid is therefore about 5.3% wider than a square. For the portrait cat, source ratio is 1179/2556 = 0.461; its 80×87 grid rendered with 10×19 cells has ratio 0.484, about 5% wider than the source. At 1280×720, the renderer scales the portrait grid to roughly 4×8 px cells to fit its height; this keeps the full subject visible but softens small features.

**Recommended correction:** Calibrate the converter's character aspect ratio to the chosen font's measured cell metrics. For portrait images, choose output columns and font size together so fitting the full height does not reduce cell width to only a few pixels.

**Expected improvement:** Less horizontal stretching and sharper small facial features, especially in the portrait sample.

### 4. Contrast, brightness, and tonal range — medium severity

**Responsible code:** `calculate_luminance`, `adjust_luminance`, `_prepare_ascii_grid`, and `convert_to_cells` in `converter.py`; `PygameRenderer.render_frame` in `renderer.py`.

**Evidence:** Preview conversion uses default brightness, contrast, and gamma (all neutral), and does not enable dithering. `img2.jpg` has a source luminance median of 0, 90th percentile 78.2, and maximum 193.3 at the 80×87 conversion size. Its rendered cat is consequently concentrated in dark magenta shades on black, although the original is also dominated by a black background. In both images, glyph coverage and foreground RGB jointly determine the visible area and brightness; the renderer uses a fixed black background.

The dog comparison with dithering off/on showed some changed local texture but no material recognisability improvement at 80×40. Dithering is therefore a possible tuning option, not a demonstrated first fix for these samples.

**Recommended correction:** Evaluate brightness/contrast and glyph coverage together against rendered rasters, using per-image measurements; keep the original color channel data intact while tuning the grayscale-to-glyph mapping. Compare dither settings on gradients before enabling it by default.

**Expected improvement:** Better separation of subject midtones from dark background without clipping highlights or globally brightening accurate source colors.

### 5. Color accuracy — low severity (strength), with a rendering caveat

**Responsible code:** RGB construction in `converter.convert_to_cells`; foreground selection in `PygameRenderer._foreground` and glyph blitting in `PygameRenderer.render_frame`.

**Evidence:** For both samples, every cell RGB exactly matched the pixel in the converter's resized RGB image: 0 mismatches out of 3,200 dog cells and 6,960 cat cells. The Pygame captures also preserve the cat's magenta color. The visual caveat is that foreground color is painted only on glyph ink over a black background; the area-averaged display color is therefore darker than the cell's RGB value. This is most apparent in dark fur and thin glyph strokes.

**Recommended correction:** Retain exact RGB conversion. Tune the glyph coverage and background/display model together, and validate perceptual output from rendered pixels rather than treating cell RGB equality as proof of visual color equality.

**Expected improvement:** Preserve source hues while making their displayed brightness and coverage more faithful.

### 6. Charset suitability — high severity

**Responsible code:** `DEFAULT_CHARSET` and `map_brightness_to_character` in `converter.py`.

**Evidence:** The measured coverage reversals above directly contradict the charset's documented dense-to-light assumption. In addition, `@` is the darkest-input glyph. For `img2.jpg`, 4,038 of 6,960 cells map to `@`; 3,516 have RGB `(0, 0, 0)` and the remaining 522 have very dark nonzero RGB. With a black renderer background, the exact-black cells are invisible while still consuming per-cell rendering work; the remaining dark cells have little foreground contrast.

**Recommended correction:** Use a font-calibrated monotonic charset and make the black-background/darkest-cell policy explicit: cells indistinguishable from the background should not need a visible glyph. Validate the choice against actual source and rendered images.

**Expected improvement:** Smoother density progression, fewer invisible dark cells, clearer silhouettes, and less wasted drawing.

### 7. Animation fidelity — medium severity

**Responsible code:** `AnimationEngine.generate_frame` in `animation.py`; preview effect configuration in `preview._animation_engine` in `preview.py`.

**Evidence:** The current wave changes at most one adjacent charset level per cell, but the changed-cell count accumulates: at t=4 seconds versus t=0, 1,700/3,200 dog glyphs (53%) and 3,154/6,960 cat glyphs (45%) differ. Actual Pygame renders at t=0 and t=4 remain recognizable, so this is not evidence of complete subject loss; it does show that much of the original texture is animated over a short interval.

**Recommended correction:** Reduce wave strength on high-detail subject regions and compare frame sequences at normal playback speed. Prefer motion that changes background or low-salience areas while keeping eyes, face, and silhouette stable.

**Expected improvement:** The wallpaper retains a stable recognizable subject while still showing motion around it.

### 8. Motion distribution and protected regions — medium severity

**Responsible code:** `_prepare_strength_map` and `generate_frame` in `animation.py`; `preview._animation_engine` in `preview.py`; `demo_animation.make_preview` in `demo_animation.py`.

**Evidence:** The real-time preview sets one global strength of 0.75, provides no `strength_map`, and has no protected regions. The measured frame changes therefore include subject cells as well as background cells. The GIF demo does configure one protected rectangle, but it is fixed at the top-left 4×2 cells; that position is not derived from either sample's subject and does not protect the dog or cat face.

**Recommended correction:** Use a content- or region-derived strength map and protect salient subject features; verify that protected cells remain unchanged across the generated sequence.

**Expected improvement:** Motion is concentrated where it adds atmosphere and no longer ripples through facial features or important contours.

### 9. Rendering, font, and cell spacing — medium severity

**Responsible code:** `_find_monospace_font`, `PygameRenderer.render_frame`, and `_glyph_surface` in `renderer.py`; `frame_to_image` in `demo_animation.py`.

**Evidence:** The live renderer picks DejaVu Sans Mono and measures 10×19 px cells at font size 16. It scales glyph surfaces smoothly when the grid does not fit. This is appropriate for keeping the grid intact, but the portrait sample is reduced to approximately 4×8 px cells in a 1280×720 fit, which visibly limits eye and whisker detail. The GIF demo instead uses `ImageFont.load_default(size=14)` and infers one cell width from the widest charset glyph; this is a different rasterizer and font from the live preview, so GIF appearance is not a reliable proxy for the Pygame window.

The live display environment also reported that the requested 1280×720 window was forcibly resized to 1222×1456. The renderer uses the resulting surface size, but this means observed framing is environment-dependent.

**Recommended correction:** Base conversion aspect ratio and preview resolution on the actual selected font metrics, and assess each image at the intended display size. Use the same font metrics when comparing demo output with live output.

**Expected improvement:** More stable cell geometry, comparable previews, and improved detail for tall images.

### 10. Performance — high severity for the portrait sample

**Responsible code:** Per-pixel loops in `_prepare_ascii_grid` and `convert_to_cells` in `converter.py`; per-cell work in `AnimationEngine.generate_frame` in `animation.py`; per-cell cache lookup and `blit` in `PygameRenderer.render_frame` in `renderer.py`; pacing and measurement in `RealtimePreview.run`.

**Evidence:** Sequential live runs at target 30 FPS reported:

| Sample | Grid | Generation avg | Rendering avg | Achieved FPS | Dropped frames |
|---|---:|---:|---:|---:|---:|
| `img1.jpg` | 80×40 (3,200 cells) | 10.45 ms | 14.21 ms | 29.9 | 1 |
| `img2.jpg` | 80×87 (6,960 cells) | 22.83 ms | 28.96 ms | 15.0 | 36 |

The target frame budget at 30 FPS is 33.3 ms. The portrait sample's generation plus rendering averages 51.79 ms, already over budget; the measured runtime was 15 FPS. Rendering loops over each cell and blits every non-space glyph. Since 3,516 cat cells are exact-black `@` on a black background, those blits cannot affect the visible image. Image conversion occurs before the animation loop, so the preview correctly avoids reconverting on every frame.

**Recommended correction:** First eliminate visually redundant black-on-black draws. Then profile cell generation, color-cache hit/eviction rates, and blitting separately at the intended portrait resolution before choosing a rendering optimization.

**Expected improvement:** Less wasted rendering and a clearer path to meeting the target rate. No speedup is claimed until remeasured.

## Test coverage observations

The current tests are deterministic and cover converter formulas, dimensions, colors, ANSI output, animation determinism, effects, timing, and renderer behavior with a fake Pygame module. They do not assert that sample-image output resembles its source, that the chosen font's glyph coverage is monotonic, or that salient regions are protected in the preview. The audit's sample renders exposed these gaps; this is not a failure of the existing unit tests' stated functional checks.

## Three corrections to make first

1. **Calibrate glyph density to the actual font and handle background-matching cells.** This addresses the measured nonmonotonic charset and 3,516 invisible black-on-black cat cells.
2. **Improve portrait cell geometry and fit.** Match the converter's aspect ratio to the renderer font and avoid reducing an 80×87 grid to roughly 4×8 px cells when facial detail matters.
3. **Make animation subject-aware.** Use a strength map/protected face regions; the current unmasked wave changes 45–53% of sample glyphs relative to the initial frame after four seconds.

The portrait performance issue should be addressed immediately after these visual corrections: its measured 51.79 ms average frame processing implies the current 30 FPS target was missed substantially.

## Phase 1 implementation and visual regression

**Implemented:**

- `PygameRenderer.calibrate_glyph_coverage` measures alpha-weighted ink coverage in the active font's cell using the selected font file, size, antialias setting, and cell metrics. Results are cached per renderer by those settings and charset. No audit coverage constants are hardcoded.
- `converter.map_brightness_to_calibrated_character` and the optional final `glyph_coverage` argument on `convert_to_cells` / `convert_to_ascii` map brightness to the nearest measured coverage. Existing calls without this argument retain the prior index-based mapping. Calibrated Floyd–Steinberg conversion quantizes against the same measured density levels.
- Near-duplicate coverage levels within 0.005 are collapsed deterministically, choosing the earliest character in the supplied charset. With DejaVu Sans Mono 16 px, measured alpha-weighted coverages were `@=.2663`, `#=.2098`, `%=.1698`, `*=.0866`, `+=.0851`, `==.0871`, `-=.0215`, `:=.0415`, `.=.0208`, and space `=.0000`. The resulting seven-level palette is monotonic: `@`, `#`, `%`, `*`, `:`, `-`, space. These are measurements for this font and size, not universal values.
- `PygameRenderer` skips a cell when its rendered foreground equals the configured RGB background. In 256-color mode comparison uses the quantized foreground actually rendered. Cell/frame data is unchanged; non-black backgrounds are handled by the same equality check.
- `converter.calculate_character_aspect_ratio` derives width/height from font cell metrics and falls back to the legacy 0.5 when metrics are unavailable. `preview.py` now initializes its renderer first, then passes that font's measured ratio and calibrated coverage to the converter. Existing converter positional arguments remain valid.

**Tests:** `pytest -v` completed with **130 passed** in this phase-1 snapshot. Added coverage checks for monotonic mapping, measured-density selection, near-duplicate grouping, calibration cache reuse, exact-color skip behavior in truecolor and 256-color modes, non-black backgrounds, multiple font aspect ratios, portrait/landscape geometry, and legacy converter calls. The 130 count is historical; run `.venv/bin/python -m pytest -q` from the repository root for the current suite total.

**Visual regression assets:** These PNGs were rendered through `PygameRenderer` with Pygame CE 2.5.8, DejaVu Sans Mono 16 px, truecolor, and the same 1280×720 request. The previous and updated images use the same t=0 animation setup; animation parameters were not changed. The OS resized the actual display surface to 1222×1456 in this environment.

| Sample | Original | Previous ASCII | Updated ASCII | Side-by-side |
|---|---|---|---|---|
| Dog (`img1.jpg`) | [original](../output/visual_phase1/img1_original.jpg) | [previous](../output/visual_phase1/img1_previous_ascii.png) | [updated](../output/visual_phase1/img1_updated_ascii.png) | [comparison](../output/visual_phase1/img1_side_by_side.png) |
| Cat (`img2.jpg`) | [original](../output/visual_phase1/img2_original.jpg) | [previous](../output/visual_phase1/img2_previous_ascii.png) | [updated](../output/visual_phase1/img2_updated_ascii.png) | [comparison](../output/visual_phase1/img2_side_by_side.png) |

**Inspected visual differences:** In the dog comparison, the updated output follows a monotonic palette and removes the `#`/`%` and punctuation density reversals; the dog remains recognizable. The cat retains its magenta hue and recognizable silhouette. Exact-black cells are no longer needlessly blitted. The cat still occupies a narrow portion of the preview window, and its fur/face detail remains limited by the small rendered cell width. This phase improves density ordering and removes invisible draws; it does not solve all contrast or portrait-framing limitations.

The font-derived ratio is 10/19 = 0.526316. The 80-column conversion now yields 80×42 cells for the square dog (previously 80×40) and 80×91 for the portrait cat (previously 80×87), matching the selected font's actual cell shape more closely.

**Post-change runtime measurements:** Sequential three-second preview runs at target 30 FPS, under the same display environment:

| Sample | Updated grid | Generation avg | Rendering avg | Achieved FPS | Dropped frames |
|---|---:|---:|---:|---:|---:|
| `img1.jpg` | 80×42 (3,360 cells) | 11.09 ms | 14.07 ms | 29.9 | 1 |
| `img2.jpg` | 80×91 (7,280 cells) | 23.78 ms | 16.22 ms | 15.0 | 35 |

For the cat sample, rendering time fell from the audit's 28.96 ms to 16.22 ms (about 44% lower), while generation rose from 22.83 ms to 23.78 ms because the corrected aspect ratio creates more rows. Combined measured generation/rendering time is now about 40.00 ms versus 51.79 ms. The preview still misses 30 FPS on this portrait; no target-rate improvement is claimed. The dog remained near 30 FPS.

**Remaining limitations:** Coverage calibration measures the active font at native cell size; later fit scaling can slightly change effective coverage. Near-duplicate collapse leaves seven distinct density levels in this font. The portrait remains detail-limited at 80 columns, and its frame generation plus rendering still exceeds the 30 FPS budget. Animation remains uniform and may alter salient subject cells; changing that behavior is outside this phase.
