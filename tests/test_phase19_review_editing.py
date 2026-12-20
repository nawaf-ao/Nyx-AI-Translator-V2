import json

import pytest

from nyx_ai_translator.pipeline.memory import TranslationMemory
from nyx_ai_translator.reports.editing import apply_preview, edit_fingerprint, preview_replacement
from nyx_ai_translator.reports.review_server import ReviewSession


def test_literal_selected_whole_word_protects_structure():
    original = {"1": r'{\pos(10,20)}<i>Luffy</i>\NLuffyland Luffy!', "2": "Luffy?"}
    preview = preview_replacement(original, "Luffy", r"Zoro$1", ["1"], whole_word=True)
    result = apply_preview(original, preview)
    assert result == {"1": r'{\pos(10,20)}<i>Zoro$1</i>\NLuffyland Zoro$1!', "2": "Luffy?"}
    assert original["2"] == result["2"]
    preview["after_fingerprint"] = edit_fingerprint(result)
    assert apply_preview(result, preview, undo=True) == original
    with pytest.raises(ValueError, match="changed since"):
        apply_preview({**original, "2": "Other"}, preview)


@pytest.mark.parametrize("find,replacement,ids", [
    ("", "x", ["1"]), ("Hi", "<b>x</b>", ["1"]),
    ("Hi", "x\ny", ["1"]), ("Hi", "", ["1"]),
    ("Hi", "x", ["missing"]), ("Hi", "x", []), ("Hi", "x", ["1", "1"]),
])
def test_invalid_bulk_input_fails_without_mutation(find, replacement, ids):
    original = {"1": "Hi"}
    with pytest.raises(ValueError):
        preview_replacement(original, find, replacement, ids)
    assert original == {"1": "Hi"}


def test_bulk_tag_attributes_and_regex_literal():
    original = {"1": '<font face="Luffy">a.b Luffy</font>\nHi'}
    assert preview_replacement(original, "face", "x", ["1"])["changes"] == []
    result = apply_preview(original, preview_replacement(original, "a.b", "yes", ["1"]))
    assert result["1"] == '<font face="Luffy">yes Luffy</font>\nHi'


def test_session_preview_apply_undo_save_and_stale(tmp_path):
    source = tmp_path / "test.en.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:03,000\n<i>Hi Luffy</i>\n\n2\n00:00:04,000 --> 00:00:05,000\nBye Luffy\n", encoding="utf-8")
    output = tmp_path / "test.ar.srt"
    output.write_bytes(source.read_bytes())
    session = ReviewSession(source, output)
    original = {u.id: u.original_text for u in session.output_doc.units}
    preview = session.edit_action({"action": "preview", "edits": original, "find": "Luffy", "replacement": "Zoro", "cue_ids": ["1"]})
    assert not output.with_suffix(".reviewed.srt").exists()
    with pytest.raises(ValueError, match="changed since"):
        session.edit_action({"action": "apply", "preview_id": preview["preview_id"], "edits": {**original, "2": "Changed"}})
    applied = session.edit_action({"action": "apply", "preview_id": preview["preview_id"], "edits": original})
    assert applied["can_undo"] and applied["saved"] is False
    reviewed = session.save(applied["edits"])
    assert "Zoro" in reviewed.read_text(encoding="utf-8-sig")
    assert output.read_bytes() == source.read_bytes()
    reread = ReviewSession(source, reviewed)
    assert reread.rows[0]["start"] == "00:00:01,000"
    assert session.edit_action({"action": "undo", "edits": applied["edits"]})["edits"] == original
    with pytest.raises(ValueError, match="no bulk"):
        session.edit_action({"action": "undo", "edits": original})


