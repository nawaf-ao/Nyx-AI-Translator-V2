"""Phase 28 part 2: names are written by the model in parentheses; no private markers to decode.

Offline only (0 tokens). The leaked lines are the real E07-E11 Arabic sidecar lines from Phase 28.
"""
import json
from pathlib import Path

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.pipeline.memory import MemoryEntry, TranslationMemory
from nyx_ai_translator.pipeline.output_guards import (
    LEFTOVER_MARK, SOFT_ISSUES, UNBALANCED_BRACKETS, cue_issues, leftover_marker, unbalanced_brackets,
)
from nyx_ai_translator.pipeline.qa import validate_output
from nyx_ai_translator.subtitles import parse_subtitle_text

LEAKED = json.loads((Path(__file__).parent / "fixtures" / "phase28b_leaked_name_markers.json").read_text(encoding="utf-8"))


def _cfg(**general):
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(api_key="fixture", model="openai/gpt-6-luna")
    cfg["general"].update(add_translator_note=False, fallback_providers=[], translation_memory="",
                          review_provider="", default_quality="fast")
    cfg["general"].update(general)
    return cfg


def _fake(answers, seen):
    """answers: id -> text, or id -> list of texts (one per time that id is asked)."""
    asked: dict[str, int] = {}

    def send(url, payload, **_kw):
        seen.append(payload)
        units = json.loads(payload["messages"][-1]["content"].rsplit("Translate all subtitle text:\n", 1)[1])
        reply = {}
        for u in units:
            i = str(u["id"])
            value = answers[i]
            if isinstance(value, list):
                value = value[min(asked.get(i, 0), len(value) - 1)]
            asked[i] = asked.get(i, 0) + 1
            reply[i] = value
        return {"choices": [{"message": {"content": json.dumps(reply, ensure_ascii=False)}}], "usage": {"cost": 0.0}}
    send.asked = asked
    return send


def _srt(tmp_path, *lines):
    path = tmp_path / "ep.en.srt"
    path.write_text("".join(f"{n}\n00:00:0{n},000 --> 00:00:0{n},900\n{text}\n\n" for n, text in enumerate(lines, 1)),
                    encoding="utf-8")
    return path


# ---- the default instruction ------------------------------------------------------------------------

@pytest.mark.parametrize("lang", ["ar", "de", "fr", "ja", "es"])
def test_factory_default_asks_for_parentheses_in_every_language(lang):
    cfg = _cfg()
    assert cfg["general"]["character_name_style"] == "auto"
    system = core.translation_prompt([core.TranslationUnit("1", "Meet Maya.", "Meet Maya.")], "en", lang,
                                     target_profile=core.active_target_profile(cfg, lang))[0]["content"]
    assert "parentheses (…)" in system and "name or nickname" in system
    assert "⟦" not in system and "⟧" not in system


def test_default_run_sends_parentheses_rule_and_keeps_the_reply_as_written(tmp_path, monkeypatch):
    seen: list = []
    monkeypatch.setattr(core, "json_http", _fake({"1": "أين ذهب (كراي)؟", "2": "يا (ليز)، انتظري!"}, seen))
    out = core.translate_subtitle_file(_srt(tmp_path, "Where did Krai go?", "Liz, wait!"), "en", "ar",
                                       "openrouter", _cfg(), resume=False)
    assert "parentheses (…)" in seen[0]["messages"][0]["content"]
    texts = [u.text.strip("‫‬") for u in parse_subtitle_text(out.read_text(encoding="utf-8-sig"), ".srt").units]
    assert texts == ["أين ذهب (كراي)؟", "يا (ليز)، انتظري!"]


# ---- leftover markers: always caught ----------------------------------------------------------------

def test_every_real_leaked_line_from_e07_to_e11_is_caught():
    assert len(LEAKED) == 52
    for row in LEAKED:
        assert leftover_marker("Some English source line.", row["text"]), row
        assert LEFTOVER_MARK in cue_issues("Some English source line.", row["text"], "ar"), row


