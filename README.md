<div align="center">
  <h1>ASCII Wallpaper Engine</h1>
  <p><i>Pixels are overrated.</i></p>

  <p><b>An experimental ASCII rendering engine for Linux, built in Python.</b></p>
  <p>Turn still images and video frames into character grids, then bring those grids to life.</p>
  <p><code>WORK IN PROGRESS</code> · <code>PYTHON</code> · <code>LINUX</code></p>
  <p>
    <a href="#quick-start">Quick start</a> ·
    <a href="#in-action">Demos</a> ·
    <a href="#usage">Usage</a> ·
    <a href="#how-it-works">Architecture</a> ·
    <a href="#current-limitations">Limitations</a> ·
    <a href="#contributing">Contributing</a>
  </p>
</div>

## About

ASCII Wallpaper Engine is a personal, actively evolving creative-computing project. The goal is to build a customizable animated ASCII wallpaper engine for Linux, starting with a reusable image converter, a deterministic animation system, and a graphical preview.

**Today, it is a standalone preview and rendering engine, not an installed desktop wallpaper service.** Fullscreen preview works through Pygame; compositor integration is future work.

## In action

<div align="center">
  <img src="docs/assets/procedural-demo.svg" width="100%" alt="A procedural mountain landscape alongside its colored ASCII glyph grid" />
</div>

<sub>Original mathematical landscape, rendered as a 72 × 24 character grid. No stock photography or generative AI. The checked-in illustration reproduces the converter's default luminance-to-glyph mapping; it is not a captured Pygame session.</sub>

<details>
<summary><b>Generate this demo locally with the actual converter</b></summary>

```bash
python docs/generate_demo.py
```

The script creates a deterministic RGB source image and passes it to `convert_image_to_cells` from the engine itself. It writes `docs/assets/procedural-source.png` and `docs/assets/procedural-demo.svg`. After generation, the source image can also be used with the preview and GIF-export commands:

```bash
python preview.py docs/assets/procedural-source.png --width 72 --fps 30
python demo_animation.py docs/assets/procedural-source.png --width 72 --output /tmp/ascii-demo.gif
```

The preview calibrates its glyphs and aspect ratio to the display font, so it can look different from the static documentation illustration.

[Demo source code](docs/generate_demo.py)

</details>

<details>
<summary><b>Existing engine demonstrations and visual tests</b></summary>

- [Animated GIF produced by the existing demo exporter](output/animation_preview.gif)
- [Still-image comparison](output/visual_phase1/img1_side_by_side.png)
- [Portrait comparison](output/visual_phase1/img2_side_by_side.png)
- [Visual quality audit](docs/visual_quality_audit.md)

These are original repository test artifacts, kept available for technical reference rather than displayed in the main README.

</details>

## What is implemented?

| Capability | Current implementation |
| :--- | :--- |
| Still-image conversion | ASCII glyph grids, aspect correction, custom palettes, brightness, contrast, gamma and optional Floyd–Steinberg dithering |
| Color output | Plain monochrome, ANSI truecolor and 256-color terminal output; RGB cells for graphical rendering |
| Animation | Glyph waves, ambient shimmer, moving particles, light sweeps, strength maps and protected regions |
| Preview | Resizable Pygame window, fullscreen mode, font calibration, bounded glyph cache and optional FPS overlay |
| Video | Incremental PyAV decoding, timestamp-based playback, looping, pause/restart and overdue-frame dropping |
| GIF export | Time-sampled still-image animation rendered with Pillow |
| Desktop integration | Not implemented in the inspected tree |
| Audio | Not supported; video playback is silent |

The animation engine supports all the listed effects through its Python configuration; the live still-image preview uses waves, shimmer and light sweeps by default. Particles and protected regions are demonstrated in the GIF exporter. The video route deliberately does not add generated animation effects.

## Quick start

Developed on Arch Linux. A Python environment capable of installing the pinned packages and a graphical session are needed for the Pygame preview. Terminal conversion and GIF export do not require a graphical desktop.

```bash
git clone https://github.com/tetsuyakaito/ascii-wallpaper.git
cd ascii-wallpaper

python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt

python preview.py samples/img1.jpg --width 100 --fps 30
```

Dependencies as pinned in [requirements.txt](requirements.txt):

- `pygame-ce==2.5.8` — graphical preview
- `Pillow==13.0.0` — image processing and GIF export
- `av==19.1.0` — video decoding

