"""Restricted agent access and project precedence using only isolated local records."""
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.agent import worker
from nyx_ai_translator.agent.contracts import AgentAction, AgentRequest
from nyx_ai_translator.agent.exchange import AgentTranslationExchange
from nyx_ai_translator.agent.jobs import AgentJobManager
from nyx_ai_translator.agent.mcp_server import build_server
from nyx_ai_translator.agent.security import AgentPathNotAllowedError, AgentPathPolicy, current_policy
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.gui.jobs import DEFAULT_MAX_TERMINAL_JOBS, GuiJobService
from nyx_ai_translator.pipeline.checkpoint import resume_contract
from nyx_ai_translator.projects.contracts import ProjectDefaults
from nyx_ai_translator.projects.store import ProjectStore
from phase31_support import FIXTURES, _offline_guard, estimate_guard
from test_phase10_agent_cli import _invoke


@pytest.fixture
def case(tmp_path, monkeypatch):
    root = tmp_path / "allowed"
    root.mkdir()
    source = root / "ten.srt"
    outside = tmp_path / "private.srt"
    for path in (source, outside):
        shutil.copyfile(FIXTURES / "ten.srt", path)
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path)
    db = tmp_path / "agent-jobs.sqlite3"
    exchange = tmp_path / "agent-assisted.sqlite3"
    launch = Mock(return_value=-1)
    cfg = core.default_config()
    cfg["providers"]["ollama"]["enabled"] = True

    def manager():
        return AgentJobManager(db_path=db, config_loader=lambda: cfg, worker_launcher=launch)

    def service(roots=(root,), **kwargs):
        return AgentService(config_loader=lambda: cfg, allowed_roots=roots, job_manager_factory=manager, **kwargs)

    def seed(path=source, *, database=db, **options):
        jobs = GuiJobService(lambda: cfg, db_path=database, recover_interrupted=False)
        try:
            jobs.submit(GuiJobSpec(input_path=str(path), **options), job_id="job", enqueue=False)
        finally:
            jobs.shutdown()

    def sql(statement="SELECT * FROM gui_jobs"):
        with closing(sqlite3.connect(db)) as conn, conn:
            return conn.execute(statement).fetchall()

    return SimpleNamespace(**locals())


def call(service, action, **payload):
    return service.execute(AgentRequest(AgentAction(action), payload))


@pytest.mark.parametrize("action", ["status", "wait", "pause", "continue", "cancel", "retry", "report", "artifacts"])
def test_denied_job_is_untouched_before_recovery(case, action):
    case.seed(case.outside)
    case.sql("UPDATE gui_jobs SET created_at=1")
    before = case.sql()
    with estimate_guard():
        response, code = call(case.service(), action, job_id="job")
    assert code == 2 and response.error.code.value == "path_not_allowed"
    assert str(case.outside.name) not in response.json_text()
    assert case.sql() == before
    case.launch.assert_not_called()


def test_selected_retry_denied_before_orphan_recovery(case):
    case.seed(case.root, input_mode="folder")
    case.sql("UPDATE gui_jobs SET created_at=1")
    before = case.sql()
    with estimate_guard():
        result, code = call(case.service(), "retry", job_id="job", selected_inputs=[str(case.outside)])
    assert code == 2 and result.error.code.value == "path_not_allowed"
    assert case.sql() == before
    case.launch.assert_not_called()


def batch(case, job_id="job"):
    units = core.parse_subtitle_text(case.source.read_text(encoding="utf-8-sig"), ".srt").units
    with AgentTranslationExchange(case.exchange) as exchange:
        exchange.register_job(job_id)
        return exchange.create_batch(job_id=job_id, units=units, source_language="en", target_language="ar", attempt=1)


