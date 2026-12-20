"""Phase 31 Gate 0A. Exercise public entry points and previously persisted intent."""

from contextlib import contextmanager
import json
import platform
import shutil
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from nyx_ai_translator import cli, core, diagnostics
from nyx_ai_translator.agent.contracts import AgentAction, AgentRequest
from nyx_ai_translator.agent.jobs import AgentJobManager
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec, JobState
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.models import BatchResult
from phase31_support import FIXTURES, cue_signature, estimate_guard, inventory, source_hash


@pytest.fixture
def source(tmp_path, monkeypatch):
    # Resolve the OS version before the guard. Python may run "ver" on Windows.
    platform.system()
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "settings")
    monkeypatch.setattr(core, "load_config", core.default_config)
    folder = tmp_path / "inputs"
    folder.mkdir()
    path = folder / "ten.en.srt"
    shutil.copyfile(FIXTURES / "ten.srt", path)
    before = source_hash(path), cue_signature(path)
    try:
        yield path
    finally:
        diagnostics.close_diagnostics()
        assert (source_hash(path), cue_signature(path)) == before


@contextmanager
def offline(monkeypatch):
    # Default translator arguments can be bound before monkeypatching. Inject
    # the same sentinel explicitly into services and check it even after errors.
    translator = Mock(side_effect=AssertionError("unexpected translator"))
    readiness = Mock(side_effect=AssertionError("unexpected provider readiness"))
    monkeypatch.setattr(core, "provider_setup_status", readiness)
    with estimate_guard() as guard:
        yield guard, translator
    translator.assert_not_called()
    readiness.assert_not_called()


@pytest.mark.parametrize("options", [
    [], ["--subtitle", ""], ["--video", " "], ["--folder", "inputs", "--to", "ar"],
    ["--subtitle", "inputs"], ["--subtitle", "one.srt", "--video", "two.mkv"],
    ["--subtitle", "one.srt", "--folder", "inputs"], ["--subtitle", "a.srt", "--subtitle=b.srt"],
    ["--video", "a.mkv", "--video", "b.mkv"],
])
def test_cli_invalid_selector_never_reaches_setup_or_menu(tmp_path, monkeypatch, capsys, options):
    (tmp_path / "inputs").mkdir()
    monkeypatch.chdir(tmp_path)
    before = inventory(tmp_path)
    with estimate_guard():
        monkeypatch.setattr(core, "load_config", lambda: pytest.fail("loaded configuration"))
        monkeypatch.setattr(core, "interactive", lambda *_: pytest.fail("opened menu"))
        with pytest.raises(SystemExit) as error:
            cli.main(["--estimate-only", *options])
    assert error.value.code == 2
    assert "--estimate-only" in capsys.readouterr().err
    assert inventory(tmp_path) == before


@pytest.mark.parametrize("action", [
    ["--provider-health"], ["--provider-self-test", "--yes"], ["--list-models"],
    ["--provider-capabilities"], ["--diagnostics"], ["--export-support-bundle", "support.zip"],
    ["--check"], ["--install-deps", "--yes"], ["--install-optional-deps"], ["setup"],
    ["--review-ui", "out.srt", "--review-source", "in.srt"], ["--resume-run", "old"],
])
def test_cli_rejects_conflicting_actions_before_configuration(source, monkeypatch, capsys, action):
    with estimate_guard():
        monkeypatch.setattr(core, "load_config", lambda: pytest.fail("loaded configuration"))
        with pytest.raises(SystemExit) as error:
            cli.main([*action, "--subtitle", str(source), "--estimate-only"])
    assert error.value.code == 2
    assert "--estimate-only" in capsys.readouterr().err


@pytest.mark.parametrize("provider", [
    "openrouter", "ollama", "local:ollama", "local:argos", "local:libretranslate", "local:openai-compatible",
])
def test_cli_external_estimate_never_dispatches(source, monkeypatch, capsys, provider):
    before = inventory(source.parent)
    with offline(monkeypatch):
        code = cli.main(["--estimate-only", "--subtitle", str(source), "--provider", provider, "--to", "ar"])
    assert code == 0
    output = capsys.readouterr().out
    assert output.startswith("estimate: ")
    assert json.loads(output.removeprefix("estimate: "))["units"] == 10
    assert inventory(source.parent) == before


