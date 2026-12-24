"""Arabic break policy, from offline dispatch to player text and memory."""

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.pipeline import qa, quality, sentence_style
from nyx_ai_translator.pipeline.memory import TranslationMemory, context_fingerprint


@pytest.mark.parametrize("letter", list("وفبكلس"))
@pytest.mark.parametrize("boundary", ["<ASS_BREAK_1>", r"\N", r"\n", "\n"])
def test_bare_letter_does_not_authorize_a_rewrite_or_a_retry(letter, boundary):
    for template in ("الفريق {x}|عاد اليوم", "اختيار|{x} هو الأفضل", "إنها الخطة|{x}",
                     "السؤال،{x}|صعب", "اقرأ «{x}»|مرتين", "الأقسام {x}|200", "الرمز|{x} IBM"):
        text = template.format(x=letter).replace("|", boundary)
        assert qa.repair_arabic_line_break_prefixes(text) == text
        assert not qa.semantic_media_quality_issues("", text)


@pytest.mark.parametrize("text", [
    "انظروا|ها هو قادم.", "المجموعة|ه", "المجموعة|ك", "المؤن لـ|200 جندي.",
    "مخصص لـ|IBM", "لا شيء|لـ", "مخصص لـ|", "مخصص لـ|«شركة»",
    "هل تعمل كـ|<TAG_2>تعزيزات", "أنا هنا سأ<TAG_1>|فعلها", "الحرف «كـ»|مثال",
])
def test_ambiguous_suffix_and_ineligible_hosts(text):
    text = text.replace("|", "<ASS_BREAK_1>")
    assert qa.repair_arabic_line_break_prefixes(text) == text
    assert not qa.semantic_media_quality_issues("", text)


def test_an_ambiguous_token_does_not_mask_damage_elsewhere_in_the_same_cue():
    text = "الرمز ب<ASS_BREAK_1>هنا، ساعد<ASS_BREAK_2>ني الآن."
    assert qa.repair_arabic_line_break_prefixes(text) == text
    assert qa.semantic_media_quality_issues("", text) == [
        "Arabic bound suffix stranded across subtitle line break",
    ]


def test_terminal_label_has_the_same_readability_review_as_a_matched_control():
    doc = core.parse_subtitle_text("1\n00:00:04,000 --> 00:00:07,000\nTeam\nname\n", ".srt")

    def selected(letter):
        result = quality.selective_review_candidates(
            doc, {"1": f"المجموعة<ASS_BREAK_1>{letter}"}, source_language="en", target_language="ar",
        )
        return [u.id for u in result]

    assert selected("ك") == selected("أ")


def configuration(quality_mode="balanced", credit=False, memory=None):
    cfg = core.default_config()
    cfg["general"].update(default_quality=quality_mode, add_translator_note=credit,
                          character_name_style="off", translation_memory=str(memory or ""))
    return cfg


def physical(tmp_path, ext, lines):
    path = tmp_path / f"example.en{ext}"
    text = "\n".join(f"{i}\n00:00:{4*i:02},000 --> 00:00:{4*i+3:02},000\n{line}\n"
                     for i, line in enumerate(lines, 1))
    if ext == ".vtt":
        text = "WEBVTT\n\n" + text.replace(",000", ".000")
    path.write_text(text, encoding="utf-8")
    return path


def dispatch(monkeypatch, replies):
    calls = []

    def offline(units, source, target, provider, cfg, **kwargs):
        assert (source, target, provider) == ("en", "ar", "openrouter")
        calls.append([(u.id, u.text, u.tags.get("__speaker__")) for u in units])
        return {u.id: replies[u.id] for u in units}

    monkeypatch.setattr(core, "translate_openai_compatible", offline)
    monkeypatch.setattr(core, "json_http", lambda *a, **kw: pytest.fail("unexpected request"))
    return calls


