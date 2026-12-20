"""Offline publication receipts and explicit save-only recovery."""
import json
from pathlib import Path
import platform

import jsonschema
import pytest

from nyx_ai_translator import cli, core, credentials
from nyx_ai_translator.agent import AGENT_RESULT_SCHEMA, AgentRequest, load_agent_schema, service
from nyx_ai_translator.storage import publication, recovery
from phase31_support import estimate_guard, record_provider_requests


@pytest.fixture
def episode(tmp_path, monkeypatch):
    source = tmp_path / "episode.en.srt"
    source.write_text("".join(
        f"{i}\n00:00:{2*i:02},000 --> 00:00:{2*i+1:02},000\nDialogue {i}\n\n" for i in range(1, 11)
    ), encoding="utf-8")
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "profile")
    return source


@pytest.fixture
def translation(monkeypatch):
    cfg = core.default_config()
    cfg["general"].update(default_quality="fast", add_translator_note=False, episode_workers=1)
    cfg["providers"]["openrouter"].update(enabled=True, model="test/model", api_key="synthetic-auth")
    metrics = {"prompt_tokens": 13, "completion_tokens": 8, "total_tokens": 21, "cached_tokens": 4}

    def translate(units, *args, usage, **kwargs):
        assert len(units) == 10
        usage.record_retry(core.ProviderError("rate-limit", "synthetic-auth"), 0.25)
        usage.record("openrouter", "test/model", 0.75, {"usage": metrics})
        return {unit.id: "حوار " + unit.text.split()[-1] for unit in units}

    monkeypatch.setattr(core, "load_config", lambda: cfg)
    monkeypatch.setattr(core, "configure_diagnostics", lambda *a, **kw: None)
    monkeypatch.setattr(core, "translate_units", translate)
    platform.system()  # Warm the OS name before blocking subprocesses.
    with record_provider_requests(None) as requests:
        yield cfg, metrics
        assert not requests


def block_save(event, path):
    if event == "before_publish" and path.name == "episode.ar.srt":
        raise PermissionError("synthetic-auth Dialogue 10")


def receipt(lines):
    row, = [line.removeprefix("usage: ") for line in lines if line.startswith("usage: ")]
    assert "Dialogue" not in row and "حوار" not in row and "synthetic-auth" not in row
    return json.loads(row)


@pytest.mark.parametrize("cost", [None, 0.0, 0.125])
def test_failed_cli_preserves_one_receipt(episode, translation, monkeypatch, capsys, cost):
    cfg, metrics = translation
    if cost is not None:
        metrics["cost"] = cost
    cfg["general"]["full_review"] = True
    monkeypatch.setattr(core, "run_full_review", lambda *a, **kw: pytest.fail("review after save failure"))
    monkeypatch.setattr(publication, "_hook", block_save)
    assert cli.main(["--subtitle", str(episode), "--from", "en", "--to", "ar", "--provider", "openrouter"]) == 1
    log = capsys.readouterr()
    assert not log.out and "--save-recovered" in log.err and "synthetic-auth" not in log.err
    row = receipt(log.err.splitlines())
    assert row["reason"] == "publication-failed" and row["completed_cues"] == 10
    assert row["validation_passed"] and not row["source_verified"]
    assert row["provider"] == "openrouter" and row["model"] == "test/model"
    assert row["request_count"] == row["retry_count"] == 1 and row["network_attempt_count"] == 2
    assert row["cost"] == cost
    assert all(row[key] == value for key, value in metrics.items())
    assert (core.config_dir() / "recovery" / (row["recovery_operation"] + ".json")).is_file()


