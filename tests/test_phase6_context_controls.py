import json

import pytest

from nyx_ai_translator import core as nyx
from nyx_ai_translator.pipeline.context import (
    context_state_from_config,
    load_context_file,
    load_glossary,
)


def test_context_and_glossary_files_build_report_safe_state(tmp_path):
    context_file = tmp_path / "context.md"
    context_file.write_text("A legal drama set during a storm.", encoding="utf-8")
    glossary_file = tmp_path / "glossary.json"
    glossary_file.write_text(json.dumps({"medical kit": "حقيبة الإسعافات الأولية"}, ensure_ascii=False), encoding="utf-8")
    cfg = nyx.default_config()
    cfg["general"].update({
        "context": "Maya is a woman.", "context_file": str(context_file),
        "glossary": str(glossary_file), "show_name": "Storm Road",
        "translation_style": "formal", "context_token_budget": 900,
    })

    state = context_state_from_config(cfg)
    assert state is not None
    block = state.build_context_block()
    summary = state.report_summary()

    assert "Maya is a woman" in block
    assert "legal drama" in block
    assert "medical kit = حقيبة الإسعافات الأولية" in block
    assert "Requested translation style: formal" in block
    assert summary["glossary_terms"] == 1
    assert summary["user_context_characters"] > 20
    assert "Maya is a woman" not in json.dumps(summary)
    assert len(summary["fingerprint"]) == 64


def test_glossary_accepts_empty_approval_list_but_rejects_blank_terms(tmp_path):
    bad_list = tmp_path / "list.json"
    bad_list.write_text("[]", encoding="utf-8")
    blank = tmp_path / "blank.json"
    blank.write_text('{"": "value"}', encoding="utf-8")

    assert load_glossary(bad_list) == {}
    with pytest.raises(ValueError, match="non-empty"):
        load_glossary(blank)


def test_context_file_missing_is_actionable(tmp_path):
    with pytest.raises(ValueError, match="Context file not found"):
        load_context_file(tmp_path / "missing.md")


def test_context_fingerprint_changes_with_glossary_or_style(tmp_path):
    glossary = tmp_path / "glossary.json"
    glossary.write_text('{"Maya": "مايا"}', encoding="utf-8")
    cfg = nyx.default_config()
    cfg["general"]["glossary"] = str(glossary)
    first = context_state_from_config(cfg)
    cfg["general"]["translation_style"] = "formal"
    second = context_state_from_config(cfg)

    assert first and second and first.fingerprint() != second.fingerprint()


def test_cli_exposes_context_glossary_style_and_profile(tmp_path, monkeypatch):
    subtitle = tmp_path / "input.srt"
    subtitle.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    context_file = tmp_path / "context.md"
    context_file.write_text("Drama", encoding="utf-8")
    glossary = tmp_path / "glossary.json"
    glossary.write_text('{"Hello": "مرحبًا"}', encoding="utf-8")
    captured = {}

    def fake_translate(path, source, target, provider, cfg, **kwargs):
        captured.update(cfg["general"])
        output = tmp_path / "output.srt"
        output.write_text("ok", encoding="utf-8")
        return output

    monkeypatch.setattr(nyx, "translate_input_file", fake_translate)
    result = nyx.main([
        "--subtitle", str(subtitle), "--to", "ar", "--provider", "free",
        "--context", "Maya is a woman", "--context-file", str(context_file),
        "--glossary", str(glossary), "--show-name", "Storm Road",
        "--translation-style", "formal", "--target-profile", "arabic-media",
        "--context-token-budget", "900",
    ])

    assert result == 0
    assert captured["context"] == "Maya is a woman"
    assert captured["context_file"] == str(context_file)
    assert captured["glossary"] == str(glossary)
    assert captured["show_name"] == "Storm Road"
    assert captured["translation_style"] == "formal"
    assert captured["target_profile"] == "arabic-media"
    assert captured["context_token_budget"] == 900


def test_checkpoint_context_fingerprint_prevents_unsafe_resume(tmp_path):
    source = tmp_path / "input.srt"
    source.write_text("subtitle", encoding="utf-8")
    checkpoint = tmp_path / "state.json"
    nyx.save_checkpoint(
        checkpoint, source, "en", "ar", "openrouter", "model", {"1": "مرحبا"},
        context_fingerprint="first",
    )

    assert nyx.compatible_checkpoint(
        checkpoint, source, "en", "ar", "openrouter", context_fingerprint="first",
    )
    assert not nyx.compatible_checkpoint(
        checkpoint, source, "en", "ar", "openrouter", context_fingerprint="changed",
    )
