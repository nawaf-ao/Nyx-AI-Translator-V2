from types import SimpleNamespace

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.providers.discovery import ProviderModel


def test_openrouter_model_selector_pages_ten_at_a_time(tmp_path, monkeypatch):
    cfg = core.default_config()
    cfg["providers"]["openrouter"]["api_key"] = "secret"
    models = [ProviderModel(f"vendor/model-{index}", f"Model {index}", "openrouter") for index in range(1, 13)]
    monkeypatch.setattr(core.provider_discovery, "discover_models", lambda *_args, **_kwargs: models)
    monkeypatch.setattr(core, "save_config", lambda _cfg: None)
    answers = iter(["n", "2"])
    monkeypatch.setattr(core, "prompt", lambda *_args, **_kwargs: next(answers))
    selected = core.select_provider_model("openrouter", cfg)
    assert selected == "vendor/model-12"
    assert cfg["providers"]["openrouter"]["model"] == "vendor/model-12"


def test_external_sup_runs_ocr_then_normal_translation_pipeline(tmp_path, monkeypatch):
    source_sup = tmp_path / "fixture.en.sup"
    source_sup.write_bytes(b"pgs")
    source_srt = tmp_path / "fixture.ocr.en.srt"
    source_srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    cfg = core.default_config()
    cfg["ocr"].update(enabled=True, language="English")
    fake_result = SimpleNamespace(
        artifacts={"source_srt": source_srt},
        as_dict=lambda: {"cue_count": 1, "cues": [{"image_path": "private.png"}],
                         "artifacts": {"source_srt": str(source_srt)}},
    )
    def fake_ocr(source, base, *args, **kwargs):
        working = base.with_name("fixture.en.ocr.en.srt")
        core.ownership.write_output(working, source_srt.read_bytes())
        fake_result.artifacts["source_srt"] = working
        return fake_result

    monkeypatch.setattr("nyx_ai_translator.ocr.pipeline.run_native_pgs_ocr", fake_ocr)
    captured = {}

    def fake_translate(path, source, target, provider, run_cfg, **kwargs):
        captured.update(path=path, source=source, target=target, provider=provider, cfg=run_cfg, kwargs=kwargs)
        return tmp_path / "fixture.ar.srt"

    monkeypatch.setattr(core, "translate_subtitle_file", fake_translate)
    trace = {}
    output = core.translate_external_image_subtitle(
        source_sup, "auto", "ar", "free", cfg, trace=trace,
    )
    assert output.name == "fixture.ar.srt"
    assert captured["path"].parent != tmp_path and captured["source"] == "en"
    assert not captured["path"].exists()
    assert captured["kwargs"]["output_base"] == source_sup
    assert trace["input_type"] == "external-image-subtitle"
    assert "image_path" not in trace["ocr"]["cues"][0]


def test_interactive_menu_has_external_image_subtitle_route(tmp_path, monkeypatch):
    source_sup = tmp_path / "fixture.en.sup"
    source_sup.write_bytes(b"pgs")
    cfg = core.default_config()
    answers = iter([
        "3", str(source_sup), "y", "English", "auto", "n", "n", "y",
        "auto", "ar", "7",
    ])
    monkeypatch.setattr(core, "prompt", lambda *_args, **_kwargs: next(answers))
    monkeypatch.setattr(core, "save_config", lambda _cfg: None)
    monkeypatch.setattr(core, "choose_provider", lambda _cfg: "free")
    captured = {}

    def fake_translate(path, source, target, provider, run_cfg, **kwargs):
        captured.update(path=path, source=source, target=target, provider=provider, cfg=run_cfg, kwargs=kwargs)
        return tmp_path / "fixture.ar.srt"

    monkeypatch.setattr(core, "translate_external_image_subtitle", fake_translate)
    core.interactive(cfg)
    assert captured["path"] == source_sup
    assert captured["provider"] == "free"
    assert captured["cfg"]["ocr"]["enabled"] is True


def test_provider_menu_readiness_labels_do_not_claim_missing_credentials_are_configured(monkeypatch):
    cfg = core.default_config()
    cfg["providers"]["openai"]["api_key"] = ""
    cfg["providers"]["azure"].update(api_key="", endpoint="", region="")
    cfg["providers"]["custom_openai"].update(base_url="", model="")
    assert core.provider_setup_status("google_free", cfg) == "no key required"
    assert core.provider_setup_status("openai", cfg) == "needs API key"
    assert core.provider_setup_status("azure", cfg) == "needs key/endpoint/region"
    assert core.provider_setup_status("custom_openai", cfg) == "needs server/model"
    assert core.provider_setup_status("ollama", cfg) == "disabled"
    assert core.provider_setup_status("libretranslate", cfg) == "disabled"
    cfg["providers"]["argos"].update(enabled=True, base_url="")
    monkeypatch.setattr(core.importlib.util, "find_spec", lambda _name: None)
    assert core.provider_setup_status("argos", cfg) == "needs Argos package/server"
    cfg["providers"]["argos"]["base_url"] = "http://localhost:5001"
    assert core.provider_setup_status("argos", cfg) == "local/offline"


def test_provider_back_cancels_instead_of_silently_using_default(monkeypatch):
    cfg = core.default_config()
    monkeypatch.setattr(core, "prompt", lambda *_args, **_kwargs: "5")
    assert core.choose_provider(cfg) is None


def test_cli_secret_prompt_never_displays_stored_key(monkeypatch):
    prompts = []
    monkeypatch.setattr(core.getpass, "getpass", lambda message: prompts.append(message) or "")

    assert core.prompt_secret("OpenAI API key", "stored-super-secret") == "stored-super-secret"
    assert prompts == ["OpenAI API key [press Enter to keep stored value]: "]
    assert "stored-super-secret" not in prompts[0]


def test_cli_ocr_configuration_rejects_unknown_auto_language_before_download(monkeypatch):
    answers = iter(["y", "auto"])
    monkeypatch.setattr(core, "prompt", lambda *_args, **_kwargs: next(answers))
    monkeypatch.setattr(core, "save_config", lambda _cfg: None)

    with pytest.raises(ValueError, match="OCR language is unknown"):
        core.configure_ocr(core.default_config(), detected_language="und", selected_image_track=True)


def test_quality_mode_can_be_changed_from_settings_helper(monkeypatch):
    cfg = core.default_config()
    monkeypatch.setattr(core, "prompt", lambda *_args, **_kwargs: "3")
    monkeypatch.setattr(core, "save_config", lambda _cfg: None)
    core.configure_quality_mode(cfg)
    assert cfg["general"]["default_quality"] == "refined"
