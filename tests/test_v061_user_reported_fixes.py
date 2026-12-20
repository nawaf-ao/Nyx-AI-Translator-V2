import json

from nyx_ai_translator import core
from nyx_ai_translator.models import ProviderError, ProviderUsage, SubtitleTrack, TranslationUnit
from nyx_ai_translator.providers import backends, protocol


def test_gemini_404_discovers_and_uses_available_flash_lite_model():
    cfg = core.default_config()
    cfg["providers"]["gemini"].update(api_key="secret", model="retired-model")
    calls = []

    def fake_http(url, _payload, **_kwargs):
        calls.append(url)
        if "retired-model" in url:
            raise ProviderError("provider-http", "provider HTTP 404", status=404)
        return {
            "candidates": [{"content": {"parts": [{"text": json.dumps([{"id": "1", "text": "مرحبا"}])}]}}],
            "usageMetadata": {"promptTokenCount": 8, "candidatesTokenCount": 2, "totalTokenCount": 10},
        }

    def fake_get(_url, **_kwargs):
        return {"models": [{
            "name": "models/gemini-2.5-flash-lite",
            "displayName": "Gemini 2.5 Flash-Lite",
            "supportedGenerationMethods": ["generateContent"],
        }]}

    usage = ProviderUsage()
    result = backends.translate_gemini(
        [TranslationUnit("1", "Hello", "")], "en", "ar", cfg,
        json_http=fake_http, json_get=fake_get,
        translation_prompt=protocol.translation_prompt,
        parse_json_mapping=protocol.parse_json_mapping,
        usage=usage,
    )
    assert result == {"1": "مرحبا"}
    assert len(calls) == 2 and "gemini-2.5-flash-lite" in calls[-1]
    assert cfg["providers"]["gemini"]["model"] == "retired-model"
    assert usage.request_count == 2 and usage.model == "gemini-2.5-flash-lite"
    assert cfg["_runtime"]["provider_model_fallbacks"][0]["reason"] == "HTTP 404"


def test_generated_subtitle_uses_utf8_bom_for_player_detection(tmp_path, monkeypatch):
    source = tmp_path / "sample.en.ass"
    source.write_text(
        "[Script Info]\nScriptType: v4.00+\n[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,Hello\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        core, "translate_units",
        lambda units, *_args, **_kwargs: {unit.id: "مرحبا" for unit in units},
    )
    output = core.translate_subtitle_file(
        source, "en", "ar", "openrouter", core.default_config(), overwrite=True,
    )
    assert output.read_bytes().startswith(b"\xef\xbb\xbf")
    assert "مرحبا" in output.read_text(encoding="utf-8-sig")


def test_interactive_embedded_image_track_offers_and_runs_ocr(tmp_path, monkeypatch):
    monkeypatch.setattr(core.platform, "system", lambda: "Windows")
    video = tmp_path / "image-subtitle.mkv"
    video.write_bytes(b"fixture")
    cfg = core.default_config()
    answers = iter([
        "1", str(video), "auto", "0", "y", "English", "auto", "n", "n", "y",
        "ar", "7",
    ])
    monkeypatch.setattr(core, "prompt", lambda *_args, **_kwargs: next(answers))
    monkeypatch.setattr(core, "save_config", lambda _cfg: None)
    monkeypatch.setattr(core, "ensure_embedded_dependencies", lambda **_kwargs: None)
    track = SubtitleTrack(2, 0, 2, "hdmv_pgs_subtitle", "eng", "English PGS")
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _video: [track])
    monkeypatch.setattr(core, "choose_provider", lambda _cfg: "free")
    captured = {}

    def fake_translate(video_path, source, target, provider, run_cfg, **kwargs):
        captured.update(
            video=video_path, source=source, target=target,
            provider=provider, cfg=run_cfg, kwargs=kwargs,
        )
        return tmp_path / "image-subtitle.ar.srt"

    monkeypatch.setattr(core, "translate_video_file", fake_translate)
    core.interactive(cfg)
    assert captured["video"] == video
    assert captured["kwargs"]["track_choice"] == "0"
    assert captured["cfg"]["ocr"]["enabled"] is True
    # OCR choices are normalized before they reach the pipeline so UI/menu
    # aliases cannot produce different cache/model identities.
    assert captured["cfg"]["ocr"]["language"] == "en"
    assert captured["cfg"]["ocr"]["keep_intermediate"] is True


def test_auto_source_uses_language_suffix_when_detector_is_unavailable(tmp_path, monkeypatch):
    source = tmp_path / "sample.en.srt"
    source.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nHello world\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "nyx_ai_translator.pipeline.source_language.default_detector",
        lambda: (_ for _ in ()).throw(RuntimeError("detector unavailable")),
    )
    monkeypatch.setattr(
        core, "translate_units",
        lambda units, *_args, **_kwargs: {unit.id: "مرحبا بالعالم" for unit in units},
    )
    trace = {}
    core.translate_subtitle_file(
        source, "auto", "ar", "openrouter", core.default_config(),
        overwrite=True, trace=trace,
    )
    assert trace["language_resolution"]["resolved"] == "en"
    assert trace["language_resolution"]["method"] == "metadata"
