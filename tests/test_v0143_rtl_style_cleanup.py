from __future__ import annotations

import io
import http.client
import json
import urllib.error

from nyx_ai_translator import core
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.pipeline.qa import (
    normalize_rtl_terminal_punctuation,
    is_removable_inline_emphasis,
    semantic_media_quality_issues,
    strip_rtl_ass_inline_emphasis,
    strip_rtl_inline_style_placeholders,
    validate_output,
)
from nyx_ai_translator.providers.protocol import parse_json_mapping, translation_prompt
from nyx_ai_translator.providers import http as provider_http


ASS = r"""[Script Info]
Title: RTL cleanup

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,32,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2,1,2,10,10,18,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,{\an8}{\i1}Hello{\i0}\N{\pos(100,200)}world!
Dialogue: 0,0:00:04.00,0:00:06.00,Default,,0,0,0,,Work {\b1}hard{\b0}!
"""


def test_rtl_emphasis_cleanup_removes_only_safe_inline_emphasis() -> None:
    cleaned = strip_rtl_ass_inline_emphasis(ASS, "ar", "emphasis")

    assert r"{\i1}" not in cleaned
    assert r"{\i0}" not in cleaned
    assert r"{\b1}" not in cleaned
    assert r"{\b0}" not in cleaned
    assert r"{\an8}" in cleaned
    assert r"{\pos(100,200)}" in cleaned
    assert r"\N" in cleaned


def test_rtl_cleanup_handles_leading_and_embedded_placeholders_and_validates() -> None:
    doc = core.parse_subtitle_text(ASS, ".ass")
    translations = {
        "1": "مرحبًا<TAG_3><ASS_BREAK_5><TAG_4>بالعالم!",
        "2": "اعمل <TAG_1>بجد<TAG_2>!",
    }
    translations = {
        unit.id: strip_rtl_inline_style_placeholders(
            unit, translations[unit.id], "ar", "emphasis",
        )
        for unit in doc.units
    }
    output = strip_rtl_ass_inline_emphasis(
        core.rebuild_subtitle(doc, translations), "ar", "emphasis",
    )

    assert r"{\an8}" in output
    assert r"{\pos(100,200)}" in output
    assert r"\N" in output
    assert r"{\i" not in output and r"{\b" not in output
    assert not validate_output(doc, output, "ar").ok
    assert validate_output(
        doc, output, "ar", rtl_inline_style_cleanup="emphasis",
    ).ok


def test_rtl_cleanup_is_not_applied_to_non_rtl_targets() -> None:
    assert strip_rtl_ass_inline_emphasis(ASS, "fr", "emphasis") == ASS


def test_rtl_emphasis_cleanup_removes_srt_html_emphasis() -> None:
    source = "1\n00:00:01,000 --> 00:00:03,000\nDo <i>not</i> move.\n"
    doc = core.parse_subtitle_text(source, ".srt")
    unit = doc.units[0]
    cleaned = strip_rtl_inline_style_placeholders(
        unit, "لا <INLINE_TAG_1>تتحرك<INLINE_TAG_2>.", "ar", "emphasis",
    )
    output = strip_rtl_ass_inline_emphasis(
        core.rebuild_subtitle(doc, {unit.id: cleaned}), "ar", "emphasis",
    )
    assert "<i>" not in output
    assert "</i>" not in output
    assert "لا تتحرك." in output


def test_rtl_cleanup_removes_emphasis_before_provider_request(monkeypatch) -> None:
    doc = core.parse_subtitle_text(ASS, ".ass")
    captured = []

    def fake_translate(units, *_args, **_kwargs):
        captured.extend(units)
        return {unit.id: unit.text for unit in units}

    monkeypatch.setattr(core, "translate_openai_compatible", fake_translate)
    monkeypatch.setattr(
        core.provider_routing,
        "route_translation",
        lambda provider, cfg, backends: backends[provider](),
    )
    cfg = {
        "general": {"rtl_inline_style_cleanup": "emphasis"},
        "providers": {"openrouter": {"enabled": True}},
    }
    core.translate_chunk(doc.units, "en", "ar", "openrouter", cfg)
    assert captured
    assert all(
        placeholder not in unit.text
        for unit in captured
        for placeholder, value in unit.tags.items()
        if not placeholder.startswith("__") and is_removable_inline_emphasis(value)
    )
    assert any("<ASS_BREAK_" in unit.text for unit in captured)