@pytest.mark.parametrize("ownership", ["outside", "missing", "conflict", "wrong-provider"])
def test_denied_exchange_cannot_read_submit_or_wake(case, ownership):
    if ownership != "missing":
        case.seed(case.outside if ownership == "outside" else case.source,
                  provider="free" if ownership == "wrong-provider" else "agent:codex")
        case.sql("UPDATE gui_jobs SET state='waiting-agent'")
    if ownership == "conflict":
        case.seed(database=case.tmp_path / "gui-jobs.sqlite3", provider="agent:codex")
    pending = batch(case)
    with estimate_guard():
        for action, fields in [("agent-batch", {}), ("submit-agent-batch", {
            "batch_id": pending.batch_id, "translations": {key: "نص" for key, _ in pending.units},
        })]:
            answer, code = call(case.service(), action, job_id="job", **fields)
            assert code == 2 and answer.error.code.value == "path_not_allowed"
            assert pending.batch_id not in answer.json_text()
    with AgentTranslationExchange(case.exchange) as exchange:
        assert exchange.next_batch("job").batch_id == pending.batch_id
    case.launch.assert_not_called()


def test_nested_public_paths(case):
    scrub = AgentPathPolicy.from_roots([case.root]).scrub_public_paths
    value = {"artifacts": {"batch-manifest": str(case.outside), "translated-output-1": str(case.outside)},
             "nested": [{"files": [str(case.source), str(case.outside)], "mystery": str(case.outside)}]}
    result = scrub(value)
    assert case.outside.name not in str(result)
    assert result["nested"][0]["files"][0] == str(case.source)


def test_cli_project_defaults_precede_job_defaults(case):
    project = ProjectStore.create(case.root, "series", defaults=ProjectDefaults(
        provider="ollama", model="project-model", source_language="en", target_languages=("es",), quality="fast"))
    with estimate_guard():
        code, response, _, _ = _invoke(["start", "--input", str(case.source), "--project", str(project.path)],
                                      service=case.service())
    assert code == 0, response
    spec = json.loads(case.sql("SELECT spec_json FROM gui_jobs")[0][0])
    assert [spec[k] for k in ("provider", "model", "source_language", "target_languages", "quality")] == [
        "ollama", "project-model", "en", ["es"], "fast"]
    assert (spec["batch_tokens"], spec["qa_mode"], spec["context_memory"]) == (1500, "normal", "smart")


@pytest.mark.parametrize("waker", ["broader", "narrower", "unrestricted"])
def test_parked_worker_keeps_submitter_and_waker_restrictions(case, waker):
    launches = []
    def record_launch(*args):
        launches.append(current_policy().allowed_roots)
        return -1

    case.launch.side_effect = record_launch
    with _offline_guard(deny_dispatch=False):
        started, code = call(case.service(), "start", input_path=str(case.source), provider="agent:codex", target_languages=["ar"])
        assert code == 0, started.json_text()
        job_id = started.result["job"]["id"]
        assert "_agent_roots" not in started.json_text()
        case.sql("UPDATE gui_jobs SET state='waiting-agent'")
        pending = batch(case, job_id)
        roots = {"broader": (case.tmp_path,), "narrower": (case.source,), "unrestricted": ()}[waker]
        service = case.service(roots)
        answer, code = call(service, "agent-batch", job_id=job_id)
        assert code == 0 and pending.batch_id in answer.json_text()
        answer, code = call(service, "submit-agent-batch", job_id=job_id, batch_id=pending.batch_id,
                            translations={key: text for key, text in pending.units})
        assert code == 0, answer.json_text()
    assert launches == [(case.root,), (case.source if waker == "narrower" else case.root,)]


def test_real_launcher_combines_environment_with_explicit_roots(case, monkeypatch):
    from nyx_ai_translator.agent.jobs import launch_agent_worker
    env_key = "NYX_AGENT_ALLOWED_ROOTS"
    monkeypatch.setenv(env_key, str(case.root))
    seen = []
    def spawn(command, **kwargs):
        seen.append(kwargs["env"][env_key])
        return SimpleNamespace(pid=12345)

    monkeypatch.setattr("subprocess.Popen", spawn)
    case.launch.side_effect = launch_agent_worker
    for root in (case.tmp_path, case.source):
        response, code = call(case.service((root,)), "start", input_path=str(case.source), provider="free", target_languages=["ar"])
        assert code == 0, response.json_text()
    assert seen == [str(case.root), str(case.source)]


