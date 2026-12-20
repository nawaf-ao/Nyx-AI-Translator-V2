"""Phase 24 Gate 9: cache-friendly prompts and cached-token logging, estimate vs actual, formality and
language profiles, optional .nfo context, and QA warnings that stay dismissed."""

from __future__ import annotations

import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import ProviderUsage, TranslationUnit
from nyx_ai_translator.pipeline.dismissed import load_dismissed
from nyx_ai_translator.pipeline.nfo import find_nfo, nfo_context
from nyx_ai_translator.pipeline.profiles import formality_rule, resolve_target_profile
from nyx_ai_translator.providers.protocol import translation_prompt
from nyx_ai_translator.reports.review_server import ReviewSession

SRT = ("1\n00:00:01,000 --> 00:00:03,000\nWait for me.\n\n"
       "2\n00:00:04,000 --> 00:00:06,000\nThe train leaves at six.\n")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    return tmp_path


def _cfg(**general):
    cfg = core.default_config()
    cfg["general"].update(add_translator_note=False, fallback_providers=[], translation_memory="", review_provider="",
                          default_quality="fast", **general)
    cfg["providers"]["openrouter"]["api_key"] = "test-key"
    return cfg


def _fake(monkeypatch, texts, seen=None, usage=None):
    def fake(url, payload, **_kw):
        if seen is not None:
            seen.append(payload)
        items = json.loads(payload["messages"][-1]["content"].rsplit("Translate all subtitle text:\n", 1)[1])
        out = [{"id": i["id"], "text": texts.get(i["text"], "نص")} for i in items]
        return {"choices": [{"message": {"content": json.dumps(out, ensure_ascii=False)}}],
                "usage": usage or {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120, "cost": 0.0002,
                                   "prompt_tokens_details": {"cached_tokens": 64}}}
    monkeypatch.setattr(core, "json_http", fake)


# ---- caching ---------------------------------------------------------------------------------------------
def test_cached_tokens_are_logged_from_openrouter_and_gemini_shapes():
    usage = ProviderUsage()
    usage.record("openrouter", "m", 0.1, {"usage": {"prompt_tokens": 100, "prompt_tokens_details": {"cached_tokens": 60}}})
    usage.record("gemini", "g", 0.1, {"usage": {"prompt_tokens": 50, "cached_tokens": 10}})
    usage.record("openrouter", "m", 0.1, {"usage": {"prompt_tokens": 10}})
    assert usage.cached_tokens == 70 and usage.as_dict()["cached_tokens"] == 70
    other = ProviderUsage()
    other.merge(usage)
    assert other.cached_tokens == 70


def test_run_stable_text_comes_before_batch_lines():
    units = [TranslationUnit("1", "Hi.", "Hi.", tags={"__speaker__": "RAN"})]
    system = translation_prompt(units, "en", "ar")[0]["content"]
    assert system.index("Target-language profile: arabic-media") < system.index("The speaker field identifies")
    plain = translation_prompt([TranslationUnit("1", "Hi.", "Hi.")], "en", "ar")[0]["content"]
    assert system.startswith(plain)  # the shared prefix is identical; batch lines only extend it


def test_anthropic_models_get_a_cache_breakpoint_others_do_not(home, monkeypatch):
    for model, marked in (("anthropic/claude-haiku-5.5", True), ("openai/gpt-6-luna", False)):
        seen: list[dict] = []
        _fake(monkeypatch, {}, seen)
        source = home / f"{marked}.en.srt"
        source.write_text(SRT, encoding="utf-8")
        cfg = _cfg()
        cfg["providers"]["openrouter"]["model"] = model
        core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, resume=False)
        content = seen[0]["messages"][0]["content"]
        assert isinstance(content, list) is marked
        if marked:
            assert content[0]["cache_control"] == {"type": "ephemeral"} and "subtitle translator" in content[0]["text"]


def test_estimate_vs_actual_is_reported(home, monkeypatch):
    _fake(monkeypatch, {})
    source = home / "e.en.srt"
    source.write_text(SRT, encoding="utf-8")
    trace: dict = {}
    lines: list[str] = []
    core.translate_subtitle_file(source, "en", "ar", "openrouter", _cfg(), resume=False, trace=trace,
                                 progress=lines.append)
    compare = trace["estimate_vs_actual"]
    assert compare["estimate_basis"] == trace["estimate"]["estimate_basis"] == "fixed-rule"
    assert core.estimate_actual_comparison(trace["estimate"], {})["estimate_basis"] == "fixed-rule"
    assert any("fixed-rule" in line for line in lines)
    assert compare["estimated"]["requests"] >= 1 and compare["actual"]["requests"] >= 1
    assert compare["actual"]["cached_input_tokens"] == 64 * compare["actual"]["requests"]
    assert any(line.startswith("Estimate vs actual: requests") and "cached" in line for line in lines)