@pytest.mark.parametrize("surface", ["cli", "agent"])
def test_uncertain_recovery_receipt_never_authorizes_damaged_bytes(episode, translation, monkeypatch, capsys, surface):
    cfg, _ = translation
    retained = []
    retain = recovery._retain

    def uncertain(stage, name, data):
        retained.append(retain(stage, name, data))
        raise OSError("synthetic-auth private verification error")

    monkeypatch.setattr(publication, "_hook", block_save)
    monkeypatch.setattr(recovery, "_retain", uncertain)
    if surface == "cli":
        assert cli.main(["--subtitle", str(episode), "--from", "en", "--to", "ar", "--provider", "openrouter"]) == 1
        message = capsys.readouterr().err
        assert "--list-recovery" in message and "--save-recovered" in message
        usage = failure = receipt(message.splitlines())
    else:
        monkeypatch.setattr(service, "record_exception", lambda *a, **kw: ("test-support-id", ""))
        client = service.AgentService(config_loader=lambda: cfg, allowed_roots=[episode.parent])
        response, code = client.execute(AgentRequest("translate", {
            "input_path": str(episode), "provider": "openrouter", "source_language": "en",
            "target_languages": ["ar"], "quality": "fast",
        }))
        jsonschema.validate(json.loads(response.json_text()), load_agent_schema(AGENT_RESULT_SCHEMA))
        assert code == 5 and response.status == "failed" and response.error.code == "translation_failed"
        assert not response.artifacts and response.error.details["support_id"] == "test-support-id"
        assert not any(text in response.json_text() for text in ("Dialogue", "synthetic-auth", ".recovery", "episode.en"))
        message = response.error.message
        usage, failure = response.usage, response.error.details["publication_failure"]
    assert "could not verify" in message and "synthetic-auth" not in message
    assert failure["reason"] == "publication-failed" and failure["completed_cues"] == 10
    assert usage["request_count"] == 1 and usage["network_attempt_count"] == 2
    operation = failure["recovery_operation"]
    assert len(retained) == 2 and recovery.list_completed(episode, core.config_dir)[0]["operation"] == operation
    for path in retained:
        if surface == "cli":
            path.unlink()
        else:
            path.write_bytes(b"x" * path.stat().st_size)
    assert not recovery.list_completed(episode, core.config_dir)
    output = episode.with_name("copy.srt")
    with pytest.raises(ValueError, match="manually"):
        recovery.save_copy(episode, operation, output, core.config_dir)
    assert not output.exists()


def test_failed_progress_does_not_replace_save_error(episode, translation, monkeypatch):
    cfg, _ = translation
    monkeypatch.setattr(publication, "_hook", block_save)
    trace = {}

    def progress(message):
        if message.startswith("usage: "):
            raise BrokenPipeError()

    with pytest.raises(PermissionError) as exc:
        core.translate_subtitle_file(episode, "en", "ar", "openrouter", cfg, progress=progress, trace=trace)
    assert trace["publication_failure"]["recovery_operation"] == exc.value.recovery_operation


@pytest.fixture
def failed_validation(monkeypatch):
    finalize = core.finalize_output

    def invalidate(doc, output, intended, language, general, trace, result, **kwargs):
        text = finalize(doc, output, intended, language, general, trace, result, **kwargs)
        result.ok = False
        result.errors.append("synthetic QA failure")
        return text

    monkeypatch.setattr(core, "finalize_output", invalidate)


def test_failed_validation_is_not_a_completed_save(episode, translation, failed_validation):
    cfg, _ = translation
    trace, lines = {}, []
    with pytest.raises(publication.ValidationFailure):
        core.translate_subtitle_file(episode, "en", "ar", "openrouter", cfg, trace=trace, progress=lines.append)
    row = receipt(lines)
    assert row["request_count"] == 1 and "recovery_operation" not in row and "publication_failure" not in trace


@pytest.mark.parametrize("surface", ["cli", "agent"])
def test_failed_validation_and_blocked_save_keep_usage(episode, translation, failed_validation,
                                                       monkeypatch, capsys, surface):
    cfg, metrics = translation
    metrics["cost"] = 0.125
    blocked = []

    def deny(event, path):
        if event == "before_publish" and path.name == "episode.ar.failed.srt":
            blocked.append(path)
            raise PermissionError("synthetic-auth Dialogue 10")

    monkeypatch.setattr(publication, "_hook", deny)
    if surface == "cli":
        assert cli.main(["--subtitle", str(episode), "--from", "en", "--to", "ar", "--provider", "openrouter"]) == 1
        log = capsys.readouterr()
        assert len(blocked) == 1 and "--save-recovered" not in log.err
        usage = failure = receipt(log.err.splitlines())
    else:
        client = service.AgentService(config_loader=lambda: cfg, allowed_roots=[episode.parent])
        response, code = client.execute(AgentRequest("translate", {
            "input_path": str(episode), "provider": "openrouter", "source_language": "en",
            "target_languages": ["ar"], "quality": "fast",
        }))
        assert len(blocked) == 1 and code == 5 and response.status == "failed"
        assert response.usage.get("request_count") == 1
        assert "passed validation" not in response.error.message and not response.artifacts
        usage, failure = response.usage, response.error.details["publication_failure"]
    assert usage["request_count"] == usage["retry_count"] == 1
    assert usage["total_tokens"] == 21 and usage["cost"] == 0.125
    assert failure["reason"] == "validation-failed"
    assert failure["validation_passed"] is False and failure["source_verified"] is False
    assert "recovery_operation" not in failure and "completed_cues" not in failure
    assert not recovery.list_completed(episode, core.config_dir)


