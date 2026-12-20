import pytest
from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.reports.evidence_text import (
    exact_visible_quote, preserve_one_word_edit, project_source, projected_quote,
)
from nyx_ai_translator.reports.bilingual import BilingualReview
from nyx_ai_translator.subtitles.common import parse_subtitle_text


@pytest.mark.parametrize("tag,fmt,accepted",[
    (r"{\3c&HFFFFFF&\4c&HABCDEF&}", "ass", True), ("<i>", "srt", True),
    (r"{\k15}", "ass",False), (r"{\p1}", "ass",False), ("{not spoken?}", "ass",False),
    ("<v Alice>", "vtt",False), ("<i>", "ass",False),
])
def test_legacy_quote_only_ignores_verified_presentation_tag(tag,fmt,accepted):
    original="Sister "+tag+"looks happy."
    unit=TranslationUnit("1","",original,tags={"<TAG_1>":tag})
    assert exact_visible_quote("Sister looks happy.",unit,fmt)==(original if accepted else None)
    assert exact_visible_quote("Sister is happy.",unit,fmt) is None
    unit.tags.clear()
    assert exact_visible_quote("Sister looks happy.",unit,fmt) is None


@pytest.mark.parametrize(("ext", "raw", "visible", "invalid"), [
    ("ass", r"Hello {private-note}there", "Hello there", "private-note"),
    ("ssa", r"Hello {\k20}there", "Hello there", r"\k20"),
    ("ass", r"Hello <i>there</i>", "Hello <i>there</i>", "Hello there"),
    ("ssa", r"Hello <i>there</i>", "Hello <i>there</i>", "Hello there"),
    ("ass", r"A message\nnot for you.", "A message not for you.", "A message for you."),
    ("ass", r"Hello\hthere", "Hello there", r"\h"),
    ("srt", "Hello <i>there</i>!", "Hello there!", "<i>"),
    ("vtt", "Hello <i>there</i>!", "Hello there!", "there</i>"),
    ("vtt", "Hello <v Alice>there", "Hello there", "Alice"),
    ("srt", r"Hello\Nthere\h!", r"Hello\Nthere\h!", "Hello there !"),
    ("vtt", r"Hello\nthere\h!", r"Hello\nthere\h!", "Hello there !"),
    ("srt", r"Hello {\an8}there", "Hello there", r"\an8"),
    ("vtt", "Wait <00:00:01.555>for <c.green>me</c>!", "Wait for me!", "green"),
    ("srt", "Wait <i>not</i> here", "Wait not here", "Wait here"),
    ("ass", "مرحبًا\u200f برنا، Jo!", "مرحبًا برنا، Jo!", "\u200f"),
])
def test_version_four_uses_one_projection_for_packets_and_quotes(ext, raw, visible, invalid):
    if ext in ("ass", "ssa"):
        body = "[Events]\nDialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,," + raw
    else:
        body = "1\n00:00:01,000 --> 00:00:02,000\n" + raw
    doc = parse_subtitle_text(body, "." + ext)
    unit, = doc.units
    projected = project_source(unit, doc.format)
    assert projected.text == visible and len(projected.spans) == len(visible)
    assert projected_quote(visible, unit, doc.format) == raw
    assert projected_quote(invalid, unit, doc.format) is None


def test_version_four_uses_first_visible_match_even_if_raw_match_exists_later():
    raw = r"{Go now}Go\hnow. Go now."
    unit = TranslationUnit("1", "", raw)
    projected = project_source(unit, "ass")
    assert projected.text == "Go now. Go now."
    start, end = projected.spans[2]
    assert raw[start:end] == r"\h"
    assert projected_quote("Go now", unit, "ass") == r"Go\hnow"


def test_drawing_coordinates_never_support_a_quote():
    unit = TranslationUnit("1", "", r"{\p1}m 7381 9274 l 5842 1637{\p0}")
    assert project_source(unit, "ass").text == ""
    assert projected_quote("7381", unit, "ass") is None


def test_ambiguous_braces_cannot_remove_real_words():
    unit = TranslationUnit("1", "", "Go {note {inside} not} now")
    with pytest.raises(ValueError, match="Ambiguous"):
        projected_quote("Go now", unit, "ass")


def test_edit_is_applied_in_place_and_persisted(tmp_path):
    s,d=[tmp_path/(lang+".srt") for lang in ("en","fr")]
    prefix="1\n00:00:01,000 --> 00:00:02,000\n"
    s.write_text(prefix+"It is open.\n",encoding="utf8")
    d.write_text(prefix+"Cette porte est\nbien fermée.\n",encoding="utf8")
    r=BilingualReview(tmp_path/"ledger.sqlite",s,d)
    p=r.packet()
    issue=dict(id="1",category="meaning",source_quote="open",reason="Restore meaning",replacement="Cette porte est bien ouverte.")
    reply=dict(snapshot=r.key,checked_ids=["1"],issues=[issue])
    stored=r.record(p,reply)["proposals"][0]["replacement"]
    assert stored=="Cette porte est<ASS_BREAK_1>bien ouverte."
    assert issue["replacement"]=="Cette porte est bien ouverte."
    r.decide("1","accept")
    assert "Cette porte est\nbien ouverte." in r.export().read_text(encoding="utf-8-sig")


@pytest.mark.parametrize("text,fix",[
    ("un deux<ASS_BREAK_1>trois quatre","cinq six trois quatre"),
    ("un deux<ASS_BREAK_1>trois quatre","un deux trois"),
    ("un <TAG_1>deux<ASS_BREAK_1>trois quatre","un deux trois cinq"),
    ("- un deux<ASS_BREAK_1>- trois quatre","- un sept - trois quatre"),
    ("un deux<ASS_BREAK_1>trois quatre","un deux trois\ncinq"),
    ("un deux<ASS_BREAK_1>trois quatre","un deux <TAG_2>trois cinq"),
])
def test_unsafe_line_break_recovery_is_not_attempted(text,fix):
    unit=TranslationUnit("1",text,text,tags={"<ASS_BREAK_1>":r"\N"})
    assert preserve_one_word_edit(unit,fix)==fix
