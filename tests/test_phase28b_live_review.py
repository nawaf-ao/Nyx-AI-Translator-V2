"""Phase 28 part 2: Live Review opens the translation beside the video and compares it with the original."""
import pytest
from nyx_ai_translator.playback.contracts import SubtitleCandidate
from nyx_ai_translator.playback.discovery import DiscoveryResult
from nyx_ai_translator.playback.sessions import review_default_track


def _track(id_, origin, language, score, state="ready", editable=True):
    return SubtitleCandidate(id=id_, origin=origin, source_ref=id_, language=language, language_label=language,
                             title="", codec="ass", format="ass", kind="text", editable=editable, state=state,
                             recommended_score=score)


def _discovery(*tracks, recommended):
    return DiscoveryResult(list(tracks), recommended, "high", "")


def test_translation_file_next_to_the_video_opens_for_editing():
    english = _track("en", "embedded", "en", 160)
    italian = _track("it", "embedded", "it", 60)
    arabic = _track("ar", "sidecar", "ar", 120)
    assert review_default_track(_discovery(english, arabic, italian, recommended="en")) == "ar"


def test_same_language_or_unknown_or_broken_files_keep_the_recommended_track():
    english = _track("en", "embedded", "en", 160)
    assert review_default_track(_discovery(english, _track("en2", "sidecar", "en", 120), recommended="en")) == "en"
    assert review_default_track(_discovery(english, _track("x", "sidecar", "und", 120), recommended="en")) == "en"
    assert review_default_track(_discovery(english, _track("bad", "sidecar", "ar", 10, state="malformed",
                                                           editable=False), recommended="en")) == "en"


def test_a_recommended_file_stays_selected():
    file_track = _track("f", "sidecar", "en", 200)
    assert review_default_track(_discovery(file_track, _track("ar", "sidecar", "ar", 100),
                                           recommended="f")) == "f"
    assert review_default_track(_discovery(recommended=None)) is None


def test_a_reviewed_copy_reopens_before_the_first_translation(tmp_path):
    from nyx_ai_translator.playback.discovery import discover_subtitles

    media = tmp_path / "E07.mkv"
    media.write_bytes(b"\x1a\x45\xdf\xa3")
    cue = "1\n00:00:01,000 --> 00:00:02,000\n{}\n"
    (tmp_path / "E07.ar.srt").write_text(cue.format("مرحبا"), encoding="utf-8")
    (tmp_path / "E07.ar.reviewed.srt").write_text(cue.format("أهلا"), encoding="utf-8")
    result = discover_subtitles(media, probe_func=lambda _media: [])
    chosen = next(c for c in result.candidates if c.id == review_default_track(result))
    assert chosen.path is not None and chosen.path.name == "E07.ar.reviewed.srt"


def _static(name):
    from pathlib import Path
    return (Path(__file__).parents[1] / "nyx_ai_translator/gui/static" / name).read_text(encoding="utf-8")


def test_both_save_buttons_apply_typed_text_first():
    # Codex review of part 2: Save used to drop text typed without "Apply edit".
    script = _static("playback-review.js")
    for handler in ("async function saveTrack()", "async function saveAllTracks()"):
        body = script.split(handler, 1)[1].split("\n}\n", 1)[0]
        assert "await applyTypedEditBeforeSave()" in body.split("try {", 1)[0]
        assert "await restoreSelectedCue(selectedCueId, selectedOrdinal)" in body  # back to the user's line
    helper = script.split("async function applyTypedEditBeforeSave()", 1)[1].split("\n}\n", 1)[0]
    assert "hasTypedEdit()" in helper and "applyCueEdit(" in helper and "return false" in helper


def test_no_comparison_is_kept_as_a_choice_and_settings_wording_matches_the_default():
    script = _static("playback-review.js")
    assert 'chosenReferenceId === "" ? ""' in script
    assert "chosenReferenceId = event.target.value;" in script
    html = _static("index.html")
    assert "Automatic: AI writes names in parentheses (every language)" in html
    assert "otherwise quotes" not in html