def test_cli_failed_estimate_stops_and_redacts(source, monkeypatch, capsys):
    cfg = core.default_config()
    canary = "fictional estimate credential"
    cfg["providers"]["openrouter"]["api_key"] = canary
    monkeypatch.setattr(core, "load_config", lambda: cfg)
    monkeypatch.setattr(core, "estimate_file", Mock(side_effect=ValueError(canary)))
    with offline(monkeypatch):
        code = cli.main(["--subtitle", str(source), "--estimate-only", "--to", "ar"])
    output = capsys.readouterr()
    assert code == 1 and "Estimate failed" in output.err
    assert canary not in output.err + output.out


def test_cli_estimate_cost_still_translates_once(source, monkeypatch, capsys):
    calls = []
    estimate = core.estimate_file

    def inspect(*args, **kwargs):
        calls.append("estimate")
        return estimate(*args, **kwargs)

    def translate(path, *args, **kwargs):
        calls.append("translate")
        assert path == source
        return source.with_suffix(".ar.srt")

    with estimate_guard(), monkeypatch.context() as patch:
        patch.setattr(core, "estimate_file", inspect)
        patch.setattr(core, "translate_input_file", translate)
        assert cli.main(["--subtitle", str(source), "--estimate-cost", "--to", "ar"]) == 0
    assert calls == ["estimate", "translate"]
    assert "estimate: " in capsys.readouterr().out


def test_gui_rejects_folder_submission_but_preserves_preview(source, tmp_path, monkeypatch):
    before = inventory(source.parent)
    payload = {
        "input_path": str(source.parent), "input_mode": "folder", "estimate_only": True,
        "provider": "agent:codex", "artifact_directory": str(tmp_path / "reports"),
    }
    with offline(monkeypatch) as (_, translator):
        app = create_app(config_loader=core.default_config, translator=translator, folder_translator=translator)
        jobs = app.state.nyx_runtime.jobs
        enqueue = Mock(side_effect=AssertionError("unexpected worker"))
        monkeypatch.setattr(jobs._executor, "submit", enqueue)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            assert client.get("/").status_code == 200
            refused = client.post("/api/jobs", json=payload)
            assert refused.status_code == 400
            assert "folder estimate cannot start a translation job" in refused.json()["error"]
            assert jobs.list() == []
            enqueue.assert_not_called()
            preview = client.post("/api/estimate", json=payload)
            assert preview.status_code == 200
            data = preview.json()
            assert data["status"] == "estimated" and data["files"] == 1 and data["cues"] == 10
            assert jobs.list() == []
    assert not (tmp_path / "reports").exists()
    assert not (core.config_dir() / "agent-assisted.sqlite3").exists()
    assert inventory(source.parent) == before


@pytest.mark.parametrize(("mode", "name"), [
    ("folder", None), ("auto", None), ("video", "clip.mkv"), ("auto", "clip.mkv"),
    ("subtitle", "image.sup"), ("auto", "image.sup"), ("video", "ten.en.srt"),
    ("subtitle", "missing.srt"),
])
def test_durable_refusal_precedes_reservation_and_artifacts(source, tmp_path, monkeypatch, mode, name):
    path = source.parent / name if name else source.parent
    if path.suffix in {".sup", ".mkv"}:
        path.touch()
    payload = {
        "input_path": str(path), "input_mode": mode, "provider": "agent:claude",
        "estimate_only": True, "artifact_directory": str(tmp_path / "reports"),
    }
    before = inventory(source.parent)
    launch = Mock(side_effect=AssertionError("unexpected worker"))
    reserve = Mock(side_effect=AssertionError("unexpected reservation"))
    with offline(monkeypatch) as (_, translator), AgentJobManager(
        db_path=tmp_path / "jobs.db", config_loader=core.default_config, translator=translator,
        folder_translator=translator, worker_launcher=launch,
    ) as manager:
        monkeypatch.setattr(manager, "_reserve", reserve)
        with pytest.raises(ValueError, match="folder estimate|external text subtitle"):
            manager.start(payload, idempotency_key="gate0a")
        with pytest.raises(ValueError, match="folder estimate|external text subtitle"):
            manager._jobs.submit(GuiJobSpec.from_mapping(payload))
        reserve.assert_not_called()
        launch.assert_not_called()
        assert manager._jobs.list() == []
        assert not manager.agent_exchange_db_path.exists()
        assert manager._db.execute("SELECT COUNT(*) FROM agent_idempotency").fetchone() == (0,)
    assert not (tmp_path / "reports").exists()
    assert inventory(source.parent) == before


