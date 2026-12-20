"""Durable estimate publication, privacy and agent path authorization."""
from concurrent.futures import ThreadPoolExecutor
import errno
import json
import os
from pathlib import Path
import platform
import threading
from types import SimpleNamespace
from uuid import uuid4

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.agent.contracts import AgentAction, AgentRequest
from nyx_ai_translator.agent.jobs import AgentJobManager
from nyx_ai_translator.agent.security import AgentPathPolicy
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.diagnostics import close_diagnostics, configure_diagnostics, flush_diagnostics
from nyx_ai_translator.gui.contracts import GuiJobSpec, JobState
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.projects import ProjectStore
from nyx_ai_translator.reports import editing
from nyx_ai_translator.storage import publication
from phase31_support import FIXTURES, estimate_guard, source_hash


DIALOGUE = "private estimate dialogue marker"
SECRET = f"synthetic-{uuid4().hex}"
OMITTED = "[omitted by allowed-root policy]"


@pytest.fixture
def source(tmp_path, monkeypatch):
    platform.system()
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "settings")
    path = tmp_path / "inputs" / "Episode.en.srt"
    path.parent.mkdir()
    text = (FIXTURES / "ten.srt").read_text(encoding="utf-8")
    path.write_bytes(text.replace("Beacon-SRT-1 ", DIALOGUE + " " + SECRET + " ").encode("utf-8-sig"))
    before = source_hash(path)
    yield path
    assert source_hash(path) == before
    assert not list(tmp_path.rglob(".nyx-estimate-*.tmp"))


def config():
    cfg = core.default_config()
    cfg["providers"]["openrouter"]["api_key"] = SECRET
    return cfg


def run(jobs, source, **kwargs):
    spec = GuiJobSpec(input_path=str(source), estimate_only=True, **kwargs)
    job = jobs.submit(spec, enqueue=False)
    return jobs.run_pending(job.id)


@pytest.mark.parametrize("explicit", [False, True])
def test_reports_numbered_and_previous_jobs_keep_their_own_bytes(tmp_path, source, explicit):
    directory = tmp_path / "reports" if explicit else source.parent
    destination = str(directory) if explicit else None
    with estimate_guard() as guard:
        jobs = guard.manage_jobs(GuiJobService(config, db_path=tmp_path / "gui.db"))
        previous = {}
        for n, suffix in enumerate(["", ".2", ".3"], 1):
            job = run(jobs, source, artifact_directory=destination, target_languages=("ar", "ja", "fr")[:n])
            assert job.state == JobState.COMPLETED
            report = directory / f"Episode.en.nyx-estimate{suffix}.json"
            assert job.report_path == jobs.artifact(job.id, "estimate") == jobs.artifact(job.id, "report") == report
            payload = json.loads(report.read_text(encoding="utf-8"))
            assert payload["target_count"] == n and payload["units"] == 10
            previous[job.id] = report, report.read_bytes()
            for earlier, (path, content) in previous.items():
                assert jobs.refresh(earlier).report_path == path
                assert path.read_bytes() == content
    assert len(list(tmp_path.rglob("*.nyx-estimate*.json"))) == 3


def test_parallel_jobs_with_same_stem_publish_distinct_complete_reports(tmp_path, source, monkeypatch):
    other = source.with_suffix(".vtt")
    other.write_bytes((FIXTURES / "ten.vtt").read_bytes())
    barrier = threading.Barrier(2, timeout=5)
    original = publication._publish_no_clobber

    def simultaneous(stage, candidate):
        assert stage.parent == candidate.parent
        assert json.loads(stage.read_text(encoding="utf-8"))["units"] == 10
        if candidate.name == "Episode.en.nyx-estimate.json":
            barrier.wait()
        original(stage, candidate)

    monkeypatch.setattr(publication, "_publish_no_clobber", simultaneous)
    with estimate_guard() as guard, ThreadPoolExecutor(max_workers=2) as pool:
        jobs = guard.manage_jobs(GuiJobService(config, db_path=tmp_path / "gui.db"))
        futures = [pool.submit(run, jobs, file, target_languages=targets)
                   for file, targets in [(source, ("ar",)), (other, ("ar", "ja"))]]
        first, second = (f.result(timeout=10) for f in futures)
        assert first.state == second.state == JobState.COMPLETED
        assert {first.report_path.name, second.report_path.name} == {
            "Episode.en.nyx-estimate.json", "Episode.en.nyx-estimate.2.json",
        }
        for index, job in enumerate([first, second], 1):
            assert json.loads(job.report_path.read_bytes())["target_count"] == index