# Older Live Review behaviours fixed in part 2 (owner request after Codex's review).
_ASS = """[Script Info]
ScriptType: v4.00+

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,{\\i1}I think I want{\\i0} to fill a role\\Nthat our group is lacking.
Dialogue: 0,0:00:04.00,0:00:05.00,Default,,0,0,0,,One line only.
"""


def _review_document(tmp_path, text=_ASS, name="movie.ar.ass"):
    from nyx_ai_translator.playback.discovery import manual_candidate
    from nyx_ai_translator.playback.tracks import TrackDocument

    media = tmp_path / "movie.mkv"
    media.write_bytes(b"media")
    source = tmp_path / name
    source.write_text(text, encoding="utf-8")
    return TrackDocument(manual_candidate(media, source), source, media, tmp_path / "drafts")


def _dialogue_texts(rendered):
    import re

    # The text is the 10th field; Arabic direction marks added on save are not part of what was typed.
    return [re.sub("[\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", line.split(",", 9)[9])
            for line in rendered.splitlines() if line.startswith("Dialogue:")]


@pytest.mark.parametrize("typed, expected", [
    # A retyped two-line cue: every word is kept, the break goes where it was typed, italics stay on word edges.
    ("أظن أنني أريد\nأن أشغل دورًا", "{\\i1}أظن أنني{\\i0} أريد\\Nأن أشغل دورًا"),
    # Typed as one line: the old break is dropped instead of landing inside the last word.
    ("NEW TEXT typed as one line", "{\\i1}NEW TEXT{\\i0} typed as one line"),
    # Small edits keep the exact styling positions and the original break.
    ("I think I want to fill a role\nthat our group is lacking!", "{\\i1}I think I want{\\i0} to fill a role\\Nthat our group is lacking!"),
    # Blank lines and leading/trailing breaks never reach the file.
    ("\n\nI think I want to fill a role\n\n\nthat our group is lacking.\n",
     "{\\i1}I think I want{\\i0} to fill a role\\Nthat our group is lacking."),
])
def test_typed_line_breaks_are_saved_where_typed_and_nothing_is_lost(tmp_path, typed, expected):
    document = _review_document(tmp_path)
    document.patch("1", typed, 0)
    rendered = document.content()["content"]
    assert _dialogue_texts(rendered)[0] == expected
    assert len(rendered.splitlines()) == len(_ASS.splitlines())  # no raw newline cut the ASS line


def test_a_break_typed_into_a_one_line_cue_becomes_an_ass_break(tmp_path):
    document = _review_document(tmp_path)
    document.patch("2", "two\nlines", 0)
    saved = document.save()
    assert _dialogue_texts(saved.read_text(encoding="utf-8-sig"))[1] == "two\\Nlines"


def test_srt_blank_lines_in_an_edit_do_not_split_the_cue(tmp_path):
    srt = "1\n00:00:01,000 --> 00:00:02,000\n<i>Hello</i> there\nsecond line\n\n2\n00:00:03,000 --> 00:00:04,000\nNext\n"
    document = _review_document(tmp_path, srt, "movie.ar.srt")
    from nyx_ai_translator.subtitles import parse_subtitle_text
    with pytest.raises(ValueError, match="empty|blank"):
        document.patch("1", "first\n\n\nsecond\nthird", 0)
    assert not document.dirty and document.revision == 0 and not list(tmp_path.glob("*.reviewed.srt"))
    document.patch("1", "first\nsecond\nthird", document.revision)
    saved = document.save()
    units = parse_subtitle_text(saved.read_text(encoding="utf-8-sig"), ".srt").units
    assert len(units) == 2 and units[1].text == "Next"
    assert "first" in saved.read_text(encoding="utf-8-sig") and "third" in saved.read_text(encoding="utf-8-sig")


