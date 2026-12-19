from __future__ import annotations

from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

import converter
import preview
from render_presets import PRESETS, PRINTABLE_ASCII, QUALITY_CHOICES, resolve_quality
from renderer import PygameRenderer, RendererConfig, rgb_to_xterm256


def _bright_pattern_image(size: tuple[int, int] = (96, 48)) -> Image.Image:
    """Synthetic bright image with local color/detail for glyph selection."""
    image = Image.new("RGB", size, (230, 210, 160))
    draw = ImageDraw.Draw(image)
    for y in range(0, size[1], 4):
        for x in range(0, size[0], 4):
            color = (
                235,
                120 + (x * 7) % 120,
                90 + (y * 11) % 150,
            )
            draw.rectangle((x, y, x + 2, y + 2), fill=color)
    return image


def _calibrated_atlas(monkeypatch, quality: str = "balanced"):
    monkeypatch.setenv("SDL_AUDIODRIVER", "dummy")
    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    renderer = PygameRenderer(RendererConfig(resolution=(320, 240), font_size=12))
    atlas = renderer.calibrate_glyph_atlas(PRESETS[quality].charset)
    return renderer, atlas


def test_cli_parses_quality_and_glyph_only_flags() -> None:
    parser = preview.make_parser()
    defaults = parser.parse_args(["samples/img1.jpg"])
    assert defaults.quality is None
    assert defaults.glyph_only is False
    assert defaults.graphics_glyphs is False
    graphics = parser.parse_args(["samples/img1.jpg", "--graphics-glyphs", "--background-fill"])
    assert graphics.graphics_glyphs and graphics.background_fill
    with pytest.raises(SystemExit):
        parser.parse_args(["samples/img1.jpg", "--text-only", "--graphics-glyphs"])

    selected = parser.parse_args(
        ["samples/vid1.mp4", "--quality", "fast", "--glyph-only"]
    )
    assert selected.quality == "fast"
    assert selected.glyph_only is True
    assert set(QUALITY_CHOICES) == {"fast", "balanced", "detailed"}
    with pytest.raises(SystemExit):
        parser.parse_args(["samples/img1.jpg", "--quality", "maximum"])


def test_default_quality_is_detailed_for_stills_and_balanced_for_video() -> None:
    still = resolve_quality(None, is_video=False)
    video = resolve_quality(None, is_video=True)
    assert still.name == "detailed"
    assert video.name == "balanced"
    assert still.glyph_set == video.glyph_set == "ascii"
    assert still.charset == video.charset == PRINTABLE_ASCII
    assert resolve_quality(None, is_video=False, graphics_glyphs=True).glyph_set == "braille"
    assert resolve_quality(None, is_video=True, graphics_glyphs=True).glyph_set == "extended"
    assert still.background_fill is False and video.background_fill is False


def test_glyph_only_disables_background_fill_for_any_preset() -> None:
    for quality in QUALITY_CHOICES:
        preset = resolve_quality(quality, glyph_only=True)
        assert preset.name == quality
        assert preset.background_fill is False
    explicit = resolve_quality("fast", is_video=True)
    assert explicit.name == "fast" and explicit.glyph_set == "ascii"


def test_static_engine_can_opt_into_extended_atlas_without_filling_backgrounds(
    tmp_path, monkeypatch
) -> None:
    renderer, atlas = _calibrated_atlas(monkeypatch, "detailed")
    try:
        image = _bright_pattern_image()
        image_path = tmp_path / "bright.png"
        image.save(image_path)
        preset = resolve_quality("detailed", graphics_glyphs=True)
        engine = preview._animation_engine(
            image_path,
            16,
            char_aspect_ratio=0.5,
            glyph_coverage=atlas.coverage,
            charset="abcdef",  # ignored in favour of the calibrated atlas
            glyph_atlas=atlas,
            source_image=image,
            render_preset=preset,
            background_color=(0, 0, 0),
            quantize_rgb=rgb_to_xterm256,
        )
        cells = [base.cell for row in engine._base for base in row]
        assert engine.charset == atlas.charset
        assert engine.width == 16
        assert engine.height >= 1
        assert {cell.character for cell in cells} <= set(atlas.charset)
        # Braille/extended atlas includes non-ASCII glyphs; the engine must be
        # able to use that full repertoire without falling back to ASCII.
        assert any(not character.isascii() for character in atlas.charset)
        assert all(cell.background is None for cell in cells)
    finally:
        renderer.close()


def test_static_engine_glyph_only_leaves_backgrounds_transparent(
    tmp_path, monkeypatch
) -> None:
    renderer, atlas = _calibrated_atlas(monkeypatch, "balanced")
    try:
        image = _bright_pattern_image()
        image_path = tmp_path / "bright.png"
        image.save(image_path)
        engine = preview._animation_engine(
            image_path,
            12,
            char_aspect_ratio=0.5,
            glyph_coverage=atlas.coverage,
            charset=atlas.charset,
            glyph_atlas=atlas,
            source_image=image,
            render_preset=resolve_quality("balanced", glyph_only=True, graphics_glyphs=True),
        )
        cells = [base.cell for row in engine._base for base in row]
        assert all(cell.background is None for cell in cells)
    finally:
        renderer.close()


