"""Offline export, retranslation and read-only attribution through real subtitle paths."""
import hashlib
import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.pipeline import qa
from nyx_ai_translator.playback.discovery import manual_candidate
from nyx_ai_translator.playback.tracks import TrackDocument
from nyx_ai_translator.projects import ConsistencyAuditor
from nyx_ai_translator.providers.protocol import PAYLOAD_HEADER
from nyx_ai_translator.reports.review_server import ReviewSession
from nyx_ai_translator.storage import leases, publication
from nyx_ai_translator.subtitles import credits


BRAND = "Translated by SubNyx"
OLD_MARKER = "NYX-TRANSLATION: generated-by=Nyx AI Translator; schema=1"
NEW_MARKER = "SUBNYX: generated-by=SubNyx; schema=1"
SOURCE = ("Open the gate.", "Find the river.")
TARGET = ("Ouvrez la porte.", "Trouvez la rivière.")
SRT_OPENING = "0\n00:00:00,000 --> 00:00:03,000\n" + r"{\an8}"


def subtitle(ext, lines, name):
    """Independent player bytes including an early cue and a nonsequential identifier."""
    first, second = lines
    note = BRAND + ("\nContributor — " + name if name else "")
    if ext == ".srt":
        opening = SRT_OPENING + note + "\n\n" if name is not None else ""
        return (opening + f"12\n00:00:00,120 --> 00:00:01,060\n{first}\n\n"
                f"24\n00:00:01,200 --> 00:00:04,500\n{second}")
    if ext == ".vtt":
        opening = (
            "STYLE\n::cue(.nyx-translator-credit) { font-size: 70%; }\n\n"
            "nyx-translator-note\n00:00:00.000 --> 00:00:03.000 line:5% position:50% align:center\n"
            "<c.nyx-translator-credit>" + note.replace("&", "&amp;") + "</c>\n\n"
        ) if name is not None else ""
        return (
            "WEBVTT - demo\nKind: captions\n\nSTYLE\n::cue(.red) { color: red; }\n\n"
            "REGION\nid:base\n\nNOTE Keep me\n\n"
            f"NOTE {OLD_MARKER}\n\nNOTE {NEW_MARKER}\n\n" + opening +
            f"gate\n00:00.120 --> 00:01.060 region:base\n{first}\n\n"
            f"river\n00:01.200 --> 00:04.500 align:start\n{second}"
        )
    ssa = ext == ".ssa"
    style = "V4 Styles" if ssa else "V4+ Styles"
    fields = "Start, End, Text" if ssa else "Start, End, Name, Effect, Text"
    actor = "" if ssa else "Ari,,"
    tag = "" if ssa else "Nyx Translator,nyx-translator-credit,"
    opening = (f"Dialogue: 0:00:00.00,0:00:03.00,{tag}" + r"{\an8\fs28}"
               + note.replace("\n", r"\N") + "\n") if name is not None else ""
    return (f"[Script Info]\n; {OLD_MARKER}\n; {NEW_MARKER}\n"
            f"[{style}]\nFormat: Name, Fontsize\nStyle: Default,40\nStyle: Sign,20\n"
            f"[Events]\nFormat: {fields}\n" + opening +
            f"Dialogue: 0:00:00.12,0:00:01.06,{actor}{first}\n"
            f"Dialogue: 0:00:01.20,0:00:04.50,{actor}{second}")


@pytest.fixture
def job(tmp_path, monkeypatch):
    monkeypatch.setattr(leases, "state_root", lambda **kw: tmp_path / "state")
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "profile")
    cfg = core.default_config()
    cfg["general"].update(default_quality="balanced", character_name_style="off", request_interval=0,
                          fallback_providers=[], translator_note_text="Old profile")
    cfg["providers"]["openrouter"].update(api_key="fixture")
    sent = []

    def send(url, payload, **kwargs):
        raw = json.dumps(payload, ensure_ascii=False)
        assert not any(value in raw for value in ("Alex", "Sam", BRAND, "Contributor —", "Old profile"))
        sent.append(json.loads(payload["messages"][-1]["content"].rsplit(PAYLOAD_HEADER, 1)[1]))
        answers = {"1": TARGET[0], "2": TARGET[1]}
        return {"choices": [{"message": {"content": json.dumps(answers)}}]}

    monkeypatch.setattr(core, "json_http", send)
    return cfg, sent