def test_saving_a_reviewed_copy_again_numbers_it_and_reopening_picks_the_newest(tmp_path):
    import os
    from nyx_ai_translator.playback.discovery import discover_subtitles

    document = _review_document(tmp_path, name="movie.ar.ass")
    document.patch("2", "first save", 0)
    first = document.save()
    document.patch("2", "second save", document.revision)
    second = document.save()
    assert (first.name, second.name) == ("movie.ar.reviewed.ass", "movie.ar.reviewed-2.ass")
    os.utime(first, (1_000_000, 1_000_000))  # make the order unambiguous on coarse file clocks
    result = discover_subtitles(tmp_path / "movie.mkv", probe_func=lambda _media: [])
    chosen = next(c for c in result.candidates if c.id == review_default_track(result))
    assert chosen.path is not None and chosen.path.name == "movie.ar.reviewed-2.ass"


@pytest.mark.parametrize("sep", ["\u2028", "\u2029", "\x85", "\r\n", "\v", "\f"])
def test_review_reopens_both_sides_of_pasted_separator(tmp_path, sep):
    document = _review_document(tmp_path)
    document.patch("2", f"First{sep}Second", 0)
    saved = document.save()
    assert _dialogue_texts(saved.read_text(encoding="utf-8-sig"))[1] == r"First\NSecond"
    assert document.cues()["cues"][1]["text"] == "First\nSecond"


def test_review_hard_space_is_editable_and_independent_of_newlines(tmp_path):
    document = _review_document(tmp_path, _ASS.replace("One line only.", r"Mr.\hLee left."))
    assert document.cues()["cues"][1]["text"] == "Mr.\xa0Lee left."
    document.patch("2", "Mr.\xa0Lee\u2028left!", 0)
    saved = document.save()
    assert _dialogue_texts(saved.read_text(encoding="utf-8-sig"))[1] == r"Mr.\hLee\Nleft!"
    assert document.cues()["cues"][1]["text"] == "Mr.\xa0Lee\nleft!"
    document.patch("2", "Mr. Lee\nleft!", document.revision)
    assert _dialogue_texts(document.save().read_text(encoding="utf-8-sig"))[1] == r"Mr. Lee\Nleft!"


def test_roundtrip_rejects_truncated_ass_even_when_count_and_times_match(tmp_path, monkeypatch):
    from nyx_ai_translator.playback import tracks
    document = _review_document(tmp_path)
    document.patch("2", "First\nSecond", 0)
    rebuild = tracks.rebuild_subtitle
    monkeypatch.setattr(tracks, "rebuild_subtitle",
                        lambda *args, **kw: rebuild(*args, **kw).replace(r"First\NSecond", "First"))
    with pytest.raises(ValueError, match="complete edited cue"):
        document.save()
    assert document.dirty and not list(tmp_path.glob("*.reviewed.ass"))


def test_g1_live_vtt_visible_literals_survive_reopening(tmp_path):
    header = "WEBVTT\n\nid\n00:01.000 --> 00:03.000 align:start\n"
    text = header + "<v Sam><i>Old &amp; <INLINE_TAG_2></i></v>\n"
    doc = _review_document(tmp_path, text, "movie.fr.vtt")
    original = doc.source_path.read_bytes().decode("utf-8-sig")
    for word in ("First", "Second"):
        assert doc.cues()["cues"][0]["text"].endswith(" & <INLINE_TAG_2>")
        doc.patch("1", word + " & <INLINE_TAG_2>", doc.revision)
        saved = doc.save()
        assert saved.read_bytes().decode("utf-8-sig") == original.replace("Old", word)


def test_g1_live_review_rejects_lost_hidden_markup(tmp_path, monkeypatch):
    from nyx_ai_translator.playback import tracks

    document = _review_document(tmp_path, "1\n00:00:01,000 --> 00:00:02,000\n<i>Old</i>\n", "movie.fr.srt")
    document.patch("1", "New", 0)
    monkeypatch.setattr(tracks, "_restore_protected_layout", lambda unit, text, **kw: text)
    with pytest.raises(ValueError, match="markup|styling"):
        document.save()
    assert document.dirty and document._draft_path.is_file() and not list(tmp_path.glob("*.reviewed.srt"))