def test_rtl_cleanup_does_not_glue_words_after_removing_misplaced_style_tags() -> None:
    doc = core.parse_subtitle_text(ASS, ".ass")
    unit = doc.units[1]

    assert strip_rtl_inline_style_placeholders(
        unit, "إنه استفزاز<TAG_1>أنا<TAG_2>!", "ar", "emphasis",
    ) == "إنه استفزاز أنا!"
    assert strip_rtl_inline_style_placeholders(
        unit, "ساعد<TAG_1>ني<TAG_2>!", "ar", "emphasis",
    ) == "ساعدني!"


def test_arabic_orphan_clitic_across_line_break_is_review_candidate() -> None:
    issues = semantic_media_quality_issues(
        "to keep us from getting rest",
        "هذه خدعة ل<ASS_BREAK_1>منعنا من الراحة",
    )
    assert "Arabic bound clitic stranded across subtitle line break" in issues
    suffix_issues = semantic_media_quality_issues(
        "deep enough to transform her into the Shiyuu",
        "عميقة بما يكفي لتحويل<ASS_BREAK_1>ها إلى الشيو",
    )
    assert "Arabic bound suffix stranded across subtitle line break" in suffix_issues


def test_arabic_morphology_retry_requires_natural_rephrasing() -> None:
    unit = core.TranslationUnit(
        "1",
        "The parcel arrived<ASS_BREAK_1>by train.",
        "",
        tags={
            "__review_translation__": "وصل الطرد ب<ASS_BREAK_1>القطار.",
            "__review_strict__": "1",
            "__review_arabic_morphology__": "1",
        },
    )
    messages = translation_prompt([unit], "en", "ar")

    assert "Do not merely attach the clitic" in messages[0]["content"]
    assert "Rephrase the complete sentence" in messages[0]["content"]
    assert "preserving every line-break placeholder exactly once" in messages[0]["content"]
    assert "أفتخر" not in messages[0]["content"] and "دائماً" not in messages[0]["content"]
    payload = json.loads(messages[1]["content"].split("Translate all subtitle text:\n")[1])
    assert payload[0]["draft_translation"] == unit.tags["__review_translation__"]


def test_translation_prompt_preserves_kinship_and_investigation_terms() -> None:
    unit = core.TranslationUnit(
        "1",
        "My daughter-in-law has an alibi.",
        "My daughter-in-law has an alibi.",
    )
    messages = translation_prompt([unit], "en", "ar")

    system = messages[0]["content"]
    assert "kinship" in system and "distinctions between specialized terms" in system
    assert unit.text in messages[1]["content"]
    unrelated = core.TranslationUnit("2", "Please close the window.", "")
    assert system == translation_prompt([unrelated], "en", "ar")[0]["content"]
    assert all(word not in system for word in ("daughter-in-law", "wife", "alibi", "murder"))


def test_arabic_orphan_clitic_blocks_final_output_validation() -> None:
    source = core.parse_subtitle_text(
        "1\n00:00:01,000 --> 00:00:03,000\nGo and get a read.\n",
        ".srt",
    )
    broken = (
        "1\n00:00:01,000 --> 00:00:03,000\n"
        "اذهب إلى نايفو و\nاستطلع الوضع.\n"
    )
    result = core.validate_output(
        source,
        broken,
        "ar",
        source_language="en",
        target_profile="arabic-media",
    )
    assert not result.ok
    assert "Arabic bound morphology remains after repair: #1" in result.errors


def test_srt_and_vtt_physical_line_breaks_are_protected_and_restored() -> None:
    srt = "1\n00:00:01,000 --> 00:00:02,000\nFirst line\nSecond line\n"
    srt_doc = core.parse_subtitle_text(srt, ".srt")
    assert srt_doc.units[0].text == "First line<ASS_BREAK_1>Second line"
    assert "السطـر الأول\nالسطر الثاني" in core.rebuild_subtitle(
        srt_doc, {"1": "السطـر الأول<ASS_BREAK_1>السطر الثاني"},
    )

    vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nFirst line\nSecond line\n"
    vtt_doc = core.parse_subtitle_text(vtt, ".vtt")
    assert vtt_doc.units[0].text == "First line<ASS_BREAK_1>Second line"
    assert "السطـر الأول\nالسطر الثاني" in core.rebuild_subtitle(
        vtt_doc, {"1": "السطـر الأول<ASS_BREAK_1>السطر الثاني"},
    )