def test_fuzzy_is_language_scoped_approved_readonly_and_warns(tmp_path):
    with TranslationMemory(tmp_path / "memory.sqlite") as memory:
        for source, target, language, status in [
            ("Bring 10 ships", "ten", "ar", "approved"),
            ("Bring 11 ships", "eleven", "ar", "proposed"),
            ("Bring 11 ships", "rejected", "ar", "rejected"),
            ("Bring 11 ships", "French", "fr", "approved"),
            ("I do not agree", "negative", "ar", "approved"),
            ("Help US", "country", "ar", "approved"),
        ]:
            entry = memory.propose(source, target, "en", language, "old-scene")
            memory.set_status(entry, status)
        before = memory.entries()
        result = memory.suggest("Bring 11 ships", "en", "ar")
        assert len(result) == 1 and result[0]["target_text"] == "ten"
        assert "Numbers differ." in result[0]["warnings"]
        assert result[0]["automatic_reuse"] is False
        assert any("negation" in warning for warning in memory.suggest("I do agree", "en", "ar")[0]["warnings"])
        assert any("Capitalization" in warning for warning in memory.suggest("Help us", "en", "ar")[0]["warnings"])
        assert memory.entries() == before
        assert memory.lookup("Bring 11 ships", "en", "ar", "old-scene") is None
        with pytest.raises(ValueError):
            memory.suggest("test", "auto", "ar")


def test_preview_json_roundtrip():
    original = {"1": "أهلاً لوفي!"}
    preview = json.loads(json.dumps(preview_replacement(original, "لوفي", "زورو", ["1"])))
    assert apply_preview(original, preview)["1"] == "أهلاً زورو!"


def test_readonly_memory_does_not_create_or_migrate(tmp_path):
    import sqlite3
    path = tmp_path / "other.sqlite"
    sqlite3.connect(path).close()
    before = path.read_bytes()
    with TranslationMemory(path, read_only=True) as memory:
        with pytest.raises(sqlite3.OperationalError):
            memory.suggest("Hi", "en", "ar")
    assert path.read_bytes() == before
    with pytest.raises(sqlite3.OperationalError):
        TranslationMemory(tmp_path / "missing.sqlite", read_only=True)
    assert not (tmp_path / "missing.sqlite").exists()


def test_agent_preview_apply_binds_content_and_preserves_original(tmp_path):
    from nyx_ai_translator.agent.security import AgentPathPolicy
    from nyx_ai_translator.reports.editing import agent_review_operation

    source = tmp_path / "source.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:03,000\nHi Luffy\n", encoding="utf-8")
    original = source.read_bytes()
    policy = AgentPathPolicy((tmp_path,))
    request = {"input_path": str(source), "find": "Luffy", "replacement": "Zoro", "cue_ids": ["1"]}
    preview = agent_review_operation("review-edit", request, policy)["preview"]
    destination = tmp_path / "reviewed.srt"
    apply = {**request, "operation": "apply", "output_path": str(destination), "expected_preview": preview["preview_id"]}
    with pytest.raises(ValueError, match="matching expected"):
        agent_review_operation("review-edit", {**apply, "replacement": "Nami"}, policy)
    assert not destination.exists()
    assert agent_review_operation("review-edit", apply, policy)["saved"]
    assert source.read_bytes() == original
    assert "Zoro" in destination.read_text(encoding="utf-8-sig")
    with pytest.raises(FileExistsError):
        agent_review_operation("review-edit", apply, policy)
    source.write_text(source.read_text().replace("03,000", "04,000"))
    with pytest.raises(ValueError, match="matching expected"):
        agent_review_operation("review-edit", {**apply, "output_path": str(tmp_path / "other.srt")}, policy)


def test_agent_review_path_policy_and_request_contract(tmp_path):
    from io import StringIO
    from nyx_ai_translator.agent.cli import main
    from nyx_ai_translator.agent.service import AgentService
    from nyx_ai_translator import core

    source = tmp_path / "source.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:03,000\nHi Luffy\n")
    service = AgentService(config_loader=core.default_config, allowed_roots=(tmp_path,))
    output = StringIO()
    status = main(["review-edit", "--input-path", str(source), "--find", "Luffy", "--replacement", "Zoro", "--cue-id", "1"], service=service, stdout=output, stderr=StringIO())
    assert status == 0
    assert json.loads(output.getvalue())["result"]["preview"]["matched_cues"] == 1
    output = StringIO()
    status = main(["memory-suggest", "--memory-path", str(tmp_path.parent / "outside.sqlite"), "--source-text", "Hi", "--source-language", "en", "--target-language", "ar"], service=service, stdout=output, stderr=StringIO())
    assert status != 0


