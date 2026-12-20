import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.pipeline.qa import evaluate_multilingual_qa


def qa(source, output, **kwargs):
    stamp = "1\n00:00:01,000 --> 00:00:04,000\n"
    doc = core.parse_subtitle_text(stamp + source + "\n", ".srt")
    return evaluate_multilingual_qa(doc, stamp + output + "\n", source_language="en", target_language="ar", **kwargs)


@pytest.mark.parametrize("source,output", [
    ("Hey, you!", "أنت، hey!"), ("Look outside.", "انظر outside."), ("Run now!", "هيا run!")
])
def test_advisory_source_copies(source, output):
    result = qa(source, output)
    assert result.likely_source_leftover_ids == ("1",)
    if "outside" not in source:  # Four or more lowercase letters already trigger the separate script check.
        assert not result.unexpected_script_ids
    assert not qa(source, output, mixed_source=True).likely_source_leftover_ids


@pytest.mark.parametrize("text", ["Bam!", "Hup."])
def test_whole_cue_warning_remains_separate(text):
    result = qa(text, text)
    assert result.copy_through_ids == ("1",) and not result.likely_source_leftover_ids


@pytest.mark.parametrize("token", ["S", "E-", "GPS", "iPhone", "USB-C", "AX-pro", "Maya", "site.org",
                                    "someone@example.org", "https://example.org/path"])
def test_identifiers_and_names(token):
    assert not qa(f"See {token}.", f"انظر إلى {token}.").likely_source_leftover_ids


@pytest.mark.parametrize("quality,reviewer", [("fast", ""), ("balanced", "openrouter")])
def test_warning_neither_retries_nor_edits(tmp_path, monkeypatch, quality, reviewer):
    calls = []
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(api_key="fixture", model="openai/gpt-6-luna")
    cfg["general"].update(add_translator_note=False, fallback_providers=[], translation_memory="",
                          review_provider=reviewer, reviewer_consent=True, default_quality=quality)

    def send(url, payload, **kwargs):
        calls.append(payload)
        return {"choices": [{"message": {"content": json.dumps({"1": "أنت، hey!"})}}]}

    monkeypatch.setattr(core, "json_http", send)
    src = tmp_path / "sample.en.srt"
    src.write_text("1\n00:00:01,000 --> 00:00:04,000\nHey, you!\n", encoding="utf8")
    trace = {}
    output = core.translate_subtitle_file(src, "en", "ar", "openrouter", cfg, trace=trace)
    assert len(calls) == 1 and "أنت، hey!" in output.read_text(encoding="utf-8-sig")
    assert list(trace["multilingual_qa"]["likely_source_leftover_ids"]) == ["1"]


def test_url_schemes_without_parser_protection():
    from nyx_ai_translator.pipeline.qa import _copied_word_in_arabic
    for uri in ("https://example.org/path", "ftp://files.org/", "mailto:user@example.org"):
        assert not _copied_word_in_arabic(f"See {uri}", f"انظر إلى {uri}")