def test_gui_only_exchange_owner(case):
    case.seed(database=case.tmp_path / "gui-jobs.sqlite3", provider="agent:codex")
    pending = batch(case)
    with _offline_guard(deny_dispatch=False):
        response, code = call(case.service(), "submit-agent-batch", job_id="job", batch_id=pending.batch_id,
                              translations={key: text for key, text in pending.units})
    assert code == 0, response.json_text()
    case.launch.assert_not_called()


@pytest.mark.parametrize("fallback", [(), ("openrouter",)])
def test_authorized_management_and_retry(case, fallback):
    case.seed(case.root, input_mode="folder", provider="free", fallback_providers=fallback)
    with estimate_guard():
        for action in ("status", "pause", "continue", "cancel"):
            answer, code = call(case.service(), action, job_id="job")
            assert code == 0, answer.json_text()
        with core.BatchManifest(case.root / ".nyx-runs") as manifest:
            # Keep dispatch forbidden while recording the same resume options as the seeded job.
            saved = case.sql("SELECT spec_json FROM gui_jobs WHERE id='job'")[0][0]
            spec, _, _, route = GuiJobService._decode_spec(saved)
            cfg = GuiJobService._configured_copy(spec, case.cfg)
            target = spec.target_languages[0]
            run = manifest.start_run({
                "folder": spec.input_path, "source_language": spec.source_language, "target_language": target,
                "provider": spec.provider, "_route": route, "recursive": spec.recursive, "track_choice": spec.track,
                "preferred_languages": list(spec.subtitle_languages), "overwrite_policy": spec.overwrite_policy,
                "existing_subtitles": spec.existing_subtitles, "selection": None,
                "skip_existing": spec.skip_existing or spec.overwrite_policy == "never",
                "context_memory": cfg["general"]["context_memory"],
                "_contract": resume_contract(cfg, spec.provider, spec.source_language, target),
            })
            manifest.seed_jobs(run, [case.source])
            manifest.update_job(manifest.claim(run, case.source), "failed")
        with closing(sqlite3.connect(case.db)) as db, db:
            db.execute("UPDATE gui_jobs SET state='stopped', batch_run_id=?, batch_results_json=?",
                       (run, json.dumps([{"input_path": str(case.source), "status": "failed"}])))
        answer, code = call(case.service(), "wait", job_id="job", timeout_seconds=0)
        assert answer.result["job"]["state"] == "stopped"
        answer, code = call(case.service(), "retry", job_id="job", selected_inputs=[case.source.name])
        assert code == 0, answer.json_text()
        assert any("billed again" in warning for warning in answer.warnings) == bool(fallback)
        assert json.loads(case.sql("SELECT spec_json FROM gui_jobs WHERE id!='job'")[0][0])["selected_inputs"] == [
            str(case.source)]
    case.launch.assert_called_once()


def test_detached_discovery_checks_all_paths_before_hash(case, monkeypatch):
    monkeypatch.setattr(core, "load_config", lambda: case.cfg)
    plan = Mock(return_value=SimpleNamespace(index=None, queued=[case.source, case.outside], not_queued=dict))
    monkeypatch.setattr(core, "plan_folder_inputs", plan)
    digest = Mock(side_effect=AssertionError("unexpected input read"))
    monkeypatch.setattr("nyx_ai_translator.reports.manifest.file_sha256", digest)
    with estimate_guard():
        started, code = call(case.service(), "start", input_mode="folder", input_path=str(case.root), provider="free", target_languages=["ar"])
        assert code == 0, started.json_text()
        assert worker.main(["--db", str(case.db), "--job-id", started.result["job"]["id"]]) == 0
    plan.assert_called_once()
    digest.assert_not_called()
    assert "allowed roots" in str(case.sql("SELECT error FROM gui_jobs"))
    with closing(sqlite3.connect(case.root / ".nyx-runs" / "manifest.sqlite3")) as db:
        assert db.execute("SELECT status FROM runs").fetchall() == [("aborted",)]


