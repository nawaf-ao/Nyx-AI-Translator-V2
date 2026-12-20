"""Synthetic Phase 35 decoding, preflight, and positional-state regressions."""
import hashlib
import json
import sqlite3

from fastapi.testclient import TestClient
import pytest

from phase31_support import _offline_guard
from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.pipeline import qa
from nyx_ai_translator.playback.discovery import manual_candidate
from nyx_ai_translator.playback.proxy import media_fingerprint
from nyx_ai_translator.playback.tracks import TrackDocument
from nyx_ai_translator.reports.bilingual import BilingualReview
from nyx_ai_translator.reports.review_server import ReviewSession
from nyx_ai_translator.subtitle_encoding import (
    SubtitleEncodingError, SubtitleEncodingUncertain, decode_subtitle_bytes,
)

SRT = "1\n00:00:01,000 --> 00:00:02,000\n{}\n"
ASS = "[Events]\nFormat: Start, End, Text, Actor\n"
LINE = "Dialogue: 0:00:01.00,0:00:02.00,{},Bob\n"
VTT = "WEBVTT\n\none\n00:01.000 --> 00:02.000 align:start\nHi\n"
MERGED = VTT + "two\n00:02.000 --> 00:03.000\nBye\n"
AMB = SRT.format("Price: €").encode("cp1252")
LEGACY = {
    "gbk": "这是我们今天要去的地方。你准备好了吗？",
    "big5": "這是我們今天要去的地方。你準備好了嗎？",
    "shift_jis": "今日はとてもいい天気ですね。駅に行きましょう。",
    "euc_kr": "안녕하세요. 오늘 날씨가 정말 좋습니다.",
    "cp1251": "Привет, как дела? Сегодня прекрасная погода.",
    "cp1253": "Καλημέρα, πώς είσαι σήμερα; Πάμε σπίτι.",
    "cp1255": "שלום לכולם, מה שלומך היום?",
}
COMPAT = {
    "cp1256": ["«مرحبا»", "السعر 5£", "مرحبـا … – — “ ” ‘ ’ « » ° £ € © ® ± × ÷", "لا", "مرحباً Café", "نعم", "مرحباً!", "أين John رقم 23؟", "مَرْحَبًا بِكُمْ، كيف الحال؟", "أين القطار؟\n\n2\n00:00:03,000 --> 00:00:04,000\nوصلت يا Sam."],
    "cp1252": ["Wait… what?", "“Hello” – she said", "£5", "30°", "Café… “ok” «» ° £ € © ® ± × ÷", "It’s fine.", "Café", "Ça va ?", "Voilà John, 23 ans.", "Café déjà vu — bientôt", "Qué tal?\n\n2\n00:00:03,000 --> 00:00:04,000\nTrès bien."],
}


@pytest.mark.parametrize("codec,line", LEGACY.items())
def test_legacy_exact_or_ask(codec, line):
    text = SRT.format(line)
    data = text.encode(codec)
    try:
        decision = decode_subtitle_bytes(data)
    except SubtitleEncodingUncertain as error:
        assert 1 <= len(error.previews) <= 3 and line not in str(error)
    else:
        assert decision.text == text and decision.text.encode(decision.encoding) == data
    assert decode_subtitle_bytes(data, override=codec).text == text


@pytest.mark.parametrize("codec,line", [(k, v) for k, lines in COMPAT.items() for v in lines])
def test_compatibility_cohort(codec, line):
    text = SRT.format(line)
    assert decode_subtitle_bytes(text.encode(codec)).text == text


@pytest.mark.parametrize("data", [AMB, SRT.format("À").encode("cp1252"), SRT.format("€").encode()[:-2]])
def test_ambiguous_never_dispatched(tmp_path, monkeypatch, data):
    path = tmp_path / "a.srt"
    path.write_bytes(data)
    monkeypatch.setattr(core, "translate_units", lambda *a, **k: pytest.fail("dispatched"))
    with pytest.raises(SubtitleEncodingError):
        core.translate_subtitle_file(path, "en", "fr", "free", core.default_config())
    assert path.read_bytes() == data


