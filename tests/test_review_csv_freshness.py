"""A saved review belongs to the cue it checked, even after Review saves a copy."""

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.pipeline import qa
from nyx_ai_translator.reports.review_server import ReviewSession


@pytest.mark.parametrize("ext,subtitle", [
    (".srt", "1\n00:00:01,000 --> 00:00:04,000\nDark <i>clouds</i>?"),
    (".ass", "[Events]\n" + r"Dialogue: 0,0:00:01.00,0:00:04.00,Default,,0,0,0,,Dark {\i1}clouds{\i0}?"),
    (".vtt", "WEBVTT\n\nsky\n00:01.000 --> 00:04.000\nDark <i>clouds</i>?"),
])
def test_corrected_copy_drops_saved_warning(tmp_path, monkeypatch, ext, subtitle):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path)
    source, draft, csv = tmp_path / f"sky.en{ext}", tmp_path / f"sky.ar{ext}", tmp_path / "sky.csv"
    source.write_text(subtitle + "\n", encoding="utf8")
    doc = core.parse_subtitle_text(source.read_text("utf8"), ext)
    text = doc.units[0].text.replace("Dark ", "سحب").replace("clouds", "داكنة")
    values = {"1": text + (" & مطر" if ext == ".vtt" else "")}
    draft.write_text(core.rebuild_subtitle_for_target(doc, values, "ar"), encoding="utf8")
    issue = qa.ProfessionalQaIssue("1", "translation", "warning", "target-cps", "Too fast")
    report = qa.ProfessionalQaReport("normal", issues=(issue, qa.inline_spacing_issue("1")))
    qa.write_review_csv(csv, doc, values, qa.ValidationResult(True), "fixture", professional_qa=report)

    session = ReviewSession(source, draft, csv)
    row, = session.rows
    assert "target-cps" in row["warnings"] and "inline-spacing" in row["warnings"]
    corrected = session.save({"1": row["translated"].replace("سحب", "سحب ")})
    reopened, = ReviewSession(source, corrected, csv).rows
    assert reopened == ReviewSession(source, corrected).rows[0]
    assert reopened["severity"] == "ok" and not reopened["warnings"]


@pytest.mark.parametrize("change", ["source", "timing"])
def test_only_matching_rows_keep_saved_notes(tmp_path, monkeypatch, change):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path)
    source, draft, csv = tmp_path / "map.en.srt", tmp_path / "map.fr.srt", tmp_path / "map.csv"
    subtitle = "1\n00:00:01,000 --> 00:00:03,000\nEast\n\n2\n00:00:04,000 --> 00:00:06,000\nWest\n"
    doc = core.parse_subtitle_text(subtitle, ".srt")
    values = {"1": "Est", "2": "Ouest"}
    output = core.rebuild_subtitle_for_target(doc, values, "fr")
    issues = tuple(qa.ProfessionalQaIssue(uid, "translation", "error", "target-cps", "Too fast") for uid in values)
    qa.write_review_csv(csv, doc, values, qa.ValidationResult(True), "fixture", target_language="fr",
                        professional_qa=qa.ProfessionalQaReport("normal", issues=issues))
    old, new = ("East", "North") if change == "source" else ("03,000", "03,500")
    source.write_text(subtitle.replace(old, new), encoding="utf8")
    draft.write_text(output.replace(old, new), encoding="utf8")
    changed, unchanged = ReviewSession(source, draft, csv).rows
    assert changed == ReviewSession(source, draft).rows[0]
    assert unchanged["severity"] == "error" and "target-cps" in unchanged["warnings"]


def test_legacy_note_keeps_subtitle_timestamps(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path)
    source, draft, csv = tmp_path / "a.en.srt", tmp_path / "a.fr.srt", tmp_path / "a.csv"
    header = "1\n00:00:01,000 --> 00:00:04,000\n"
    source.write_text(header + "Snow\n", encoding="utf8")
    draft.write_text(header + "Neige\n", encoding="utf8")
    csv.write_text("id,start,end,severity,warnings\n1,00:00:01,00:04.000,warning,Check grammar\n", encoding="utf8")
    row, = ReviewSession(source, draft, csv).rows
    assert row["warnings"] == "Check grammar"
    assert (row["start"], row["end"]) == ("00:00:01,000", "00:00:04,000")


def test_untagged_mixed_script_draft_keeps_matching_warning(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path)
    source, draft, csv = tmp_path / "train.en.srt", tmp_path / "train.srt", tmp_path / "train.csv"
    source.write_text("1\n00:00:01,000 --> 00:00:04,000\nWhich express train?\n", encoding="utf8")
    doc = core.parse_subtitle_text(source.read_text("utf8"), ".srt")
    values = {"1": "Northbound Metro Express عبر?"}
    draft.write_text(core.rebuild_subtitle_for_target(doc, values, "ar"), encoding="utf8")
    csv.write_text("id,translated,severity,warnings\n1," + values["1"] + ",warning,Check name\n", encoding="utf8")
    assert "Check name" in ReviewSession(source, draft, csv).rows[0]["warnings"]