def test_no_estimate_comparison_when_the_route_reports_no_tokens(home, monkeypatch):
    # Gate 10 retry01: agent/Free routes showed "input tokens 2319 -> 0"; nothing to compare is not shown.
    _fake(monkeypatch, {}, usage={"cost": 0.0})
    source = home / "n.en.srt"
    source.write_text(SRT, encoding="utf-8")
    trace: dict = {}
    lines: list[str] = []
    core.translate_subtitle_file(source, "en", "ar", "openrouter", _cfg(), resume=False, trace=trace,
                                 progress=lines.append)
    assert "estimate_vs_actual" not in trace and not any(line.startswith("Estimate vs actual") for line in lines)


# ---- formality and language profiles -----------------------------------------------------------------------
def test_german_formality_follows_the_setting():
    units = [TranslationUnit("1", "Can you help me?", "Can you help me?")]
    profile = resolve_target_profile("auto", "de")
    assert profile.name == "german-media"
    base = translation_prompt(units, "en", "de", target_profile=profile)[0]["content"]
    assert "Formality:" not in base and "du or Sie" in base
    from dataclasses import replace
    more = translation_prompt(units, "en", "de", target_profile=replace(profile, formality="more"))[0]["content"]
    less = translation_prompt(units, "en", "de", target_profile=replace(profile, formality="less"))[0]["content"]
    assert "formal address (Sie)" in more and "informal address (du)" in less


def test_formality_soft_fallback_and_validation():
    assert "polite forms" in formality_rule("ja", "more")
    assert "relaxed, casual register" in formality_rule("ar", "less")
    assert formality_rule("ar", "default") == ""
    with pytest.raises(ValueError):
        formality_rule("de", "very")
    with pytest.raises(ValueError):
        core.active_target_profile({"general": {"formality": "polite"}}, "de")


def test_arabic_prompt_is_unchanged_by_default_formality():
    units = [TranslationUnit("1", "Wait for me.", "Wait for me.")]
    default = translation_prompt(units, "en", "ar", target_profile=core.active_target_profile({"general": {}}, "ar"))
    explicit = translation_prompt(units, "en", "ar", target_profile=core.active_target_profile(
        {"general": {"formality": "default"}}, "ar"))
    assert default == explicit and "Formality" not in default[0]["content"]


@pytest.mark.parametrize("code,name", [("fr", "french-media"), ("es", "spanish-media"), ("ru", "russian-media"),
                                       ("he", "hebrew-media"), ("ja", "universal")])
def test_each_language_gets_its_profile(code, name):
    assert resolve_target_profile("auto", code).name == name


# ---- .nfo ---------------------------------------------------------------------------------------------------
NFO = ("<?xml version='1.0' encoding='UTF-8'?><episodedetails><title>The Last Train</title>"
       "<showtitle>Detective Show</showtitle><genre>Mystery</genre><genre>Anime</genre>"
       "<plot>A detective boy solves a murder on a night train.</plot></episodedetails>")


def test_nfo_is_found_and_parsed_safely(tmp_path):
    media = tmp_path / "Show - S01E01.en.srt"
    media.write_text(SRT, encoding="utf-8")
    assert find_nfo(media) is None
    (tmp_path / "Show - S01E01.nfo").write_text(NFO, encoding="utf-8")
    text, fields = nfo_context(find_nfo(media))
    assert fields == ("show", "title", "genre", "plot") and "Genre: Mystery, Anime" in text
    bomb = tmp_path / "bad.nfo"
    bomb.write_text("<!DOCTYPE x [<!ENTITY a 'b'>]><movie><title>&a;</title></movie>", encoding="utf-8")
    assert nfo_context(bomb) is None
    junk = tmp_path / "junk.nfo"
    junk.write_text("https://www.imdb.com/title/tt0000000/", encoding="utf-8")
    assert nfo_context(junk) is None


