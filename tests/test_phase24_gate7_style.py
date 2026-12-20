"""Phase 24 Gate 7: RTL marks stay display-only; optional Netflix-Arabic profile (warnings, dialogue only)."""

from __future__ import annotations

import hashlib
import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline.qa import anchor_rtl_lines
from nyx_ai_translator.pipeline.readability import visible_text
from nyx_ai_translator.pipeline.style_profile import accept_shorter, line_issues, presentation_kind

RLM = "‏"
LONG = "هذه جملة طويلة جدًا لا يمكن قراءتها بسهولة في الوقت المتاح لها على الشاشة يا صديقي العزيز"


def test_marks_are_idempotent_and_removable():
    line = "قابلت John في 2024؟"
    once = anchor_rtl_lines(line)
    assert once == anchor_rtl_lines(once)
    bare = once.replace("\u202b", "").replace("\u202c", "").replace(RLM, "")
    assert bare == line
    assert hashlib.sha256(bare.encode()).hexdigest() == hashlib.sha256(line.encode()).hexdigest()


def test_marks_are_never_counted_in_length():
    assert len(visible_text(anchor_rtl_lines("مرحبا"))) == len("مرحبا")


@pytest.mark.parametrize("text,code", [
    ("ماذا؟!", "style-interrobang"),
    ("انتظر...", "style-ellipsis"),
    ("مرحبا ، كيف حالك", "style-space-before-punctuation"),
    ("زر www.example.com الآن", "style-latin-url"),
    ("-هل أتيت؟\n-نعم.", "style-two-speaker-hyphen"),
    ("أين أنت يا\nسامي؟", "style-vocative-break"),
    (LONG, "style-line-length"),
])
def test_each_rule_fires_on_its_own_example(text, code):
    assert code in {c for c, _m in line_issues(text, None)}


@pytest.mark.parametrize("text", ["ماذا؟", "انتظر…", "مرحبا، كيف حالك؟", "- هل أتيت؟\n- نعم.", "أين أنت يا سامي؟",
                                  "رقم الغرفة 12.", "قال: «لا»."])
def test_compliant_lines_get_no_warning(text):
    assert line_issues(text, 3.0) == []


def test_reading_speed_uses_duration():
    assert "style-reading-speed" in {c for c, _m in line_issues("كلام كثير جدًا في وقت قصير", 1.0)}
    assert line_issues("كلام كثير جدًا في وقت قصير", 3.0) == []


def test_signs_songs_titles_and_notes_are_not_dialogue():
    def unit(text, style="Default", original=None):
        return TranslationUnit("1", text, original or text, tags={"__style__": style})
    assert presentation_kind(unit("Where is it?")) == "dialogue"
    assert presentation_kind(unit("Notebook page", "Sign-Notebook")) == "sign"
    assert presentation_kind(unit("la la la", "OP Romaji")) == "sign"
    assert presentation_kind(unit("Text", original="{\\an8}Text")) == "sign"
    assert presentation_kind(unit("Text", original="{\\pos(10,10)}Text")) == "sign"
    assert presentation_kind(unit("♪ Under the moon ♪")) == "sign"
    assert presentation_kind(unit("[door slams]")) == "sign"
    assert presentation_kind(unit("CECILE DORM")) == "sign"
    assert presentation_kind(unit("TN: Senpai means senior.")) == "sign"


def test_shortening_keeps_names_numbers_and_negations():
    draft = "لم أرَ John منذ 3 أيام، ولا أعرف أين ذهب بالضبط"
    assert accept_shorter(draft, "لم أرَ John منذ 3 أيام ولا أعرف أين ذهب") == (True, "ok")
    assert accept_shorter(draft, "لم أرَ John منذ أيام ولا أعرف أين ذهب")[1] == "number dropped or changed"
    assert accept_shorter(draft, "رأيت John منذ 3 أيام ولا أعرف أين ذهب")[1] == "negation dropped"
    assert accept_shorter(draft, "لم أره منذ 3 أيام ولا أعرف أين ذهب")[1] == "name dropped"
    assert accept_shorter(draft, draft + " حقًا")[1] == "not shorter"
    assert accept_shorter("قابلت غوكو أمس في الحديقة", "قابلته أمس", ("غوكو",))[1] == "name dropped"
    assert accept_shorter("أ<ASS_BREAK_1>ب ج د", "أ ب")[1] == "markers changed"