@pytest.mark.parametrize("status", ["pending", "translating"])
def test_mixed_resume_refused_before_launch_and_before_worker_commit(case, monkeypatch, status):
    monkeypatch.setattr(core, "load_config", lambda: case.cfg)
    run_dir = case.root / "runs"
    with core.BatchManifest(run_dir) as manifest:
        run = manifest.start_run({})
        manifest.seed_jobs(run, [case.source])
        job = dict(input_path=str(case.root), input_mode="folder", run_dir=str(run_dir), resume_run=run, provider="free", target_languages=["ar"])
        with estimate_guard():
            started, code = call(case.service(), "start", **job)
            assert code == 0, started.json_text()
        manifest.seed_jobs(run, [case.outside])
        manifest.connection.execute("UPDATE jobs SET status=? WHERE input_path=?", (status, str(case.outside)))
        manifest.connection.commit()
        def snapshot():
            return [list(manifest.connection.execute("SELECT * FROM " + table)) for table in ("runs", "jobs")]

        before = snapshot()
        records = case.sql()
        translate = core.translate_folder
        with estimate_guard():
            refused, code = call(case.service(), "start", **job)
            assert code == 2 and refused.error.code.value == "path_not_allowed"
            assert worker.main(["--db", str(case.db), "--job-id", started.result["job"]["id"]]) == 2
            with case.service().path_policy.active(), pytest.raises(AgentPathNotAllowedError):
                translate(case.root, "en", "ar", "free", case.cfg, run_dir=run_dir, resume_run=run)
        assert before == snapshot()
        assert case.sql() == records
    case.launch.assert_called_once()


@pytest.mark.parametrize("redirect", ["reports", "bound"])
def test_project_derived_paths_checked_before_launch(case, monkeypatch, redirect):
    project = ProjectStore.create(case.root, "series")
    if redirect == "reports":
        original = Path.resolve
        def resolve(path, *args, **kwargs):
            if path == project.path / "reports":
                return case.tmp_path
            return original(path, *args, **kwargs)
        monkeypatch.setattr(Path, "resolve", resolve)
    else:
        bind = ProjectStore.bind_job_payload
        monkeypatch.setattr(ProjectStore, "bind_job_payload",
                            lambda store, job: {**bind(store, job), "glossary": str(case.outside)})
    with estimate_guard():
        result, code = call(case.service(), "start", input_path=str(case.source), project_path=str(project.path))
        assert code == 2 and result.error.code.value == "path_not_allowed"
    assert not case.db.exists()
    case.launch.assert_not_called()