def test_unicode_damage_is_relative(tmp_path):
    text = SRT.format('Hi <font face="A�">friend</font> �')
    assert decode_subtitle_bytes(text.encode()).text == text
    doc = core.parse_subtitle_text(text, ".srt")
    assert core.validate_output(doc, text).ok
    assert not core.validate_output(doc, text.replace("Hi", "Hi�")).ok
    assert not qa.rewrite_damage("Hi�", "Bonjour�")
    assert qa.rewrite_damage("Hi", "Bonjour�")
    assert qa.unit_review_severity(doc.units[0], text.splitlines()[2], core.validate_output(doc, text), "fr")[0] != "error"
    path = tmp_path / "a.srt"
    path.write_bytes(text.encode())
    assert core.estimate_file(path)["warnings"]


def preflight(text, ext):
    return core.subtitle_preflight(text, core.parse_subtitle_text(text, ext))


@pytest.mark.parametrize("time", ["wrong", "0:63:00.00", "0:00:03.00"])
def test_invalid_ass_event(time):
    assert not preflight(ASS + LINE.format("Hi").replace("0:00:01.00", time), ".ass").ok


def test_indented_and_mixed_ass():
    text = ASS.upper() + "  " + LINE.format("Hello, there") + LINE.format(r"{\p1}m 0 0 l 1 1{\p0}Hi")
    doc = core.parse_subtitle_text(text, ".ssa")
    assert [u.original_text for u in doc.units] == ["Hello, there"]
    assert doc.units[0].tags["__start__"] == "0:00:01.00"
    assert core.rebuild_subtitle(doc, {"1": "Salut"}) == text.replace("Hello, there", "Salut")
    result = preflight(text, ".ssa")
    assert result.ok and result.warnings
    pure = ASS + LINE.format("Hi") + LINE.format(r"{\p1}m 0 0 l 1 1{\p0}")
    assert not preflight(pure, ".ass").warnings


def test_short_srt_and_orphan():
    text = "Orphan\n00:01,000 --> 00:02,000\nHi\n"
    report = preflight(text, ".srt")
    assert report.ok and report.warnings


def test_headerless_credit():
    text = VTT.split("\n\n", 1)[1].replace(".", ",") + "\n" + VTT.split("\n\n", 1)[1]
    report = preflight(text, ".vtt")
    assert report.ok and len(report.warnings) >= 2
    decorated = qa.add_translator_note_to_output(text, "vtt")
    assert decorated.endswith(text)


@pytest.mark.parametrize("entry", ["estimate", "live", "review", "preview", "translate"])
def test_unsafe_vtt(tmp_path, monkeypatch, entry):
    path, video = tmp_path / "a.vtt", tmp_path / "a.mkv"
    path.write_text(MERGED, encoding="utf8")
    video.write_bytes(b"synthetic")
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _: [])
    monkeypatch.setattr(core, "translate_units", lambda *a, **k: pytest.fail("dispatched"))
    if entry == "preview":
        with client(tmp_path) as api:
            api.get("/")
            items = api.post("/api/folders/discover", json={"path": str(tmp_path)}).json()["items"]
            assert not next(i for i in items if i["name"] == "a.vtt")["selectable"]
        return
    with pytest.raises(ValueError):
        if entry == "estimate":
            core.estimate_file(path)
        elif entry == "live":
            TrackDocument(manual_candidate(video, path), path, video, tmp_path/"drafts")
        elif entry == "review":
            ReviewSession(path, path)
        else:
            core.translate_subtitle_file(path, "en", "fr", "free", core.default_config())


def client(root):
    app = create_app(session_token="g2", config_loader=core.default_config, job_db_path=root/"jobs.db")
    return TestClient(app, base_url="http://127.0.0.1")


def test_local_choice(tmp_path):
    path = tmp_path / "external.srt"
    path.write_bytes(AMB)
    with client(tmp_path) as api:
        api.get("/")
        payload = {"input_path": str(path)}
        response = api.post("/api/estimate", json=payload)
        assert response.status_code == 400
        body = response.json()
        detail = api.post("/api/folders/discover", json={"path": str(tmp_path)}).json()["items"][0]
        assert detail["status"] == body["code"] == "encoding-uncertain"
        assert detail["detail"] == body["error"] and "--input-encoding" not in body["error"]
        assert 1 <= len(body["previews"]) <= 3 and "Price" not in body["error"]
        assert all(len(p["preview"]) <= 360 for p in body["previews"])
        assert api.post("/api/estimate", json={**payload, "input_encoding": "cp1252"}).status_code == 200


