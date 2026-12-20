"""Review fidelity and upgrade regressions, using only synthetic subtitles."""
import json

import pytest

from nyx_ai_translator.playback.discovery import manual_candidate
from nyx_ai_translator.playback.tracks import TrackDocument
from nyx_ai_translator.reports.evidence_text import project_source, projected_quote
from nyx_ai_translator.reports.review_server import ReviewSession
from phase31b_gate5_support import process_volume, root as root

HEAD = {
    "srt": "1\n00:00:01,000 --> 00:00:02,000\n",
    "vtt": "WEBVTT\n\nfirst\n00:01.000 --> 00:02.000 align:start\n",
    "ass": "[Events]\nDialogue: 0,0:00:01.00,0:00:02.00,Default,Sam,0,0,0,,",
}


def track(folder, body, ext="srt"):
    media = folder / "clip.mkv"
    path = folder / ("clip." + ext)
    if not path.exists():
        path.write_bytes((HEAD[ext] + body + "\n").encode())
        media.write_bytes(b"synthetic")
    return TrackDocument(manual_candidate(media, path), path, media, folder / "drafts")


@pytest.mark.parametrize("ext,body,visible", [
    ("srt", "{Music} Hello", "{Music} Hello"),
    ("vtt", "{Music} A &amp; B &lt;go&gt;", "{Music} A & B <go>"),
    ("srt", "Mail <a@example.test> now", "Mail <a@example.test> now"),
    ("srt", "Visit https://example.test <TAG_1>", "Visit https://example.test <TAG_1>"),
    ("srt", '{"a":1}', '{"a":1}'),
    ("vtt", "<ruby>日<rt>にち</rt></ruby> here", "日にち here"),
])
def test_display_and_resave(tmp_path, ext, body, visible):
    doc = track(tmp_path, body, ext)
    original = doc.source_path
    assert doc.cues()["cues"][0]["text"] == visible
    for suffix in ("!", "!!"):
        doc.patch("1", visible + suffix, doc.revision)
        copy = doc.save()
        assert copy.read_text(encoding="utf-8-sig") == HEAD[ext] + body + suffix + "\n"
        assert doc.cues()["cues"][0]["text"] == visible + suffix
    assert original.read_text(encoding="utf8") == HEAD[ext] + body + "\n"


def test_verbatim_edit_is_written(tmp_path):
    doc = track(tmp_path, '{"a":1}')
    doc.patch("1", '{"a":2}', 0)
    assert '{"a":2}' in doc.save().read_text(encoding="utf-8-sig")


@pytest.mark.parametrize("ext,before,after", [("ass", " ", "Next"), ("vtt", "a\n\nb", "Next")])
def test_invalid_patch_is_atomic(tmp_path, ext, before, after):
    doc = track(tmp_path, "Hello", ext)
    doc.patch("1", "Valid", 0)
    draft = doc._draft_path.read_bytes()
    with pytest.raises(ValueError):
        doc.patch("1", before, 1)
    assert doc.revision == 1 and doc._draft_path.read_bytes() == draft
    assert doc.undo(1)["cue"]["text"] == "Hello"
    doc.patch("1", after, 2)
    assert after in doc.save().read_text(encoding="utf-8-sig")


@pytest.mark.parametrize("ext,body,expected", [
    ("ass", r"{\pos(12,34)}Old {\i1}word{\i0} here", r"{\pos(12,34)}New word here"),
    ("ass", r"{\i1\an8\move(1,2,3,4)}Old{\i0}", r"{\an8\move(1,2,3,4)}New word here"),
    ("ass", r"{\an8}{\pos(12,34)}Old", r"{\an8}{\pos(12,34)}New word here"),
    ("srt", "Old <i>word</i> here", "New word here"),
    ("vtt", "<v Sam>Old <i>word</i> here", "New word here"),
])
def test_plain_raw_retyping(tmp_path, ext, body, expected):
    path = track(tmp_path, body, ext).source_path
    session = ReviewSession(path, path)
    assert session.rows[0]["translated"] == body
    copy = session.save_request({"edits": {"1": "New word here"}})
    assert copy.read_text(encoding="utf-8-sig") == HEAD[ext] + expected + "\n"
    explicit = r"{\pos(45,67)}Override" if ext == "ass" else "<b>Override</b>"
    assert explicit in session.save({"1": explicit}).read_text(encoding="utf-8-sig")