ANIME_ASS = (
    "[Script Info]\nScriptType: v4.00+\n\n[V4+ Styles]\n"
    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
    "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, "
    "MarginV, Encoding\n"
    "Style: Default,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1\n"
    "Style: Sign-Notebook,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,8,10,10,10,1\n"
    "Style: Song,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,8,10,10,10,1\n"
    "\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    "Dialogue: 0,0:00:01.00,0:00:02.00,Sign-Notebook,,0,0,0,,{\\pos(320,40)}Day 1: Bought bread, milk, eggs and "
    "flour. Day 2: The teacher said the test moves to Friday and nobody may bring notes.\n"
    "Dialogue: 0,0:00:03.00,0:00:04.00,Song,,0,0,0,,Under the endless sky we run and run until the morning light comes\n"
    "Dialogue: 0,0:00:05.00,0:00:06.00,Default,,0,0,0,,I never said I would give you 3 apples, John, and you know it.\n"
)
SIGN_AR = ("اليوم 1: اشتريت خبزًا وحليبًا وبيضًا ودقيقًا. اليوم 2: قال المعلم إن الاختبار انتقل إلى الجمعة "
           "ولا يجوز لأحد إحضار ملاحظات.")
SONG_AR = "تحت السماء اللامتناهية نركض ونركض حتى يأتي ضوء الصباح ويغمرنا بالأمل والدفء"
DIALOGUE_AR = "لم أقل أبدًا إنني سأعطيك 3 تفاحات يا John، وأنت تعرف ذلك جيدًا يا صديقي العزيز."


def _fake(seen, shorter=None):
    def fake(url, payload, **_kw):
        seen.append(payload)
        items = json.loads(payload["messages"][-1]["content"].rsplit("Translate all subtitle text:\n", 1)[1])
        out = []
        for item in items:
            if "shorten_draft" in item:
                out.append({"id": item["id"], "text": shorter(item)})
            else:
                text = {"1": "<TAG_1>" + SIGN_AR, "2": SONG_AR, "3": DIALOGUE_AR}[item["id"]]
                out.append({"id": item["id"], "text": text if "<TAG_1>" in item["text"] or item["id"] != "1"
                            else SIGN_AR})
        return {"choices": [{"message": {"content": json.dumps(out, ensure_ascii=False)}}], "usage": {"cost": 0.0}}
    return fake


def _run(tmp_path, monkeypatch, **general):
    seen: list[dict] = []
    monkeypatch.setattr(core, "json_http", _fake(seen, general.pop("_shorter", None)))
    source = tmp_path / "Anime.S01E01.en.ass"
    source.write_text(ANIME_ASS, encoding="utf-8")
    cfg = core.default_config()
    cfg["general"].update(add_translator_note=False, fallback_providers=[], translation_memory="", review_provider="",
                          default_quality="fast", **general)
    cfg["providers"]["openrouter"]["api_key"] = "test-key"
    trace: dict = {}
    out = core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, resume=False, trace=trace,
                                       overwrite=True)
    return out.read_text(encoding="utf-8-sig"), trace, seen


def test_profile_off_and_on_give_byte_identical_text(tmp_path, monkeypatch):
    off_text, off_trace, _ = _run(tmp_path, monkeypatch)
    on_text, on_trace, seen = _run(tmp_path, monkeypatch, style_profile="netflix-arabic")
    assert off_text == on_text  # warnings only, no text change
    assert SIGN_AR in on_text and SONG_AR in on_text  # full sign and song kept
    warned = {i["cue_id"] for i in on_trace["professional_qa"]["issues"] if i["code"].startswith("style-")}
    assert warned == {"3"}  # only the dialogue line is measured
    assert off_trace["style_profile"]["warnings"] == 0
    assert len(seen) == 1  # no extra request without the shortening option


