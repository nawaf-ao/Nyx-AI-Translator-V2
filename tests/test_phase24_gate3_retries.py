"""Phase 24 Gate 3: retry ladder, fail closed, clean earlier-translation history."""

from __future__ import annotations

import json

import pytest

from phase31b_gate5_support import root as root

from nyx_ai_translator.models import ProviderUsage, TranslationUnit
from nyx_ai_translator.pipeline import scheduler
from nyx_ai_translator.pipeline.context import ContextState
from nyx_ai_translator.pipeline.cue_evidence import REFERENCE_NEIGHBOURS, REJECTED_ANSWER
from nyx_ai_translator.providers.protocol import translation_prompt

SOURCES = ["Where did you put the car keys?", "I left them on the kitchen table.",
           "Then why can't I find them anywhere?", "Maybe your brother took them.", "I'll call him now."]
GOOD = ["أين وضعت مفاتيح السيارة؟", "تركتها على طاولة المطبخ.", "إذن لماذا لا أجدها في أي مكان؟",
        "ربما أخذها أخوك.", "سأتصل به الآن."]


def _units():
    return [TranslationUnit(str(i), s, s) for i, s in enumerate(SOURCES, 1)]


def _run(replies, units=None, state=None):
    """``replies``: one dict per request (id -> text); a missing id is simply not returned."""
    asked: list[list[TranslationUnit]] = []

    def fake(chunk, *_a, **_k):
        asked.append(list(chunk))
        reply = replies[min(len(asked), len(replies)) - 1]
        return {u.id: reply[u.id] for u in chunk if u.id in reply}

    usage = ProviderUsage()
    out = scheduler._translate_chunk_adaptive(units or _units(), "en", "ar", "openrouter", {"general": {}},
                                              context_state=state, usage=usage, translate_chunk_func=fake)
    return out, asked, usage


def test_retry_never_replaces_a_line_accepted_on_its_first_answer():
    first = dict(zip("12345", GOOD))
    first["3"] = "Error: 504 Gateway Timeout"
    later = {k: "نص مختلف تمامًا هنا." for k in "12345"}
    out, asked, _usage = _run([first, later])
    assert [[u.id for u in c] for c in asked] == [list("12345"), ["3"]]
    assert [out[k] for k in "1245"] == [GOOD[0], GOOD[1], GOOD[3], GOOD[4]]  # untouched
    assert out["3"] == later["3"]


def test_re_asked_cue_carries_the_exact_reason_and_reference_only_neighbours():
    first = dict(zip("12345", GOOD))
    first["3"] = "Sure! Here are the translations you asked for."
    _out, asked, _usage = _run([first, {"3": GOOD[2]}])
    retry = asked[1][0]
    assert "assistant chatter" in retry.tags[REJECTED_ANSWER]
    assert json.loads(retry.tags[REFERENCE_NEIGHBOURS]) == {"before": SOURCES[:2], "after": SOURCES[3:5]}
    messages = translation_prompt(asked[1], "English", "Arabic")
    system, user = messages[0]["content"], messages[-1]["content"]
    assert "previous_answer_rejected" in system and "reference_only_neighbours" in system
    assert "never translate or return them" in system and '"previous_answer_rejected"' in user


def test_a_line_that_stays_bad_fails_closed_after_one_retry():
    first = dict(zip("12345", GOOD))
    first["5"] = "Error: 504 Gateway Timeout"
    out, asked, usage = _run([first, {"5": "Error: 504 Gateway Timeout"}, {"5": "never asked"}])
    assert len(asked) == 2  # one retry only, never a loop
    assert out["5"] == SOURCES[4]  # kept untranslated: QA then shows it as copy-through for review
    assert usage.unresolved_cue_ids == ["5"] and usage.output_guard_retry_cue_count == 1


def test_rejected_batch_is_asked_once_more_at_the_same_size_then_halved():
    calls: list[list[str]] = []

    def fake(chunk, *_a, **_k):
        calls.append([u.id for u in chunk])
        if len(chunk) > 2:
            raise ValueError("missing expected translation id(s): 3")
        return {u.id: GOOD[int(u.id) - 1] for u in chunk}

    usage = ProviderUsage()
    out = scheduler._translate_chunk_adaptive(_units(), "en", "ar", "openrouter", {"general": {}},
                                              usage=usage, translate_chunk_func=fake)
    assert calls[:2] == [list("12345"), list("12345")]
    assert usage.same_size_retry_count == 1 and out == dict(zip("12345", GOOD))


def test_neighbours_are_not_repeated_when_the_context_already_sends_them():
    first = dict(zip("12345", GOOD))
    first["3"] = "Sure! Here are the translations you asked for."
    state = ContextState(mode="smart", document_units=_units())
    _out, asked, _usage = _run([first, {"3": GOOD[2]}], state=state)
    assert REJECTED_ANSWER in asked[1][0].tags and REFERENCE_NEIGHBOURS not in asked[1][0].tags