@pytest.mark.parametrize("explicit", [False, True])
def test_json_translate_mcp_estimate_and_start_use_same_project(case, monkeypatch, explicit):
    pytest.importorskip("mcp")
    project = ProjectStore.create(case.root, "series", defaults=ProjectDefaults(
        provider="ollama", model="project-model", source_language="en", target_languages=("es",), quality="fast"))
    case.cfg["general"].update(default_provider="ollama", full_review=True, review_provider="openrouter", fallback_providers=["openrouter"],
                               glossary_analysis="ai")
    payload = dict(input_path=str(case.source), project_path=str(project.path))
    if explicit:
        payload.update(provider="auto", model="requested", source_language="auto", target_languages=["ar"],
                       quality="balanced")
    specs = []
    configure = GuiJobService._configured_copy
    def capture(spec, cfg):
        specs.append(spec)
        return configure(spec, cfg)

    monkeypatch.setattr(GuiJobService, "_configured_copy", staticmethod(capture))
    output = case.root / "result.srt"
    shutil.copyfile(case.source, output)
    translator = Mock(return_value=output)
    service = case.service(translator=translator)
    server = build_server(lambda: service)
    request = json.dumps({"schema_version": 1, "action": "translate", "payload": payload})
    with estimate_guard():
        code, answer, _, _ = _invoke(["--request", "-"], service=service, stdin_text=request)
        assert code == 0, answer
        for tool in ("nyx_estimate_translation", "nyx_start_translation"):
            _, response = asyncio.run(server.call_tool(tool, {"job": payload}))
            assert not response.get("error"), response
    translator.assert_called_once()
    assert len(specs) == 3  # Translate, estimate and the durable route check at submission.
    specs.append(GuiJobSpec.from_mapping({k: v for k, v in json.loads(
        case.sql("SELECT spec_json FROM gui_jobs")[0][0]).items() if k not in {"_agent_roots", "_route"}}))
    for spec in specs:
        assert (spec.provider, spec.model, spec.source_language, spec.target_languages, spec.quality) == (
            ("auto", "requested", "auto", ("ar",), "balanced") if explicit else
            ("ollama", "project-model", "en", ("es",), "fast"))
        configured = configure(spec, case.cfg)
        assert configured["providers"]["ollama"]["model"] == spec.model
        assert (spec.batch_tokens, spec.qa_mode, spec.context_memory) == (900 if explicit else 1500, "normal", "smart")
        general = configured["general"]
        assert not any(general[k] for k in ("full_review", "review_provider", "fallback_providers"))
        assert general["glossary_analysis"] != "ai"


def test_project_events_cannot_take_target_filename(case):
    project = ProjectStore.create(case.root, "series", defaults=ProjectDefaults(
        provider="ollama", target_languages=("es",)))
    target = core.make_output_path(case.source, "es", ".srt", False)
    with estimate_guard():
        code, result, _, _ = _invoke(["start", "--input", str(case.source), "--project", str(project.path),
                                  "--events-jsonl", str(target)], service=case.service())
    assert code == 2 and "planned job output" in result["error"]["message"] and not target.exists()
    case.launch.assert_not_called()


def test_restricted_failed_status_scrubs_nested_and_embedded_paths(case):
    case.seed()
    with closing(sqlite3.connect(case.db)) as db, db:
        db.execute("UPDATE gui_jobs SET state='failed',error=?,artifacts_json=?,usage_json=?",
                   (f"File unavailable: {case.outside}", json.dumps({"subtitle-ar": str(case.outside)}),
                    json.dumps({"nested": [{"other_path": str(case.outside)}]})))
    with estimate_guard():
        response, _ = call(case.service(), "status", job_id="job")
    assert response.result["job"]["state"] == "failed"
    assert case.outside.name not in response.json_text()


def test_parked_folder_legacy_run_refuses_outside_input_before_submission(case):
    case.seed(case.root, input_mode="folder", provider="agent:codex")
    with core.BatchManifest(case.root / ".nyx-runs") as manifest:
        run = manifest.start_run({})
        manifest.seed_jobs(run, [case.source, case.outside])
    with closing(sqlite3.connect(case.db)) as db, db:
        db.execute("UPDATE gui_jobs SET state='waiting-agent',events_json=?",
                   (json.dumps([{"message": f"run-id: {run}; manifest: legacy"}]),))
    pending = batch(case)
    with estimate_guard():
        answer, code = call(case.service(), "submit-agent-batch", job_id="job", batch_id=pending.batch_id,
                            translations={key: text for key, text in pending.units})
    assert code == 2 and answer.error.code.value == "path_not_allowed"
    with AgentTranslationExchange(case.exchange) as exchange:
        assert exchange.next_batch("job").batch_id == pending.batch_id
    case.launch.assert_not_called()


