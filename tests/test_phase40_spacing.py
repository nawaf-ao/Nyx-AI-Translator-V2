"""Inline spacing is a local advisory. Fixtures and provider replies are synthetic."""

import csv
import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.pipeline import qa
from nyx_ai_translator.reports.review_server import ReviewSession


EN = r"{\i1}The crew {\i0}can{\i1} continue."
AR = r"{\i1}الطاقم {\i0}يمكنه{\i1}المتابعة."
FIXED = AR.replace(r"{\i1}المتابعة", r"{\i1} المتابعة")


def ass(*lines):
    return "[Events]\n" + "".join(
        f"Dialogue: 0,0:00:{i*4:02}.00,0:00:{i*4+3:02}.00,Default,,0,0,0,,{line}\n"
        for i, line in enumerate(lines)
    )


@pytest.mark.parametrize("source,translated", [
    (EN, AR),
    (r"A {\b1}new{\b0} map.", r"خريطة{\b1}جديدة{\b0} هنا."),
    (r"Fresh{\u1} air", r"هواءٌ{\u1}منعش"),
    (r"{\b1}Bright{\b0}{\i1} stars", r"{\b1}نجوم{\b0}{\i1}ساطعة"),
    (r"Clear{\b0\i1} skies", r"سماء{\b0\i1}صافية"),
    ("<b>Soft</b> <u>light</u>", "<b>ضوء</b><u>ناعم</u>"),
    ("<i>Full</i> moon.", "<i>قمر</i>مكتمل."),
    ("Last <b>stop</b>", "Dernier<b>arrêt</b>"),
    ("New <u>day</u>", "Новый<u>день</u>"),
    ("<i>Soft</i> wind", "<i>Brise\u0301</i>douce"),
])
def test_warning_on_aligned_emphasis(source, translated):
    assert qa.suspicious_inline_spacing(source, translated)


@pytest.mark.parametrize("source,translated", [
    (EN, FIXED),
    (EN, AR.replace(r"يمكنه{", r"يمكنه {")),
    (EN, AR.replace(r"{\i0}", r"{\b0}")),
    (EN, AR.replace(r"{\i0}", "")),
    (r"With {\i1}care", r"بـ{\i1}عناية"),
    (r"With {\i1}care", r"بِـ{\i1}عناية"),
    ("Only <i>rain</i>", "مطر،<i>فقط</i>"),
    ("Only <i>rain</i>", "مطر<i>؟</i>"),
    ("Very <i>good</i>", "جيد<i>ًا</i>"),
    ("re<i>build</i>", "أعد<i>البناء</i>"),
    ("Word, <b>word</b>", "كلمة<b>كلمة</b>"),
    ("One <i>two</i>", "أول\n<i>ثان</i>"),
    ("One\n<i>two</i>", "أول<i>ثان</i>"),
    (r"One {\i1}two", r"أول{\i1}\Nثان"),
    (r"One\N{\i1}two", r"أول\N{\i1}ثان"),
    (r"One {\i1}two", r"أول\h{\i1}ثان"),
    ("<b>One</b> <u>two</u>", "<b>أول</b> <u>ثان</u>"),
    ("One <i>two</i>", "أول\u00a0<i>ثان</i>"),
    ("One <i>two</i>", "أول<i>ثان</i>آخر"),
    ("Word <v Sam>word", "كلمة<v Sam>كلمة"),
    (r"Stone {\pos(12,34)}bridge", r"جسر{\pos(12,34)}حجري"),
    ("and the <b>sea</b>", "וה<b>ים</b>"),
    ("Stop <u>now</u>", "马上<u>停止</u>"),
    ("Stop <u>now</u>", "すぐ<u>止まる</u>"),
    ("Stop <u>now</u>", "즉시<u>멈춰</u>"),
])
def test_uncertain_and_legitimate_boundaries(source, translated):
    assert not qa.suspicious_inline_spacing(source, translated)


@pytest.mark.parametrize("prefix", ["ب", "ل", "ف", "ك", "و", "س", "ال", "لل", "بال", "وال", "فبال", "وَبِال"])
def test_bound_prefixes(prefix):
    assert not qa.suspicious_inline_spacing("The <b>sea</b>", f"{prefix}<b>بحر</b>", "ar")