@pytest.mark.parametrize("start,end", [("\u202b", "\u202c"), ("\u200f", "\u200f"), ("", "")])
def test_unknown_language_retains_convention(tmp_path, start, end):
    doc = track(tmp_path, start + "مرحبا Jo!" + end)
    doc.candidate.language = "und"
    edited = "مرحبا Jo 42؟"
    doc.patch("1", edited, 0)
    other = ReviewSession(doc.source_path, doc.source_path).save({"1": edited})
    for path in (doc.save(), other):
        assert path.read_text(encoding="utf-8-sig") == HEAD["srt"] + start + edited + end + "\n"


@process_volume
@pytest.mark.parametrize("body,typed,ext", [
    ("Mail <a@example.test> now", "Mail  today", "srt"),
    ("{Music} Hello", " Hi", "srt"),
    ('{"a":1}', '{"a":2}', "srt"),
    ("&lt;go&gt; now", "&lt;go&gt; later", "vtt"),
])
def test_pre36_display_must_be_reconciled(root, body, typed, ext):
    old = track(root, body, ext)
    path = old._draft_path
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(dict(schema=2, association=old._association, id=path.name.split(".")[0],
                                    source_fingerprint=old.source_fingerprint, revision=1,
                                    edits={"1": typed})), encoding="utf8")
    old.close()
    before = path.read_bytes()
    reopened = track(root, body, ext)
    assert reopened.public().get("review_required") == ["1"]
    assert reopened.cues()["cues"][0]["text"] == typed
    with pytest.raises(ValueError, match="1"):
        reopened.save()
    assert path.read_bytes() == before
    corrected = reopened.cues()["cues"][0]["original_text"] + "!"
    reopened.patch("1", corrected, 1)
    reopened.close()
    resolved = track(root, body, ext)
    assert resolved.draft_restored and not resolved.public()["review_required"]
    assert resolved.save().read_text(encoding="utf-8-sig") == HEAD[ext] + body + "!\n"


def test_equivalent_visible_span(tmp_path):
    unit = track(tmp_path, "<v Alice>Café &amp; <i>مرحبا</i> &lt;x&gt;", "vtt").document.units[0]
    assert projected_quote("Cafe\u0301 & مرحبا", unit, "vtt") == "Café &amp; <i>مرحبا"
    assert project_source(unit, "vtt").text == "Café & مرحبا <x>"
    assert projected_quote("Alice", unit, "vtt") is None
    assert projected_quote("مرحبًا", unit, "vtt") is None
    assert projected_quote("\u202bمرحبا\u202c", unit, "vtt") == "مرحبا"


def test_angle_address_is_visible_evidence(tmp_path):
    unit = track(tmp_path, "<i>Mail</i> <a@example.test>").document.units[0]
    assert project_source(unit, "srt").text == "Mail <a@example.test>"


def test_blocking_neighbor_identified_without_skipping(tmp_path):
    from nyx_ai_translator.reports.bilingual import BilingualReview
    path = tmp_path / "source.ass"
    path.write_text("[Events]\n" + "".join(
        HEAD["ass"].splitlines()[1] + ("Bad {nested {note} end}" if i == 2 else "Hello") + "\n"
        for i in range(6)), encoding="utf8")
    review = BilingualReview(tmp_path / "r.sqlite", path, path)
    with pytest.raises(ValueError, match="cue 3"):
        review.packet(selected_ids=["1"])
    assert review.packet(selected_ids=["6"])["ids"] == ["6"]


@pytest.mark.parametrize("raw,visible", [
    ("<ruby>日<rt>にち</rt></ruby> means day", "日にち means day"),
    ("Show &amp;lt; here", "Show &lt; here"),
])
def test_protected_visible_tokens_keep_their_boundaries(tmp_path, raw, visible):
    doc = track(tmp_path, raw, "vtt")
    assert doc.cues()["cues"][0]["text"] == visible
    doc.patch("1", visible + "!", 0)
    assert raw + "!" in doc.save().read_text(encoding="utf-8-sig")