def test_batch_reason_goes_only_to_the_named_cue():
    seen: list[dict[str, str]] = []

    def fake(chunk, *_a, **_k):
        seen.append({u.id: u.tags.get(REJECTED_ANSWER, "") for u in chunk})
        if len(seen) == 1:
            raise ValueError("missing expected translation id(s): 4")
        return {u.id: GOOD[int(u.id) - 1] for u in chunk}

    scheduler._translate_chunk_adaptive(_units(), "en", "ar", "openrouter", {"general": {}},
                                        translate_chunk_func=fake)
    assert [k for k, v in seen[1].items() if v] == ["4"]


def test_same_size_retry_sends_the_validator_reason():
    seen: list[str] = []

    def fake(chunk, *_a, **_k):
        seen.append(chunk[1].tags.get(REJECTED_ANSWER, "") if len(chunk) > 1 else "")
        if len(seen) == 1:
            raise ValueError("lost placeholder <ASS_BREAK_1> in cue 2")
        return {u.id: GOOD[int(u.id) - 1] for u in chunk}

    scheduler._translate_chunk_adaptive(_units(), "en", "ar", "openrouter", {"general": {}},
                                        translate_chunk_func=fake)
    assert seen == ["", "lost placeholder <ASS_BREAK_1> in cue 2"]


def test_repaired_cues_never_enter_the_earlier_translation_history():
    first = dict(zip("12345", GOOD))
    first["2"] = "Sure! Here are the translations you asked for."
    state = ContextState(mode="smart", context_token_budget=4000)
    _run([first, {"2": GOOD[1]}], state=state)
    history = [(s, t) for pair_s, pair_t in state.previous_pairs for s, t in zip(pair_s, pair_t)]
    assert SOURCES[1] not in [s for s, _t in history]
    assert all("Sure" not in t for _s, t in history)
    assert [s for s, _t in history] == [SOURCES[0]] + SOURCES[2:]


def test_clean_batches_send_no_retry_keys():
    messages = translation_prompt(_units(), "English", "Arabic")
    text = messages[0]["content"] + messages[-1]["content"]
    assert "previous_answer_rejected" not in text and "reference_only_neighbours" not in text


def test_g0_exhaustion_and_resume(root, monkeypatch):
    from nyx_ai_translator import core
    from nyx_ai_translator.providers.protocol import parse_json_mapping

    source = root / "sample.en.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:03,000\nHello there.\n\n"
                      "2\n00:00:04,000 --> 00:00:06,000\nWhat happened here?\n", encoding="utf-8")
    cfg = core.default_config()
    cfg["general"].update(add_translator_note=False, request_interval=0, arabic_gender_mode="off")
    calls = []

    def backend(units, *args, usage, **kwargs):
        ids = [u.id for u in units]
        calls.append(ids)
        usage.record("openrouter", None, 0)
        raw = '{"1":"مرحبا بكم."}' if len(calls) == 1 else '{}'
        if len(calls) > 2:
            raw = json.dumps({u.id: "رد بديل." for u in units})
        return parse_json_mapping(raw, ids, units)

    monkeypatch.setattr(core, "translate_openai_compatible", backend)
    for run in range(2):
        trace, notes, usage = {}, [], ProviderUsage()
        out = core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, usage=usage, trace=trace,
                                           progress=notes.append, resume=True, checkpoint_dir=root / "progress")
        assert calls == [["1", "2"], ["2"]]
        assert usage.request_count == (0 if run else 2)
        assert trace["output_checks"]["still_untranslated_ids"] == ["2"]
        saved = out.read_text(encoding="utf-8-sig")
        assert "مرحبا بكم" in saved and "What happened here?" in saved