def test_success_receipt_includes_late_review_once(episode, translation, monkeypatch):
    cfg, metrics = translation
    metrics["cost"] = 0.125
    cfg["general"]["full_review"] = True
    lines, usage = [], core.ProviderUsage()

    def review(source, output, *args, provider_usage, **kwargs):
        assert output.exists() and provider_usage is usage
        provider_usage.record("openrouter", "test/reviewer", 0.1, {"usage": {"cost": 0.25, "total_tokens": 9}})
        return {}

    monkeypatch.setattr(core, "run_full_review", review)
    core.translate_subtitle_file(episode, "en", "ar", "openrouter", cfg, progress=lines.append, usage=usage)
    row = receipt(lines)
    assert row == usage.as_dict()
    assert (row["request_count"], row["total_tokens"], row["cost"]) == (2, 30, 0.375)


def test_partial_folder_keeps_separate_receipts(episode, translation, monkeypatch):
    cfg, metrics = translation
    metrics["cost"] = 0.125
    monkeypatch.setattr(publication, "_hook", block_save)
    other = episode.with_name("other.en.srt")
    other.write_bytes(episode.read_bytes())
    report = episode.parent / "batch.json"
    core.translate_folder(episode.parent, "en", "ar", "openrouter", cfg,
                          report_json=report, include_paths=[episode, other])
    failed, saved = json.loads(report.read_bytes())["jobs"]
    assert failed["status"] == "failed" and saved["status"].startswith("completed")
    assert failed["trace"]["publication_failure"]["completed_cues"] == 10
    assert "publication_failure" not in saved["trace"]
    for job in (failed, saved):
        usage = job["trace"]["usage"]
        assert (usage["request_count"], usage["retry_count"], usage["cost"], usage["total_tokens"]) == (1, 1, 0.125, 21)


@pytest.mark.parametrize("targets", [["ar"], ["fr", "ar", "es"], ["fr"]])
def test_agent_counts_only_attempted_targets(episode, translation, monkeypatch, targets):
    cfg, metrics = translation
    metrics["cost"] = 0.125
    observed = {}

    def translate(path, source, target, provider, config, *, usage, **options):
        if target == "fr":
            usage.record(provider, "test/model", 0.1, {"usage": {"total_tokens": 9, "cost": 0.25}})
            return publication.artifact("translated-output", path.with_name("copy.fr.srt"), path.read_bytes())
        assert target == "ar"
        return core.translate_input_file(path, source, target, provider, config, usage=usage, **options)

    def record(component, event, *args, **fields):
        observed[event] = fields
        return "synthetic-id", ""

    monkeypatch.setattr(service, "record_event", record)
    monkeypatch.setattr(service, "record_exception", record)
    monkeypatch.setattr(publication, "_hook", block_save)
    client = service.AgentService(config_loader=lambda: cfg, translator=translate, allowed_roots=[episode.parent])
    response, code = client.execute(AgentRequest("translate", {
        "input_path": str(episode), "provider": "openrouter", "source_language": "en",
        "target_languages": targets, "quality": "fast",
    }))
    jsonschema.validate(json.loads(response.json_text()), load_agent_schema(AGENT_RESULT_SCHEMA))
    if targets == ["fr"]:
        assert code == 0 and observed["agent.action.completed"]["request_count"] == 1
        return
    assert code == 5 and response.status == "failed" and response.error.code == "translation_failed"
    assert response.result is None and not response.artifacts
    assert not any(text in response.json_text() for text in ("Dialogue", "synthetic-auth", ".recovery", "episode.en"))
    failure = response.error.details["publication_failure"]
    assert failure["target"] == "ar" and failure["completed_cues"] == 10
    assert failure["recovery_operation"] and not failure["source_verified"]
    usage = response.usage
    assert usage["request_count"] == observed["agent.action.failed"]["request_count"] == (2 if "fr" in targets else 1)
    assert usage["retry_count"] == 1
    assert (usage["total_tokens"], usage["cost"]) == ((30, 0.375) if "fr" in targets else (21, 0.125))