def test_bounded_draft_disconnect_malformed_and_terminal_cleanup():
    from nyx_ai_translator.models import TranslationUnit
    from nyx_ai_translator.pipeline.preview import publish_draft
    from nyx_ai_translator.gui.jobs import JobRecord
    from nyx_ai_translator.gui.contracts import GuiJobSpec

    units = [TranslationUnit(str(i), "Hi", "Hi") for i in range(30)]
    mapping = {unit.id: "مرحبا" * 900 for unit in units}
    seen = []
    publish_draft(seen.append, units, mapping, target="ar", source_name="test.srt")
    assert len(seen[0]["rows"]) == 20 and seen[0]["rows"][0]["id"] == "10"
    assert max(len(row["text"]) for row in seen[0]["rows"]) <= 2000
    assert seen[0]["final"] is False
    publish_draft(seen.append, units, {"foreign": "bad"}, target="ar", source_name="test.srt")
    publish_draft(seen.append, units, {"0": ""}, target="ar", source_name="test.srt")
    assert len(seen) == 1
    def disconnected(_):
        raise ConnectionError("closed")
    publish_draft(disconnected, units, mapping, target="ar", source_name="test.srt")
    record = JobRecord("test", GuiJobSpec(input_path="test.srt"))
    assert record.public()["draft_preview"] == {}


@pytest.mark.parametrize("ending", ["completed", "failed", "stopped"])
def test_gui_preview_is_ephemeral_and_cleared_at_terminal(tmp_path, ending):
    import threading
    import time
    from nyx_ai_translator import core
    from nyx_ai_translator.gui.jobs import GuiJobService, JobStopped
    from nyx_ai_translator.gui.contracts import GuiJobSpec
    arrived, release = threading.Event(), threading.Event()
    source = tmp_path / "source.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:03,000\nHi\n")
    def translator(path, source_language, target, provider, cfg, **kwargs):
        cfg["_runtime"]["draft_preview"]({"rows": [{"id":"1", "text":"PRIVATE_DRAFT_CONTENT"}], "final":False})
        arrived.set()
        assert release.wait(5)
        if ending == "failed":
            raise ValueError("test failure")
        if ending == "stopped":
            raise JobStopped("test stop")
        return source
    service = GuiJobService(config_loader=core.default_config, translator=translator, db_path=tmp_path / "jobs.sqlite")
    try:
        job = service.submit(GuiJobSpec(input_path=str(source), provider="free", report_json=False))
        assert arrived.wait(5)
        assert job.public()["draft_preview"]["rows"][0]["text"] == "PRIVATE_DRAFT_CONTENT"
        assert "PRIVATE_DRAFT_CONTENT" not in json.dumps(job.events)
        release.set()
        deadline = time.monotonic() + 5
        while job.state.value != ending and time.monotonic() < deadline:
            time.sleep(0.01)
        assert job.state.value == ending
        assert job.public()["draft_preview"] == {}
    finally:
        release.set()
        service.shutdown()
    assert b"PRIVATE_DRAFT_CONTENT" not in (tmp_path / "jobs.sqlite").read_bytes()


def test_gui_bulk_api_auth_staleness_and_ass_roundtrip(tmp_path):
    from fastapi.testclient import TestClient
    from nyx_ai_translator import core
    from nyx_ai_translator.gui.app import create_app
    from test_phase8_gate8_integrated_review import ASS_SOURCE
    source = tmp_path / "source.ass"
    output = tmp_path / "output.ass"
    source.write_text(ASS_SOURCE, encoding="utf-8")
    output.write_text(ASS_SOURCE, encoding="utf-8")
    app = create_app(session_token="test", config_loader=core.default_config, job_db_path=tmp_path / "jobs.sqlite")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.post("/api/review/nope/edit", json={}).status_code == 403
        client.get("/")
        opened = client.post("/api/review/open", json={"source_path":str(source), "output_path":str(output)}).json()
        endpoint = f"/api/review/{opened['review_id']}"
        edits = {row["id"]: row["translated"] for row in opened["data"]["rows"]}
        preview = client.post(endpoint + "/edit", json={"action":"preview", "edits":edits, "find":"Hello", "replacement":"Good day", "cue_ids":list(edits)}).json()
        applied = client.post(endpoint + "/edit", json={"action":"apply", "edits":edits, "preview_id":preview["preview_id"]}).json()
        for malformed in ([], {}, {"edits": []}, {"edits": {"1": False}}, {"edits": {"1": ["No"]}}):
            response = client.post(endpoint + "/save", json=malformed)
            assert response.status_code == 400 and response.json()["error"]
        assert not list(tmp_path.glob("*.reviewed*.ass"))
        saved = client.post(endpoint + "/save", json={"edits":applied["edits"]}).json()
        assert "{\\pos(640,80)}Good day" in __import__('pathlib').Path(saved["path"]).read_text(encoding="utf-8-sig")
        assert "Hello" in output.read_text()
        assert client.post(endpoint + "/edit", json={"action":"apply", "edits":edits, "preview_id":preview["preview_id"]}).status_code == 400