@pytest.mark.parametrize("kind,recovery,expected", [
    ("styled", "Revenez vite.", "Revenez vite."),
    ("break", "Revenez vite.", "Revenez<ASS_BREAK_1>vite."),
    ("segment", "Revenez vite.", "<TAG_1>Revenez vite.<TAG_2>"),
    ("unicode", "Revenez vite.", "Revenez vite."),
    ("unicode", "\ud800", None),
    ("styled", "", None),
    ("styled", None, None),
    ("styled", "\ud800", None),
])
def test_g0_targeted_singleton_recovery(kind, recovery, expected):
    from nyx_ai_translator.models import ProviderError
    from nyx_ai_translator.providers.protocol import parse_json_mapping
    from nyx_ai_translator.subtitles import parse_subtitle_text

    units = parse_subtitle_text("1\n00:00:01,000 --> 00:00:02,000\nHello.\n\n"
                                "2\n00:00:03,000 --> 00:00:04,000\nCome <i>back</i> now.", ".srt").units
    if kind != "styled":
        source = {"break": "Come<ASS_BREAK_1>back", "segment": "<TAG_1>Come back.<TAG_2>", "unicode": "Come back."}
        units[1] = TranslationUnit("2", source[kind], "")
    calls, state, usage = [], ContextState(), ProviderUsage()

    def send(chunk, *args, **kwargs):
        ids = [u.id for u in chunk]
        calls.append(ids)
        if len(calls) == 1:
            reply = {"1": "Bonjour."}
        elif len(calls) == 2:
            reply = {"2": "\ud800" if kind == "unicode" else "Revenez."}
        elif recovery is None:
            raise ProviderError("malformed-response", "missing content")
        else:
            reply = {ids[0]: recovery}
        return parse_json_mapping(json.dumps(reply), ids, chunk)

    result = scheduler._translate_chunk_adaptive(units, "en", "fr", "openrouter", {}, usage=usage,
                                                 context_state=state, translate_chunk_func=send)
    recovery_id = "2__segment_1" if kind == "segment" else "2"
    attempts = 2 if kind == "styled" and recovery == "\ud800" else 1
    assert calls == [["1", "2"], ["2"]] + [[recovery_id]] * attempts
    assert result == {"1": "Bonjour.", "2": expected or units[1].text}
    assert usage.unresolved_cue_ids == ([] if expected else ["2"])
    assert usage.same_size_retry_count == int(kind == "unicode" or attempts == 2)
    assert usage.protected_segment_fallback_count == int(kind != "unicode")
    assert state.previous_pairs == [([units[0].text], ["Bonjour."])]


def test_g0_parallel_history(monkeypatch):
    import threading
    from nyx_ai_translator import core

    units = _units()[:4]
    monkeypatch.setattr(scheduler, "request_batches", lambda *a, **kw: [units[:2], units[2:]])
    state = ContextState(mode="none", document_units=units)
    ready = threading.Event()

    def send(chunk, *args, **kwargs):
        if chunk[0].id == "1":
            assert ready.wait(5)
        else:
            ready.set()
        return {u.id: GOOD[int(u.id)-1] for u in chunk if len(chunk) == 1 or u.id != "2"}

    monkeypatch.setattr(core, "translate_chunk", send)
    result = core.translate_units(units, "en", "ar", "openrouter", core.default_config(), parallel=2,
                                  context_state=state, context_mode="none", request_interval=0)
    assert list(result) == list("1234")
    assert [s for sources, _ in state.previous_pairs for s in sources] == [SOURCES[i] for i in (0, 2, 3)]


@pytest.mark.parametrize("budget", [False, True])
def test_g0_sentence_recovery(budget):
    from nyx_ai_translator.models import RequestBudgetError
    from nyx_ai_translator.subtitles import parse_subtitle_text

    units = parse_subtitle_text("1\n00:00:01,000 --> 00:00:02,000\nCome <i>back</i> now.", ".srt").units

    def run(reply):
        calls = []
        state, usage = ContextState(), ProviderUsage()

        def send(chunk, *args, **kwargs):
            calls.append(chunk)
            if len(calls) == 1:
                raise ValueError("lost placeholder")
            if isinstance(reply, Exception):
                raise reply
            return {"1": reply}

        out = scheduler._translate_chunk_adaptive(units, "en", "fr", "openrouter", {}, usage=usage,
                                                  context_state=state, translate_chunk_func=send)
        assert len(calls) == 2 and not state.previous_pairs
        assert usage.unresolved_cue_ids == ["1"] and out["1"] == units[0].text

    if budget:
        with pytest.raises(RequestBudgetError):
            run(RequestBudgetError("limit"))
    else:
        run("Here is the translation: Bonjour.")


def test_g0_local_payload_cleanup(monkeypatch):
    from nyx_ai_translator import core

    replies = {"1": 'One\r\n \nTwo\nNYX_STYLE_SPANS=[]', "2": "First\nLast",
               "3": "Literal NYX_STYLE_SPANS=[]"}
    units = [TranslationUnit("1", "Hello", ""), TranslationUnit("2", "Hello", "", tags={"__ass_prefix__": "Dialogue:"}),
             TranslationUnit("3", replies["3"], "")]
    monkeypatch.setattr(core, "translate_openai_compatible", lambda *a, **kw: replies)
    assert core.translate_chunk(units, "en", "fr", "openrouter", core.default_config()) == {
        "1": "One\nTwo", "2": "First Last", "3": replies["3"]}


@pytest.mark.parametrize("text", ["Hello<ASS_BREAK_1>there", "Hello<TAG_1>there"])
def test_g0_recovered_segment_guard(text):
    unit = TranslationUnit("4", text, "")
    state, usage = ContextState(), ProviderUsage()

    def send(chunk, *args, **kwargs):
        if chunk[0].text == text:
            raise ValueError("lost placeholder")
        return {chunk[0].id: "Here is the translation: Bonjour."}

    out = scheduler._translate_chunk_adaptive([unit], "en", "fr", "openrouter", {}, usage=usage,
                                              context_state=state, translate_chunk_func=send)
    assert out == {"4": text} and usage.unresolved_cue_ids == ["4"]
    assert not state.previous_pairs


