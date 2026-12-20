"""Short source interjections must not slip through mixed-script output QA."""
import pytest

from nyx_ai_translator.pipeline.qa import _has_unexpected_script, SCRIPT_SPECS
from nyx_ai_translator import core
from nyx_ai_translator.pipeline import qa


@pytest.mark.parametrize("text", [
    "أه-huh.", "أه‐huh.", "أه‑huh.", "أه–huh.",
    "Uh-huh.", "uh-huh", "huh?", "Huh?", "نعم، huh.",
])
def test_short_english_interjections_are_flagged(text):
    assert _has_unexpected_script(text, "ar", SCRIPT_SPECS["ar"][1])


@pytest.mark.parametrize("text", [
    "نعم.", "أه؟", "استخدم GPS.", "تقنية AI.", "Huh", "Mr Huh هنا.", "Hi Shin", "HUH",
])
def test_legitimate_short_names_and_acronyms_remain_allowed(text):
    assert not _has_unexpected_script(text, "ar", SCRIPT_SPECS["ar"][1])


def test_real_hyphenated_interjection_is_reported_in_output_and_cue_review():
    doc = core.parse_subtitle_text("1\n00:00:01,000 --> 00:00:02,000\nUh-huh.\n", ".srt")
    translated = "أه-huh."
    output = core.rebuild_subtitle(doc, {"1": translated})
    result = qa.evaluate_multilingual_qa(doc, output, source_language="en", target_language="ar")
    assert result.status == "warning"
    assert result.unexpected_script_ids == ("1",)
    severity, warnings = qa.unit_review_severity(
        doc.units[0], translated, core.ValidationResult(ok=True), target_language="ar", source_language="en",
    )
    assert severity == "warning"
    assert "unexpected script leakage" in warnings