@pytest.mark.parametrize("affected", [True, False])
def test_pre35_draft_and_ledger(tmp_path, affected):
    path, media = tmp_path/"a.ass", tmp_path/"a.mkv"
    media.write_bytes(b"video")
    path.write_bytes((ASS + ("  " if affected else "") + LINE.format("First") + LINE.format("Next")).encode())
    raw = hashlib.sha256(path.read_bytes()).hexdigest()
    key = hashlib.sha256((media_fingerprint(media) + ":" + str(path)).encode()).hexdigest()
    folder = tmp_path/"drafts"/key
    folder.mkdir(parents=True)
    token = "f"*32
    draft = folder/(token+".draft.json")
    draft.write_text(json.dumps(dict(schema=2, association=key, source_fingerprint=raw, id=token,
                                     revision=1, edits={"1": "Pre35"})), encoding="utf8")
    doc = TrackDocument(manual_candidate(media, path), path, media, tmp_path/"drafts")
    try:
        assert doc.draft_restored is not affected
        assert any("earlier draft" in warning for warning in doc.index()["warnings"]) == affected
        assert draft.exists()
    finally:
        doc.close()
    csv = tmp_path/"earlier.csv"
    csv.write_text("id,original,warnings\n1,Next,old finding\n", encoding="utf8")
    review = ReviewSession(path, path, csv)
    assert any("CSV" in warning for warning in review.data()["warnings"]) == affected
    ledger = tmp_path/"review.sqlite"
    snapshot = hashlib.sha256(json.dumps([1, raw, raw]).encode()).hexdigest()
    with sqlite3.connect(ledger) as db:
        db.execute("CREATE TABLE nyx_review_meta(id INTEGER PRIMARY KEY, snapshot TEXT)")
        db.execute("INSERT INTO nyx_review_meta VALUES(1,?)", (snapshot,))
    if affected:
        with pytest.raises(ValueError, match="snapshot"):
            BilingualReview(ledger, path, path)
    else:
        assert BilingualReview(ledger, path, path).key == snapshot


def test_pre35_project_correction_with_identical_dialogue(tmp_path):
    from nyx_ai_translator.projects.consistency import ConsistencyAuditor
    from nyx_ai_translator.projects.store import ProjectStore

    auditor = ConsistencyAuditor(ProjectStore.create(tmp_path, "Synthetic"))
    source, output = tmp_path/"a.en.ass", tmp_path/"a.fr.ass"
    for file in (source, output):
        file.write_bytes((ASS + "  " + LINE.format("Beacon") + LINE.format("Beacon")).encode())
    row = auditor.audit([(source, output)])[0]
    old = auditor._finding_id(hashlib.sha256(source.read_bytes()).hexdigest()*2,
                              row.rule, source, output, "1", row.expected)
    assert old != row.id
    with sqlite3.connect(auditor.store.history_path) as db:
        db.execute("UPDATE consistency_findings SET id=? WHERE id=?", (old, row.id))
    with pytest.raises(ValueError, match="stale"):
        auditor.apply_corrections(output, {"1": "Balise"}, finding_ids=[old])
    assert not list(tmp_path.glob("*consistency-reviewed*"))
    fresh = auditor.audit([(source, output)])[1]
    saved = auditor.apply_corrections(output, {"2": "Balise"}, finding_ids=[fresh.id])
    assert saved.read_text(encoding="utf-8-sig") == ASS + "  " + LINE.format("Beacon") + LINE.format("Balise")