def test_competing_creator_and_occupied_numbered_path(tmp_path, source, monkeypatch):
    requested = source.parent / "Episode.en.nyx-estimate.json"
    occupied = source.parent / "Episode.en.nyx-estimate.2.json"
    occupied.write_bytes(b"older")
    original = publication._publish_no_clobber

    def compete(stage, candidate):
        if candidate == requested:
            with candidate.open("xb") as f:
                f.write(b"winner")
        original(stage, candidate)

    monkeypatch.setattr(publication, "_publish_no_clobber", compete)
    with estimate_guard() as guard:
        jobs = guard.manage_jobs(GuiJobService(config, db_path=tmp_path / "gui.db"))
        job = run(jobs, source)
    assert job.report_path.name == "Episode.en.nyx-estimate.3.json"
    assert requested.read_bytes() == b"winner" and occupied.read_bytes() == b"older"


@pytest.mark.parametrize("failure", ["partial", "sync", "publish"])
def test_failed_second_job_cannot_damage_first_report(tmp_path, source, monkeypatch, failure):
    with estimate_guard() as guard:
        jobs = guard.manage_jobs(GuiJobService(config, db_path=tmp_path / "gui.db"))
        first = run(jobs, source)
        finished = first.report_path.read_bytes()

        def interrupted(_payload, **kwargs):
            raise OSError("write interrupted")

        def sync_failure(_fd):
            raise OSError("sync interrupted")

        def denied(stage, candidate):
            assert json.loads(stage.read_bytes())["target_count"] == 2
            raise PermissionError("publish denied")

        if failure == "partial":
            monkeypatch.setattr(editing, "json", SimpleNamespace(dumps=interrupted))
        elif failure == "sync":
            monkeypatch.setattr(publication.os, "fsync", sync_failure)
        else:
            monkeypatch.setattr(publication, "_publish_no_clobber", denied)
        second = run(jobs, source, target_languages=("ar", "ja"))
        assert second.state == JobState.FAILED
        assert second.report_path is None and not second.artifacts and not second.usage
        assert jobs.refresh(first.id).state == JobState.COMPLETED
        assert jobs.artifact(first.id, "estimate").read_bytes() == finished
        assert json.loads(finished)["target_count"] == 1
        assert list(source.parent.glob("*.json")) == [first.report_path]


@pytest.mark.parametrize("code", [errno.EPERM, errno.ENOTSUP, errno.ENOSYS])
def test_linkless_report_folder_gives_actionable_failure(source, tmp_path, monkeypatch, code):
    def unsupported(_stage, _destination):
        raise OSError(code, "raw link error")

    with estimate_guard() as guard:
        jobs = guard.manage_jobs(GuiJobService(config, db_path=tmp_path / "gui.db"))
        first = run(jobs, source)
        previous = first.report_path.read_bytes()
        monkeypatch.setattr(publication, "sys", SimpleNamespace(platform="linux"))
        monkeypatch.setattr(publication.os, "link", unsupported)
        monkeypatch.setattr(publication, "exclusive_move", unsupported)
        second = run(jobs, source)
        assert second.state == JobState.FAILED and second.report_path is None
        assert "Choose another artifacts folder" in second.error and "raw link error" not in second.error
        assert first.report_path.read_bytes() == previous
        assert list(source.parent.glob("*.json")) == [first.report_path]


def test_replaced_stage_is_not_ours_to_delete(tmp_path, monkeypatch):
    requested = tmp_path / "result.json"
    foreign = tmp_path / "other"
    foreign.write_bytes(b"other contents")
    replaced = []

    commit = publication.Stage.commit

    def replace_stage(stage, candidate, operation):
        # Swap before the Windows handle opens. Once open it can block replacement.
        os.replace(foreign, stage.path)
        replaced.append(stage.path)
        return commit(stage, candidate, operation)

    monkeypatch.setattr(publication.Stage, "commit", replace_stage)
    with pytest.raises(OSError, match="changed"):
        editing.publish_estimate_report(requested, {"units": 10})
    assert not requested.exists() and replaced[0].read_bytes() == b"other contents"