The repository also includes `run_preview.sh`, which creates a virtual environment if needed and runs the preview. Manual dependency installation as above is recommended, especially for video, because that helper's import check covers Pygame and Pillow rather than PyAV.

## Usage

### 1. Convert an image in the terminal

```bash
python converter.py samples/img1.jpg --width 100
python converter.py samples/img1.jpg --width 100 --color-mode truecolor
python converter.py samples/img2.jpg --width 80 --dither --output /tmp/ascii.txt
```

<details>
<summary><b>Converter options</b></summary>

| Flag | Purpose | Default |
| :--- | :--- | :--- |
| `--width` | Number of output columns | 100 |
| `--aspect` | Character width / height ratio | 0.5 |
| `--charset` | Unique glyphs, ordered dense to light | Built-in palette |
| `--brightness` | Luminance multiplier | 1.0 |
| `--contrast` | Contrast around mid-gray | 1.0 |
| `--gamma` | Midtone power curve | 1.0 |
| `--dither` | Floyd–Steinberg error diffusion | Off |
| `--color-mode` | monochrome / truecolor / 256color | monochrome |
| `--no-color` | Suppress ANSI escape sequences | Off |
| `--output` | Optional UTF-8 output file | None |

The built-in palette is:

```text
@#%*+=-:. 
```

The final character is a space. For the converter CLI, use `--color-mode monochrome` to keep output plain text. The live preview additionally calibrates glyph coverage against its actual font.

</details>

### 2. Animate a still image

```bash
python preview.py samples/img1.jpg --width 120 --fps 30 --show-fps
python preview.py samples/img2.jpg --width 80 --fullscreen
```

### 3. Play a video as ASCII

```bash
python preview.py samples/vid1.mp4 --width 80 --loop --show-fps
python preview.py samples/vid2.mp4 --width 60 --speed 0.75
```

| Key | Action |
| :--- | :--- |
| Esc | Exit preview |
| Space / P | Pause or resume video |
| R | Restart video |

Video support attempts common MP4, MKV, WebM, MOV, AVI, M4V, MPEG and MPG filename extensions. Actual decoding depends on the codec support in PyAV's FFmpeg build. `--speed` and `--loop` are video options; `--fps` controls the still-image preview target, not the video source timing.

<details>
<summary><b>Preview options</b></summary>

| Flag | Purpose | Default |
| :--- | :--- | :--- |
| `--width` | ASCII columns | 120 |
| `--fps` | Still-image target FPS (30 or 60) | 60 |
| `--resolution` | Window WIDTHxHEIGHT | 1280x720 |
| `--font-size` | Monospace font size | 16 |
| `--font-path` | Optional TrueType font | Auto-selected |
| `--color-mode` | monochrome / truecolor / 256color | truecolor |
| `--background` | RGB background, e.g. 0,0,0 | Black |
| `--fullscreen` | Start fullscreen | Off |
| `--show-fps` | Timing overlay | Off |
| `--loop` | Loop video | Off |
| `--speed` | Video playback multiplier | 1.0 |

</details>

### 4. Export an animated GIF

```bash
mkdir -p /tmp/ascii-demo
python demo_animation.py samples/img1.jpg \
  --width 80 --frames 24 --fps 12 \
  --output /tmp/ascii-demo/preview.gif
```

The GIF exporter has its own effect configuration and Pillow rasterizer. Its visual output is not necessarily identical to the calibrated Pygame preview.

For the full CLI reference, run any of these scripts with `--help`.

## How it works

The engine keeps conversion, animation, video decoding and rendering separate.

```mermaid
flowchart TD
    I[Still image] --> C[Converter]
    C --> G[RGB glyph grid]
    G --> A[Animation engine]
    A --> R[Pygame renderer]
    A --> GIF[Pillow GIF export]
    G --> T[ANSI / plain text]
    V[Video file] --> D[PyAV decoder]
    D --> F[Timestamped RGB frames]
    F --> VC[Frame-to-cell conversion]
    VC --> S[Video playback scheduler]
    S --> R
```

### From pixels to characters

1. Decode an image into RGB using Pillow.
2. Resize to the requested number of character columns, correcting the row count for the cell aspect ratio.
3. Calculate luminance using Rec. 601 weights: `0.299R + 0.587G + 0.114B`.
4. Map adjusted luminance to glyphs. The terminal converter uses a palette; the Pygame preview can use measured glyph coverage instead.
5. Preserve RGB foreground values in immutable `RenderedCell` objects and pass the rectangular grid to the next stage.

### Animation without destroying the source