def test_correction_isolated_from_auto_and_other_drafts(tmp_path):
    path, video = tmp_path/"a.srt", tmp_path/"a.mkv"
    path.write_bytes(AMB)
    video.write_bytes(b"video")
    candidate = manual_candidate(video, path)
    assert candidate.state == "encoding-uncertain" and not candidate.editable
    args = (candidate, path, video, tmp_path/"drafts")
    with pytest.raises(SubtitleEncodingUncertain):
        TrackDocument(*args)
    first = TrackDocument(*args, input_encoding="cp1252")
    first.patch("1", "Edited", 0)
    draft = first._draft_path
    first.close()
    for codec, restored in [("cp1251", False), ("cp1252", True)]:
        reopened = TrackDocument(*args, input_encoding=codec)
        assert reopened.draft_restored == restored
        reopened.close()
        assert draft.exists()


@pytest.mark.parametrize("ext,source", [
    (".srt", SRT.format('Hello <font face="�">friend</font>.')),
    (".srt", SRT.format("Hello �")),
    (".vtt", VTT.removeprefix("WEBVTT\n\n").replace(".", ",")),
    (".vtt", VTT.replace("WEBVTT", "WEBVTT �")),
    (".ass", ASS.upper() + "  " + LINE.format("Hi") + LINE.format(r"{\p1}m 0 0 l 1 1{\p0}Words")),
])
def test_recoverable_through_publication_and_reopening(tmp_path, monkeypatch, ext, source):
    path = tmp_path/("source"+ext)
    path.write_bytes(source.encode())
    cfg = core.default_config()
    cfg["general"].update(default_quality="fast", bilingual_output=True, add_translator_note=ext != ".ass")
    calls = []

    def fake(units, *a, **kw):
        calls.append([u.text for u in units])
        return {u.id: u.text.replace("Hello", "Salut").replace("Hi", "Salut") for u in units}

    monkeypatch.setattr(core, "translate_units", fake)
    assert core.estimate_file(path, cfg=cfg)["warnings"]
    trace = {}
    output = core.translate_subtitle_file(path, "en", "fr", "free", cfg, trace=trace)
    assert len(calls) == 1 and "m 0 0" not in str(calls)
    assert "preview" not in trace["input_encoding"]
    rendered = output.read_bytes().decode("utf-8-sig")
    assert ".failed" not in output.name and "Salut" in rendered
    if ext == ".vtt":
        assert source.split("Hi")[0] in rendered or "one\n00:01.000 --> 00:02.000 align:start" in rendered
    if ext == ".ass":
        assert LINE.format(r"{\p1}m 0 0 l 1 1{\p0}Words") in rendered
    assert path.read_bytes() == source.encode()
    session = ReviewSession(path, output)
    assert len(session.rows) == 1
    track = TrackDocument(manual_candidate(path, output), output, path, tmp_path/"drafts")
    assert len(track.index()["cues"]) == 1
    track.close()


@pytest.mark.parametrize("charset", ["utf-8", "utf-16", "utf-32", "utf-16-be", "utf-32-le"])
def test_unicode_replacement_never_legacy(charset):
    text = SRT.format("مرحبا �")
    data = text.encode(charset)
    assert decode_subtitle_bytes(data).text == text
    assert decode_subtitle_bytes(data, override=charset).text == text
    with pytest.raises(SubtitleEncodingError):
        decode_subtitle_bytes(data[:-2] if charset == "utf-8" else data[:-1], override=charset)


def test_invalid_bytes_and_controls():
    assert decode_subtitle_bytes(b"1\n\x00bad").text == "1\n\x00bad"
    for data in [b"\xef\xbb\xbf\xff", AMB + b"\x01"]:
        with pytest.raises(SubtitleEncodingError):
            decode_subtitle_bytes(data)