@pytest.mark.parametrize("quality_mode", ["balanced", "refined"])
@pytest.mark.parametrize("credit", [False, True])
def test_ass_sentence_first_and_positioned_signs_keep_words_and_breaks(tmp_path, monkeypatch, quality_mode, credit):
    path = tmp_path / "example.en.ass"
    header = (
        "[Script Info]\nScriptType: v4.00+\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize\n"
        "Style: Default,Arial,40\nStyle: Sign,Arial,40\n[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    rows = [
        ("Default", r"Plan B\Nwill not succeed.", "الخطة ب لن تنجح.", r"الخطة ب\Nلن تنجح."),
        ("Sign", r"Group C\Nhas won.", "المجموعة<ASS_BREAK_2>ك فازت.", r"المجموعة\Nك فازت."),
        ("Sign", r"Route B\Nis closed.", "الطريق ب<ASS_BREAK_2>مغلق الآن.", r"الطريق ب\Nمغلق الآن."),
        ("Sign", r"Rations for\Nthe soldiers.", "المؤن لـ<ASS_BREAK_2>الجنود.", r"المؤن لـ\Nالجنود."),
        ("Sign", r"Acting as\Nsupport.", "تعمل كـ<ASS_BREAK_2>تعزيزات.", r"تعمل\Nكتعزيزات."),
        ("Sign", r"Look now\Nhe is here.", "انظروا<ASS_BREAK_2>ها هو قادم.", r"انظروا\Nها هو قادم."),
        ("Default", "It is raining.", "إنها تمطر.", "إنها تمطر."),
    ]
    lines, expected, sent, replies = [], [], [], {}
    for i, (style, source, reply, saved) in enumerate(rows, 1):
        prefix = f"Dialogue: 0,0:00:{4*i:02}.00,0:00:{4*i+3:02}.00,{style},Ari,0,0,0,,"
        if style == "Sign":
            prefix += r"{\pos(40,70)}"
        lines.append(prefix + source)
        expected.append(prefix + r"\N".join(f"\u202b{part}\u202c" for part in saved.split(r"\N")))
        sent.append((str(i), source.replace(r"\N", " " if style == "Default" else "<ASS_BREAK_2>"), "Ari"))
        replies[str(i)] = reply

    path.write_text(header + "\n".join(lines) + "\n", encoding="utf-8")
    calls = dispatch(monkeypatch, replies)
    trace = {}
    out = core.translate_subtitle_file(path, "en", "ar", "openrouter", configuration(quality_mode, credit), trace=trace)
    assert calls == [sent]
    assert not trace["selective_review"]["cue_ids"]
    assert trace["sentence_first"]["eligible_ids"] == ["1"]
    actual = [line for line in out.read_text(encoding="utf-8-sig").splitlines() if line.startswith("Dialogue:")]
    assert len(actual) == len(rows) + int(credit)
    assert actual[int(credit):] == expected


@pytest.mark.parametrize("ext", [".srt", ".vtt"])
@pytest.mark.parametrize("credit", [False, True])
def test_physical_breaks_proposals_and_resume(tmp_path, monkeypatch, ext, credit):
    source = physical(tmp_path, ext, ["Plan B\nwill not succeed.", "Group B\nhas won."])
    memory = tmp_path / "memory.db"
    cfg = configuration("refined", credit, memory)
    calls = dispatch(monkeypatch, {"1": "الخطة ب لن تنجح.", "2": "المجموعة ب فازت."})
    for _ in range(2):
        output = core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, resume=True)
        saved = output.read_text(encoding="utf-8-sig")
        assert calls == [[("1", "Plan B will not succeed.", None), ("2", "Group B has won.", None)]]
        assert "\u202bالخطة ب\u202c\n\u202bلن تنجح.\u202c" in saved
        assert "\u202bالمجموعة\u202c\n\u202bب فازت.\u202c" in saved
        assert saved.count("-->") == 2 + int(credit)
        with TranslationMemory(memory) as db:
            assert {e.target_text for e in db.entries()} == {
                "الخطة ب<ASS_BREAK_1>لن تنجح.", "المجموعة<ASS_BREAK_1>ب فازت.",
            }


def approve_first(source, memory, target):
    units = core.parse_subtitle_text(source.read_text(encoding="utf-8"), source.suffix).units
    key = context_fingerprint(units, 0)
    if sentence_style.plan(units[0]):
        key += ":" + sentence_style.VERSION
    if len(units) > 1:
        key += ":next"
    with TranslationMemory(memory) as db:
        entry = db.propose(units[0].text, target, "en", "ar", key)
        assert entry is not None
        db.set_status(entry, "approved")


@pytest.mark.parametrize("approved", [
    "الخطة ب<ASS_BREAK_1>لن تنجح.", "تعمل كـ<ASS_BREAK_1>تعزيزات.",
    "استخدم IBM كـ<ASS_BREAK_1>أداة.", "كـ<ASS_BREAK_1>مثال.",
])
def test_approved_words_and_line_breaks_survive_without_dispatch(tmp_path, monkeypatch, approved):
    source = physical(tmp_path, ".srt", ["First part\nsecond part."])
    memory = tmp_path / "memory.db"
    approve_first(source, memory, approved)
    calls = dispatch(monkeypatch, {})
    cfg = configuration("refined", memory=memory)
    for _ in range(2):
        out = core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, resume=True)
        assert "\n".join(f"\u202b{x}\u202c" for x in approved.split("<ASS_BREAK_1>")) in out.read_text(encoding="utf-8-sig")
        assert not calls
        with TranslationMemory(memory) as db:
            assert [(e.status, e.target_text) for e in db.entries()] == [("approved", approved)]


