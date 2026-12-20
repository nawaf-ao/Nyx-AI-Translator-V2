"""Phase 24 Gate 2: output guards. Each rule fires on clear evidence and stays silent on good lines."""

from __future__ import annotations

import pytest

from nyx_ai_translator.models import ProviderUsage, TranslationUnit
from nyx_ai_translator.pipeline import scheduler
from nyx_ai_translator.pipeline.context import ContextState
from nyx_ai_translator.pipeline.output_guards import batch_issues, cue_issues


@pytest.mark.parametrize(("source", "translated", "rule"), [
    ("I left them on the table.", "آنها را روی میز گذاشتم.", "persian-urdu letters"),
    ("He always borrows things.", "Sure! Here are the translations you asked for.", "assistant chatter"),
    ("He always borrows things.", "بالتأكيد! إليك الترجمة المطلوبة.", "assistant chatter"),
    ("I'll call him now.", "Error: 504 Gateway Timeout", "error message"),
    ("I'll call him now.", '{"id": "6", "text": "سأتصل به"}', "leaked reply structure"),
    ("I'll call him right now.", "...", "padding"),
])
def test_cue_rules_fire_on_clear_evidence(source, translated, rule):
    assert any(rule in issue for issue in cue_issues(source, translated, "ar"))


@pytest.mark.parametrize(("source", "translated"), [
    ("Where are the keys?", "أين المفاتيح؟"),
    ("Charlie went to the bazaar.", "ذهب تشارلي إلى السوق."),          # Arabic ي ك, never Persian ی ک
    ("Here is the translation you asked for.", "إليك الترجمة التي طلبتها."),  # the dialogue itself says it
    ("Error 504! The server is down!", "خطأ 504! الخادم معطل!"),
    ("...", "..."),
    ("Hmm.", "همم..."),
    ("Room 504.", "الغرفة 504."),
])
def test_cue_rules_stay_silent_on_good_lines(source, translated):
    assert cue_issues(source, translated, "ar") == []


def test_persian_letters_are_only_checked_for_arabic_targets():
    assert cue_issues("I left them.", "آنها را گذاشتم.", "fa") == []


def _rows(pairs):
    return [(str(i), s, t) for i, (s, t) in enumerate(pairs, 1)]


def test_adjacent_duplicates_mean_a_slide_and_the_reply_is_asked_again():
    rows = _rows([("Where did you put the car keys?", "أين وضعت مفاتيح السيارة؟"),
                  ("I left them on the kitchen table.", "إذن لماذا لا أجدها في أي مكان؟"),
                  ("Then why can't I find them anywhere?", "ربما أخذها أخوك هذا الصباح."),
                  ("Maybe your brother took them this morning.", "إنه يستعير الأشياء دائمًا دون أن يسأل."),
                  ("He always borrows things without asking.", "سأتصل به الآن وأسأله."),
                  ("I'll call him right now and ask.", "سأتصل به الآن وأسأله.")])
    found = batch_issues(rows, "ar")
    assert set(found) == {"1", "2", "3", "4", "5", "6"}
    assert "lines slid onto the wrong cue" in found["2"]


def test_far_apart_duplicates_flag_only_those_lines():
    rows = _rows([("Maybe your brother took them this morning.", "إنه يستعير الأشياء دائمًا دون أن يسأل."),
                  ("Where did you put the car keys?", "أين وضعت مفاتيح السيارة؟"),
                  ("He always borrows things without asking.", "إنه يستعير الأشياء دائمًا دون أن يسأل.")])
    assert set(batch_issues(rows, "ar")) == {"1", "3"}


@pytest.mark.parametrize("pair", [
    (("How exciting!", "يا له من أمر مثير!"), ("How thrilling!", "يا له من أمر مثير!")),           # short synonyms
    (("That was amazing just now!", "كان ذلك مذهلًا للتو!"), ("Just now that was amazing!", "كان ذلك مذهلًا للتو!")),
    (("yume no dekasa de hariau kai?", "هل نقارن حجم أحلامنا؟"),                                     # lyric twin
     ("Shall we compare the size of our dreams?", "هل نقارن حجم أحلامنا؟")),
    (("Yes, sir, right away, sir.", "حاضر يا سيدي، فورًا."), ("Yes, sir, right away, sir!", "حاضر يا سيدي، فورًا.")),
])
def test_legitimate_shared_translations_are_not_flagged(pair):
    assert batch_issues(_rows(list(pair)), "ar") == {}


def test_merge_needs_separate_sentences():
    split_sentence = _rows([
        ("The time for the god and the demon king", "يبدو أن الوقت قد حان ليتحد الإله وملك الشياطين ويتقاتلا"),
        ("to join together has arrived.", "معًا."),
        ("We should leave before it gets dark outside.", "علينا المغادرة قبل أن يحل الظلام في الخارج."),
        ("The road through the forest is dangerous.", "الطريق عبر الغابة خطير."),
        ("Pack only what you can carry on your back.", "احزم فقط ما يمكنك حمله على ظهرك."),
    ])
    assert batch_issues(split_sentence, "ar") == {}
    merged = _rows([
        ("He is my child, all right!", "إنه طفلي حقًا! لا شيء يقول إنني يجب أن أسير على الطريق المعتاد دائمًا."),
        ("Nothing says I have to walk the usual road.", "حسنًا."),
        ("We should leave before it gets dark outside.", "علينا المغادرة قبل أن يحل الظلام في الخارج."),
        ("The road through the forest is dangerous.", "الطريق عبر الغابة خطير."),
        ("Pack only what you can carry on your back.", "احزم فقط ما يمكنك حمله على ظهرك."),
    ])
    assert set(batch_issues(merged, "ar")) == {"1", "2"}


def test_short_natural_answer_beside_a_short_line_is_not_a_merge():
    rows = _rows([
        ("What's with you?", "ما بك؟"),
        ("See ya, Zen chan!", "إلى اللقاء يا زين-تشان!"),
        ("We should leave before it gets dark.", "علينا المغادرة قبل حلول الظلام."),
        ("The forest road is dangerous at night.", "طريق الغابة خطير ليلًا."),
        ("Pack only what you can carry.", "احزم فقط ما تستطيع حمله."),
    ])
    assert batch_issues(rows, "ar") == {}


def test_scheduler_asks_again_and_records_context_only_after_acceptance():
    units = [TranslationUnit(str(i), s, s) for i, s in enumerate(
        ["Where did you put the car keys?", "He always borrows things.", "I'll call him now."], 1)]
    replies = [
        {"1": "أين وضعت مفاتيح السيارة؟", "2": "Sure! Here are the translations you asked for.", "3": "سأتصل به الآن."},
        {"2": "إنه يستعير الأشياء دائمًا."},
    ]
    asked: list[list[str]] = []

    def fake(chunk, *_a, **_k):
        asked.append([u.id for u in chunk])
        reply = replies[len(asked) - 1]
        return {u.id: reply[u.id] for u in chunk}

    state = ContextState(mode="smart")
    usage = ProviderUsage()
    out = scheduler._translate_chunk_adaptive(units, "en", "ar", "openrouter", {"general": {}},
                                              context_state=state, usage=usage, translate_chunk_func=fake)
    assert asked == [["1", "2", "3"], ["2"]]
    assert "Sure" not in "".join(out.values()) and usage.output_guard_retry_cue_count == 1
    assert all("Sure" not in " ".join(t) for _s, t in state.previous_pairs)