def test_reject_hidden_markup_in_live_text_before_draft(tmp_path):
    doc = track(tmp_path, "First", "ass")
    with pytest.raises(ValueError, match="markup"):
        doc.patch("1", r"Changed {\i1}words", 0)
    assert not doc.dirty and not doc._draft_path.exists()


def test_failed_write_and_legacy_undo_keep_both_edits(tmp_path, monkeypatch):
    doc = track(tmp_path, "{Music} First\n\n2\n00:00:03,000 --> 00:00:04,000\nNext")
    doc.patch("1", " Earlier", 0)
    doc.patch("2", "Keep", 1)
    path = doc._draft_path
    doc.close()
    legacy = json.loads(path.read_text(encoding="utf-8-sig"))
    legacy.update(schema=2)
    legacy.pop("review_required", None)
    path.write_text(json.dumps(legacy), encoding="utf8")
    before = path.read_bytes()
    doc = track(tmp_path, "")
    with monkeypatch.context() as patch:
        def fail(*args):
            raise OSError("disk full")
        patch.setattr("nyx_ai_translator.playback.tracks._atomic_json", fail)
        with pytest.raises(OSError):
            doc.patch("1", "{Music} Corrected", 2)
    assert path.read_bytes() == before and doc.public()["review_required"] == ["1"]
    doc.patch("1", "{Music} Corrected", 2)
    assert doc.undo(3)["review_required"] == ["1"]
    with pytest.raises(ValueError):
        doc.save()
    doc.redo(4)
    assert doc.edits == {"1": "{Music} Corrected", "2": "Keep"}
    assert "Keep" in doc.save().read_text(encoding="utf-8-sig")


def test_literal_comparisons_and_ruby_evidence(tmp_path):
    body = "x<y and z>w ok <ruby>漢<rt>kan</rt></ruby>! <font title=\"Private\">word</font>"
    doc = track(tmp_path, body, "vtt")
    unit = doc.document.units[0]
    visible = project_source(unit, "vtt").text
    assert visible == "x<y and z>w ok 漢 kan ! word"
    assert projected_quote("漢 kan", unit, "vtt") == "漢<rt>kan"
    assert projected_quote("Private", unit, "vtt") is None
    assert doc.cues()["cues"][0]["text"].startswith("x<y and z>w")
    doc.patch("1", doc.cues()["cues"][0]["text"].replace("ok", "fine"), 0)
    doc.save()
    assert doc.cues()["cues"][0]["text"].startswith("x<y and z>w fine")


def test_escaped_placeholder_is_visible_and_stays_escaped(tmp_path):
    doc = track(tmp_path, "Say &lt;TAG_1&gt; here", "vtt")
    assert doc.cues()["cues"][0]["text"] == "Say <TAG_1> here"
    doc.patch("1", "Say <TAG_1> now", 0)
    assert "Say &lt;TAG_1&gt; now" in doc.save().read_text(encoding="utf-8-sig")


def test_verbatim_findings_and_raw_bilingual_export(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from nyx_ai_translator.reports.bilingual import BilingualReview
    from nyx_ai_translator.reports.playback_findings import playback_action

    doc = track(tmp_path, '{"a":1}')
    ledger = BilingualReview(tmp_path / "ledger.sqlite", doc.source_path, doc.source_path)
    proposal = dict(id="1", draft='{"a":1}', replacement='{"a":2}', decision="accept")
    status = dict(checked=1, eligible=1, proposals=[proposal], uncertain_ids=[], uncertain_kept=[], awaiting_decision=0,
                  coverage_complete=True)
    monkeypatch.setattr(ledger, "status", lambda: status)
    player = SimpleNamespace(selected_id="t", document=lambda _: doc)
    view = playback_action(ledger, player, dict(action="playback-status", track_id="t"))
    assert view["findings"][0]["replacement"] == '{"a":2}'

    other = tmp_path / "styled.srt"
    other.write_bytes((HEAD["srt"] + "<i>First</i>\n").encode())
    ledger = BilingualReview(tmp_path / "styled.sqlite", other, other)
    proposal.update(draft="<i>First</i>", replacement="Plain")
    monkeypatch.setattr(ledger, "status", lambda: status)
    assert ledger.export().read_text(encoding="utf-8-sig") == HEAD["srt"] + "Plain\n"