def test_estimate_omits_dialogue_from_durable_and_public_data(source, tmp_path):
    db = tmp_path / "gui.db"
    project = ProjectStore.create(tmp_path, "Synthetic")
    close_diagnostics()
    logs = configure_diagnostics(tmp_path / "diagnostics", config())
    try:
        with estimate_guard() as guard:
            jobs = guard.manage_jobs(GuiJobService(config, db_path=db))
            job = run(jobs, source, project_path=str(project.path), full_review=True)
            assert job.state == JobState.COMPLETED
            history = project.jobs()
            assert history[0]["usage"]["estimate"]["units"] == 10
            assert "preview" not in job.usage["estimate"]["input_encoding"]
            public = json.dumps(jobs.refresh(job.id).public(), ensure_ascii=False).encode()
            report = job.report_path.read_bytes()
        flush_diagnostics()
        assert logs.event_log.is_file()
        for data in (public, report, project.history_path.read_bytes(), db.read_bytes(),
                     logs.human_log.read_bytes(), logs.event_log.read_bytes()):
            assert DIALOGUE.encode() not in data and SECRET.encode() not in data
            assert b"Beacon-SRT" not in data and b"nyx-estimate-" not in data
    finally:
        close_diagnostics()


def test_only_exact_empty_temporary_representation_is_exempt(source, tmp_path):
    policy = AgentPathPolicy.from_roots([source.parent])
    scrub = policy.scrub_public_paths
    temporary = {"prepared_input_path": "", "prepared_input_temporary": True}
    assert scrub(temporary) == temporary
    outside = str(tmp_path / "outside")
    for value in (outside, " "):
        assert scrub(dict(temporary, prepared_input_path=value))["prepared_input_path"] == OMITTED
    for flag in (1, "true", False, None):
        assert scrub(dict(temporary, prepared_input_temporary=flag))["prepared_input_path"] == OMITTED
    assert scrub({"prepared_input_path": ""})["prepared_input_path"] == OMITTED
    assert scrub({**temporary, "report_path": ""})["report_path"] == OMITTED
    assert scrub(dict(temporary, prepared_input_path=str(source)))["prepared_input_path"] == str(source.resolve())


def test_agent_estimate_and_real_report_artifact_policy(source, tmp_path):
    db = tmp_path / "jobs.db"

    def manager():
        return AgentJobManager(db_path=db, config_loader=config, worker_launcher=lambda *_: None)

    def service(root):
        return AgentService(config_loader=config, allowed_roots=[root], job_manager_factory=manager)

    with estimate_guard() as guard:
        restricted = service(source.parent)
        result, code = restricted.execute(AgentRequest(AgentAction.ESTIMATE, {"input_path": str(source)}))
        assert code == 0 and result.result["prepared_input_path"] == str(source.resolve())
        assert result.result["prepared_input_temporary"] is False
        assert DIALOGUE not in result.json_text() and SECRET not in result.json_text()
        jobs = guard.manage_jobs(GuiJobService(config, db_path=db))
        job = run(jobs, source, artifact_directory=str(tmp_path / "reports"))
        assert job.state == JobState.COMPLETED
        request = AgentRequest(AgentAction.REPORT, {"job_id": job.id})
        authorized, code = service(tmp_path).execute(request)
        assert code == 0 and authorized.result["report_path"] == str(job.report_path)
        assert authorized.result["report"]["units"] == 10
        assert any(a.kind == "report" and Path(a.path) == job.report_path for a in authorized.artifacts)
        denied, code = restricted.execute(request)
        assert code == 2 and denied.error.code.value == "path_not_allowed"
        listing, code = restricted.execute(AgentRequest(AgentAction.ARTIFACTS, {"job_id": job.id}))
        assert code == 0 and not listing.artifacts
        assert listing.result["job"]["artifacts"]["estimate"] == OMITTED
        assert listing.result["job"]["report_path"] == OMITTED
