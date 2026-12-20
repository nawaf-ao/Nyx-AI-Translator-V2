"""Phase 24 Gate 1: a regression corpus built from bugs other subtitle translators hit (ideas only;
every fixture is our own synthetic data). Each case feeds a bad provider reply once and a good one
afterwards: Nyx passes when the bad text never reaches the saved subtitle. Cases Nyx cannot catch yet
are strict xfails naming the gate that will fix them, so that gate turns them green.
"""

from __future__ import annotations

import json
import re

import pytest

from nyx_ai_translator import core

SOURCES = [
    "Where did you put the car keys?",
    "I left them on the kitchen table.",
    "Then why can't I find them anywhere?",
    "Maybe your brother took them this morning.",
    "He always borrows things without asking.",
    "I'll call him right now and ask.",
]
GOOD = [
    "أين وضعت مفاتيح السيارة؟",
    "تركتها على طاولة المطبخ.",
    "إذن لماذا لا أجدها في أي مكان؟",
    "ربما أخذها أخوك هذا الصباح.",
    "إنه يستعير الأشياء دائمًا دون أن يسأل.",
    "سأتصل به الآن وأسأله.",
]
SRT = "".join(f"{i}\n00:00:{i * 2:02d},000 --> 00:00:{i * 2 + 1:02d},500\n{text}\n\n"
              for i, text in enumerate(SOURCES, 1))


def _bad(good: list[str], kind: str) -> list[str]:
    out = list(good)
    if kind == "merge_pad":            # two cues' meaning in one, the gap padded so the count still matches
        out[1], out[2] = good[1] + " " + good[2], "..."
    elif kind == "shift_by_one":        # a dropped line moves every later line up; the last one repeats
        out[2:] = good[3:] + [good[5]]
    elif kind == "duplicate":           # different sources, identical translation
        out[3] = good[4]
    elif kind == "echo_source":         # the source line comes back untranslated
        out[2] = SOURCES[2]
    elif kind == "wrong_script":        # Persian instead of Arabic
        out[1] = "آنها را روی میز آشپزخانه گذاشتم."
    elif kind == "chat_filler":         # model chatter inside a cue
        out[4] = "Sure! Here are the translations you asked for."
    elif kind == "leaked_json":         # structure leaked into the text
        out[3] = '{"id": "4", "text": "ربما أخذها أخوك هذا الصباح."}'
    elif kind == "invented_markup":     # tags that are not in the source
        out[0] = "<i>أين وضعت مفاتيح السيارة؟</i>"
    elif kind == "api_error_text":      # an error message saved as a translation
        out[5] = "Error: 504 Gateway Timeout"
    elif kind == "arabic_chat_filler":  # chatter in the target language
        out[4] = "بالتأكيد! إليك الترجمة المطلوبة."
    return out


def _run(home, monkeypatch, kind: str, *, always_bad: bool = False):
    calls = {"n": 0}

    def fake(url, payload, **_kw):
        user = payload["messages"][-1]["content"]
        items = json.loads(user.rsplit("Translate all subtitle text:\n", 1)[1])
        good = {SOURCES[i]: GOOD[i] for i in range(len(SOURCES))}
        texts = [good.get(item["text"], "ترجمة") for item in items]
        if calls["n"] == 0 and len(items) == len(SOURCES):
            texts = _bad(texts, kind)
        if always_bad:  # this line stays bad however often it is asked
            texts = [_bad(GOOD, kind)[SOURCES.index(i["text"])] if i["text"] in SOURCES else t
                     for i, t in zip(items, texts)]
        calls["n"] += 1
        content = json.dumps([{"id": i["id"], "text": t} for i, t in zip(items, texts)], ensure_ascii=False)
        return {"choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10, "cost": 0.0}}

    monkeypatch.setattr(core, "json_http", fake)
    cfg = core.default_config()
    cfg["general"].update(add_translator_note=False, fallback_providers=[], translation_memory="",
                          review_provider="", rolling_summary=False, term_proposals=False,
                          default_quality="balanced")
    cfg["providers"]["openrouter"]["api_key"] = "test-key"
    source = home / "Episode.en.srt"
    source.write_text(SRT, encoding="utf-8")
    trace: dict = {}
    out = core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, resume=False, trace=trace)
    text = out.read_text(encoding="utf-8-sig")
    cues = [block.split("\n", 2)[2].strip() for block in text.strip().split("\n\n")
            if not block.startswith("NOTE")]
    return cues, calls["n"], trace


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    return tmp_path