def test_default_text_preserves_canvas_and_draws_colored_ink(monkeypatch) -> None:
    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    monkeypatch.setenv("SDL_AUDIODRIVER", "dummy")
    canvas = (13, 37, 61)
    renderer = PygameRenderer(RendererConfig(resolution=(80, 60), background_color=canvas))
    try:
        preset = resolve_quality("balanced")
        atlas = renderer.calibrate_glyph_atlas(preset.charset)
        image = Image.new("RGB", (80, 60), (225, 90, 30))
        engine = preview._animation_engine(
            None, 5, glyph_atlas=atlas, source_image=image,
            background_color=canvas, render_preset=preset,
        )
        for t in (0.0, 1.0):
            frame = engine.generate_frame(t)
            cells = [cell for row in frame.cells for cell in row]
            assert all(cell.character in PRINTABLE_ASCII and cell.background is None for cell in cells)
            raster = renderer.rasterize_frame(frame, (80, 60))
            colors = set(raster.get_flattened_data())
            assert canvas in colors
            assert any(red > max(green, blue) for red, green, blue in colors)
    finally:
        renderer.close()


def test_static_engine_without_preset_keeps_legacy_transparent_cells(
    tmp_path, monkeypatch
) -> None:
    renderer, atlas = _calibrated_atlas(monkeypatch, "balanced")
    try:
        image = _bright_pattern_image()
        image_path = tmp_path / "bright.png"
        image.save(image_path)
        engine = preview._animation_engine(
            image_path,
            8,
            char_aspect_ratio=0.5,
            charset=atlas.charset,
            glyph_atlas=atlas,
            source_image=image,
        )
        assert all(
            base.cell.background is None for row in engine._base for base in row
        )
    finally:
        renderer.close()


class _FakeAtlas:
    def __init__(self, charset: str = " █") -> None:
        self.charset = charset
        self.entries = tuple(range(len(charset)))
        self.cell_size = (7, 14)
        self.coverage = {
            character: (1.0 if character != " " else 0.0)
            for character in charset
        }


class _FakeRenderer:
    def __init__(self) -> None:
        self.config = SimpleNamespace(monochrome_color=(230, 230, 230))
        self.cell_metrics = (7, 14)
        self.calibrated_charsets: list[str] = []
        self.closed = False
        self.atlas = _FakeAtlas()

    def calibrate_glyph_atlas(self, charset=None):
        self.calibrated_charsets.append(charset)
        return self.atlas

    def close(self) -> None:
        self.closed = True


class _FakePerformance:
    def __init__(self) -> None:
        self.frames_rendered = 1
        self.actual_fps = 60.0
        self.processing_ms = 0.0
        self.generation_ms = 0.0
        self.rendering_ms = 0.0
        self.dropped_frames = 0


def _install_static_main_fakes(monkeypatch, image_path):
    renderer = _FakeRenderer()
    captured: dict[str, object] = {}

    def fake_engine(path, width, **kwargs):
        captured["image_path"] = path
        captured["output_width"] = width
        captured["engine_kwargs"] = kwargs
        engine = object()
        captured["engine"] = engine
        return engine

    class FakePreview:
        def __init__(self, source, active_renderer, fps):
            captured["frame_source"] = source
            captured["fps"] = fps

        def run(self, max_frames=None):
            return _FakePerformance()

    monkeypatch.setattr(preview, "PygameRenderer", lambda _config: renderer)
    monkeypatch.setattr(preview, "_animation_engine", fake_engine)
    monkeypatch.setattr(preview, "RealtimePreview", FakePreview)
    monkeypatch.setattr(
        preview, "make_guidance_worker", lambda *, disabled=False: None
    )
    return renderer, captured


def test_preview_main_static_uses_detailed_preset_and_atlas(tmp_path, monkeypatch) -> None:
    image = _bright_pattern_image((24, 12))
    image_path = tmp_path / "still.png"
    image.save(image_path)
    renderer, captured = _install_static_main_fakes(monkeypatch, image_path)

    assert preview.main([str(image_path)]) == 0
    assert renderer.closed
    assert renderer.calibrated_charsets == [PRINTABLE_ASCII]
    kwargs = captured["engine_kwargs"]
    assert captured["output_width"] == 120
    assert kwargs["glyph_atlas"] is renderer.atlas
    assert kwargs["charset"] == renderer.atlas.charset
    assert kwargs["render_preset"].name == "detailed"
    assert kwargs["render_preset"].background_fill is False
    assert kwargs["background_color"] == (0, 0, 0)
    assert kwargs["color_mode"] == "truecolor"
    assert kwargs["monochrome_color"] == (230, 230, 230)
    assert kwargs["quantize_rgb"] is rgb_to_xterm256
    assert kwargs["glyph_coverage"] == renderer.atlas.coverage