@pytest.mark.parametrize("ext", [".srt", ".ass", ".ssa", ".vtt"])
@pytest.mark.parametrize("name", ["Sam & نُور", "", None, "Alex"])
def test_retranslation_and_review(tmp_path, job, ext, name):
    cfg, sent = job
    cfg["general"].update(_credit_contributor=name or "", add_translator_note=name is not None)
    source = tmp_path / ("journey.en" + ext)
    original = subtitle(ext, SOURCE, "Alex").replace("\n", "\r\n").encode("utf-8-sig")
    source.write_bytes(original)
    output = core.translate_subtitle_file(source, "en", "fr", "openrouter", cfg)
    expected = [{"id": str(i), "text": text} for i, text in enumerate(SOURCE, 1)]
    if ext == ".ass":
        for item in expected:
            item["speaker"] = "Ari"
    assert sent == [expected]
    saved = subtitle(ext, TARGET, name).replace("\n", "\r\n").encode("utf-8-sig")
    assert output.read_bytes() == saved
    doc = credits.existing_document(output)
    assert credits.authored_credit_id(doc) == ("1" if name is not None else None)
    if ext == ".srt":
        assert credits.receipt(hashlib.sha256(saved).hexdigest()) == ("off" if name is None else None)
    reviewed = ReviewSession(source, output)
    assert [(row["original"], row["translated"]) for row in reviewed.rows] == list(zip(SOURCE, TARGET))
    assert reviewed.save({"1": "Entrez."}).read_bytes() == saved.replace(b"Ouvrez la porte.", b"Entrez.")
    assert source.read_bytes() == original and output.read_bytes() == saved


@pytest.mark.parametrize("bad", [
    "A\nB", "A\r", "A\u0085B", "A\u2028B", "A\u2029B", "A\u200f", "\u202eA", "A\u2069", "\u2066A",
    "A\x00B", "A\ud800", "<b>A", r"A{\an7}", r"A\N", "A&#x202e;", "A" * 25, "楽" * 13, "A" + "\u0300"*48,
    "SubNyx", "sub-nyx", "ＳｕｂＮｙｘ", "Sub\u200cNyx", "Nyx AI Translator", "Translated By SubNYX",
    "SubNyx!", "\u200c", "\u0300", "\u115f", "\u1160", "\u3164", "\uffa0", "A\u3164B", "\u2800",
    5, None, ["A"],
])
def test_reject_unsafe_and_reserved_input_before_dispatch(tmp_path, job, bad):
    cfg, sent = job
    source = tmp_path / "case.en.srt"
    source.write_bytes(subtitle(".srt", SOURCE, None).encode())
    cfg["general"]["_credit_contributor"] = bad
    with pytest.raises(ValueError, match="translator credit"):
        core.translate_subtitle_file(source, "en", "fr", "openrouter", cfg)
    assert not sent
    assert not list(tmp_path.glob("*.fr.srt"))


def test_unicode_boundary_and_hidden_conflict():
    for name in ("A" * 24, "夢" * 12, "راميّ Alex", "نیما\u200cعلی", "नम\u200dस्ते", "A" + "\u0300" * 47):
        assert credits.validate_contributor(name) == name
    with pytest.raises(ValueError, match="hidden"):
        credits.export_credit({"_credit_contributor": "Alex", "add_translator_note": False})


def test_partial_legacy_settings_leave_credit_disabled():
    for partial in ({}, {"translator_note_text": "My team"}):
        assert credits.export_credit(partial) == (False, "")
    assert credits.export_credit(core.default_config()["general"]) == (True, BRAND)


