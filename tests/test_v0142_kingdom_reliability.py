import io
import json
import urllib.error

import pytest

from nyx_ai_translator import core as nyx
from nyx_ai_translator.agent.contracts import AgentErrorCode
from nyx_ai_translator.agent.service import _classify_error
from nyx_ai_translator.models import ProviderError, ProviderUsage
from nyx_ai_translator.pipeline import qa
from nyx_ai_translator.providers import http, protocol


def _ass_document():
    return nyx.parse_subtitle_text(
        "[Script Info]\nTitle: test\n[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,"
        "That goes\\N{\\i1}and {\\i0}Shun {\\i1}and {\\i0}Riboku!\n",
        ".ass",
    )


def test_ass_literal_line_break_is_not_latin_script_leakage():
    doc = _ass_document()
    unit = doc.units[0]
    output = nyx.rebuild_subtitle(
        doc,
        {unit.id: "هذا ينطبق<ASS_BREAK_5><TAG_1>و<TAG_2>شون "
                  "<TAG_3>و<TAG_4>ريبوكو!"},
    )

    result = qa.evaluate_multilingual_qa(
        doc, output, source_language="en", target_language="ar",
    )

    assert result.unexpected_script_ids == ()


def test_real_glued_latin_fragment_is_still_detected_and_can_block_strict_qa():
    doc = nyx.parse_subtitle_text(
        "1\n00:00:01,000 --> 00:00:02,000\nBring medicine.\n", ".srt"
    )
    output = nyx.rebuild_subtitle(doc, {"1": "أحضر medicaة."})

    warning = qa.validate_output(
        doc, output, "ar", source_language="en", strict_script_qa=False,
    )
    strict = qa.validate_output(
        doc, output, "ar", source_language="en", strict_script_qa=True,
    )

    assert warning.ok
    assert not strict.ok
    assert any("script leakage" in error for error in strict.errors)


def test_provider_mapping_rejects_reordered_ass_placeholders():
    unit = _ass_document().units[0]
    response = json.dumps([
        {
            "id": unit.id,
            "text": "هذا<ASS_BREAK_5><TAG_1><TAG_3>و<TAG_2><TAG_4>ريبوكو",
        }
    ], ensure_ascii=False)

    with pytest.raises(ValueError, match="reordered placeholder"):
        protocol.parse_json_mapping(response, [unit.id], [unit])


def test_final_validation_rejects_kingdom_italic_control_reordering():
    doc = _ass_document()
    output = nyx.rebuild_subtitle(
        doc,
        {"1": "هذا<ASS_BREAK_5><TAG_1><TAG_3>و<TAG_2><TAG_4>ريبوكو"},
    )

    result = qa.validate_output(doc, output, "ar", source_language="en")

    assert not result.ok
    assert any("styling/control sequence changed" in error for error in result.errors)


def test_style_alignment_never_nests_one_repeated_span_inside_another_pair():
    translated = "<TAG_1>و<TAG_2> شون <TAG_3>و<TAG_4> ريبوكو"

    first = qa.align_protected_style_translation(
        translated, "<TAG_1>", "<TAG_2>", "و",
    )
    second = qa.align_protected_style_translation(
        first, "<TAG_3>", "<TAG_4>", "و",
    )

    assert qa.presentation_control_sequence(second) == qa.presentation_control_sequence(translated)
    assert "<TAG_1><TAG_3>" not in second
    assert "<TAG_2><TAG_4>" not in second


def test_http_400_keeps_bounded_redacted_provider_detail(monkeypatch):
    fake_secret = "sk-" + "12345678901234567890"
    body = json.dumps({
        "error": {
            "code": "invalid_model",
            "param": "model",
            "message": "Unknown model " + fake_secret,
        }
    }).encode("utf-8")

    def fail(*_args, **_kwargs):
        raise urllib.error.HTTPError(
            "https://provider.invalid", 400, "Bad Request", {}, io.BytesIO(body)
        )

    monkeypatch.setattr("nyx_ai_translator.providers.http.open_provider_request", fail)
    with pytest.raises(ProviderError) as caught:
        http.json_http("https://provider.invalid", {"x": 1}, max_retries=0)

    message = str(caught.value)
    assert "invalid_model" in message
    assert "param=model" in message
    assert fake_secret not in message
    assert "[REDACTED]" in message

    code, _exit, recoverable, action = _classify_error(caught.value)
    assert code == AgentErrorCode.TRANSLATION_FAILED
    assert recoverable is True
    assert action and action["type"] == "retry_with_alternate_route"


def test_usage_distinguishes_transport_retries_from_pipeline_recovery():
    usage = ProviderUsage()
    usage.record_validation_split()
    usage.record_protected_segment_fallback()
    usage.semantic_review_cue_count = 12
    usage.semantic_strict_retry_cue_count = 3
    usage.style_alignment_span_count = 4

    report = usage.as_dict()

    assert report["retry_count"] == 0
    assert report["retry_scope"] == "transport-only"
    assert report["validation_split_count"] == 1
    assert report["protected_segment_fallback_count"] == 1
    assert report["semantic_review_cue_count"] == 12
    assert report["semantic_strict_retry_cue_count"] == 3
    assert report["style_alignment_span_count"] == 4


def test_single_reordered_placeholder_uses_protected_segment_fallback(monkeypatch):
    unit = nyx.TranslationUnit(
        "61", "That<TAG_1>and<TAG_2>Shun<TAG_3>and<TAG_4>Riboku", ""
    )

    def fake_translate(chunk, *_args, **_kwargs):
        current = chunk[0]
        if current.id == "61":
            raise ValueError("reordered placeholder(s) for id 61")
        return {current.id: "عربي"}

    monkeypatch.setattr(nyx, "translate_chunk", fake_translate)
    usage = ProviderUsage()
    result = nyx._translate_chunk_adaptive(
        [unit], "en", "ar", "openrouter", nyx.default_config(), usage=usage,
    )

    assert result["61"] == "عربي<TAG_1>عربي<TAG_2>عربي<TAG_3>عربي<TAG_4>عربي"
    assert usage.protected_segment_fallback_count == 1


def test_arabic_refinement_leaves_ambiguous_styled_boundaries_intact():
    assert nyx.refine_arabic_media_translation(
        "Workin' hard <TAG_1>and <TAG_2>workin' late!",
        "نعمل بجد <TAG_1>ون <TAG_2>نعمل حتى وقت متأخر!",
        "ar",
    ) == "نعمل بجد <TAG_1>ون <TAG_2>نعمل حتى وقت متأخر!"
    assert nyx.refine_arabic_media_translation(
        "something's bothering <TAG_1>me<TAG_2>",
        "هناك شيء يزعج <TAG_1>ني<TAG_2>",
        "ar",
    ) == "هناك شيء يزعج <TAG_1>ني<TAG_2>"