def test_nfo_context_is_opt_in_and_listed_in_the_privacy_receipt(home, monkeypatch):
    source = home / "Show - S01E01.en.srt"
    source.write_text(SRT, encoding="utf-8")
    (home / "Show - S01E01.nfo").write_text(NFO, encoding="utf-8")
    seen: list[dict] = []
    _fake(monkeypatch, {}, seen)
    trace: dict = {}
    core.translate_subtitle_file(source, "en", "ar", "openrouter", _cfg(), resume=False, trace=trace)
    assert "night train" not in json.dumps(seen, ensure_ascii=False) and "nfo_context" not in trace
    seen.clear()
    trace = {}
    core.translate_subtitle_file(source, "en", "ar", "openrouter", _cfg(nfo_context=True), resume=False, trace=trace,
                                 overwrite=True)
    assert "night train" in json.dumps(seen, ensure_ascii=False)
    assert trace["nfo_context"]["fields"] == ["show", "title", "genre", "plot"]
    assert list(trace["privacy_receipt"]["media_metadata_fields"]) == ["show", "title", "genre", "plot"]


# ---- dismissed warnings --------------------------------------------------------------------------------------
def test_a_dismissed_warning_does_not_return_after_a_rerun(home, monkeypatch):
    texts = {"Wait for me.": "انتظرني...", "The train leaves at six.": "يغادر القطار في السادسة."}
    _fake(monkeypatch, texts)
    source = home / "e.en.srt"
    source.write_text(SRT, encoding="utf-8")
    csv_path = home / "e.review.csv"
    cfg = _cfg(style_profile="netflix-arabic")
    trace: dict = {}
    out = core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, resume=False, trace=trace,
                                       review_csv=csv_path)
    codes = [i["code"] for i in trace["professional_qa"]["issues"] if i["cue_id"] == "1"]
    assert "style-ellipsis" in codes
    session = ReviewSession(source, out, review_csv=csv_path)
    row = next(r for r in session.rows if r["id"] == "1")
    assert "style-ellipsis" in row["warnings"]
    data = session.dismiss_warnings("1")
    row = next(r for r in data["rows"] if r["id"] == "1")
    assert row["warnings"] == "" and row["severity"] == "ok"
    stored = (home / "config" / "dismissed-warnings-v2.sqlite").read_bytes()
    assert b"Wait" not in stored and b"ellipsis" not in stored and len(load_dismissed()) >= 1  # hashes only

    trace = {}
    core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, resume=False, trace=trace,
                                 review_csv=home / "retry.csv", overwrite=True)
    assert not [i for i in trace["professional_qa"]["issues"] if i["cue_id"] == "1" and i["code"] == "style-ellipsis"]
    assert trace["dismissed_warnings_hidden"] >= 1

    csv_path = home / "changed.csv"
    texts["Wait for me."] = "انتظر هنا..."
    trace = {}
    changed = core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, resume=False,
                                          trace=trace, review_csv=csv_path, overwrite=True)
    assert any(i["code"] == "style-ellipsis" for i in trace["professional_qa"]["issues"])
    assert "style-ellipsis" in ReviewSession(source, changed, review_csv=csv_path).rows[0]["warnings"]

    # Gate 10 retry02: a warning whose own text contains "; " (the review table splits on it) stays dismissed too
    numbers = home / "num.en.srt"
    numbers.write_text("1\n00:00:01,000 --> 00:00:03,000\nWait 20 minutes.\n", encoding="utf-8")
    texts["Wait 20 minutes."] = "انتظر عشرين دقيقة."
    numbers_csv = home / "num.review.csv"
    trace = {}
    out = core.translate_subtitle_file(numbers, "en", "ar", "openrouter", _cfg(), resume=False, trace=trace,
                                       review_csv=numbers_csv)
    assert [i for i in trace["professional_qa"]["issues"] if i["code"] == "numeric-content-changed"]
    ReviewSession(numbers, out, review_csv=numbers_csv).dismiss_warnings("1")
    trace = {}
    core.translate_subtitle_file(numbers, "en", "ar", "openrouter", _cfg(), resume=False, trace=trace,
                                 review_csv=home / "retry-num.csv", overwrite=True)
    assert not [i for i in trace["professional_qa"]["issues"] if i["code"] == "numeric-content-changed"]

    # a different source line is a new key: its warning is shown
    source.write_text(SRT.replace("Wait for me.", "Wait for us."), encoding="utf-8")
    texts["Wait for us."] = "انتظرنا..."
    trace = {}
    core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, resume=False, trace=trace, overwrite=True)
    assert [i for i in trace["professional_qa"]["issues"] if i["cue_id"] == "1" and i["code"] == "style-ellipsis"]