def test_menu_and_agent_choice_is_local(tmp_path, monkeypatch, capsys):
    from nyx_ai_translator.agent.contracts import AgentAction, AgentRequest
    from nyx_ai_translator.agent.service import AgentService
    from nyx_ai_translator.subtitle_encoding import read_subtitle_text

    path = tmp_path/"uncertain.srt"
    path.write_bytes(AMB)
    agent = AgentService(config_loader=core.default_config, allowed_roots=[tmp_path])
    payload = {"input_path": str(path)}
    for action in (AgentAction.INSPECT, AgentAction.ESTIMATE):
        error, code = agent.execute(AgentRequest(action, payload))
        assert code == 2 and "cp1252" in error.json_text() and "Price" not in error.json_text()
        answer, code = agent.execute(AgentRequest(action, {**payload, "input_encoding": "cp1252"}))
        assert code == 0 and "Price" not in answer.json_text()
    answers = iter(["2", str(path), "en", "fr", "cp1252", "7"])
    monkeypatch.setattr(core, "prompt", lambda *a: next(answers))
    monkeypatch.setattr(core, "choose_provider", lambda cfg: "free")
    captured = []

    def translate(file, src, dst, provider, cfg, **kwargs):
        captured.append(read_subtitle_text(file, override=cfg["general"]["input_encoding"]).text)
        return path

    monkeypatch.setattr(core, "translate_input_file", translate)
    cfg = core.default_config()
    core.interactive(cfg)
    assert captured == [AMB.decode("cp1252")] and cfg["general"]["input_encoding"] == "auto"
    assert "Price" in capsys.readouterr().out


def test_embedded_validation_and_track_choice(tmp_path):
    from nyx_ai_translator.media.extract import validate_extracted_subtitle
    from nyx_ai_translator.models import SubtitleTrack

    media, path = tmp_path/"a.mkv", tmp_path/"a.srt"
    media.write_bytes(b"video")
    path.write_bytes(AMB)
    track = SubtitleTrack(1, 0, None, "subrip", "eng")
    with pytest.raises(SubtitleEncodingUncertain):
        validate_extracted_subtitle(path, track)
    validate_extracted_subtitle(path, track, choice="cp1252")
    candidate = manual_candidate(media, path)
    candidate.origin = "embedded"
    doc = TrackDocument(candidate, path, media, tmp_path/"drafts", input_encoding="cp1252")
    assert doc.document.units[0].text == "Price: €"
    doc.close()
    path.write_bytes(SRT.format("مرحبا").encode())
    doc = TrackDocument(candidate, path, media, tmp_path/"drafts", input_encoding="cp1252")
    assert doc.document.units[0].text == "مرحبا"
    doc.close()


