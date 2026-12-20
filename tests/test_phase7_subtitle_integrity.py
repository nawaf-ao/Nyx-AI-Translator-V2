from nyx_ai_translator.subtitles import parse_subtitle_text, rebuild_subtitle, subtitle_preflight


def test_literal_nyx_placeholder_names_round_trip_without_data_loss():
    srt = "1\n00:00:01,000 --> 00:00:02,000\nShow <TAG_1> and <ASS_BREAK_2> literally\n"
    srt_doc = parse_subtitle_text(srt, ".srt")
    assert "<TAG_1>" not in srt_doc.units[0].text
    assert rebuild_subtitle(srt_doc, {"1": srt_doc.units[0].text}) == srt

    ass = """[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,Show <TAG_1> literally
"""
    ass_doc = parse_subtitle_text(ass, ".ass")
    assert rebuild_subtitle(
        ass_doc, {ass_doc.units[0].id: ass_doc.units[0].text},
    ) == ass


def test_vtt_lossless_rebuild_changes_only_payload():
    source = "WEBVTT - demo\n\nNOTE keep me\nmetadata\n\nintro\n00:01.000 --> 00:03.000 line:90% align:start\nHello\nworld\n\n"
    doc = parse_subtitle_text(source, ".vtt")
    output = rebuild_subtitle(doc, {"1": "مرحبا\nبالعالم"})
    assert output.startswith("WEBVTT - demo")
    assert "NOTE keep me\nmetadata" in output
    assert "intro\n00:01.000 --> 00:03.000 line:90% align:start" in output
    assert "مرحبا\nبالعالم" in output


def test_malformed_srt_without_blank_lines_is_recovered_and_reported():
    source = "1\n00:00:01,000 --> 00:00:02,000\nHello\n2\n00:00:03,000 --> 00:00:04,000\nThere\n"
    doc = parse_subtitle_text(source, ".srt")
    report = subtitle_preflight(source, doc)
    assert report.ok
    assert len(doc.units) == 2
    assert "missing blank separators" in report.warnings[0]


def test_arrow_inside_srt_dialogue_is_not_misparsed_as_timing():
    source = (
        "HEADER keep\n\n1\n00:00:01,000 --> 00:00:02,000\n"
        "Turn A --> B\n\nTRAILER keep\n"
    )
    doc = parse_subtitle_text(source, ".srt")
    assert len(doc.units) == 1
    assert "Turn A --> B" in doc.units[0].text
    rebuilt = rebuild_subtitle(doc, {"1": "انتقل من A --> B"})
    assert "HEADER keep" in rebuilt
    assert "TRAILER keep" in rebuilt


def test_arrow_inside_vtt_dialogue_is_not_misparsed_as_timing():
    source = "WEBVTT\n\n00:01.000 --> 00:02.000\nA --> B\n"
    doc = parse_subtitle_text(source, ".vtt")
    assert len(doc.units) == 1
    assert "A --> B" in doc.units[0].text


def test_preflight_warns_about_inherited_replacement_characters():
    source = "1\n00:00:01,000 --> 00:00:02,000\nBad \ufffd text\n"
    report = subtitle_preflight(source, parse_subtitle_text(source, ".srt"))
    assert report.ok
    assert any("1" in warning for warning in report.warnings)


def test_srt_inline_styling_is_protected_and_restored():
    source = (
        "1\n00:00:01,000 --> 00:00:02,000\n"
        '<i>Hello</i> <font color="#ff0">world</font>\n'
    )
    doc = parse_subtitle_text(source, ".srt")

    assert "<i>" not in doc.units[0].text
    assert "<INLINE_TAG_" in doc.units[0].text
    output = rebuild_subtitle(
        doc,
        {"1": "<INLINE_TAG_1>مرحبا<INLINE_TAG_2> <INLINE_TAG_3>بالعالم<INLINE_TAG_4>"},
    )

    assert '<i>مرحبا</i> <font color="#ff0">بالعالم</font>' in output


def test_vtt_speaker_class_and_timestamp_tags_are_preserved():
    source = (
        "WEBVTT\n\n00:00:01.000 --> 00:00:03.000 align:start\n"
        "<v Roger><c.yellow>Hello</c> <00:00:02.000>there</v>\n"
    )
    doc = parse_subtitle_text(source, ".vtt")
    assert doc.units[0].tags["__speaker__"] == "Roger"
    translated = doc.units[0].text.replace("Hello", "مرحبا").replace("there", "هناك")
    output = rebuild_subtitle(doc, {"1": translated})

    assert "<v Roger><c.yellow>مرحبا</c> <00:00:02.000>هناك</v>" in output
    assert "align:start" in output


def test_ass_custom_event_order_exposes_speaker_style_and_timing():
    source = (
        "[Script Info]\nTitle: demo\n\n[Events]\n"
        "Format: Name, Style, End, Start, Text\n"
        "Dialogue: Maya,Whisper,0:00:02.00,0:00:01.00,Hello\n"
    )
    doc = parse_subtitle_text(source, ".ass")
    assert doc.units[0].tags["__speaker__"] == "Maya"
    assert doc.units[0].tags["__style__"] == "Whisper"
    assert doc.units[0].tags["__start__"] == "0:00:01.00"
    assert doc.units[0].tags["__end__"] == "0:00:02.00"


def test_ass_dialogue_outside_events_is_not_translated():
    source = "[Script Info]\nDialogue: not,an,event\n"
    assert parse_subtitle_text(source, ".ass").units == []


def test_validation_rejects_srt_output_that_loses_inline_styling():
    from nyx_ai_translator.pipeline.qa import validate_output

    source = "1\n00:00:01,000 --> 00:00:02,000\n<i>Hello</i>\n"
    doc = parse_subtitle_text(source, ".srt")
    broken = "1\n00:00:01,000 --> 00:00:02,000\nمرحبا\n"

    result = validate_output(doc, broken, target_language="ar")

    assert not result.ok
    assert any("missing subtitle styling/control" in error for error in result.errors)


def test_preflight_rejects_invalid_or_reversed_timestamps_before_translation():
    invalid = "1\nnot-a-time --> 00:00:02,000\nHello\n"
    reversed_time = "1\n00:00:03,000 --> 00:00:02,000\nHello\n"

    invalid_report = subtitle_preflight(invalid, parse_subtitle_text(invalid, ".srt"))
    reversed_report = subtitle_preflight(reversed_time, parse_subtitle_text(reversed_time, ".srt"))

    assert not invalid_report.ok
    assert any("invalid timestamp" in error for error in invalid_report.errors)
    assert not reversed_report.ok
    assert any("not after" in error for error in reversed_report.errors)
