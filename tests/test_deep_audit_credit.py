"""A product name or an opening spoken line must never disappear from review."""
import pytest
from nyx_ai_translator import core
from nyx_ai_translator.subtitles.credits import authored_credit_id

CREDIT="Translated By Nyx Translator"

@pytest.mark.parametrize("suffix,source", [
    (".srt","1\n00:00:00,000 --> 00:00:03,000\nSomeone wrote "+CREDIT+".\n"),
    (".vtt","WEBVTT - example\n\nspoken\n00:00:00.000 --> 00:00:03.000\n"+CREDIT+"\n"),
    (".ass","[Script Info]\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\nDialogue: 0,0:00:00.00,0:00:03.00,Default,,0,0,0,,"+CREDIT+"\n")
])
def test_credit_like_dialogue_survives_and_real_credit_is_added_once(suffix,source):
    def parse(s):
        return core.parse_subtitle_text(s, suffix)
    assert authored_credit_id(parse(source)) is None
    hidden=core.add_translator_note_to_output(source,suffix,visible=False)
    assert authored_credit_id(parse(hidden)) is None
    visible=core.add_translator_note_to_output(hidden,suffix)
    doc=parse(visible)
    assert authored_credit_id(doc)==doc.units[0].id
    assert len(doc.units)==2 and doc.units[1].original_text==parse(source).units[0].original_text
    assert core.add_translator_note_to_output(visible,suffix)==visible


@pytest.mark.parametrize("fmt",["srt","vtt","webvtt"])
def test_literal_provenance_in_spoken_dialogue_is_not_metadata(fmt):
    from nyx_ai_translator.subtitles.credits import has_authored_marker, METADATA
    body="1\n00:00:00,000 --> 00:00:03,000\nNOTE "+METADATA+"\n"
    assert not has_authored_marker(body,fmt)
    assert has_authored_marker("NOTE "+METADATA+"\r\n\r\n"+body,fmt)

def test_late_zero_id_is_not_generated_credit():
    raw="0\n00:00:07,000 --> 00:00:10,000\n"+r"{\an8}Ordinary sign"+"\n"
    doc=core.parse_subtitle_text(core.add_translator_note_to_output(raw,"srt",visible=False),".srt")
    assert authored_credit_id(doc) is None