@pytest.mark.parametrize("ext", [".ass", ".ssa", ".vtt"])
def test_legacy_literal_export_reopens_and_retranslates(tmp_path, job, ext):
    cfg, sent = job
    cfg["general"].update(add_translator_note=True, translator_note_text="My team")
    source = tmp_path / ("journey.en" + ext)
    text = subtitle(ext, SOURCE, None).replace(f"; {OLD_MARKER}\n; {NEW_MARKER}\n", "").replace(
        f"NOTE {OLD_MARKER}\n\nNOTE {NEW_MARKER}\n\n", "")
    if ext == ".ssa":
        text = text.replace("Start, End, Text", "Start, End, Actor, Effect, Text")
        for line in SOURCE:
            text = text.replace("," + line, ",,," + line)
    source.write_bytes(text.encode())
    result = core.translate_subtitle_file(source, "en", "fr", "openrouter", cfg)
    old = result.read_text("utf-8-sig")
    assert old.count(OLD_MARKER) == old.count("My team") == 1 and NEW_MARKER not in old
    assert credits.authored_credit_id(credits.existing_document(result)) == "1"
    assert qa.add_translator_note_to_output(old, ext) == old
    assert qa.add_translator_note_to_output(old, ext, "My team") == old
    assert [row["translated"] for row in ReviewSession(source, result).rows] == list(TARGET)
    assert [u.original_text for u in ConsistencyAuditor._documents(source, result)[1]] == list(TARGET)
    branded = old.replace("My team", BRAND)
    assert NEW_MARKER in qa.add_translator_note_to_output(branded, ext)
    # A literal with the new signature must never gain authority via legacy fallback.
    forged = qa.add_translator_note_to_output(branded, ext).replace(BRAND, "My team")
    assert credits.authored_credit_id(core.parse_subtitle_text(forged, ext)) is None
    original = qa.add_translator_note_to_output(text, ext, "My team")
    hidden = qa.add_translator_note_to_output(text, ext, visible=False)
    literal = qa.add_translator_note_to_output(hidden, ext, "My team")
    assert credits.authored_credit_id(core.parse_subtitle_text(literal, ext)) == "1"
    assert qa.add_translator_note_to_output(literal, ext, "My team") == literal
    source.write_bytes(original.encode())
    cfg["general"]["_credit_contributor"] = "Lia"
    updated = core.translate_subtitle_file(source, "en", "fr", "openrouter", cfg)
    rendered = updated.read_text("utf-8-sig")
    assert len(sent) == 2 and sent[0] == sent[1]
    assert "My team" not in rendered and rendered.count(BRAND) == rendered.count("Contributor — Lia") == 1
    assert rendered.count(OLD_MARKER) == rendered.count(NEW_MARKER) == 1
    assert source.read_bytes() == original.encode()


@pytest.mark.parametrize("label", [
    BRAND + "\nContributor - Alex", BRAND + "\nContributor — ", BRAND + "\nContributor — Alex ",
    BRAND + "\nContributor — SubNyx", BRAND + "\nContributor — Alex\nAnother line",
    BRAND + "\nContributor — " + "A" * 25, "Other " + BRAND, BRAND.swapcase(),
])
def test_lookalikes_are_never_evidence_or_discarded(label):
    text = SRT_OPENING + label + "\n\n" + subtitle(".srt", SOURCE, None)
    doc = core.parse_subtitle_text(text, ".srt")
    assert credits.provenance(doc) is None and credits.authored_credit_id(doc) is None
    assert credits.dialogue_document(doc) is doc
    assert qa.add_translator_note_to_output(text, ".srt") == SRT_OPENING + BRAND + "\n\n" + text


def test_custom_receipt_is_bound_to_original_bytes(tmp_path, job):
    cfg, sent = job
    cfg["general"]["_credit_contributor"] = ""
    raw = (SRT_OPENING + "Old studio\n\n" + subtitle(".srt", SOURCE, None)).encode()
    credits.remember(hashlib.sha256(raw).hexdigest(), "custom")
    moved = tmp_path / "renamed.en.srt"
    moved.write_bytes(raw)
    assert credits.authored_credit_id(credits.existing_document(moved)) == "1"
    moved.write_bytes(raw.replace(b"Old studio", b"Ordinary sign"))
    assert credits.authored_credit_id(credits.existing_document(moved)) is None
    with pytest.raises(ValueError, match="Ambiguous"):
        core.translate_subtitle_file(moved, "en", "fr", "openrouter", cfg)
    assert not sent


def test_live_review_and_publication_protect_credit(tmp_path, job):
    output = tmp_path / "local.fr.srt"
    data = subtitle(".srt", TARGET, "Sam")
    output.write_bytes(data.encode())
    media = tmp_path / "local.mkv"
    media.write_bytes(b"fixture")
    track = TrackDocument(manual_candidate(media, output), output, media, tmp_path / "drafts")
    try:
        assert track.index()["cue_count"] == 2
        with pytest.raises(ValueError, match="cue"):
            track.patch("1", "Replacement", track.revision)
        with pytest.raises(ValueError, match="translator credit"):
            publication.reviewed(track.document, data.replace("Sam", "Replacement"), [tmp_path / "copy.srt"],
                                 expected={"1": "Replacement"}, recheck=lambda: None, protected=(output,))
    finally:
        track.close()
    assert not (tmp_path / "copy.srt").exists()
    assert output.read_bytes() == data.encode()