def test_shortening_one_request_and_meaning_guard(tmp_path, monkeypatch):
    calls = []

    def drop_number(item):
        calls.append(item["id"])
        return "لم أقل إنني سأعطيك تفاحات يا John، وأنت تعرف."  # drops the 3 -> rejected

    text, trace, seen = _run(tmp_path, monkeypatch, style_profile="netflix-arabic", shorten_long_dialogue=True,
                             _shorter=drop_number)
    assert calls == ["3"]  # the sign and the song are never asked; one try for the dialogue line
    assert DIALOGUE_AR in text and SIGN_AR in text and SONG_AR in text
    assert trace["dialogue_shortening"]["accepted"] == 0
    assert trace["dialogue_shortening"]["kept_in_full"] == {"number dropped or changed": 1}

    good = "لم أقل إنني سأعطيك 3 تفاحات يا John، وأنت تعرف."
    text, trace, _ = _run(tmp_path, monkeypatch, style_profile="netflix-arabic", shorten_long_dialogue=True,
                          _shorter=lambda item: good)
    assert good in text and trace["dialogue_shortening"]["accepted"] == 1


def test_shortening_needs_the_profile(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="Netflix-Arabic style profile"):
        _run(tmp_path, monkeypatch, shorten_long_dialogue=True)


def test_auto_direction_changes_only_style_encoding():
    from nyx_ai_translator.subtitles.ass import set_ass_auto_base_direction
    changed, count = set_ass_auto_base_direction(ANIME_ASS.replace("\n", "\r\n"))
    assert count == 3
    before, after = ANIME_ASS.replace("\n", "\r\n").split("\r\n"), changed.split("\r\n")
    diffs = [(a, b) for a, b in zip(before, after) if a != b]
    assert len(diffs) == 3 and all(a.startswith("Style:") and a.rsplit(",", 1)[0] == b.rsplit(",", 1)[0]
                                   and b.endswith(",-1") for a, b in diffs)
    assert set_ass_auto_base_direction(changed)[1] == 0  # idempotent


def test_auto_direction_defaults_on_and_can_be_disabled(tmp_path, monkeypatch):
    off_text, _t, _s = _run(tmp_path, monkeypatch, rtl_ass_auto_direction=False)
    assert ",8,10,10,10,1" in off_text and ",-1\n" not in off_text
    on_text, trace, _s = _run(tmp_path, monkeypatch)
    assert trace["rtl_ass_auto_direction"]["styles_changed"] == 3
    assert [line for line in on_text.splitlines() if line.startswith("Dialogue:")] == \
        [line for line in off_text.splitlines() if line.startswith("Dialogue:")]


def test_shortening_keeps_addressee_gender_and_number():
    draft = "حين تشاهدين رجالك يموتون، هل<ASS_BREAK_1>ترين الصدفة أم العاقبة؟"
    assert accept_shorter(draft, "حين يموت رجالك، أترى<ASS_BREAK_1>فرصة أم عاقبة؟")[1] == "addressee gender changed"
    assert accept_shorter(draft, "حين يموت رجالك، أترين<ASS_BREAK_1>الصدفة أم العاقبة؟") == (True, "ok")
    assert accept_shorter("هل أنتم مستعدون لما سيأتي بعد قليل؟", "هل أنت مستعد لما سيأتي؟")[1] == \
        "addressee number changed"
    assert accept_shorter("قلت لك إنني لن أذهب إلى هناك أبدًا", "إليك الترجمة: لن أذهب")[1] == "output check failed"


def test_every_shortened_line_is_listed_for_review(tmp_path, monkeypatch):
    good = "لم أقل إنني سأعطيك 3 تفاحات يا John، وأنت تعرف."
    _text, trace, _s = _run(tmp_path, monkeypatch, style_profile="netflix-arabic", shorten_long_dialogue=True,
                            _shorter=lambda item: good)
    flagged = [i for i in trace["professional_qa"]["issues"] if i["code"] == "style-shortened"]
    assert [i["cue_id"] for i in flagged] == ["3"]