def test_checkpoint_isolation(tmp_path, monkeypatch):
    from nyx_ai_translator.pipeline import preparation

    path = tmp_path/"before.ass"
    path.write_bytes((ASS + "  " + LINE.format("First") + LINE.format("Next")).encode())
    cfg = core.default_config()
    cfg["providers"]["ollama"]["enabled"] = True
    cfg["general"].update(default_quality="fast", add_translator_note=False)
    opts = dict(resume=True, checkpoint_dir=tmp_path/"slots")
    calls = []

    def fake(units, *args, **kwargs):
        calls.append([u.id for u in units])
        return {u.id: "Réponse." for u in units}

    monkeypatch.setattr(core, "translate_units", fake)
    original = preparation.prepare_context

    def old(doc, *args, **kwargs):
        doc.interpretation = ""
        return original(doc, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(preparation, "prepare_context", old)
        core.translate_subtitle_file(path, "en", "fr", "ollama", cfg, **opts)
    slot, = opts["checkpoint_dir"].glob("*.json")
    data = json.loads(slot.read_bytes())
    data["translations"] = {"1": "Old translation of Next."}
    slot.write_bytes(json.dumps(data).encode())
    before = slot.read_bytes()
    for expected in (0, 2):
        estimate = core.estimate_file(path, cfg=cfg, provider="ollama", source_language="en", targets=("fr",), **opts)
        assert estimate["privacy_receipt"]["checkpoint_hits"] == expected
        calls.clear()
        output = core.translate_subtitle_file(path, "en", "fr", "ollama", cfg, **opts)
        assert calls == ([] if expected else [["1", "2"]])
        assert "Old translation" not in output.read_text(encoding="utf8") and slot.read_bytes() == before


@pytest.mark.parametrize("content", ["", "Hi", r"{\p1}m 0 0 l 1 1{\p0}"])
def test_ass_zero_duration_warns(content):
    text = ASS + LINE.format(content).replace("0:00:02.00", "0:00:01.00") + LINE.format("Next")
    report = preflight(text, ".ass")
    assert report.ok and report.warnings
    doc = core.parse_subtitle_text(text, ".ass")
    assert [u.original_text for u in doc.units] == (["Hi", "Next"] if content == "Hi" else ["Next"])
    assert not doc.interpretation


@pytest.mark.parametrize("event,changed", [
    ("Dialogue: 0:00:00.00,0:00:01.00\n", False),
    ("Dialogue: 0:00:00.00,0:00:01.00,Missing actor\n", True),
    (r"Dialogue: bad,bad,{\p1}m 0 0 l 1 1{\p0},Bob" + "\n", False),
    ("Dialogue: bad,bad,,Bob\n", False),
])
def test_ass_shell_does_not_block_dialogue(event, changed):
    text = ASS + event + LINE.format("Next")
    report = preflight(text, ".ass")
    assert report.ok
    if "bad" not in event:
        assert report.warnings
    doc = core.parse_subtitle_text(text, ".ass")
    assert bool(doc.interpretation) == changed
    assert [(u.id, u.original_text) for u in doc.units] == [("1", "Next")]
    assert core.rebuild_subtitle(doc, {"1": "Salut"}) == text.replace("Next", "Salut")


@pytest.fixture
def mixed_folder(tmp_path):
    files = [tmp_path / f"Episode{i}.srt" for i in range(1, 4)]
    for path, raw in zip(files, [SRT.format("Café").encode(), AMB, SRT.format("مرحبا").encode("cp1256")]):
        path.write_bytes(raw)
    return files


def test_folder_preview_choice_only_for_uncertain(tmp_path, mixed_folder):
    with client(tmp_path) as api:
        api.get("/")
        options = {"path": str(tmp_path), "input_encoding": "windows-1252"}
        items = api.post("/api/folders/discover", json=options).json()["items"]
        details = {item["name"]: item["detail"] for item in items if item["selectable"]}
        for path, codec in zip(mixed_folder, ["utf-8", "cp1252", "cp1256"]):
            assert codec in details[path.name]


def test_folder_estimate_choice_only_for_uncertain(tmp_path, mixed_folder):
    with client(tmp_path) as api:
        api.get("/")
        options = {"input_path": str(tmp_path), "input_mode": "folder", "input_encoding": "windows-1252",
                   "selected_inputs": [str(p) for p in mixed_folder]}
        result = api.post("/api/estimate", json=options).json()
        assert result["files"] == 3 and result["input_encoding"]["encoding"] == "utf-8"
        single = {"input_path": str(mixed_folder[0]), "input_encoding": "windows-1252"}
        assert api.post("/api/estimate", json=single).json()["input_encoding"]["encoding"] == "cp1252"


def test_folder_translation_choice_only_for_uncertain(tmp_path, monkeypatch, mixed_folder):
    sent = []
    cfg = core.default_config()
    cfg["general"].update(default_quality="fast", add_translator_note=False, input_encoding="cp1252")

    def translate(units, source, target, provider, run_cfg, **kwargs):
        sent.extend((u.text, run_cfg["general"]["input_encoding"]) for u in units)
        return {u.id: "Bonjour." for u in units}

    monkeypatch.setattr(core, "translate_units", translate)
    with _offline_guard(deny_dispatch=False):
        results = core.translate_folder(tmp_path, "en", "fr", "free", cfg, include_paths=mixed_folder)
    assert sorted(sent) == sorted([("Café", "auto"), ("Price: €", "cp1252"), ("مرحبا", "auto")]), results
    assert cfg["general"]["input_encoding"] == "cp1252"


@pytest.mark.parametrize("codec,lines", [
    ("cp1252", ["Wait… what?", "“Hello” – she said", "£5", "30°"]),
    ("cp1256", ["«مرحبا»", "السعر 5£"]),
])
def test_punctuation_keeps_auto_checkpoint_reading(tmp_path, codec, lines):
    source = tmp_path / "legacy.srt"
    text = SRT.format("\n".join(lines))
    source.write_bytes(text.encode(codec))
    decision = core.read_subtitle_text(source)
    assert decision.text == text and not decision.revision