def test_agent_start_refuses_folder_estimate_through_public_service(source, tmp_path, monkeypatch):
    launch = Mock(side_effect=AssertionError("unexpected worker"))
    with offline(monkeypatch) as (_, translator):
        service = AgentService(
            config_loader=core.default_config,
            job_manager_factory=lambda: AgentJobManager(
                db_path=tmp_path / "jobs.db", config_loader=core.default_config,
                translator=translator, folder_translator=translator, worker_launcher=launch,
            ),
        )
        result, code = service.execute(AgentRequest(AgentAction.START, {
            "input_mode": "folder", "input_path": str(source.parent), "estimate_only": True,
            "artifact_directory": str(tmp_path / "reports"), "provider": "agent:codex",
        }, idempotency_key="refused-estimate"))
        assert code == 2 and result.error.code.value == "invalid_input"
        assert "folder estimate" in result.error.message
        launch.assert_not_called()
    assert not (tmp_path / "reports").exists()


def test_persisted_folder_estimate_cannot_translate_or_retry(source, tmp_path, monkeypatch):
    before = inventory(source.parent)
    with offline(monkeypatch) as (guard, translator):
        jobs = guard.manage_jobs(GuiJobService(
            core.default_config, translator, folder_translator=translator, db_path=tmp_path / "jobs.db",
        ))
        # Recreate a row written by the previous version, bypassing new submission checks.
        job = jobs.submit(GuiJobSpec(input_path=str(source), estimate_only=True), enqueue=False)
        legacy = dict(job.spec.as_dict(), input_mode="folder", input_path=str(source.parent),
                      provider="agent:codex", artifact_directory=str(tmp_path / "reports"))
        jobs._db.execute("UPDATE gui_jobs SET spec_json=? WHERE id=?", (json.dumps(legacy), job.id))
        jobs._db.commit()
        folder = Mock(side_effect=AssertionError("unexpected folder dispatch"))
        monkeypatch.setattr(jobs, "_run_folder", folder)
        failed = jobs.run_pending(job.id)
        assert failed.state == JobState.FAILED
        assert "folder estimate cannot start a translation job" in failed.error
        folder.assert_not_called()
        with pytest.raises(ValueError, match="folder estimate"):
            jobs.retry(job.id)
        assert len(jobs.list()) == 1
    assert not (tmp_path / "reports").exists()
    assert not (core.config_dir() / "agent-assisted.sqlite3").exists()
    assert inventory(source.parent) == before


@pytest.mark.parametrize("provider", ["agent:codex", "openrouter", "local:argos"])
def test_agent_translate_refuses_estimate_and_dedicated_action_succeeds(source, monkeypatch, provider):
    payload = {"input_path": str(source), "provider": provider, "estimate_only": True}
    with offline(monkeypatch) as (_, translator):
        service = AgentService(config_loader=core.default_config, translator=translator)
        refused, code = service.execute(AgentRequest(AgentAction.TRANSLATE, payload))
        assert code == 2 and refused.error.code.value == "invalid_input"
        assert "estimate action" in refused.error.message
        result, code = service.execute(AgentRequest(AgentAction.ESTIMATE, payload))
        assert code == 0 and result.result["units"] == 10
        assert result.usage["provider_requests"] == 0


def test_durable_text_estimate_never_uses_connected_agent(source, tmp_path, monkeypatch):
    launch = Mock(return_value=None)
    with offline(monkeypatch) as (_, translator), AgentJobManager(
        db_path=tmp_path / "jobs.db", config_loader=core.default_config, translator=translator,
        folder_translator=translator, worker_launcher=launch,
    ) as manager:
        job, reused = manager.start({
            "input_path": str(source), "provider": "agent:codex", "estimate_only": True,
            "artifact_directory": str(tmp_path / "reports"),
        }, idempotency_key="gate0a-text")
        assert not reused and job.spec.input_mode == "subtitle"
        assert manager.wake_agent_assisted(job.id) is False
        result = manager._jobs.run_pending(job.id)
        launch.assert_called_once_with(manager.db_path, job.id)
        assert result.state == JobState.COMPLETED and result.output_path is None
        assert result.usage["estimate"]["units"] == 10
        assert result.report_path.parent == tmp_path / "reports"
        assert json.loads(result.report_path.read_text(encoding="utf-8"))["units"] == 10
        assert not manager.agent_exchange_db_path.exists()


def test_ordinary_folder_job_reaches_injected_translator(source):
    output = source.with_suffix(".ar.srt")
    translate = Mock(return_value=[BatchResult(source, "completed", output)])
    with estimate_guard() as guard:
        jobs = guard.manage_jobs(GuiJobService(core.default_config, folder_translator=translate))
        job = jobs.submit(GuiJobSpec(input_mode="folder", input_path=str(source.parent)), enqueue=False)
        assert jobs.run_pending(job.id).state == JobState.COMPLETED
        translate.assert_called_once()
        assert translate.call_args.args[0] == source.parent