@pytest.mark.parametrize("ext", [".srt", ".vtt", ".ass"])
def test_g1_review_save_validation(tmp_path, ext):
    from io import BytesIO
    from nyx_ai_translator.reports.review_server import make_handler

    source = tmp_path / ("draft" + ext)
    header = {"a": "[Events]\nFormat: Layer, Start, End, Style, Text\nDialogue: 0,0:00:01.00,0:00:03.00,Default,",
              "v": "WEBVTT\n\nid\n00:01.000 --> 00:03.000\n",
              "s": "5\n00:00:01,000 --> 00:00:03,000\n"}[ext[1]]
    source.write_bytes((header + "Old").encode())
    session = ReviewSession(source, source)
    for value in (None, [], {"1": 42}, {1: "Text"}, {"1": "\ud800"}, {"1": "A\fB"},
                  {"1": "A\r\n \r\nB"}, {"1": "A\r\rB"}, {"1": "A\n\nB"}):
        with pytest.raises(ValueError):
            session.save(value)
    handler = make_handler(session, "test")
    obj = object.__new__(handler)
    obj.path = "/api/save"
    results = []
    obj._json = lambda status, obj: results.append(status)
    for body in ([], {}, {"edits": None}, {"edits": {"1": False}}, {"edits": {"1": ["x"]}}):
        data = json.dumps(body).encode()
        obj.headers = {"Host": "localhost", "Cookie": "nyx_review_session=test", "Content-Length": str(len(data))}
        obj.rfile = BytesIO(data)
        obj.do_POST()
        assert results[-1] == 400
    if ext == ".ass":
        with pytest.raises(ValueError, match="ASS"):
            session.save({"1": "One\nTwo"})
    assert not list(tmp_path.glob("*.reviewed*"))
    value = r"One\NTwo" if ext == ".ass" else "One\rTwo\r\nThree"
    text = session.save({"1": value}).read_bytes().decode("utf-8-sig")
    assert text == header + (value if ext == ".ass" else "One\nTwo\nThree")


@pytest.mark.parametrize("ext,source,edited", [
    (".ass", r"{\i1}First{\i0}\NMore", r"New\NMore"),
    (".ass", "First", r"{\an8}New"),
    (".ass", r"{\an8}First", r"{\an2}New"),
    (".ass", r"{\pos(12,34)}First", r"{\pos(34,56)}New"),
    (".vtt", "<v Jo><i>First</i></v>", "<v Jo>New</v>"),
    (".srt", "<i>First</i>", "New"),
])
def test_g1_raw_review_saves_deliberate_markup(tmp_path, ext, source, edited):
    path = tmp_path / ("review" + ext)
    head = ("[Events]\nFormat: Layer, Start, End, Text\nDialogue: 0,0:00:01.00,0:00:03.00," if ext == ".ass"
            else ("WEBVTT\n\n" if ext == ".vtt" else "") + "1\n00:00:01.000 --> 00:00:03.000\n")
    path.write_bytes((head + source).encode())
    session = ReviewSession(path, path)
    saved = session.save({"1": edited})
    assert saved.read_bytes().decode("utf-8-sig") == head + edited
    assert path.read_bytes() == (head + source).encode()