@pytest.mark.parametrize("failure", ["budget", "upstream"])
def test_g0_targeted_terminal_error(failure):
    from nyx_ai_translator.models import RequestBudgetError, ProviderError
    error = RequestBudgetError("limit") if failure == "budget" else ProviderError("provider-unavailable", "upstream", True)
    calls = []

    def send(chunk, *args, **kwargs):
        calls.append([u.id for u in chunk])
        if len(calls) == 1:
            return {"1": GOOD[0]}
        raise error

    with pytest.raises(type(error)):
        scheduler._translate_chunk_adaptive(_units()[:2], "en", "ar", "openrouter", {}, translate_chunk_func=send)
    assert calls == [["1", "2"], ["2"]]


def test_g0_invalid_annotation_does_not_silently_drop_dialogue(monkeypatch):
    from nyx_ai_translator import core
    from nyx_ai_translator.models import PartialTranslationError

    reply = {"1": "First NYX_STYLE_SPANS=[]\nLast", "2": "Accepted"}
    monkeypatch.setattr(core, "translate_openai_compatible", lambda *a, **kw: reply)
    with pytest.raises(PartialTranslationError) as failure:
        core.translate_chunk(_units()[:2], "en", "fr", "openrouter", core.default_config())
    assert failure.value.valid_mapping == {"2": "Accepted"}


def test_g0_mixed_recovery_does_not_restart_rejected_siblings():
    first = {"1": GOOD[0], "2": "Error: 504 Gateway Timeout"}
    result, calls, usage = _run([first, {}, {"3": GOOD[2]}], units=_units()[:3])
    assert [[u.id for u in call] for call in calls] == [list("123"), ["2"], ["3"]]
    assert result == {"1": GOOD[0], "2": SOURCES[1], "3": GOOD[2]}
    assert usage.unresolved_cue_ids == ["2"]


def test_g0_targeted_malformed_envelope_keeps_sibling():
    from nyx_ai_translator.models import ProviderError
    calls, usage = [], ProviderUsage()

    def send(chunk, *args, **kwargs):
        calls.append([u.id for u in chunk])
        if len(calls) == 1:
            return {"1": GOOD[0]}
        raise ProviderError("malformed-response", "missing content")

    out = scheduler._translate_chunk_adaptive(_units()[:2], "en", "ar", "openrouter", {}, usage=usage,
                                              translate_chunk_func=send)
    assert calls == [["1", "2"], ["2"]] and usage.unresolved_cue_ids == ["2"]
    assert out == {"1": GOOD[0], "2": SOURCES[1]}


def test_g0_unresolved_skips_optional_requests_and_does_not_cross_targets(tmp_path, monkeypatch):
    from nyx_ai_translator import core

    path = tmp_path / "optional.en.srt"
    path.write_text("1\n00:00:01,000 --> 00:00:03,000\nHello.\n\n"
                    "2\n00:00:04,000 --> 00:00:05,000\n" + "أهلا بكم " * 9 + "\n", encoding="utf-8")
    cfg = core.default_config()
    cfg["general"].update(default_quality="refined", add_translator_note=False, request_interval=0,
                          style_profile="netflix-arabic", shorten_long_dialogue=True)
    calls, usage = [], ProviderUsage()

    def send(units, *args, **kwargs):
        calls.append([u.id for u in units])
        return {"1": GOOD[0]} if len(calls) == 1 else {}

    monkeypatch.setattr(core, "translate_chunk", send)
    monkeypatch.setattr(core, "selective_review_candidates", lambda doc, *a, **kw: doc.units[1:])
    monkeypatch.setattr(core.preparation, "alignment_requests",
                        lambda *a: ([TranslationUnit("style-2", "test", "")], {"style-2": ("2", "", "")}))
    core.translate_subtitle_file(path, "en", "ar", "openrouter", cfg, usage=usage)
    assert calls == [["1", "2"], ["2"]] and usage.unresolved_cue_ids == ["2"]

    cfg["general"].update(default_quality="fast", shorten_long_dialogue=False, style_profile="off")
    monkeypatch.setattr(core.preparation, "alignment_requests", lambda *a: ([], {}))
    monkeypatch.setattr(core, "translate_chunk", lambda *a, **kw: {"1": "Bonjour.", "2": "Bienvenue."})
    trace = {}
    core.translate_subtitle_file(path, "en", "fr", "openrouter", cfg, usage=usage, trace=trace)
    assert trace["output_checks"]["failed_closed_cue_ids"] == []
