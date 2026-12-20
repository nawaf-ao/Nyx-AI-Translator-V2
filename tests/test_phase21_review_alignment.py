from concurrent.futures import ThreadPoolExecutor
import pytest
from nyx_ai_translator import core
from nyx_ai_translator.reports.review_server import ReviewSession


@pytest.mark.parametrize("fmt", ["srt", "ass", "vtt"])
def test_credit_alignment_and_no_clobber(tmp_path, fmt):
    samples = {
        "srt": "1\n00:00:01,000 --> 00:00:03,000\nWait.\n\n2\n00:00:13,000 --> 00:00:15,000\nWait.\n",
        "vtt": "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nWait.\n\n00:00:13.000 --> 00:00:15.000\nWait.\n",
        "ass": "[Script Info]\nTitle: Test\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\nDialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,Wait.\nDialogue: 0,0:00:13.00,0:00:15.00,Default,,0,0,0,,Wait.\n",
    }
    source = tmp_path / f"episode.en.{fmt}"
    draft = tmp_path / f"episode.fr.{fmt}"
    source.write_text(samples[fmt], encoding="utf-8")
    data = core.add_translator_note_to_output(
        samples[fmt].replace("Wait.", "Attends."), "." + fmt
    )
    draft.write_text(data, encoding="utf-8")
    first = ReviewSession(source, draft)
    assert [r["translated"] for r in first.rows] == ["Attends.", "Attends."]
    with ThreadPoolExecutor(2) as pool:
        paths = list(
            pool.map(lambda s: first.save({"2": s}), ["Patiente.", "Reste ici."])
        )
    assert len(set(paths)) == 2
    assert draft.read_text(encoding="utf-8") == data
    for p, s in zip(paths, ["Patiente.", "Reste ici."]):
        assert (
            p.read_text(encoding="utf-8-sig").count(core.DEFAULT_TRANSLATOR_NOTE) == 1
        )
        assert [r["translated"] for r in ReviewSession(source, p).rows] == [
            "Attends.",
            s,
        ]
    source.write_text(samples[fmt] + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="changed"):
        first.save({})


def test_unsigned_dialogue_not_dropped(tmp_path):
    p = tmp_path / "a.srt"
    q = tmp_path / "b.srt"
    s = "1\n00:00:05,000 --> 00:00:06,000\nStop.\n"
    p.write_text(s)
    q.write_text(
        "0\n00:00:00,000 --> 00:00:03,000\nTranslated By Nyx Translator\n\n" + s
    )
    with pytest.raises(ValueError, match="cue counts"):
        ReviewSession(p, q)


@pytest.mark.parametrize("fmt", ["srt", "ass", "vtt"])
@pytest.mark.parametrize("marks", [("\u200f", "\u200f"), ("\u202b", "\u202c")])
def test_review_only_changes_accepted_payload_and_preserves_rtl_marks(tmp_path, fmt, marks):
    mark, end = marks
    samples = {
        "srt": "1\n00:00:01,000 --> 00:00:03,000\nONE\n\n2\n00:00:04,000 --> 00:00:05,000\nTWO\n",
        "vtt": "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nONE\n\n00:00:04.000 --> 00:00:05.000\nTWO\n",
        "ass": "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\nDialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,{\\i1}ONE\nDialogue: 0,0:00:04.00,0:00:05.00,Default,,0,0,0,,TWO\n",
    }
    source, draft = tmp_path / ("en."+fmt), tmp_path / ("ar."+fmt)
    source.write_text(samples[fmt], encoding="utf-8")
    value = samples[fmt].replace("ONE", mark+"مرحبا!"+end).replace("TWO", mark+"نعم."+end)
    draft.write_text(value, encoding="utf-8")
    review = ReviewSession(source, draft)
    assert review.save({}).read_text(encoding="utf-8-sig") == value
    assert review.save({"2":"صحيح."}).read_text(encoding="utf-8-sig") == value.replace("نعم.", "صحيح.")