@pytest.mark.parametrize("suffix", ["ني", "نا", "ه", "هَا", "هم", "هما", "هن", "ك", "كما", "كم", "كنّ"])
def test_bound_object_pronouns(suffix):
    assert not qa.suspicious_inline_spacing("Saw <i>them</i>.", f"رأى<i>{suffix}</i>.", "ar")


@pytest.mark.parametrize("ext,header", [
    (".srt", "1\n00:00:01,000 --> 00:00:04,000\n"),
    (".vtt", "WEBVTT\n\nfirst\n00:01.000 --> 00:04.000 align:start\n"),
])
def test_report_csv_and_live_review_agree(tmp_path, monkeypatch, ext, header):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    source, draft = tmp_path / f"sample.en{ext}", tmp_path / f"sample.ar{ext}"
    source.write_text(header + "<b>Cold</b> <u>rain</u>\n", encoding="utf8")
    draft.write_text(header + "<b>مطر</b><u>بارد</u>\n", encoding="utf8")
    doc = core.parse_subtitle_text(source.read_text("utf8"), ext)
    output = draft.read_text("utf8")
    values = {"1": core.parse_subtitle_text(output, ext).units[0].text}
    result = qa.evaluate_multilingual_qa(doc, output, target_language="ar", source_language="en")
    assert result.inline_spacing_ids == ("1",) and result.status == "warning"
    validation = qa.validate_output(doc, output, "ar", multilingual_qa=result, strict_script_qa=True)
    assert validation.ok and any("inline emphasis" in w for w in validation.warnings)
    report = qa.professional_subtitle_qa(doc, values, target_language="ar", multilingual_qa=result)
    assert [i.code for i in report.issues] == ["inline-spacing"]
    assert not qa.summary_issues({"multilingual_qa": result.as_dict(), "professional_qa": report.as_dict()})
    assert not qa.professional_subtitle_qa(doc, values, multilingual_qa=result, for_selection=True).issues
    row, = ReviewSession(source, draft).rows
    assert row["severity"] == "warning" and row["warnings"].count("inline-spacing") == 1
    for name, supplied in [("direct", None), ("job", report)]:
        path = tmp_path / f"{name}.csv"
        qa.write_review_csv(path, doc, values, validation, "fixture", professional_qa=supplied)
        with path.open(encoding="utf8", newline="") as f:
            saved, = csv.DictReader(f)
        assert saved["severity"] == "warning" and saved["warnings"] == row["warnings"]
        assert ReviewSession(source, draft, path).rows[0]["warnings"] == row["warnings"]
    assert not qa.evaluate_multilingual_qa(doc, output.replace("</b>", "</b> "),
                                           target_language="ar").inline_spacing_ids


