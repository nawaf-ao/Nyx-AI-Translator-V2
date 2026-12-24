"""Review warnings must survive GUI job and folder history reloads, offline."""

import json
from http.client import RemoteDisconnected
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.gui.jobs import GuiJobService, _manifest_results
from nyx_ai_translator.providers.protocol import PAYLOAD_HEADER
from test_phase33_gate2 import route as offline_route

route = offline_route
TITLE = "Subtitle saved — review incomplete."


@pytest.mark.parametrize("mode", ["subtitle", "folder"])
@pytest.mark.parametrize("outcome", ["quota", "delivery-uncertain", "rejected", "ok"])
def test_saved_review_status_survives_job_reload(route, tmp_path, monkeypatch, mode, outcome):
    cfg, install, calls = route
    source = tmp_path / "window.en.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:04,000\nOpen the window.\n\n"
                      "2\n00:00:04,000 --> 00:00:07,000\nClose the door.\n", encoding="utf-8")
    primary = {"1": "Ouvre la fenêtre.", "2": "Ferme la porte."}
    reviewed = {"1": "Ouvrez la fenêtre."}
    monkeypatch.setattr(core, "selective_review_candidates", lambda doc, *a, **kw: [doc.units[0]])

    def answer(req, attempt):
        if attempt == 2:
            if outcome == "rejected":
                raise HTTPError(req.full_url, 401, "private auth response", {}, BytesIO(b"{}"))
            if outcome == "quota":
                raise HTTPError(req.full_url, 402, "private quota response", {}, BytesIO(b"{}"))
            if outcome == "delivery-uncertain":
                raise RemoteDisconnected("private network failure")
        assert attempt <= 2
        mapping = primary if attempt == 1 else reviewed
        return {"choices": [{"message": {"content": json.dumps(mapping)}, "finish_reason": "stop"}]}

    install(answer)
    options = {"input_path": str(source)}
    if mode == "folder":
        options.update(input_path=str(tmp_path), selected_inputs=[str(source)])
    spec = GuiJobSpec.from_mapping(dict(
        input_mode=mode, provider="openrouter", source_language="en", target_languages=["fr"],
        quality="refined", resume=True, translator_note="off", report_json=True, **options))
    database = tmp_path / "jobs.db"
    jobs = GuiJobService(lambda: cfg, db_path=database)
    try:
        job = jobs.run_pending(jobs.submit(spec, enqueue=False).id)
        if outcome == "rejected":
            assert job.public()["state"] == "failed" and not job.output_path
            assert not list(tmp_path.glob("*.fr*.srt")) and len(calls) == 2
            cfg["providers"]["openrouter"]["api_key"] = "replacement-synthetic"
            retry = GuiJobSpec.from_mapping(jobs.retry_payload(job))
            job = jobs.run_pending(jobs.submit(retry, retry_of=job, enqueue=False).id)
            assert len(calls) == 2  # Reuse the accepted primary without another review request.
        initial = job.public()
        run_id = jobs._folder_run_id(job) if mode == "folder" else None
    finally:
        jobs.shutdown()
    jobs = GuiJobService(lambda: cfg, db_path=database)
    try:
        restored = jobs.get(job.id).public()
    finally:
        jobs.shutdown()

    requests = [json.loads(json.loads(req.data)["messages"][-1]["content"].rpartition(PAYLOAD_HEADER)[2])
                for req in calls]
    assert [[(row["id"], row["text"]) for row in batch] for batch in requests] == [
        [("1", "Open the window."), ("2", "Close the door.")], [("1", "Open the window.")]]
    for field in ("message", "state", "output_path", "batch_results"):
        assert restored[field] == initial[field]
    # Folder usage includes the previous manifest attempt. A new single-file job starts at zero.
    assert restored["usage"]["request_count"] == (0 if outcome == "rejected" and mode == "subtitle" else 2)
    assert restored["output_path"], restored["message"]
    output = Path(restored["output_path"])
    doc = core.parse_subtitle_text(output.read_text("utf-8-sig"), ".srt")
    expected = {**primary, **reviewed} if outcome == "ok" else primary
    assert doc.units[0].original_text == r"{\an8}Translated by SubNyx"
    assert [(cue["number"], unit.text) for cue, unit in zip(doc.cues[1:], doc.units[1:], strict=True)] == list(expected.items())
    if outcome == "ok":
        assert TITLE not in restored["message"]
        return

    def check(message):
        assert TITLE in message and str(output) in message
        assert "Further provider work was skipped." in message
        assert ("may have been billed" in message) == (outcome == "delivery-uncertain")
        assert ("due to quota." in message) == (outcome == "quota")
        assert ("The provider rejected the optional review. Check the provider settings." in message) == (outcome == "rejected")
        assert "private auth response" not in message
        assert "private quota response" not in message and "private network failure" not in message

    assert restored["state"] == "completed-with-warnings"
    check(restored["message"])
    if mode == "folder":
        row, = restored["batch_results"]
        assert row["status"] == "completed-with-warnings"
        check(row["detail"])
        manifest = Path(restored["artifacts"]["batch-manifest"])
        recovered, = _manifest_results(manifest, run_id, tmp_path)
        check(recovered["detail"])
        output.write_text("changed after publication", encoding="utf-8")
        changed, = _manifest_results(manifest, run_id, tmp_path)
        assert not changed["output_path"] and TITLE not in changed["detail"]
    else:
        trace = json.loads(Path(restored["report_path"]).read_text("utf-8"))["trace"]
        notice = trace["review_incomplete"]
        check(notice["message"])
        assert notice["category"] == outcome
        assert notice["unknown_charge"] is (outcome == "delivery-uncertain")