@pytest.mark.parametrize("attributes", [{}, {"validation_passed": True}, {"source_verified": False}])
def test_agent_unrelated_error_has_no_save_receipt(episode, attributes):
    def translate(*args, usage, trace, **options):
        usage.record("free", None, 0)
        trace["publication_failure"] = {"completed_cues": 10}
        error = OSError("Translation publication failed")
        error.__dict__.update(attributes)
        raise error

    client = service.AgentService(config_loader=core.default_config, translator=translate)
    response, code = client.execute(AgentRequest("translate", {
        "input_path": str(episode), "provider": "free", "target_languages": ["fr"],
    }))
    assert code == 5 and not response.usage and "publication_failure" not in response.error.details


@pytest.fixture
def save_only(monkeypatch, capsys):
    def denied(*args, **kwargs):
        pytest.fail("save-only action touched configuration, credentials or diagnostics")

    monkeypatch.setattr(core, "load_config", denied)
    monkeypatch.setattr(core, "configure_diagnostics", denied)
    monkeypatch.setattr(credentials, "default_store", denied)
    monkeypatch.setattr(credentials, "hydrate_credentials", denied)

    def invoke(*args, code=0):
        with estimate_guard():
            assert cli.main(list(map(str, args))) == code
        log = capsys.readouterr()
        assert not log.err and "synthetic-auth" not in log.out and "Dialogue" not in log.out
        row = json.loads(log.out)
        assert row["source_verified"] is False and row["request_count"] == 0
        return row

    return invoke


def test_verified_copy_with_collision_and_retry(episode, save_only):
    data = episode.read_text(encoding="utf-8").replace("Dialogue", "Bonjour").encode("utf-8-sig")
    with pytest.raises(PermissionError) as exc:
        with recovery.completed(episode, "fr", ".srt", data, {}, core.config_dir):
            raise PermissionError()
    listing = save_only("--list-recovery", episode)
    row, = listing["candidates"]
    assert row["operation"] == exc.value.recovery_operation and not row["source_verified"]
    assert row["expected_size"] == len(data) and str(episode.parent) not in str(listing)
    output = episode.with_name("copy.srt")
    output.write_bytes(b"keep")
    args = [f"--save-recovered={episode}", "--operation", row["operation"], "--output", output]
    first = save_only(*args)
    assert first["created"] and Path(first["output"]).read_bytes() == data
    assert output.read_bytes() == b"keep"
    again = save_only(*args)
    assert not again["created"] and again["output"] == first["output"] and again["status"] == "already-saved"
    assert save_only("--list-recovery", episode) == listing


def test_no_match_and_unsafe_errors_stay_local(episode, save_only, monkeypatch):
    listing = save_only("--list-recovery", episode)
    assert listing["candidates"] == [] and "manually" in listing["guidance"]
    args = ["--save-recovered", episode, "--operation", "a" * 32, "--output", episode.with_name("copy.srt")]
    assert "manually" in save_only(*args, code=1)["guidance"]

    def fail(*args):
        raise PermissionError("synthetic-auth Dialogue 10")

    monkeypatch.setattr(recovery, "save_copy", fail)
    assert save_only(*args, code=1)["status"] == "recovery-unavailable"


@pytest.mark.parametrize("args", [
    ["--list-recovery"], ["--save-recovered", "x"], ["--operation", "synthetic-auth"],
    ["--output", "x", "--subtitle", "y", "--to", "ar"],
    ["--save-recovered", "x", "--operation", "a", "--output", "y", "--overwrite"],
    ["--list-recovery", "x", "--list-recovery", "y"],
    ["--list-recovery", "x", "--save-recovered", "x", "--operation", "a", "--output", "y"],
    ["--provider-self-test", "--yes", "--list-recovery=x"],
])
def test_recovery_rejects_conflicting_or_incomplete_actions(save_only, args):
    assert save_only(*args, code=2)["status"] == "invalid-arguments"