def test_spacing_dismissal_keeps_information_without_wrong_severity(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    source, draft = tmp_path / "sample.en.srt", tmp_path / "sample.ar.srt"
    header = "1\n00:00:01,000 --> 00:00:04,000\n"
    source.write_text(header + "Heavy <b>rain</b>\n", encoding="utf8")
    draft.write_text(header + "مطر<b>غزير</b>\n", encoding="utf8")
    session = ReviewSession(source, draft)
    assert "inline-spacing" in session.rows[0]["warnings"]
    session.dismiss_warnings("1")
    review = tmp_path / "report.csv"
    review.write_text("id,severity,warnings\n1,ok,information\n", encoding="utf8")
    row, = ReviewSession(source, draft, review).rows
    assert row["warnings"] == "information" and row["severity"] == "ok"
    draft.write_text(header + "مطر <b>غزير</b>\n", encoding="utf8")
    assert not ReviewSession(source, draft).rows[0]["warnings"]


@pytest.mark.parametrize("other", ["source", "info", "actionable"])
def test_dismissed_spacing_in_nyx_csv(tmp_path, monkeypatch, other):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    source, draft = tmp_path / "sample.en.srt", tmp_path / "sample.ar.srt"
    header = "1\n00:00:01,000 --> 00:00:04,000\n"
    source.write_text(header + "Heavy <b>rain</b>\n", encoding="utf8")
    draft.write_text(header + "مطر<b>غزير</b>\n", encoding="utf8")
    session = ReviewSession(source, draft)
    session.dismiss_warnings("1")
    issue = {
        "source": qa.ProfessionalQaIssue("1", "source", "info", "unusual-source-readability", "Long line"),
        "info": qa.ProfessionalQaIssue("1", "translation", "info", "unbalanced-target-lines",
                                        "target line balance is 10%; profile minimum is 40%"),
        "actionable": qa.ProfessionalQaIssue("1", "translation", "warning", "target-cps", "Too fast"),
    }[other]
    review = tmp_path / "report.csv"
    values = {"1": session.output_doc.units[0].text}
    report = qa.ProfessionalQaReport("normal", issues=(issue, qa.inline_spacing_issue("1")))
    validation = qa.validate_output(session.source_doc, draft.read_text("utf8"), "ar")
    qa.write_review_csv(review, session.source_doc, values, validation, "fixture", professional_qa=report)
    with review.open(encoding="utf8", newline="") as stream:
        original, = csv.DictReader(stream)
    assert original["severity"] == "warning" and "inline-spacing" in original["warnings"]
    row, = ReviewSession(source, draft, review).rows
    assert issue.code in row["warnings"] and "inline-spacing" not in row["warnings"]
    assert row["severity"] == ("warning" if other == "actionable" else "ok")



@pytest.mark.parametrize("quality,full", [
    ("fast", False), ("fast", True), ("balanced", False), ("balanced", True),
    ("refined", False), ("refined", True), ("best", False),
])
def test_advisory_preserves_output_and_provider_work(tmp_path, monkeypatch, quality, full):
    # Cue 1 has only a join. Cue 2 warrants risky review. Cue 3 needs script repair.
    detector = qa.suspicious_inline_spacing

    def run(enabled):
        folder = tmp_path / str(enabled)
        folder.mkdir()
        monkeypatch.setattr(core, "config_dir", lambda: folder / "config")
        monkeypatch.setattr(qa, "suspicious_inline_spacing", detector if enabled else lambda *args: False)
        src = folder / "sample.en.ass"
        src.write_text(ass(EN, "Where are you going?", "A storm is coming."), encoding="utf8")
        cfg = core.default_config()
        cfg["general"]["rtl_inline_style_cleanup"] = "keep"
        cfg["providers"]["openrouter"].update(api_key="fixture", model="openai/gpt-6-luna")
        cfg["general"].update(default_quality=quality, full_review=full, best_review_scope="risky",
                              request_interval=0, add_translator_note=False, fallback_providers=[],
                              translation_memory="", rolling_summary=False, term_proposals=False)
        calls, trace = [], {}

        def send(url, payload, **kwargs):
            system, user = (m["content"] for m in payload["messages"])
            if "Translate all subtitle text:\n" in user:
                items = json.loads(user.rsplit("Translate all subtitle text:\n", 1)[1])
                ids = [str(i["id"]) for i in items]
                repair = "Target-script repair" in system
                phase = "repair" if repair else "review" if "Selective review pass" in system else "translate"
                calls.append((phase, ids))
                replies = {"1": "الطاقم <TAG_2>يمكنه<TAG_3>المتابعة.", "2": "إلى أين تذهب؟",
                           "3": "عاصفة قادمة." if repair else "عاصفة coming.", "style-1-1": "يمكنه"}
                answer = {uid: replies[uid] for uid in ids}
            else:
                packet = json.loads(user)
                calls.append(("full", packet["ids"]))
                answer = dict(snapshot=packet["snapshot"], checked_ids=packet["ids"], issues=[], uncertain_ids=[])
            return {"choices": [{"message": {"content": json.dumps(answer)}}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10, "cost": 0.0001}}

        monkeypatch.setattr(core, "json_http", send)
        draft = core.translate_subtitle_file(src, "en", "ar", "openrouter", cfg, trace=trace, resume=False)
        assert list(trace["multilingual_qa"]["inline_spacing_ids"]) == (["1"] if enabled else [])
        assert [i["cue_id"] for i in trace["professional_qa"]["issues"]
                if i["code"] == "inline-spacing"] == (["1"] if enabled else [])
        assert r"يمكنه{\i1}المتابعة" in draft.read_text("utf-8-sig")
        assert ("repair", ["3"]) in calls
        assert "1" not in trace["selective_review"]["cue_ids"]
        reviews = [uid for phase, ids in calls if phase == "full" for uid in ids]
        if full or quality == "best":
            assert trace["best_review"]["state"] == "complete"
            # Best can independently select the styled cue. Compare the full
            # request/ID sequence with the detector off and on below.
            assert "2" in reviews
            if full:
                assert "1" in reviews
        else:
            assert not reviews
        return draft.read_bytes(), calls, trace["selective_review"]

    assert run(False) == run(True)