def test_a_marker_that_was_in_the_source_is_not_a_leak():
    assert not leftover_marker("Press ⟦A⟧ to start", "اضغط ⟦A⟧ للبدء")


def test_final_qa_reports_leaked_markers_as_an_error():
    source = "1\n00:00:01,000 --> 00:00:02,000\nWhere is Krai?\n\n2\n00:00:03,000 --> 00:00:04,000\nLiz!\n"
    output = "1\n00:00:01,000 --> 00:00:02,000\nأين ⟦كراي⟧؟\n\n2\n00:00:03,000 --> 00:00:04,000\n(ليز)!\n"
    qa = validate_output(parse_subtitle_text(source, ".srt"), output, "ar")
    assert any("leftover internal marker" in e for e in qa.errors), qa.errors
    clean = output.replace("⟦كراي⟧", "(كراي)")
    qa = validate_output(parse_subtitle_text(source, ".srt"), clean, "ar")
    assert not any("leftover internal marker" in e for e in qa.errors)


def test_a_leaked_marker_twice_is_never_saved(tmp_path, monkeypatch):
    seen: list = []
    fake = _fake({"1": ["⟦كراي⟧!", "⟦ن⟧كراي⟦/ن⟧!"], "2": "(ليز)، انتظري!"}, seen)
    monkeypatch.setattr(core, "json_http", fake)
    out = core.translate_subtitle_file(_srt(tmp_path, "Krai!", "Liz, wait!"), "en", "ar", "openrouter", _cfg(),
                                       resume=False)
    assert fake.asked["1"] == 2
    text = out.read_text(encoding="utf-8-sig")
    assert "⟦" not in text and "Krai!" in text  # kept as the source line and reported for review


def test_saved_translation_with_a_leaked_marker_is_not_reused(tmp_path, monkeypatch):
    seen: list = []
    monkeypatch.setattr(core, "json_http", _fake({"1": "(كراي)!"}, seen))
    leaked = MemoryEntry(1, "Krai!", "⟦كراي⟧!", "en", "ar", "x", "approved", 3)
    monkeypatch.setattr(TranslationMemory, "lookup", lambda self, *a, **k: leaked)
    out = core.translate_subtitle_file(_srt(tmp_path, "Krai!"), "en", "ar", "openrouter",
                                       _cfg(translation_memory=str(tmp_path / "tm.sqlite")), resume=False)
    assert seen, "the line must be translated again instead of reused"
    assert "(كراي)" in out.read_text(encoding="utf-8-sig") and "⟦" not in out.read_text(encoding="utf-8-sig")


# ---- unbalanced brackets: one retry, then keep the translation --------------------------------------

@pytest.mark.parametrize(("source", "answer", "flag"), [
    ("Where did Krai go?", "أين ذهب (كراي؟", True),
    ("Where did Krai go?", "أين ذهب كراي)؟", True),
    ("Where did Krai go?", "أين ذهب )كراي(؟", True),
    ("Where did Krai go?", "أين ذهب (كراي)؟", False),
    ("Krai and Liz left.", "غادر (كراي) و(ليز).", False),
    ("(sighs) Krai...", "(يتنهد) (كراي)...", False),
    ("(laughing) I knew it", "(يضحك) كنت أعرف", False),
    ("He said (and I quote", "قال (وأنا أقتبس", False),  # the source line itself is open: never flagged
    ("{\\pos(10,20)}Krai!", "{\\pos(10,20)}(كراي)!", False),
    ("Where did Krai go?", "أين ذهب «كراي»؟", False),  # another style is the model's choice, not an error
])
def test_unbalanced_brackets(source, answer, flag):
    assert unbalanced_brackets(source, answer) is flag
    assert (UNBALANCED_BRACKETS in cue_issues(source, answer, "ar")) is flag


def test_unbalanced_brackets_is_the_only_soft_issue():
    assert SOFT_ISSUES == {UNBALANCED_BRACKETS}


