"""Phase 23 Gate 2: F7 marker without credit, F8 script repair, F9/F12 review severity,
F10 context on by default, F11 Arabic addressee-number rule."""

import json
import re

from nyx_ai_translator import core
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.gui.jobs import _effective_context_memory
from nyx_ai_translator.models import TranslationUnit, ValidationResult
from nyx_ai_translator.pipeline.profiles import ARABIC_MEDIA_PROFILE
from nyx_ai_translator.pipeline.qa import (
    NYX_TRANSLATION_METADATA, add_translator_note_to_output, restore_tags, unit_review_severity,
)
from nyx_ai_translator.pipeline.quality import quality_settings
from nyx_ai_translator.reports.review_server import ReviewSession

TIMES = ["00:00:01,000 --> 00:00:03,000", "00:00:04,000 --> 00:00:06,000", "00:00:07,000 --> 00:00:09,000"]
ENGLISH = ["The whole team was assembled.", "So you're the little detectives.", "Sonoko, what did you tell her?"]


def _srt(lines):
    return "\n\n".join(f"{i}\n{t}\n{line}" for i, (t, line) in enumerate(zip(TIMES, lines), 1)) + "\n"


def _fake_openrouter(monkeypatch, reply):
    """Patch the HTTP layer; ``reply(items, system_prompt)`` returns {id: text}."""
    captured = []

    def fake(url, payload, **_kw):
        captured.append(payload)
        user = payload["messages"][-1]["content"]
        items = json.loads(user.rsplit("Translate all subtitle text:\n", 1)[1])
        out = reply(items, payload["messages"][0]["content"])
        return {"choices": [{"message": {"content": json.dumps(out, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}

    monkeypatch.setattr(core, "json_http", fake)
    return captured


def _cfg(**general):
    c = core.default_config()
    c["general"].update(add_translator_note=False, fallback_providers=[], translation_memory="",
                        review_provider="", rolling_summary=False, term_proposals=False, **general)
    c["providers"]["openrouter"]["api_key"] = "test-key"
    return c


ARABIC = {"The whole team was assembled.": "اجتمع الفريق بأكمله.",
          "So you're the little detectives.": "إذن أنتنّ المحققات الصغيرات.",
          "Sonoko, what did you tell her?": "سونوكو، ماذا أخبرتِها؟"}


# F7 ---------------------------------------------------------------------------

def test_marker_only_in_formats_that_support_metadata():
    for fmt, text in (("srt", _srt(["أ", "ب", "ج"])),
                      ("ass", "[Script Info]\nTitle: x\n\n[Events]\nFormat: Layer, Start, End, Style, Name, "
                              "MarginL, MarginR, MarginV, Effect, Text\n"
                              "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,أ\n")):
        out = add_translator_note_to_output(text, fmt, visible=False)
        assert (NYX_TRANSLATION_METADATA in out) == (fmt == "ass")
        assert core.DEFAULT_TRANSLATOR_NOTE not in out and "nyx-translator-credit" not in out
        assert "Translated By Nyx" not in out
        assert add_translator_note_to_output(out, fmt, visible=False) == out  # idempotent


def test_credit_off_output_is_recognised_as_nyx_output(tmp_path, monkeypatch):
    _fake_openrouter(monkeypatch, lambda items, _s: {str(i["id"]): ARABIC[i["text"]] for i in items})
    source = tmp_path / "Episode.en.srt"
    source.write_text(_srt(ENGLISH), encoding="utf-8")
    out = core.translate_subtitle_file(source, "en", "ar", "openrouter", _cfg(), resume=False)
    text = out.read_text(encoding="utf-8-sig")
    assert NYX_TRANSLATION_METADATA not in text and core.DEFAULT_TRANSLATOR_NOTE not in text
    assert "Translated By Nyx" not in text
    doc = core.parse_subtitle_text(text, ".srt")
    assert len(doc.units) == 3
    assert core.subtitle_preflight(text, doc).warnings == ()
    (tmp_path / "Episode.ara.srt").write_text(_srt(["x", "y", "z"]), encoding="utf-8")
    assert core.existing_translation_for(source, "ar", ".srt") == out


# F8 ---------------------------------------------------------------------------

def test_balanced_repairs_script_leakage_for_a_prompt_model(tmp_path, monkeypatch):
    def reply(items, system):
        if "Target-script repair" in system or "target_script_leakage" in json.dumps(items):
            return {str(i["id"]): ARABIC[i["text"]] for i in items}
        return {str(i["id"]): ARABIC[i["text"]].replace("سونوكو", "سونoko") for i in items}

    captured = _fake_openrouter(monkeypatch, reply)
    source = tmp_path / "Episode.en.srt"
    source.write_text(_srt(ENGLISH), encoding="utf-8")
    out = core.translate_subtitle_file(source, "en", "ar", "openrouter", _cfg(default_quality="balanced"),
                                       resume=False)
    assert "سونoko" not in out.read_text(encoding="utf-8-sig")
    assert len(captured) >= 2  # the first answer, then a targeted repair


# F9 / F12 ---------------------------------------------------------------------

def test_review_table_flags_leakage_without_a_review_csv(tmp_path):
    source = tmp_path / "Episode.en.srt"
    source.write_text(_srt(ENGLISH), encoding="utf-8")
    target = tmp_path / "Episode.ar.srt"
    target.write_text(_srt([ARABIC[ENGLISH[0]], ARABIC[ENGLISH[1]], "سونoko، ماذا أخبرتِها؟"]), encoding="utf-8")
    rows = {r["id"]: r for r in ReviewSession(source, target).rows}
    assert rows["3"]["severity"] == "warning" and "script leakage" in rows["3"]["warnings"]
    assert rows["1"]["severity"] == rows["2"]["severity"] == "ok"


def test_cue_markup_is_not_counted_as_untranslated_text():
    tags = {"<INLINE_TAG_1>": '<font face="Trebuchet MS" size="24">', "<INLINE_TAG_2>": "</font>"}
    unit = TranslationUnit("1", "<INLINE_TAG_1>Your reputation precedes you.<INLINE_TAG_2>",
                           '<font face="Trebuchet MS" size="24">Your reputation precedes you.</font>', tags=tags)
    ok = restore_tags("<INLINE_TAG_1>سمعتكنّ تسبقكنّ.<INLINE_TAG_2>", tags)
    bad = restore_tags("<INLINE_TAG_1>سمعتكنّ precedes you.<INLINE_TAG_2>", tags)
    assert unit_review_severity(unit, ok, ValidationResult(ok=True), "ar", source_language="en")[0] == "ok"
    assert unit_review_severity(unit, bad, ValidationResult(ok=True), "ar", source_language="en")[0] == "warning"


# F10 --------------------------------------------------------------------------

def test_balanced_sends_surrounding_cues_to_prompt_models(tmp_path, monkeypatch):
    captured = _fake_openrouter(monkeypatch, lambda items, _s: {str(i["id"]): ARABIC[i["text"]] for i in items})
    source = tmp_path / "Episode.en.srt"
    source.write_text(_srt(ENGLISH), encoding="utf-8")
    cfg = _cfg(default_quality="balanced", batch_token_budget=1)  # one cue per request
    cfg["_runtime"] = {"explicit_quality_controls": ["batch_token_budget"]}  # context left to the preset
    core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, resume=False)
    assert quality_settings("balanced").context_memory == "smart"
    second = next(p["messages"][-1]["content"] for p in captured
                  if "So you're the little detectives." in p["messages"][-1]["content"].rsplit("Translate all", 1)[1])
    assert "The whole team was assembled." in second.rsplit("Translate all", 1)[0]


def test_context_stays_off_where_no_prompt_carries_it():
    assert _effective_context_memory("free", "smart") == "none"
    assert _effective_context_memory("google_cloud", "smart") == "none"
    assert _effective_context_memory("deepl", "smart") == "none"
    assert _effective_context_memory("deepl", "nearby") == "nearby"
    assert _effective_context_memory("openrouter", "smart") == "smart"
    assert _effective_context_memory("agent:claude", "smart") == "smart"
    assert GuiJobSpec.from_mapping({"input_path": "x.srt"}).context_memory == "smart"


# F11 --------------------------------------------------------------------------

def test_arabic_rule_limits_the_dual_to_two_clear_listeners():
    rules = " ".join(ARABIC_MEDIA_PROFILE.prompt_rules)
    assert re.search(r"dual only when exactly two listeners", rules)
    assert "group" in rules and "plural" in rules
