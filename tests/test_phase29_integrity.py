"""Independent examples exercise safety boundaries without any translation service."""
import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import ProviderUsage, TranslationUnit
from nyx_ai_translator.pipeline import scheduler, sentence_style as sf
from nyx_ai_translator.pipeline.output_guards import cue_issues
from nyx_ai_translator.pipeline.qa import professional_subtitle_qa
from nyx_ai_translator.subtitles import parse_subtitle_text


def document(text, style="Default"):
    return parse_subtitle_text(
        "[Script Info]\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        f"Dialogue: 0,0:00:01.00,0:00:03.00,{style},Speaker,0,0,0,,{text}", ".ass"
    )


@pytest.mark.parametrize("style", ["Flashback", "Flashback Italics", "Italics", "FLASHBACK", "Flashback - Italics"])
def test_flashback_dialogue(style):
    doc = document(r"The last train\Nhas already left.", style)
    unit, = doc.units
    plan = sf.plan(unit)
    assert plan.plain == "The last train has already left."
    for target in ("لقد غادر القطار الأخير.", "The last train has already left.", "終電はもう出た。"):
        out, omitted = sf.restore(plan, target)
        assert not omitted
        a, b = out.split(plan.breaks[0])
        assert any(c.isalnum() for c in a) and any(c.isalnum() for c in b)
        assert a + (" " if " " in target else "") + b == target
        assert f",{style},Speaker," in core.rebuild_subtitle_for_target(doc, {"1": out}, "ar")


@pytest.mark.parametrize("style, line", [
    ("Sign", r"Market\NWest entrance"), ("Shop Sign", r"Market\NWest entrance"),
    ("Flashback", r"{\pos(20,30)}Market\NWest entrance"), ("Flashback", r"First\N\NSecond"),
    ("Flashback", r"One\N- Two"), ("Flashback", r"{\k15}Come\Nhere"),
    ("Flashback", r"First\N♪ Second"), ("Flashback", r"{\an8}First\NSecond"),
    ("Flashback", r"Here {\p1}m 0 0 l 2 2{\p0}\Nnow"),
])
def test_preserve_protected_layouts(style, line):
    assert not any(sf.plan(u) for u in document(line, style).units)


def test_new_punctuation_line_warning_only():
    def codes(source, target):
        return {i.code for i in professional_subtitle_qa(
            document(source), {"1": target}, target_language="ar"
        ).issues}
    assert "punctuation-only-line" in codes(r"First\Nlast.", "انتهى<ASS_BREAK_1>.")
    assert "displaced-edge-break" in codes(r"First\Nlast.", "انتهى<ASS_BREAK_1>")
    assert "punctuation-only-line" not in codes(r"First\N...", "انتهى<ASS_BREAK_1>...")
    assert "punctuation-only-line" not in codes(r"First\Nlast.", "انتهى<ASS_BREAK_1>♪")


def test_group_is_retried_and_applied_together():
    calls = []
    units = [TranslationUnit(str(i), s, s) for i, s in enumerate(
        ["Hello.", "The king's...", "...treasure...", "...a wonderful...", "...find!", "Goodbye."], 1
    )]
    first = dict(zip("123456", ["مرحبًا.", "كنز الملك...", "...", "...اكتشاف رائع...", "...!", "وداعًا."]))
    fixed = dict(zip("2345", ["كنز...", "...الملك...", "...اكتشاف...", "...رائع!"]))

    def fake(group, *args, **kw):
        calls.append([u.id for u in group])
        return first.copy() if len(calls) == 1 else fixed.copy()

    usage = ProviderUsage()
    out = scheduler._translate_chunk_adaptive(
        units, "en", "ar", "openrouter", core.default_config(), usage=usage, translate_chunk_func=fake
    )
    assert calls == [list("123456"), list("2345")]
    assert out == {**first, **fixed}
    assert usage.output_guard_retry_cue_count == 4


@pytest.mark.parametrize("retry", [{"1": "اختراع"}, {"1": "مفتاح", "2": "...!"}, {"1":"حسنًا","2":"⟦س⟧"}])
def test_group_keeps_draft_on_partial_or_invalid_replacement(retry):
    calls, log = [], []
    units = [TranslationUnit("1","The king's...",""), TranslationUnit("2","...key!","")]
    first = {"1": "مفتاح الملك...", "2": "...!"}

    def fake(group, *args, **kw):
        calls.append([u.id for u in group])
        return first.copy() if len(calls) == 1 else retry.copy()

    out = scheduler._translate_chunk_adaptive(
        units, "en", "ar", "openrouter", core.default_config(), progress=log.append, translate_chunk_func=fake
    )
    assert calls == [["1", "2"], ["1", "2"]]
    assert out == first and any("Warning" in msg for msg in log)


@pytest.mark.parametrize("source", ["...treasure...", "宝物", "كنز", "trésor", "宝藏"])
def test_single_word_punctuation(source):
    assert cue_issues(source, "...!")
    for s in ("...", "♪", "...?!"):
        assert not cue_issues(s, "...!")


def test_never_rewrite_another_speaker():
    units = [TranslationUnit("1","My...","", tags={"__speaker__":"A"}),
             TranslationUnit("2","...key!","", tags={"__speaker__":"B"})]
    first = {"1":"ملكي...", "2":"...!"}
    seen = []

    def fake(group, *args, **kw):
        seen.append([u.id for u in group])
        return first.copy()

    result = scheduler._translate_chunk_adaptive(
        units, "en", "ar", "openrouter", core.default_config(), translate_chunk_func=fake
    )
    assert seen == [["1", "2"]] and result == first