@pytest.mark.parametrize("mode", ["keep", "remove", "emphasis"])
def test_approved_italics_follow_selected_style_policy(tmp_path, monkeypatch, mode):
    source = physical(tmp_path, ".srt", ["Choose <i>plan</i> B\nthis time."])
    memory = tmp_path / "memory.db"
    cfg = configuration("refined", memory=memory)
    cfg["general"]["rtl_inline_style_cleanup"] = mode
    # Remove prepares a plain source before memory lookup. Legacy emphasis
    # keeps the source markup until rendering.
    lookup = source
    word = "<INLINE_TAG_1>الخطة<INLINE_TAG_2>"
    if mode == "remove":
        lookup = tmp_path / "plain.srt"
        lookup.write_text(source.read_text(encoding="utf-8").replace("<i>plan</i>", "plan"), encoding="utf-8")
        word = "الخطة"
    approved = f"اختر {word} ب<ASS_BREAK_1>هذه المرة."
    approve_first(lookup, memory, approved)
    calls = dispatch(monkeypatch, {})
    out = core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg)
    expected = "<i>الخطة</i>" if mode == "keep" else "الخطة"
    assert f"\u202bاختر {expected} ب\u202c\n\u202bهذه المرة.\u202c" in out.read_text(encoding="utf-8-sig")
    assert not calls
    with TranslationMemory(memory) as db:
        assert [e.target_text for e in db.entries("approved")] == [approved]


def test_approval_does_not_hide_an_incomplete_future_prefix_line(tmp_path, monkeypatch):
    source = physical(tmp_path, ".srt", ["I will\ndo it."])
    memory = tmp_path / "memory.db"
    approve_first(source, memory, "سأ<ASS_BREAK_1>فعلها.")
    calls = dispatch(monkeypatch, {})
    with pytest.raises(RuntimeError, match="Arabic bound morphology remains after repair: #1"):
        core.translate_subtitle_file(source, "en", "ar", "openrouter", configuration(memory=memory))
    assert not calls


@pytest.mark.parametrize("ext", [".srt", ".vtt"])
@pytest.mark.parametrize("damaged_memory", [False, True])
def test_real_suffix_damage_retries_and_recovers_only_the_unapproved_cue(tmp_path, monkeypatch, ext, damaged_memory):
    source = physical(tmp_path, ext, ["Put\nus.", "Help\nme.", "We are here."])
    memory = tmp_path / "memory.db"
    approved = "ضع<ASS_BREAK_1>نا." if damaged_memory else "الخطة ب<ASS_BREAK_1>فازت."
    approve_first(source, memory, approved)
    calls = []

    def offline(units, *args, **kwargs):
        calls.append([(u.id, u.text) for u in units])
        replies = {"2": "ساعد ني." if len(calls) < 3 else "ساعدني الآن.", "3": "نحن هنا."}
        return {u.id: replies[u.id] for u in units}

    monkeypatch.setattr(core, "translate_openai_compatible", offline)
    cfg = configuration(memory=memory)
    if damaged_memory:
        with pytest.raises(RuntimeError, match="Arabic bound morphology remains after repair: #1"):
            core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg)
    else:
        out = core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg)
        saved = out.read_text(encoding="utf-8-sig")
        assert "\u202bالخطة ب\u202c\n\u202bفازت.\u202c" in saved
        assert "\u202bساعدني\u202c\n\u202bالآن.\u202c" in saved
        assert "\u202bنحن هنا.\u202c" in saved
    assert calls == [
        [("2", "Help me."), ("3", "We are here.")],
        [("2", "Help me.")], [("2", "Help me.")],
    ]
    with TranslationMemory(memory) as db:
        assert [e.target_text for e in db.entries("approved")] == [approved]


@pytest.mark.parametrize("ext", [".srt", ".vtt"])
@pytest.mark.parametrize("damage", ["ضع\nنا هنا.", "ضع\nنا\nهنا.", "ساعد\nني\nالآن."])
def test_last_cue_suffix_is_attributed_after_opening_credit(tmp_path, ext, damage):
    last = "Put\nus here." if damage.count("\n") == 1 else "Put\nus\nhere."
    source = physical(tmp_path, ext, ["Hello.", last]).read_text(encoding="utf-8")
    doc = core.parse_subtitle_text(source, ext)
    output = source.replace("Hello.", "مرحبا.").replace(last, damage)
    for text in (output, qa.add_translator_note_to_output(output, ext)):
        assert qa.arabic_bound_morphology_issue_ids(doc, text) == ("2",)


@pytest.mark.parametrize("ext", [".srt", ".vtt"])
def test_persistent_suffix_alone_on_middle_line_blocks_after_bounded_recovery(tmp_path, monkeypatch, ext):
    path = physical(tmp_path, ext, ["Put\nus\nhere.", "We agree."])
    calls = dispatch(monkeypatch, {"1": "ضع نا هنا.", "2": "نحن متفقون."})
    with pytest.raises(RuntimeError, match="Arabic bound morphology remains after repair: #1"):
        core.translate_subtitle_file(path, "en", "ar", "openrouter", configuration())
    affected = ("1", "Put us here.", None)
    assert calls == [[affected, ("2", "We agree.", None)], [affected], [affected]]