The animation engine converts a still image once and generates frames from a timestamp. Seeded effects allow deterministic playback. Protected regions and strength maps can reduce or disable effects in selected cells.

Video is different: each decoded frame becomes its own ASCII grid. Playback follows presentation timestamps and skips overdue frames instead of accumulating an unbounded queue.

<details>
<summary><b>Repository map</b></summary>

```text
ascii-wallpaper/
├── converter.py          # Image → glyph / RGB cells, terminal CLI
├── animation.py          # Time-based character effects
├── renderer.py           # Pygame rendering, glyph cache and timing
├── preview.py            # Image/video preview CLI
├── video_source.py       # Incremental PyAV decoding
├── video_playback.py     # Timestamp-based scheduling
├── demo_animation.py    # Animated GIF exporter
├── run_preview.sh        # Virtualenv helper
├── requirements.txt
├── benchmarks/          # Converter, animation, renderer, video
├── tests/               # Converter, animation, renderer, video
├── samples/             # Example images and videos
├── output/              # Existing generated artifacts
└── docs/                # Visual audit and video support notes
```

</details>

## Testing & performance

Run the tests in the virtual environment:

```bash
python -m pip install pytest
python -m pytest -v
```

Test files cover conversion and color mapping, deterministic animation, glyph caching and renderer behavior, playback controls, timestamp scheduling, frame dropping and video decoding. Some renderer/playback tests use fake backends or clocks; passing them alone does not prove real-world rendering performance.

Benchmark entry points:

```bash
python benchmarks/benchmark_converter.py
python benchmarks/benchmark_animation.py --width 120 --height 60
python benchmarks/benchmark_renderer.py --iterations 10
python benchmarks/benchmark_video.py samples/vid1.mp4 --width 80 --frames 30
```

<details>
<summary><b>Historical video benchmark — actual documented results</b></summary>

The repository's [video support notes](docs/video_support.md) record the following sample run on a 720×408, 30 FPS source, at ASCII width 80 and a 30-frame benchmark:

| Measurement | Recorded value |
| :--- | ---: |
| Isolated mean decode | 1.7 ms |
| Isolated mean ASCII conversion | 63.9 ms |
| End-to-end achieved FPS | 7.21 |
| Dropped frames | 91 |
| Mean playback latency | 149.5 ms |
| Mean conversion + rendering | 132.5 ms |
| Python traced peak memory | 8.45 MiB |

This historical run **did not sustain the source's 30 FPS**. Native FFmpeg/Pygame allocations are not included in the Python memory figure. These results depend on the machine, media, grid size, font and display environment. They are not newly measured results or a real-time performance guarantee.

See also the [visual quality audit](docs/visual_quality_audit.md) for historical still-image experiments. Some of its findings predate improvements now present in the code, such as glyph coverage calibration.

</details>

## Current limitations

- Desktop background/compositor integration is not implemented. The current window is a preview, including when fullscreen.
- Dense grids and video conversion can be expensive; reduce `--width` if playback falls behind.
- No audio decoding or synchronization.
- Video restart decodes from the beginning; exact seeking is not exposed.
- The still-image converter rejects animated or multi-frame inputs; video support is a separate path.
- Appearance depends on the chosen font, character density, color mode and background.
- Cross-platform compatibility and compositor-specific behavior have not been established.

## Roadmap

These are directions for future work, not shipping features.

- [ ] Improve conversion and rendering throughput, especially for video.
- [ ] Improve visual fidelity across images, fonts and grid sizes.
- [ ] Explore stable Linux desktop/compositor integration.
- [ ] Make configuration and effect presets easier to use.
- [ ] Document repeatable benchmarks and supported environments.

## Contributing

This is a learning project. Feedback, bug reports and ideas around Linux rendering, typography, creative coding and performance are welcome.

If you want to propose a change, open an [issue](https://github.com/tetsuyakaito/ascii-wallpaper/issues) or discuss it before a large refactor. For bug reports, include the input format, command, grid size, Python version, Linux environment and relevant error/output. For performance changes, compare before/after measurements with the same input and settings.

Please preserve working image-mode behavior and avoid mixing unrelated refactors with a feature or performance fix.

**License:** No license file was present in the inspected repository tree. Do not assume an open-source license has been granted; clarify reuse terms with the repository owner.

---

<div align="center">
  <sub>Built out of curiosity. Still learning, still rendering.</sub>
  <br/>
  <a href="https://github.com/tetsuyakaito">tetsuyakaito</a>
</div>
