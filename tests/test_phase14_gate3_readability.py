from __future__ import annotations

import csv
from pathlib import Path

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.pipeline.qa import (
    professional_subtitle_qa,
    validate_output,
    write_review_csv,
)
from nyx_ai_translator.pipeline.readability import (
    reflow_text,
    reflow_translations,
    resolve_readability_profile,
)
from nyx_ai_translator.subtitles import parse_subtitle_text, rebuild_subtitle


ASS = """[Script Info]
Title: Phase 14
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sign,Arial,30,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,8,10,10,30,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 2,0:00:01.00,0:00:04.00,Sign,Luffy,10,20,30,fx,{\\pos(640,80)}<i>This deliberately long styled translation remains safe and balanced.</i>
"""


def test_auto_profiles_are_target_aware_and_custom_values_are_bounded() -> None:
    assert resolve_readability_profile("ar").name == "arabic"
    assert resolve_readability_profile("ja").name == "cjk"
    assert resolve_readability_profile("fr").name == "general"
    custom = resolve_readability_profile(
        "fr", "custom",
        {"characters_per_line": 38, "characters_per_second": 19},
    )
    assert custom.name == "custom"
    assert custom.characters_per_line == 38
    with pytest.raises(ValueError, match="characters per line"):
        resolve_readability_profile(
            "fr", "custom", {"characters_per_line": 200},
        )
    with pytest.raises(ValueError, match="unknown readability"):
        resolve_readability_profile("fr", "custom", {"secret_rule": 1})


def test_source_anomalies_remain_informational_but_target_regressions_are_found() -> None:
    source = (
        "1\n00:00:00,000 --> 00:05:00,000\nHi\n\n"
        "2\n00:05:01,000 --> 00:05:03,000\nShort source\n"
    )
    doc = parse_subtitle_text(source, ".srt")
    report = professional_subtitle_qa(
        doc,
        {
            "1": "مرحبا",
            "2": "هذه ترجمة طويلة جدا وممتدة بصورة غير ضرورية " * 5,
        },
        mode="pro",
        target_language="ar",
    )
    first = [issue for issue in report.issues if issue.cue_id == "1"]
    second = [issue for issue in report.issues if issue.cue_id == "2"]
    assert first
    assert {issue.origin for issue in first} == {"source"}
    assert any(
        issue.origin == "translation"
        and issue.code in {"reading-speed-regression", "translation-expansion", "long-target-line"}
        for issue in second
    )


def test_dense_title_card_is_not_treated_as_translation_failure() -> None:
    crawl = "A long time ago in a galaxy far away " * 12
    source = f"1\n00:00:01,000 --> 00:00:31,000\n{crawl}\n"
    doc = parse_subtitle_text(source, ".srt")
    report = professional_subtitle_qa(
        doc, {"1": "منذ زمن بعيد في مجرة بعيدة " * 10},
        mode="pro", target_language="ar",
    )
    assert any(issue.origin == "source" for issue in report.issues)
    assert not any(issue.origin == "pipeline" for issue in report.issues)
    assert not any(
        issue.origin == "translation" and issue.severity == "warning"
        for issue in report.issues
    )


def test_opt_in_srt_reflow_balances_text_and_preserves_source_breaks() -> None:
    profile = resolve_readability_profile("en", "custom", {
        "characters_per_line": 30,
    })
    value = "This target sentence is deliberately long enough to need two balanced subtitle lines."
    changed = reflow_text(value, profile)
    assert changed.count("\n") == 1
    assert changed.replace("\n", " ") == value
    assert reflow_text("Source-defined\nbreak remains", profile) == "Source-defined\nbreak remains"


def test_ass_reflow_preserves_event_shell_position_and_inline_tags() -> None:
    doc = parse_subtitle_text(ASS, ".ass")
    unit = doc.units[0]
    profile = resolve_readability_profile(
        "en", "custom", {"characters_per_line": 36},
    )
    translations, changed = reflow_translations(
        doc, {unit.id: unit.text}, profile,
    )
    output = rebuild_subtitle(doc, translations)
    validation = validate_output(doc, output, "en", source_language="en")
    assert changed == (unit.id,)
    assert validation.ok, validation.errors
    assert "\\N" in output
    assert "Dialogue: 2,0:00:01.00,0:00:04.00,Sign,Luffy,10,20,30,fx," in output
    assert "{\\pos(640,80)}" in output
    assert "<i>" in output and "</i>" in output


def test_gui_contract_validates_custom_readability_before_provider_work() -> None:
    spec = GuiJobSpec(
        input_path="sample.srt",
        target_languages=("ar",),
        readability_profile="custom",
        readability_config={"characters_per_line": 40.0},
        reflow_target=True,
    )
    assert spec.reflow_target
    with pytest.raises(ValueError, match="characters per second"):
        GuiJobSpec(
            input_path="sample.srt",
            readability_profile="custom",
            readability_config={"characters_per_second": 100.0},
        )


def test_readability_findings_reach_existing_review_csv(tmp_path: Path) -> None:
    source = "1\n00:00:01,000 --> 00:00:02,000\nHi\n"
    doc = parse_subtitle_text(source, ".srt")
    translations = {"1": "مرحبا " * 20}
    output = rebuild_subtitle(doc, translations)
    validation = validate_output(doc, output, "ar", source_language="en")
    report = professional_subtitle_qa(
        doc, translations, mode="pro", target_language="ar",
    )
    destination = tmp_path / "review.csv"
    write_review_csv(
        destination, doc, translations, validation, "test",
        target_language="ar", source_language="en",
        professional_qa=report,
    )
    with destination.open(encoding="utf-8", newline="") as handle:
        row = next(csv.DictReader(handle))
    assert row["severity"] == "warning"
    assert "translation" in row["warnings"]


def test_pipeline_applies_reflow_locally_and_records_trace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "sample.en.srt"
    source.write_text(
        "1\n00:00:01,000 --> 00:00:04,000\nA short source sentence.\n",
        encoding="utf-8",
    )
    translated = (
        "هذه جملة عربية مترجمة طويلة بما يكفي لكي يعاد توزيعها "
        "بأمان على سطرين متوازنين"
    )

    def fake_translate(units, *_args, **_kwargs):
        return {unit.id: translated for unit in units}

    monkeypatch.setattr(core, "translate_units", fake_translate)
    cfg = core.default_config()
    cfg["general"].update({
        "readability_profile": "custom",
        "readability_config": {"characters_per_line": 40},
        "reflow_target": True,
    })
    trace: dict = {}
    output = core.translate_subtitle_file(
        source, "en", "ar", "free", cfg,
        overwrite=True, trace=trace,
    )
    rebuilt = output.read_text(encoding="utf-8-sig")
    dialogue = next(
        unit for unit in parse_subtitle_text(rebuilt, ".srt").units
        if "Translated By Nyx Translator" not in unit.original_text
    )
    assert "\n" in dialogue.original_text
    assert trace["target_reflow"]["enabled"] is True
    assert trace["target_reflow"]["changed_count"] == 1
