from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.gui.jobs import GuiJobService, JobRecord
from nyx_ai_translator.models import BatchResult, SubtitleTrack
from nyx_ai_translator.reports.manifest import BatchManifest


SRT = "1\n00:00:01,000 --> 00:00:02,000\nHello\n"
ASS = """[Script Info]\nScriptType: v4.00+\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\nStyle: Default,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\nDialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,Hello\n"""
VTT = "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nHello\n"


def cfg() -> dict:
    value = core.default_config()
    value["providers"]["openrouter"].update(enabled=True, api_key="gate7-secret", model="test-model")
    return value


def wait(service: GuiJobService, job_id: str, timeout: float = 3) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = service.get(job_id)
        if job and job.state.value in {"completed", "completed-with-warnings", "failed"}:
            return job.public()
        time.sleep(0.01)
    raise AssertionError(service.get(job_id).public())


def test_folder_discovery_reports_mixed_status_buckets(tmp_path, monkeypatch):
    # A skippable translation must cover exactly the same timed cues.
    (tmp_path / "ready.en.srt").write_text(
        SRT + "\n2\n00:00:03,000 --> 00:00:05,000\nOur trip starts soon.\n", encoding="utf-8"
    )
    (tmp_path / "styled.en.ass").write_text(ASS, encoding="utf-8")
    (tmp_path / "captions.en.vtt").write_text(VTT, encoding="utf-8")
    (tmp_path / "broken.en.srt").write_text("not a subtitle", encoding="utf-8")
    (tmp_path / "images.sup").write_bytes(b"PG")
    (tmp_path / "legacy.sub").write_bytes(b"legacy")
    (tmp_path / "movie.mkv").write_bytes(b"media")
    (tmp_path / "ready.ar.srt").write_text(
        "\ufeff1\n00:00:01,000 --> 00:00:02,000\nمرحباً بكم في هذه المدينة الجميلة\n"
        "\n2\n00:00:03,000 --> 00:00:05,000\nسنبدأ رحلتنا بعد لحظات قليلة\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _path: [SubtitleTrack(2, 0, 3, "ass", "eng", "English")])
    app = create_app(session_token="gate7", config_loader=cfg)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        result = client.post("/api/folders/discover", json={
            "path": str(tmp_path), "target_language": "ar", "skip_existing": True,
            # ready.ar.srt is not Nyx output, so only any-valid skips it.
            "existing_subtitles": "any-valid",
        })
    assert result.status_code == 200
    data = result.json()
    assert data["counts"] == {
        "malformed": 1, "ready": 3, "needs-ocr": 1,
        "unsupported-image": 1, "skipped-existing": 1,
    }
    by_name = {item["name"]: item for item in data["items"]}
    assert by_name["movie.mkv"]["track"]["codec"] == "ass"
    assert by_name["legacy.sub"]["selectable"] is False
    assert by_name["ready.en.srt"]["status"] == "skipped-existing"


def test_folder_job_selected_inputs_results_and_history_survive_restart(tmp_path):
    folder = tmp_path / "inputs"
    folder.mkdir()
    source = folder / "one.en.srt"
    source.write_text(SRT, encoding="utf-8")
    db = tmp_path / "jobs.sqlite3"

    def folder_translator(root, *_args, include_paths=None, progress=None, **_kwargs):
        assert root == folder.resolve()
        assert include_paths == [source.resolve()]
        progress("run-id: gate7-run; manifest: memory")
        output = source.with_name("one.ar.srt")
        output.write_text("\ufeff1\n00:00:01,000 --> 00:00:02,000\nمرحبا\n", encoding="utf-8")
        return [BatchResult(source.resolve(), "completed", output)]

    service = GuiJobService(cfg, db_path=db, folder_translator=folder_translator)
    try:
        job = service.submit(GuiJobSpec(
            input_mode="folder", input_path=str(folder), provider="openrouter",
            target_languages=("ar",), selected_inputs=(str(source),), report_json=False,
        ))
        done = wait(service, job.id)
        assert done["state"] == "completed"
        assert done["batch_results"][0]["status"] == "completed"
        assert Path(done["artifacts"]["batch-results"]).is_file()
    finally:
        service.shutdown()
    restored = GuiJobService(cfg, db_path=db, folder_translator=folder_translator)
    try:
        assert restored.get(done["id"]).public()["batch_results"] == done["batch_results"]
    finally:
        restored.shutdown()


def test_folder_selection_cannot_escape_root(tmp_path):
    folder = tmp_path / "folder"
    folder.mkdir()
    outside = tmp_path / "outside.srt"
    outside.write_text(SRT, encoding="utf-8")
    service = GuiJobService(cfg)
    try:
        try:
            service.submit(GuiJobSpec(
                input_mode="folder", input_path=str(folder), provider="openrouter",
                selected_inputs=(str(outside),),
            ))
        except ValueError as exc:
            assert "inside the chosen folder" in str(exc)
        else:
            raise AssertionError("outside selection was accepted")
    finally:
        service.shutdown()


def test_retry_selected_accepts_only_failed_batch_paths(tmp_path, monkeypatch):
    folder = tmp_path / "folder"
    folder.mkdir()
    failed = folder / "failed.en.srt"
    failed.write_text(SRT, encoding="utf-8")

    def failing_input(*_args, **_kwargs):
        raise ValueError("provider failed")

    # Selected retries require a real run record. Stub the translator at the file boundary.
    monkeypatch.setattr(core, "translate_input_file", failing_input)
    service = GuiJobService(cfg)
    try:
        original = service.submit(GuiJobSpec(
            input_mode="folder", input_path=str(folder), provider="openrouter",
            selected_inputs=(str(failed),), report_json=False,
        ))
        result = wait(service, original.id)
        assert result["state"] == "failed"
        assert "no subtitle that passed QA" in result["error"]
        retry = service.retry_selected(original.id, [str(failed)])
        assert retry.id != original.id
        assert retry.spec.selected_inputs == (str(failed.resolve()),)
    finally:
        service.shutdown()


def test_terminal_folder_retry_reuses_recorded_manifest_run_id(tmp_path):
    folder = tmp_path / "folder"
    folder.mkdir()
    source = folder / "one.en.srt"
    source.write_text(SRT, encoding="utf-8")
    calls = []

    def folder_translator(*_args, progress=None, resume_run=None, **_kwargs):
        calls.append(resume_run)
        progress("run-id: durable-folder-run; manifest: test")
        return [BatchResult(source.resolve(), "failed", detail="test failure")]

    service = GuiJobService(cfg, folder_translator=folder_translator)
    try:
        original = service.submit(GuiJobSpec(
            input_mode="folder", input_path=str(folder), provider="openrouter",
            selected_inputs=(str(source),), report_json=False,
        ))
        wait(service, original.id)
        retried = service.retry(original.id)
        wait(service, retried.id)
        assert calls == [None, "durable-folder-run"]
    finally:
        service.shutdown()


def test_stopped_folder_restores_partial_results_and_usage_from_manifest(tmp_path):
    folder = tmp_path / "folder"
    folder.mkdir()
    one = folder / "one.en.srt"
    two = folder / "two.en.srt"
    one.write_text(SRT, encoding="utf-8")
    two.write_text(SRT, encoding="utf-8")
    output = folder / "one.ar.srt"
    output.write_text("\ufeff1\n00:00:01,000 --> 00:00:02,000\nمرحبا\n", encoding="utf-8")
    manifest = BatchManifest(folder / ".nyx-runs")
    run_id = manifest.start_run({"provider": "openrouter"})
    manifest.seed_jobs(run_id, [one, two])
    first_id = manifest.claim(run_id, one)
    manifest.update_job(first_id, "completed", output=output)
    manifest.add_event(first_id, "info", "pipeline-trace", {
        "usage": {"request_count": 1, "total_tokens": 321, "cost": 0.001, "retry_count": 0},
    })
    manifest.claim(run_id, two)
    manifest.update_job(manifest.connection.execute(
        "SELECT id FROM jobs WHERE run_id=? AND input_path=?", (run_id, str(two.resolve())),
    ).fetchone()[0], "translating")
    manifest.close()
    service = GuiJobService(cfg)
    try:
        record = JobRecord(
            "folder-stop", GuiJobSpec(input_mode="folder", input_path=str(folder), provider="openrouter"),
            events=[{"message": f"run-id: {run_id}; manifest: test"}],
        )
        service._restore_partial_folder_state(record)
        assert record.usage["request_count"] == 1
        assert record.usage["total_tokens"] == 321
        assert [item["status"] for item in record.batch_results] == ["completed", "translating"]
        assert record.output_path is None and record.batch_results[0]["output_path"] is None
        assert output.is_file()
        assert record.artifacts["batch-manifest"].is_file()
    finally:
        service.shutdown()


def test_gate7_shell_exposes_folder_discovery_filters_and_selected_retry():
    app = create_app(session_token="gate7", config_loader=cfg)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        text = client.get("/").text
    assert "Files in this folder" in text
    assert "Include subfolders" in text
    assert "Overwrite files SubNyx made before" not in text
    assert '<input type="hidden" id="folderOverwritePolicy" value="never">' in text
    assert "Existing files are never changed" in text
    script = (Path(__file__).parents[1] / "nyx_ai_translator" / "gui" / "static" / "nyx.js").read_text(encoding="utf-8")
    assert "/api/folders/discover" in script
    assert "Retry selected failures" in script