def test_redirected_folder_entry_refused_before_manifest(case, monkeypatch):
    resolve = Path.resolve
    def redirected(path, *args, **kwargs):
        return case.outside if path == case.source else resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", redirected)
    translate = core.translate_folder
    with estimate_guard(), case.service().path_policy.active(), pytest.raises(AgentPathNotAllowedError):
        translate(case.root, "en", "ar", "free", case.cfg)
    assert not (case.root / ".nyx-runs").exists()


def test_restricted_exchange_expires_other_dialogue_only_after_authorization(case):
    case.seed(provider="agent:codex")
    pending = batch(case)
    batch(case, "expired")
    with AgentTranslationExchange(case.exchange) as exchange:
        exchange.cancel_registered_job("expired")
    with closing(sqlite3.connect(case.exchange)) as db, db:
        db.execute("UPDATE agent_translation_batches SET updated_at=1")
        db.execute("UPDATE agent_translation_jobs SET updated_at=1")
        db.commit()
        with _offline_guard(deny_dispatch=False):
            denied, code = call(case.service(), "agent-batch", job_id="expired")
            assert code == 2 and denied.error.code.value == "path_not_allowed"
            assert db.execute("SELECT count(*) FROM agent_translation_batches").fetchone() == (2,)
            answer, code = call(case.service(), "agent-batch", job_id="job")
            assert code == 0 and pending.batch_id in answer.json_text()
        assert db.execute("SELECT job_id FROM agent_translation_batches").fetchall() == [("job",)]
        assert db.execute("SELECT job_id FROM agent_translation_jobs").fetchall() == [("job",)]


def test_restricted_history_expires_and_bounds_terminal_jobs_after_authorization(case):
    case.seed()
    with closing(sqlite3.connect(case.db)) as db, db:
        db.executemany(
            "INSERT INTO gui_jobs(id,spec_json,state,message,error,usage_json,artifacts_json,events_json,"
            "created_at,updated_at) SELECT ?,spec_json,'completed',message,error,usage_json,artifacts_json,"
            "events_json,created_at,updated_at FROM gui_jobs WHERE id='job'",
            [(str(i),) for i in range(DEFAULT_MAX_TERMINAL_JOBS + 2)])
        db.execute("UPDATE gui_jobs SET updated_at=1 WHERE id IN ('job','0')")
    with estimate_guard():
        denied, code = call(case.service((case.outside,)), "status", job_id="job")
        assert code == 2 and denied.error.code.value == "path_not_allowed"
        assert case.sql("SELECT count(*) FROM gui_jobs") == [(DEFAULT_MAX_TERMINAL_JOBS + 3,)]
        answer, code = call(case.service(), "status", job_id="job")
        assert code == 0 and answer.result["job"]["state"] == "queued"
    assert case.sql("SELECT id FROM gui_jobs WHERE updated_at=1") == [("job",)]
    assert case.sql("SELECT count(*) FROM gui_jobs WHERE state='completed'") == [(DEFAULT_MAX_TERMINAL_JOBS,)]


def test_restricted_recursive_scan_skips_unreadable_subfolder(case, monkeypatch):
    blocked = case.root / "blocked"
    blocked.mkdir()
    scandir = os.scandir

    def deny_one(path):
        if path == blocked:
            raise PermissionError("Access denied")
        return scandir(path)

    monkeypatch.setattr(os, "scandir", deny_one)
    with estimate_guard(), case.service().path_policy.active():
        index = core.FolderIndex(case.root, recursive=True)
        assert index.files_in(blocked) == []
        assert index.files_in(case.root) == [case.source]


def test_restricted_diagnostics_retain_reason_and_authorized_path(case, monkeypatch):
    scrub = case.service().path_policy.scrub_public_paths
    reason = "Failed to read: "
    allowed = reason + str(case.source)
    assert scrub({"error": allowed})["error"] == allowed
    monkeypatch.setattr(Path, "resolve", Mock(side_effect=AssertionError("unexpected path lookup")))
    for detail in (str(case.outside), f"{case.source} and {case.outside}"):
        message = scrub({"message": reason + detail})["message"]
        assert reason in message and case.outside.name not in message
