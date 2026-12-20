
import pytest

from nyx_ai_translator import core as nyx
from nyx_ai_translator.pipeline import qa


def document(text: str = "Hello there."):
    return nyx.parse_subtitle_text(
        f"1\n00:00:01,000 --> 00:00:02,000\n{text}\n", ".srt"
    )


@pytest.mark.parametrize(
    ("target", "translated", "script"),
    [
        ("ar", "مرحبًا بك.", "Arabic"),
        ("ja", "こんにちは。", "Japanese"),
        ("ru", "Добро пожаловать.", "Cyrillic"),
    ],
)
def test_target_script_qa_passes_supported_non_latin_targets(target, translated, script):
    doc = document()
    output = nyx.rebuild_subtitle(doc, {"1": translated})

    result = qa.evaluate_multilingual_qa(
        doc, output, source_language="en", target_language=target,
    )

    assert result.status == "passed"
    assert result.expected_script == script
    assert result.script_ratio >= 0.55
    assert result.checks["semantic_correctness"] == "not-evaluated"


def test_wrong_target_script_is_reported_without_claiming_semantic_failure():
    doc = document()
    output = nyx.rebuild_subtitle(doc, {"1": "This is still English."})

    result = qa.evaluate_multilingual_qa(
        doc, output, source_language="en", target_language="ar",
    )

    assert result.status == "warning"
    assert result.script_ratio == 0
    assert any("expected Arabic" in warning for warning in result.warnings)
    assert result.checks["semantic_correctness"] == "not-evaluated"


def test_non_latin_target_warns_on_lowercase_latin_and_foreign_script_leakage():
    doc = nyx.parse_subtitle_text(
        "1\n00:00:01,000 --> 00:00:02,000\nWe should leave now.\n\n"
        "2\n00:00:02,000 --> 00:00:03,000\nBring the keys.\n",
        ".srt",
    )
    output = nyx.rebuild_subtitle(doc, {
        "1": "\u064a\u062c\u0628 \u0623\u0646 leave \u0627\u0644\u0622\u0646.",
        "2": "\u0623\u062d\u0636\u0631 \u043a\u043b\u044e\u0447\u0438 \u0627\u0644\u0633\u064a\u0627\u0631\u0629.",
    })

    result = qa.evaluate_multilingual_qa(
        doc, output, source_language="en", target_language="ar",
    )

    assert result.status == "warning"
    assert result.unexpected_script_ids == ("1", "2")
    assert any("unexpected script leakage" in warning for warning in result.warnings)
    severity, warning = qa.unit_review_severity(
        doc.units[0], "\u064a\u062c\u0628 \u0623\u0646 leave \u0627\u0644\u0622\u0646.",
        nyx.ValidationResult(ok=True), target_language="ar", source_language="en",
    )
    assert severity == "warning"
    assert "unexpected script leakage" in warning


def test_non_latin_target_warns_when_latin_text_is_glued_to_target_script():
    doc = document("Chopper needs medicine.")
    output = nyx.rebuild_subtitle(doc, {"1": "تشوبر يحتاج medicaة."})

    result = qa.evaluate_multilingual_qa(
        doc, output, source_language="en", target_language="ar",
    )

    assert result.status == "warning"
    assert result.unexpected_script_ids == ("1",)


def test_latin_target_uses_offline_language_detection():
    doc = document("We must leave before the storm arrives.")
    output = nyx.rebuild_subtitle(
        doc, {"1": "Nous devons partir avant l'arrivée de la tempête."}
    )

    result = qa.evaluate_multilingual_qa(
        doc, output, source_language="en", target_language="fr",
    )

    assert result.status == "passed"
    assert result.detected_language == "fr"
    assert result.checks["target_language"] == "evaluated"


def test_unknown_target_check_is_explicitly_not_evaluated_when_detector_unavailable(monkeypatch):
    doc = document()
    output = nyx.rebuild_subtitle(doc, {"1": "Saluton al ĉiuj."})
    monkeypatch.setattr(qa, "detect_unit_languages", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("offline")))

    result = qa.evaluate_multilingual_qa(
        doc, output, source_language="en", target_language="eo",
    )

    assert result.status == "not-evaluated"
    assert result.checks["target_language"] == "not-evaluated"


def test_copy_through_and_source_leftovers_are_conservative_about_names_and_acronyms():
    doc = document("Tell Maya at NASA to bring the medical kit.")
    copied = nyx.rebuild_subtitle(doc, {"1": doc.units[0].text})
    names_only = nyx.rebuild_subtitle(doc, {"1": "أخبري مايا في NASA أن تحضر الحقيبة الطبية."})

    copied_result = qa.evaluate_multilingual_qa(
        doc, copied, source_language="en", target_language="ar",
    )
    names_result = qa.evaluate_multilingual_qa(
        doc, names_only, source_language="en", target_language="ar",
    )

    assert copied_result.copy_through_ids == ("1",)
    assert names_result.copy_through_ids == ()
    assert names_result.likely_source_leftover_ids == ()


def test_intentional_mixed_source_does_not_raise_copy_or_leftover_warnings():
    doc = document("Maya")
    output = nyx.rebuild_subtitle(doc, {"1": "Maya"})

    result = qa.evaluate_multilingual_qa(
        doc, output, source_language="en", target_language="ar", mixed_source=True,
    )

    assert result.copy_through_ids == ("1",)
    assert not any("copied through" in warning for warning in result.warnings)
    assert result.checks["source_leftovers"] == "not-evaluated"


def test_universal_validation_rejects_identifier_timing_replacement_and_control_damage():
    doc = document()
    damaged = "2\n00:00:01,500 --> 00:00:02,500\nمرحبًا\ufffd\x01\n"

    result = qa.validate_output(doc, damaged, "ar", source_language="en")

    assert not result.ok
    assert "cue/event identifiers or ordering changed" in result.errors
    assert "cue timings changed" in result.errors
    assert any("replacement character" in error for error in result.errors)
    assert any("control character" in error for error in result.errors)


def test_pipeline_trace_records_multilingual_qa_without_semantic_overclaim(tmp_path, monkeypatch):
    source = tmp_path / "demo.en.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello Maya.\n", encoding="utf-8")
    monkeypatch.setattr(
        nyx, "translate_units",
        lambda units, *args, **kwargs: {item.id: "مرحبًا يا مايا." for item in units},
    )
    trace = {}

    nyx.translate_subtitle_file(
        source, "en", "ar", "free", nyx.default_config(), overwrite=True, trace=trace,
    )

    assert trace["multilingual_qa"]["status"] == "passed"
    assert trace["multilingual_qa"]["expected_script"] == "Arabic"
    assert trace["multilingual_qa"]["checks"]["semantic_correctness"] == "not-evaluated"
