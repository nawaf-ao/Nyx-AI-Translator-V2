"""Offline publication and recognition on the workspace volume."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import subprocess

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.media.probe import codec_to_ext
from nyx_ai_translator.playback.discovery import manual_candidate
from nyx_ai_translator.playback.tracks import TrackDocument
from nyx_ai_translator.reports.review_server import ReviewSession
from nyx_ai_translator.storage import leases
from nyx_ai_translator.subtitles import credits
from phase31_support import _network_guard
from nyx_ai_translator.media.folder_sources import describe_source
from phase31b_gate5_support import repo_work
from test_phase23_gate2_existing_subtitles import ENGLISH, NYX, srt

NOTE = "NOTE " + credits.METADATA
OPEN = "0\n00:00:00,000 --> 00:00:03,000\n" + r"{\an8}"
DEFAULT = OPEN + core.DEFAULT_TRANSLATOR_NOTE + "\n\n"


@pytest.fixture(scope="module")
def drive():
    with repo_work() as root:
        yield root


@pytest.fixture
def episode(drive, request, monkeypatch):
    root = drive / request.node.name
    root.mkdir()
    monkeypatch.setattr(leases, "state_root", lambda **kw: root / "private")
    source = root / "Ep.en.srt"
    source.write_bytes(srt(ENGLISH).encode())
    calls = []

    def translate(units, *args, **kwargs):
        calls.extend(u.id for u in units)
        return {u.id: NYX[int(u.id) - 1] for u in units}

    monkeypatch.setattr(core, "translate_units", translate)
    _network_guard(monkeypatch, pytest.fail)
    yield source, calls


def publish(source, note):
    cfg = core.default_config()
    cfg["general"].update(default_quality="fast", add_translator_note=bool(note), translator_note_text=note)
    return core.translate_subtitle_file(source, "en", "ar", "free", cfg)


@pytest.mark.parametrize("note", ["", "Custom", core.DEFAULT_TRANSLATOR_NOTE])
def test_rerun_and_move(episode, note, monkeypatch):
    source, calls = episode
    other = source.with_name("Ep.ar.srt")
    other.write_bytes(srt(ENGLISH).encode())
    result = publish(source, note)
    raw = result.read_bytes()
    assert NOTE.encode() not in raw and raw.startswith(b"\xef\xbb\xbf")
    assert result.name == "Ep.ar.2.srt" and other.read_bytes() == srt(ENGLISH).encode()
    renamed = result.with_name("Ep.ar.3.srt")
    result.rename(renamed)
    calls.clear()
    cfg = core.default_config()
    cfg["general"]["add_translator_note"] = not bool(note)
    jobs = core.translate_folder(source.parent, "en", "ar", "free", cfg, include_paths=[source])
    assert not calls and jobs[0].status == "skipped-existing"
    assert not core.existing_subtitle_decision(source, "ar", policy="never-skip").skip
    assert core.existing_subtitle_decision(source, "ar", policy="any-valid").path == renamed
    reviewed = ReviewSession(source, renamed).save({"1": NYX[0] + "!"})
    assert len(ReviewSession(source, reviewed).rows) == 3
    reviewed.replace(renamed)
    assert core.existing_subtitle_decision(source, "ar").skip
    if note != core.DEFAULT_TRANSLATOR_NOTE:
        with monkeypatch.context() as patch:
            patch.setattr(leases, "state_root", lambda **kw: source.parent / "elsewhere")
            assert not core.existing_subtitle_decision(source, "ar").skip
        renamed.write_bytes(raw.replace("أين".encode(), "عين".encode()))
        assert not core.existing_subtitle_decision(source, "ar").skip
    else:
        monkeypatch.setattr(leases, "state_root", lambda **kw: source.parent / "elsewhere")
        assert core.existing_subtitle_decision(source, "ar").skip
        renamed.write_bytes(raw.replace(b"00:00:01", b"00:00:02"))
        assert not core.existing_subtitle_decision(source, "ar").skip


def test_portable_signature(episode):
    source, _ = episode
    path = source.with_name("Ep.ar.srt")
    for note in (*core.LEGACY_DEFAULT_TRANSLATOR_NOTES, core.DEFAULT_TRANSLATOR_NOTE):
        path.write_bytes((OPEN + note + "\n\n" + srt(NYX)).encode())
        assert core.existing_subtitle_decision(source, "ar").skip
        assert len(ReviewSession(source, path).rows) == 3
    for opening in (OPEN + "Sign", OPEN + core.DEFAULT_TRANSLATOR_NOTE + "!", DEFAULT.replace(",000", ".000"),
                    DEFAULT.replace("0\n", "1\n", 1), DEFAULT.replace(r"{\an8}", "")):
        text = opening.rstrip() + "\n\n" + srt(NYX)
        assert credits.authored_credit_id(core.parse_subtitle_text(text, ".srt")) is None
        assert core.add_translator_note_to_output(text, ".srt") == DEFAULT + text
    custom = OPEN + "Custom\n\n" + srt(NYX)
    assert core.add_translator_note_to_output(custom, ".srt", "Custom") == custom


def test_legacy_live_review(episode):
    source, _ = episode
    path = source.with_name("Ep.ar.srt")
    media = source.with_name("Ep.mkv")
    media.write_bytes(b"synthetic")
    body = DEFAULT + srt([NOTE, *NYX[1:]])
    before = (NOTE + "\n\n" + body).replace("\n", "\r\n").encode()
    path.write_bytes(before)
    track = TrackDocument(manual_candidate(media, path), path, media, source.parent/"drafts")
    try:
        for text in ["First", "Second"]:
            track.patch("3", text, track.revision)
            copy = track.save()
            expected = body.replace(NYX[1], text).replace("\n", "\r\n")
            assert copy.read_bytes() == expected.encode("utf-8-sig")
            assert len(ReviewSession(source, copy).rows) == 3
    finally:
        track.close()
    assert path.read_bytes() == before


@pytest.mark.slow
def test_auto_probe(episode):
    probe = core.find_executable("ffprobe")
    if not probe:
        pytest.skip("ffprobe unavailable")
    source, _ = episode
    path = publish(source, core.DEFAULT_TRANSLATOR_NOTE)
    for file in (path, ReviewSession(source, path).save({"1": NYX[0] + "!"}), publish(source, "")):
        info = subprocess.run([str(probe), "-v", "error", "-show_entries", "stream=codec_name",
                               "-of", "csv=p=0", str(file)], capture_output=True, timeout=15)
        assert info.returncode == 0 and info.stdout.strip() == b"subrip", info.stderr


def test_actor_and_text_codec():
    ass = "[Events]\nFormat: Start, End, Actor, Effect, Text\nDialogue: 0:00:04.00,0:00:06.00,A,,Hi\n"
    decorated = core.add_translator_note_to_output(ass, ".ass")
    assert ",Nyx Translator,nyx-translator-credit," in decorated
    assert core.add_translator_note_to_output(decorated, ".ass") == decorated
    short = ass.replace("Actor, Effect", "Actor").replace(",A,,Hi", ",A,Hi")
    once = core.add_translator_note_to_output(short, ".ass")
    assert core.add_translator_note_to_output(once, ".ass") == once
    assert codec_to_ext("text") == ".srt"


def test_hindi_and_derivative(episode):
    source, _ = episode
    path = source.with_name("Ep.hi.srt")
    path.write_bytes((DEFAULT + "1\n00:00:05,000 --> 00:00:06,000\nहाँ\n").encode())
    assert core.is_translated_target_file(path, "hi")
    assert not core.is_translated_target_file(path, "ar")
    assert describe_source(source.with_name("Ep.fr.consistency-reviewed-2.srt")).derived


def test_control_warning(episode):
    source, _ = episode
    source.write_bytes((srt(ENGLISH) + "\x1b\x00").encode())
    assert core.estimate_file(source)["warnings"]
    assert source.read_bytes().endswith(b"\x1b\x00")


def test_receipt_bounds_and_failure(episode, monkeypatch):
    source, _ = episode
    digests = [hashlib.sha256(bytes([n])).hexdigest() for n in range(5)]
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(lambda key: credits.remember(key, "off"), digests[:3]))
    assert all(credits.receipt(key) == "off" for key in digests[:3])
    monkeypatch.setattr(credits, "RECEIPT_LIMIT", 3)
    credits.remember(digests[3], "custom")
    credits.remember(digests[4], "off")
    assert sum(bool(credits.receipt(key)) for key in digests) == 3
    book = credits.receipt_path()
    assert b"Ep." not in book.read_bytes()
    book.write_bytes(b"{")
    assert not any(credits.receipt(key) for key in digests)
    monkeypatch.setattr(credits, "remember", lambda *a: (_ for _ in ()).throw(OSError()))
    with pytest.warns(RuntimeWarning, match="nyx-only"):
        path = publish(source, "")
    assert path.exists() and not core.existing_subtitle_decision(source, "ar").skip


@pytest.mark.parametrize("ext,text,expected", [
    (".srt", "72\n00:00:07,250 --> 00:00:09,100\n<i>Yes!</i>", "<i>Yes!</i>"),
    (".vtt", "WEBVTT - Demo\n\nNOTE keep\n\nSTYLE\n::cue { color: lime }\n\n"
             "title\n00:07.250 --> 00:09.100 align:end\n<v A>A &amp; B &lt; C</v>\n",
     "<v A>A &amp; B &lt; C</v>"),
    (".ass", "[Events]\nFormat: Layer, Start, End, Actor, Effect, Text\n"
             "Dialogue: 0,0:00:01.00,0:00:03.00,A,,{\\p1}m 0 0 l 1 1{\\p0}\n"
             "Dialogue: 2,0:00:07.25,0:00:09.10,Sam,fx,{\\i1\\k20}أين 12؟{\\i0}\n",
     r"{\i1\k20}أين 12؟{\i0}"),
    (".ssa", "[Events]\nFormat: Start, End, Text, Name\n"
             "Dialogue: 0:00:07.25,0:00:09.10,One, two,A", "One, two"),
])
def test_fixed_shell_round_trip(ext, text, expected):
    from nyx_ai_translator.pipeline.qa import stabilize_rtl_bidi_presentation

    raw = text.replace("\n", "\r\n")
    doc = core.parse_subtitle_text(raw, ext)
    assert core.subtitle_preflight(raw, doc).ok
    assert [(u.id, u.original_text) for u in doc.units] == [("1", expected)]
    rendered = doc.serialize(core.rebuild_subtitle(doc, {"1": doc.units[0].text}))
    assert rendered.encode("utf-8-sig") == raw.encode("utf-8-sig")
    assert core.parse_subtitle_text(rendered, ext).units[0].original_text == expected
    if ext == ".ass":
        rtl = stabilize_rtl_bidi_presentation("أين 12?", "ar")
        assert rtl == "\u202bأين 12؟\u202c"
        assert stabilize_rtl_bidi_presentation(rtl, "ar") == rtl


def test_receipt_never_authorizes_overwrite(episode):
    source, _ = episode
    original = publish(source, "")
    before = original.read_bytes()
    cfg = core.default_config()
    cfg["general"].update(default_quality="fast", add_translator_note=False)
    jobs = core.translate_folder(source.parent, "en", "ar", "free", cfg, include_paths=[source],
                                 overwrite_policy="always", existing_subtitles="never-skip")
    assert jobs[0].output_path.name == "Ep.ar.2.srt" and original.read_bytes() == before
    credits.receipt_path().write_text("{}", encoding="utf8")
    again = core.translate_folder(source.parent, "en", "ar", "free", cfg, include_paths=[source])
    assert again[0].status == "skipped-existing" and again[0].output_path == jobs[0].output_path
    jobs[0].output_path.write_bytes(before.replace("أين".encode(), "عين".encode()))
    changed = core.translate_folder(source.parent, "en", "ar", "free", cfg, include_paths=[source])
    assert changed[0].output_path.name == "Ep.ar.3.srt"


def test_ordinary_opening_needs_evidence_and_an_extra_cue(episode):
    source, _ = episode
    sign = OPEN + "Ordinary sign\n\n"
    raw = sign + srt(NYX)
    target = source.with_name("Ep.ar.srt")
    for prefix in ("", NOTE + " edited\n\n"):
        target.write_bytes((prefix + raw).encode())
        assert credits.authored_credit_id(core.parse_subtitle_text(prefix + raw, ".srt")) is None
        with pytest.raises(ValueError, match="cue counts"):
            ReviewSession(source, target)
        assert not core.existing_subtitle_decision(source, "ar").skip
        assert core.add_translator_note_to_output(prefix + raw, ".srt", visible=False) == prefix + raw
    # An exact old marker is evidence for a custom label. When both sides
    # have the sign, paired review must retain all four events.
    source.write_bytes((sign + srt(ENGLISH)).encode())
    marked = NOTE + "\n\n" + raw
    target.write_bytes(marked.encode())
    rows = ReviewSession(source, target).rows
    assert len(rows) == 4 and "Ordinary sign" in rows[0]["translated"]
    assert core.add_translator_note_to_output(marked, ".srt", visible=False) == raw


def test_legacy_custom_credit_survives_review_and_audit(episode):
    from nyx_ai_translator.projects import ConsistencyAuditor, ProjectDefaults, ProjectStore

    source, calls = episode
    target = source.with_name("Ep.ar.srt")
    label = OPEN + "ترجمة نيكس\n\n"
    raw = (NOTE + "\n\n" + label + srt(NYX)).encode("utf-8-sig")
    target.write_bytes(raw)
    assert core.existing_subtitle_decision(source, "ar", policy="nyx-only").path == target
    jobs = core.translate_folder(source.parent, "en", "ar", "free", core.default_config(), include_paths=[source])
    assert not calls and jobs[0].status == "skipped-existing"
    assert not source.with_name("Ep.ar.2.srt").exists()
    media = source.with_name("Ep.mkv")
    media.write_bytes(b"synthetic")
    store = ProjectStore.create(source.parent, "Fixture", defaults=ProjectDefaults(
        source_language="en", target_languages=("ar",)))
    auditor = ConsistencyAuditor(store)
    for file in (target, target.with_name("Ep.ar.reviewed.srt")):
        session = ReviewSession(source, file)
        assert len(session.rows) == 3 and session.rows[0]["translated"] == NYX[0]
        auditor.audit([(source, file)])
        track = TrackDocument(manual_candidate(media, file), file, media, source.parent/"drafts")
        try:
            assert track.index()["cue_count"] == 3
            if file == target:
                track.patch("3", "وصلنا!", track.revision)
                copy = track.save()
                assert copy.read_text(encoding="utf-8-sig") == label + srt([NYX[0], "\u202bوصلنا!\u202c", NYX[2]])
                assert credits.receipt(hashlib.sha256(copy.read_bytes()).hexdigest()) == "custom"
            else:
                assert session.rows[1]["translated"] == "\u202bوصلنا!\u202c"
        finally:
            track.close()
    assert target.read_bytes() == raw