def test_source_aware_punctuation_handles_tags_and_multiple_marks() -> None:
    assert normalize_rtl_terminal_punctuation(
        "Really?!", "؟!<TAG_1>حقًا<TAG_2>", "ar",
    ) == "<TAG_1>حقًا<TAG_2>؟!"
    assert normalize_rtl_terminal_punctuation(
        "Stop...", "...توقف<ASS_BREAK_1>الآن", "ar",
    ) == "توقف<ASS_BREAK_1>الآن..."
    assert normalize_rtl_terminal_punctuation(
        "Were you lying again?", "هل كنت تكذب مرة أخرى ؟", "ar",
    ) == "هل كنت تكذب مرة أخرى؟"
    assert normalize_rtl_terminal_punctuation(
        "Hello!<ASS_BREAK_1>Ready?",
        "مرحبا !<ASS_BREAK_1>جاهز ؟<INLINE_TAG_1>",
        "ar",
    ) == "مرحبا!<ASS_BREAK_1>جاهز؟<INLINE_TAG_1>"


def test_gui_contract_exposes_rtl_cleanup_mode() -> None:
    spec = GuiJobSpec(input_path="episode.ass", rtl_inline_style_cleanup="emphasis")
    assert spec.as_dict()["rtl_inline_style_cleanup"] == "emphasis"


def test_provider_protocol_accepts_identical_concatenated_json_documents() -> None:
    payload = (
        '{"120__segment_1":"النص"}'
        '{"120__segment_1":"النص"}'
    )
    assert parse_json_mapping(
        payload, expected_ids=["120__segment_1"],
    ) == {"120__segment_1": "النص"}


def test_transient_openrouter_style_http_400_is_retried(monkeypatch) -> None:
    attempts = 0

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self) -> bytes:
            return b'{"ok":true}'

    def urlopen(*_args, **_kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            body = b'{"error":{"code":400,"message":"Provider returned error"}}'
            raise urllib.error.HTTPError(
                "https://openrouter.invalid", 400, "Bad Request", {}, io.BytesIO(body),
            )
        return Response()

    waits: list[float] = []
    monkeypatch.setattr("nyx_ai_translator.providers.http.open_provider_request", urlopen)
    assert provider_http.json_http(
        "https://openrouter.invalid", {}, max_retries=2, sleeper=waits.append,
    ) == {"ok": True}
    assert attempts == 2
    assert len(waits) == 1 and 0.5 <= waits[0] <= 1


def test_truncated_chunked_provider_get_is_retried(monkeypatch) -> None:
    attempts = 0

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self) -> bytes:
            return b'{"ok":true}'

    def urlopen(*_args, **_kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise http.client.IncompleteRead(b'{"partial":')
        return Response()

    waits: list[float] = []
    monkeypatch.setattr("nyx_ai_translator.providers.http.open_provider_request", urlopen)
    monkeypatch.setattr(provider_http.time, "sleep", waits.append)
    assert provider_http.json_get("https://provider.invalid", max_retries=1) == {"ok": True}
    assert attempts == 2
    assert len(waits) == 1 and 0.5 <= waits[0] <= 1


def test_openrouter_nested_upstream_error_detail_is_bounded() -> None:
    body = json.dumps({
        "error": {
            "code": 400,
            "message": "Provider returned error",
            "metadata": {
                "provider_name": "OpenAI",
                "raw": json.dumps({
                    "error": {
                        "type": "invalid_request_error",
                        "message": "Unsupported request parameter",
                    }
                }),
                "request_body": "must never be included",
            },
        }
    }).encode()
    exc = urllib.error.HTTPError(
        "https://openrouter.invalid", 400, "Bad Request", {}, io.BytesIO(body),
    )
    error = provider_http._http_failure(exc, get=False, form=False)
    # The structured invalid request takes precedence over the generic upstream wrapper.
    assert error.category == "provider-http" and not error.retryable
    assert "upstream_provider=OpenAI" in str(error)
    assert "upstream_type=invalid_request_error" in str(error)
    assert "Unsupported request parameter" not in str(error)
    assert "must never be included" not in str(error)


def test_rtl_terminal_punctuation_is_repaired_per_protected_subtitle_line() -> None:
    assert normalize_rtl_terminal_punctuation(
        "Hello!<ASS_BREAK_1>How are you?",
        "!مرحبا<ASS_BREAK_1>؟كيف حالك",
        "Arabic",
    ) == "مرحبا!<ASS_BREAK_1>كيف حالك؟"


def test_retry_after_accepts_seconds_and_http_dates() -> None:
    assert provider_http._retry_after_seconds("2.5") == 2.5
    assert provider_http._retry_after_seconds("Wed, 21 Oct 2099 07:28:00 GMT") > 0
    assert provider_http._retry_after_seconds("not-a-date") is None