def test_unbalanced_brackets_retry_once_then_fixed(tmp_path, monkeypatch):
    seen: list = []
    fake = _fake({"1": ["أين ذهب (كراي؟", "أين ذهب (كراي)؟"]}, seen)
    monkeypatch.setattr(core, "json_http", fake)
    out = core.translate_subtitle_file(_srt(tmp_path, "Where did Krai go?"), "en", "ar", "openrouter", _cfg(),
                                       resume=False)
    assert fake.asked["1"] == 2
    assert "أين ذهب (كراي)؟" in out.read_text(encoding="utf-8-sig")


def test_unbalanced_brackets_twice_keeps_the_translation_not_the_english(tmp_path, monkeypatch):
    seen: list = []
    messages: list[str] = []
    fake = _fake({"1": "أين ذهب (كراي؟"}, seen)
    monkeypatch.setattr(core, "json_http", fake)
    out = core.translate_subtitle_file(_srt(tmp_path, "Where did Krai go?"), "en", "ar", "openrouter", _cfg(),
                                       resume=False, progress=messages.append)
    assert fake.asked["1"] == 2  # one retry only
    text = out.read_text(encoding="utf-8-sig")
    assert "أين ذهب (كراي؟" in text and "Where did Krai go?" not in text
    assert any("kept the translation for review" in m for m in messages)


# ---- optional cast list backup (not part of the factory default) ------------------------------------

def test_cast_list_wraps_a_name_the_model_missed(tmp_path, monkeypatch):
    seen: list = []
    monkeypatch.setattr(core, "json_http", _fake({"1": "أين ذهب كراي؟", "2": "(ليز)، انتظري!"}, seen))
    glossary = tmp_path / "glossary.json"
    glossary.write_text(json.dumps({"entries": [
        {"source_term": "Krai", "target_term": "كراي", "status": "approved", "category": "name"},
        {"source_term": "Liz", "target_term": "ليز", "status": "approved", "category": "name"}]},
        ensure_ascii=False), encoding="utf-8")
    trace: dict = {}
    out = core.translate_subtitle_file(_srt(tmp_path, "Where did Krai go?", "Liz, wait!"), "en", "ar", "openrouter",
                                       _cfg(glossary=str(glossary)), resume=False, trace=trace)
    text = out.read_text(encoding="utf-8-sig")
    assert "(كراي)" in text and "(ليز)" in text and "((ليز))" not in text
    assert trace["character_names"]["cast_backup_wrapped"] == 1


def test_professional_qa_accepts_name_parentheses_but_not_lost_or_unbalanced_ones():
    from nyx_ai_translator.pipeline.qa import professional_subtitle_qa

    def bracket_warning(source: str, translated: str) -> bool:
        doc = parse_subtitle_text(f"1\n00:00:01,000 --> 00:00:03,000\n{source}\n", ".srt")
        report = professional_subtitle_qa(doc, {doc.units[0].id: translated}, target_language="ar")
        return any(issue.code == "bracket-balance-changed" for issue in report.issues)

    assert not bracket_warning("What are we going to do, Arnold?", "ماذا سنفعل يا (أرنولد)؟")
    assert not bracket_warning("Krai (sighs) is late.", "(كراي) (يتنهد) متأخر.")
    assert bracket_warning("Krai (sighs) is late.", "كراي متأخر.")
    assert bracket_warning("Arnold?", "(أرنولد؟")
    assert bracket_warning("[door opens]", "الباب يفتح")


def test_unreadable_output_reports_the_read_error_instead_of_crashing(monkeypatch):
    # Codex review of part 2: the marker check must not hide the real error when the output cannot be read back.
    from nyx_ai_translator.pipeline import qa

    doc = parse_subtitle_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", ".srt")

    def broken_parser(text, ext):
        raise ValueError("simulated unreadable subtitle")

    monkeypatch.setattr(qa, "parse_subtitle_text", broken_parser)
    errors = qa.validate_output(doc, "1\n00:00:01,000 --> 00:00:02,000\nمرحبا\n", "ar").errors
    assert any("simulated unreadable subtitle" in error for error in errors)
    leaked = qa.validate_output(doc, "1\n00:00:01,000 --> 00:00:02,000\n⟦n⟧مرحبا\n", "ar").errors
    assert any("leftover internal marker" in error for error in leaked)