@pytest.mark.parametrize("draft,candidate", [
    ("ولن أحضر الحفل الليلة", "أحضر الحفل"),
    ("فلا تذهبي إلى هناك اليوم", "تذهبي اليوم"),
    ("أنتما تعرفان كل شيء عني", "أنتم تعرفونني"),
    ("أنتم تعرفون كل شيء عني", "أنتن تعرفنني"),
    ("أنتَ هنا منذ وقت طويل", "أنتِ هنا"),
    ("قابلت (ريم) أمس في المساء", "قابلتها أمس"),
    ("- سأعود قريبا<ASS_BREAK_1>- بالطبع", "سأعود<ASS_BREAK_1>نعم"),
    ("هذه <NYX_LITERAL_abc_1> رسالة طويلة", "رسالة"),
])
def test_g2_shortening_damage(draft, candidate):
    assert not accept_shorter(draft, candidate)[0]


def test_g2_shortening_keeps_permitted_alternatives():
    assert accept_shorter("ولن أحضر مع ريم الساعة 3 مساء اليوم", "لن آتي مع رِيم الساعة ٣", ("ريم",))[0]


def test_g2_fresh_script_qa_after_shortening(tmp_path, monkeypatch):
    path = tmp_path / "long.srt"
    path.write_text("1\n00:00:01,000 --> 00:00:02,000\nA long sentence for you.\n")
    cfg = core.default_config()
    cfg["general"].update(default_quality="refined", style_profile="netflix-arabic",
                          shorten_long_dialogue=True, add_translator_note=False)
    calls = []

    def shorten(units, *args, **kw):
        calls.append([u.id for u in units])
        return {"1": "لا تقرأ Я"}

    monkeypatch.setattr(core, "translate_units", lambda *a, **kw: {"1": LONG})
    monkeypatch.setattr(core, "selective_review_candidates", lambda *a, **kw: [])
    monkeypatch.setattr(core, "translate_chunk", shorten)
    trace = {}
    out = core.translate_subtitle_file(path, "en", "ar", "openrouter", cfg, trace=trace)
    assert calls == [["1"]]
    assert LONG in out.read_text(encoding="utf8")
    report = trace["dialogue_shortening"]
    assert not report["accepted"] and not report.get("accepted_ids")
    assert sum(report["kept_in_full"].values()) == 1


def test_g2_shortening_keeps_valid_sibling_and_reports_only_retained_edits(tmp_path, monkeypatch):
    path = tmp_path / "pair.srt"
    path.write_text("1\n00:00:01,000 --> 00:00:02,000\nA very long sentence for you.\n\n"
                    "2\n00:00:03,000 --> 00:00:04,000\nAnother long sentence.\n")
    cfg = core.default_config()
    cfg["general"].update(default_quality="fast", style_profile="netflix-arabic",
                          shorten_long_dialogue=True, add_translator_note=False)
    calls = []

    def shorten(units, *args, **kw):
        calls.append([u.id for u in units])
        return {"1": "لا تقرأ Я", "2": "لا تتأخر"}

    monkeypatch.setattr(core, "translate_units", lambda *a, **kw: {"1": LONG, "2": LONG + " الآن"})
    monkeypatch.setattr(core, "translate_chunk", shorten)
    trace = {}
    out = core.translate_subtitle_file(path, "en", "ar", "openrouter", cfg, trace=trace)
    assert calls == [["1", "2"]]
    text = out.read_text(encoding="utf8")
    assert LONG in text and "Я" not in text and "لا تتأخر" in text
    assert trace["dialogue_shortening"]["accepted_ids"] == ["2"]
    assert not trace["multilingual_qa"]["unexpected_script_ids"]
    assert [i["cue_id"] for i in trace["professional_qa"]["issues"] if i["code"] == "style-shortened"] == ["2"]


def test_g2_shortening_allows_implied_plural_subject():
    assert accept_shorter("أنتم تعرفون كل شيء عني", "تعرفون كل شيء عني") == (True, "ok")