def test_preview_main_static_honours_quality_and_glyph_only(tmp_path, monkeypatch) -> None:
    image = _bright_pattern_image((16, 8))
    image_path = tmp_path / "still.png"
    image.save(image_path)
    renderer, captured = _install_static_main_fakes(monkeypatch, image_path)

    assert preview.main([str(image_path), "--quality", "fast", "--glyph-only"]) == 0
    assert renderer.calibrated_charsets == [PRESETS["fast"].charset]
    preset = captured["engine_kwargs"]["render_preset"]
    assert preset.name == "fast"
    assert preset.background_fill is False


def test_preview_main_static_guidance_submits_original_source_image(
    tmp_path, monkeypatch
) -> None:
    image = _bright_pattern_image((16, 8))
    image_path = tmp_path / "still.png"
    image.save(image_path)
    renderer, captured = _install_static_main_fakes(monkeypatch, image_path)
    submitted: list[Image.Image] = []
    guided_calls: list[dict[str, object]] = []

    class FakeWorker:
        def submit(self, source, frame_index):
            submitted.append(source)
            return 1

        def close(self):
            pass

    class FakeGuided:
        def __init__(self, source, engine, worker, **kwargs):
            guided_calls.append({"source": source, "engine": engine, **kwargs})
            self.last_error = None

    worker = FakeWorker()
    monkeypatch.setattr(
        preview, "make_guidance_worker", lambda *, disabled=False: None if disabled else worker
    )
    monkeypatch.setattr(preview, "GuidedImageFrameSource", FakeGuided)

    assert preview.main([str(image_path), "--ai-guidance"]) == 0
    engine_kwargs = captured["engine_kwargs"]
    assert submitted and submitted[0] is engine_kwargs["source_image"]
    assert guided_calls[0]["source"] is engine_kwargs["source_image"]
    assert guided_calls[0]["engine"] is captured["engine"]
    assert guided_calls[0]["glyph_profiles"] == {}
    assert guided_calls[0]["glyph_coverage"] == renderer.atlas.coverage


def _install_video_main_fakes(monkeypatch, atlas_coverage=None):
    renderer = _FakeRenderer()
    if atlas_coverage is not None:
        renderer.atlas.coverage = atlas_coverage
    captured: dict[str, object] = {}

    class FakeSource:
        def __init__(self, path):
            captured["source_path"] = path

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    class FakePlayback:
        def __init__(self, source, active_renderer, **kwargs):
            captured["playback_source"] = source
            captured["playback_renderer"] = active_renderer
            captured.update(kwargs)

        def run(self, max_frames=None):
            return _FakePerformance()

    import video_playback
    import video_source

    monkeypatch.setattr(video_source, "VideoSource", FakeSource)
    monkeypatch.setattr(video_playback, "VideoPlayback", FakePlayback)
    monkeypatch.setattr(preview, "PygameRenderer", lambda _config: renderer)
    monkeypatch.setattr(
        preview, "make_guidance_worker", lambda *, disabled=False: None
    )
    return renderer, captured


def test_preview_main_video_uses_balanced_preset_and_atlas(tmp_path, monkeypatch) -> None:
    video_path = tmp_path / "clip.mp4"
    video_path.write_bytes(b"not decoded by the fake playback")
    coverage = {
        character: index / (len(converter.DEFAULT_CHARSET) + 1)
        for index, character in enumerate(converter.DEFAULT_CHARSET)
    }
    renderer, captured = _install_video_main_fakes(monkeypatch, coverage)

    assert preview.main([str(video_path), "--glyph-only", "--speed", "2.0"]) == 0
    assert renderer.closed
    assert renderer.calibrated_charsets == [PRINTABLE_ASCII]
    assert captured["playback_renderer"] is renderer
    assert captured["glyph_atlas"] is renderer.atlas
    assert captured["render_preset"].name == "balanced"
    assert captured["render_preset"].background_fill is False
    assert captured["glyph_profiles"] is None
    assert captured["glyph_coverage"] == coverage
    assert captured["background_color"] == (0, 0, 0)
    assert captured["color_mode"] == "truecolor"
    assert captured["monochrome_color"] == (230, 230, 230)
    assert captured["quantize_rgb"] is rgb_to_xterm256
    assert captured["speed"] == 2.0
    assert captured["loop"] is False
    assert captured["guidance_worker"] is None


def test_preview_main_video_explicit_quality_and_partial_coverage_fallback(
    tmp_path, monkeypatch
) -> None:
    video_path = tmp_path / "clip.mp4"
    video_path.write_bytes(b"")
    # A partial atlas coverage map (missing most DEFAULT_CHARSET glyphs) must
    # degrade to None instead of raising inside the converter/analyzer.
    renderer, captured = _install_video_main_fakes(
        monkeypatch, {" ": 0.0, "█": 1.0}
    )

    assert preview.main([str(video_path), "--quality", "fast"]) == 0
    assert renderer.calibrated_charsets == [PRESETS["fast"].charset]
    assert captured["render_preset"].name == "fast"
    assert captured["render_preset"].background_fill is False
    assert captured["glyph_coverage"] is None