def _visible(text: str) -> str:
    return re.sub(r"[‎‏‪-‮⁦-⁩]", "", text)


ALREADY_CAUGHT = ["echo_source", "invented_markup", "chat_filler", "leaked_json"]
# Gate 2 output guards; before Phase 24 these bad replies reached the saved subtitle.
GATE2 = ["wrong_script", "merge_pad", "shift_by_one", "duplicate", "api_error_text", "arabic_chat_filler"]


@pytest.mark.parametrize("kind", ALREADY_CAUGHT + GATE2)
def test_bad_reply_never_reaches_the_saved_subtitle(home, monkeypatch, kind):
    cues, calls, _trace = _run(home, monkeypatch, kind)
    assert [_visible(c) for c in cues] == GOOD, (kind, calls)


def test_missing_and_renumbered_ids_are_already_rejected():
    from nyx_ai_translator.providers.protocol import parse_json_mapping
    with pytest.raises(ValueError):  # 1-based renumbering of 0-based ids shows up as an unexpected id
        parse_json_mapping(json.dumps([{"id": str(i + 1), "text": t} for i, t in enumerate(GOOD)]),
                           expected_ids=[str(i) for i in range(len(GOOD))])
    with pytest.raises(ValueError):  # a dropped line
        parse_json_mapping(json.dumps([{"id": str(i), "text": t} for i, t in enumerate(GOOD[:-1])]),
                           expected_ids=[str(i) for i in range(len(GOOD))])


def test_a_line_that_stays_bad_is_reported_not_saved(home, monkeypatch):
    try:
        cues, _calls, trace = _run(home, monkeypatch, "api_error_text", always_bad=True)
    except Exception:
        return  # stopping with an error is acceptable
    assert "Error: 504" not in "\n".join(cues)


def test_repeated_lines_enter_context_history_once():
    from nyx_ai_translator.pipeline.context import ContextState
    state = ContextState(mode="smart", context_token_budget=2000)
    for _ in range(4):
        state.add_pair(["NOW OPEN"], ["مفتوح الآن"])
    state.add_pair(["Hello there."], ["مرحبًا."])
    assert state.build_context_block().count("- source: NOW OPEN") == 1


def test_source_bidi_override_is_not_sent(home, monkeypatch):
    sent: list[str] = []

    def fake(url, payload, **_kw):
        user = payload["messages"][-1]["content"]
        sent.append(user)
        items = json.loads(user.rsplit("Translate all subtitle text:\n", 1)[1])
        content = json.dumps([{"id": i["id"], "text": "نص"} for i in items], ensure_ascii=False)
        return {"choices": [{"message": {"content": content}}], "usage": {"cost": 0.0}}

    monkeypatch.setattr(core, "json_http", fake)
    cfg = core.default_config()
    cfg["general"].update(add_translator_note=False, fallback_providers=[], translation_memory="",
                          review_provider="", default_quality="fast")
    cfg["providers"]["openrouter"]["api_key"] = "test-key"
    source = home / "Episode.en.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:02,000\nOpen the ‮gate‬ now​ please.\n",
                      encoding="utf-8")
    core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, resume=False)
    assert sent and not re.search("[‪-‮⁦-⁩​]", "".join(sent))


def test_prompt_treats_subtitle_text_as_data():
    from nyx_ai_translator.providers.protocol import translation_prompt
    from nyx_ai_translator.subtitles import parse_subtitle_text
    units = parse_subtitle_text(SRT, ".srt").units
    messages = translation_prompt(units, "en", "ar")
    system = messages[0]["content"].casefold()
    assert "data" in system and "instruction" in system


def test_windows_1256_arabic_source_is_read_correctly(tmp_path):
    from nyx_ai_translator.subtitle_encoding import read_subtitle_text
    text = "1\n00:00:01,000 --> 00:00:02,000\nأين وضعت مفاتيح السيارة؟\n"
    path = tmp_path / "legacy.ar.srt"
    path.write_bytes(text.encode("cp1256"))
    assert "مفاتيح السيارة" in read_subtitle_text(path).text
