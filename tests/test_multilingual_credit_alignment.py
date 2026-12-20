import pytest

from nyx_ai_translator.pipeline import qa
from nyx_ai_translator.subtitles import parse_subtitle_text


def subtitles(ext, lines):
    if ext == ".ass":
        return "[Events]\nFormat: Start, End, Actor, Effect, Text\n" + "".join(
            f"Dialogue: 0:00:{i:02}.00,0:00:{i+1:02}.00,A,,{line}\n"
            for i, line in enumerate(lines, 4)
        )
    text = "\n".join(
        f"{i}\n00:00:{i:02},000 --> 00:00:{i+1:02},000\n{line}\n"
        for i, line in enumerate(lines, 4)
    )
    return "WEBVTT\n\n" + text.replace(",000", ".000") if ext == ".vtt" else text


@pytest.mark.parametrize("ext", [".srt", ".ass", ".vtt"])
def test_opening_note_preserves_dialogue_qa(ext):
    source = ["Find the compass.", "Look outside.", "Wait for me.", "Close the door."]
    doc = parse_subtitle_text(subtitles(ext, source), ext)
    output = subtitles(ext, [source[0], "انظر outside.", "\u200fانتظرني.\u200f", source[-1]])
    plain = qa.evaluate_multilingual_qa(doc, output, source_language="en", target_language="ar")
    assert plain.copy_through_ids == ("1", "4")
    assert plain.likely_source_leftover_ids == ("2",)
    assert plain.unexpected_script_ids == ("1", "2", "4")
    credited = qa.add_translator_note_to_output(output, ext)
    assert qa.evaluate_multilingual_qa(doc, credited, source_language="en", target_language="ar") == plain


def test_literal_permission_and_inline_spacing_stay_with_the_source_cue():
    source = subtitles(".srt", ["Type שלום exactly.", "<b>Heavy</b> rain."])
    output = subtitles(".srt", ["اكتب שלום تمامًا.", "<b>مطر</b>غزير שלום."])
    doc = parse_subtitle_text(source, ".srt")
    result = qa.evaluate_multilingual_qa(doc, qa.add_translator_note_to_output(output, ".srt"), target_language="ar")
    assert result.unexpected_script_ids == ("2",)
    assert result.inline_spacing_ids == ("2",)


def test_credit_like_dialogue_is_still_checked():
    text = qa.add_translator_note_to_output(subtitles(".srt", ["مرحبًا."]), ".srt")
    doc = parse_subtitle_text(text, ".srt")
    assert qa.evaluate_multilingual_qa(doc, text, target_language="ar").copy_through_ids == ("1", "2")


def test_mistimed_dialogue_cannot_borrow_a_literal_after_a_credit():
    doc = parse_subtitle_text(subtitles(".srt", ["Type שלום exactly."]), ".srt")
    output = subtitles(".srt", ["اكتب שלום تمامًا."]).replace("04,000", "04,500")
    result = qa.evaluate_multilingual_qa(doc, qa.add_translator_note_to_output(output, ".srt"), target_language="ar")
    assert result.unexpected_script_ids
    assert any("timing" in warning for warning in result.warnings)
