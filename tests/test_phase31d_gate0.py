"""Phase 31d Gate 0. Local ten-cue jobs with injected replies and disposable history."""
import asyncio
from contextlib import closing, nullcontext
import json
import socket
import sqlite3
from unittest.mock import Mock

import pytest

from nyx_ai_translator import core, credentials
from nyx_ai_translator.agent.contracts import AgentRequest
from nyx_ai_translator.agent.exchange import AgentTranslationExchange
from nyx_ai_translator.agent.jobs import AgentJobManager
from nyx_ai_translator.agent.mcp_server import build_server
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui.contracts import GuiJobSpec, JobState
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.models import ProviderError, TranslationUnit
from nyx_ai_translator.providers import discovery, protocol
from nyx_ai_translator.storage import publication
from phase31b_gate5_support import root as root, sample
from test_phase10_agent_cli import _invoke
from test_phase14_gate1_credentials import FakeStore


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(core, "load_config", core.default_config)
    monkeypatch.setattr(credentials, "default_store", FakeStore)
    monkeypatch.setattr(credentials, "_SESSION_CREDENTIALS", {})
    monkeypatch.setattr(core, "json_http", lambda *a, **kw: pytest.fail("unexpected HTTP"))
    connect = socket.socket.connect

    def local_only(sock, address):
        # Windows asyncio uses a local socket pair to wake the event loop.
        if not isinstance(address, tuple) or address[0] not in {"127.0.0.1", "::1"}:
            pytest.fail("unexpected connection")
        return connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", local_only)


@pytest.mark.parametrize("origin", ["external", "embedded", "ocr"])
def test_receipt_only_discloses_applicable_ocr(tmp_path, monkeypatch, origin):
    text = sample(tmp_path)
    source = text if origin == "external" else tmp_path / "video.mkv"
    if source != text:
        source.touch()
    prepared = core.PreparedEstimateInput(text, origin, "auto")
    monkeypatch.setattr(core, "prepare_estimate_input", lambda *a, **kw: nullcontext(prepared))
    service = AgentService(config_loader=core.default_config)
    response, code = service.execute(AgentRequest("estimate", dict(
        input_path=str(source), source_language="en", provider="free",
        ocr=dict(enabled=True, language="en", allow_download=True))))
    assert code == 0, response.error
    receipt = response.result["privacy_receipt"]
    if origin == "ocr":
        assert receipt["ocr_download_authorized"] is True
    else:
        assert "ocr_download_authorized" not in receipt


@pytest.mark.parametrize("durable", [False, True])
def test_target_state_does_not_leak(root, durable):
    seen = []

    def translate(path, source, target, provider, cfg, *, usage, **kwargs):
        seen.append((list(usage.unresolved_cue_ids), cfg["_runtime"].get("fallback_events")))
        usage.record(provider, None, 0)
        if target == "ar":
            usage.unresolved_cue_ids.append("1")
            cfg["_runtime"]["fallback_events"] = ["first"]
        return publication.artifact("translated-output", path.with_suffix(f".{target}.srt"), path.read_bytes())

    payload = dict(input_path=str(sample(root)), provider="free", target_languages=["ar", "fr"])
    if durable:
        jobs = GuiJobService(core.default_config, translator=translate, db_path=root / "jobs.db")
        try:
            job = jobs.run_pending(jobs.submit(GuiJobSpec.from_mapping(payload), enqueue=False).id)
            assert job.state == JobState.COMPLETED
            totals = job.usage
        finally:
            jobs.shutdown()
    else:
        service = AgentService(config_loader=core.default_config, translator=translate)
        response, code = service.execute(AgentRequest("translate", payload))
        assert code == 0, response.error
        totals = response.usage
    assert totals["request_count"] == 2
    assert seen == [([], None), ([], None)]


COMPARISON = {"estimate_basis": "fixed-rule", "estimated": {"requests": 1}, "actual": {"requests": 1}}


def folder_translate(path, *args, usage, trace, **kwargs):
    usage.record("free", None, 0, {"usage": {"cost": 0.25, "total_tokens": 15}})
    trace["estimate_vs_actual"] = COMPARISON
    return publication.artifact("translated-output", path.with_suffix(".out.srt"), path.read_bytes())


@pytest.mark.parametrize("json_on,html_on", [(False, False), (True, False), (False, True), (True, True)])
def test_folder_reports_and_usage(root, monkeypatch, json_on, html_on):
    src = sample(root / "in")
    monkeypatch.setattr(core, "translate_input_file", folder_translate)
    jobs = GuiJobService(core.default_config, db_path=root / "gui.db")
    spec = GuiJobSpec(input_path=str(src.parent), input_mode="folder", selected_inputs=(str(src),),
                      provider="free", report_json=json_on, review_html=html_on, run_dir=str(root / "out"))
    try:
        job = jobs.run_pending(jobs.submit(spec, enqueue=False).id)
        assert job.state == JobState.COMPLETED, job.message
        assert (job.usage["request_count"], job.usage["cost"], job.usage["total_tokens"]) == (1, 0.25, 15)
        assert "batch-results" in job.artifacts
        assert ("batch-report" in job.artifacts) == json_on
        assert ("batch-review" in job.artifacts) == html_on
        assert ("batch-jobs" in job.artifacts) == (html_on or json_on)
        if json_on:
            assert json.loads(job.report_path.read_bytes())["jobs"][0]["trace"]["estimate_vs_actual"] == COMPARISON
    finally:
        jobs.shutdown()


def test_failed_folder_keeps_usage(root, monkeypatch):
    def fail(*a, usage, **kw):
        usage.record("free", None, 0, {"usage": {"cost": 0.5}})
        raise ProviderError("rate-limit", "opaque", retry_after=8)

    monkeypatch.setattr(core, "translate_input_file", fail)
    src = sample(root / "in")
    jobs = GuiJobService(core.default_config, db_path=root / "jobs.db")
    try:
        spec = GuiJobSpec(input_path=str(src.parent), input_mode="folder", provider="free", selected_inputs=(str(src),))
        job = jobs.run_pending(jobs.submit(spec, enqueue=False).id)
        assert job.state == JobState.FAILED
        assert (job.usage["request_count"], job.usage["cost"]) == (1, 0.5)
        assert job.events[-1].get("error_category") == "rate-limit"
        assert job.events[-1]["retry_after"] == 8
    finally:
        jobs.shutdown()


@pytest.mark.parametrize("flag", ["", "--report-json", "--review-html"])
def test_human_folder_bundle(root, monkeypatch, flag):
    src = sample(root / "in")
    monkeypatch.setattr(core, "translate_input_file", folder_translate)
    with publication.collect() as run:
        assert core.main(["--folder", str(src.parent), "--provider", "free", "--from", "en",
                          "--to", "ar", "--run-dir", str(root / "out"), *([flag] if flag else [])]) == 0
    expected = {"batch-report", "batch-jobs"} if flag else set()
    if flag == "--review-html":
        expected.add("batch-review")
    assert set(run.paths) == expected
    assert all(path.exists() for path in run.paths.values())


@pytest.mark.parametrize("option", ["--list-models", "--provider-health", "--folder"])
def test_cli_errors(tmp_path, monkeypatch, capsys, option):
    def fail(*a, **kw):
        raise ProviderError("network", "offline failure synthetic-private-value")

    cfg = core.default_config()
    cfg["providers"]["openrouter"]["api_key"] = "synthetic-private-value"
    monkeypatch.setattr(core, "load_config", lambda: cfg)
    monkeypatch.setattr(discovery, "discover_models", fail)
    monkeypatch.setattr(discovery, "provider_health", fail)
    monkeypatch.setattr(core, "translate_folder", fail)
    assert core.main([option, *([str(tmp_path), "--to", "fr"] if option == "--folder" else [])]) == 1
    err = capsys.readouterr().err
    assert "offline failure" in err and "synthetic-private-value" not in err


def test_cli_readiness_and_ocr(tmp_path):
    sup = tmp_path / "ten.sup"
    sup.touch()
    assert core.main(["--subtitle", str(sup), "--to", "ar"]) == 3


def test_cli_unconfigured_self_test(monkeypatch):
    monkeypatch.setattr("nyx_ai_translator.providers.self_test.provider_health",
                        lambda *a: {"status": "not-ready", "problems": ["no key"]})
    assert core.main(["--provider-self-test", "--provider", "openrouter", "--yes"]) == 3


def test_legitimate_path(tmp_path):
    source = sample(tmp_path / "Tom && Jerry")
    code, result, *_ = _invoke(["inspect", "--input", str(source)], service=AgentService(config_loader=core.default_config))
    assert code == 0, result
    for suffix in ("&&powershell -Command whoami", " && rm file"):
        with pytest.raises(ValueError, match="shell-like"):
            AgentService(config_loader=core.default_config).path_policy.resolve(
                str(source) + suffix, label="input")


@pytest.mark.parametrize("action", ["start", "translate"])
@pytest.mark.parametrize("field,choice", [("provider", "choose_provider"), ("target_languages", "choose_target")])
def test_machine_omission(tmp_path, action, field, choice):
    launch = Mock(return_value=-1)
    translator = Mock(side_effect=RuntimeError("unexpected translation"))
    service = AgentService(config_loader=core.default_config, translator=translator,
                           job_manager_factory=lambda: AgentJobManager(config_loader=core.default_config,
                                                                        worker_launcher=launch))
    payload = dict(input_path=str(sample(tmp_path)), provider="auto", target_languages=["fr"])
    del payload[field]
    code, data, *_ = _invoke(["--request", "-"], service=service,
                             stdin_text=json.dumps(dict(action=action, payload=payload)))
    assert (code, data["status"]) == (2, "blocked")
    assert data["error"]["required_action"]["type"] == choice
    assert not launch.called and not translator.called and not (tmp_path / "agent-jobs.sqlite3").exists()
    if action == "start":
        _, mcp = asyncio.run(build_server(lambda: service).call_tool("nyx_start_translation", {"job": payload}))
        assert mcp["error"]["required_action"]["type"] == choice


@pytest.mark.parametrize("category,expected", [
    ("authentication", 3), ("rate-limit", 4), ("provider-unavailable", 4), ("malformed-response", 5),
    ("qa", 5), ("validation", 5), ("blocked", 5), ("request-size", 5),
])
def test_sync_and_reloaded_errors(tmp_path, category, expected):
    def fail(*a, **kw):
        if category == "qa":
            raise RuntimeError("Quality assurance failed")
        if category == "validation":
            return protocol.parse_json_mapping("{}", ["1"])
        raise ProviderError(category, "opaque failure", retry_after=5)

    payload = dict(input_path=str(sample(tmp_path)), provider="free", target_languages=["fr"])
    database = tmp_path / "agent-jobs.sqlite3"
    jobs = GuiJobService(core.default_config, translator=fail, db_path=database)
    try:
        job = jobs.run_pending(jobs.submit(GuiJobSpec.from_mapping(payload), enqueue=False).id)
    finally:
        jobs.shutdown()
    service = AgentService(config_loader=core.default_config, translator=fail)
    sync, first = service.execute(AgentRequest("translate", payload))
    saved, second = service.execute(AgentRequest("status", {"job_id": job.id}))
    assert (first, second) == (expected, expected)
    assert (sync.status, sync.error.code, sync.error.recoverable) == (saved.status, saved.error.code, saved.error.recoverable)
    assert sync.error.required_action == saved.error.required_action
    assert sync.error.details["category"] == saved.error.details["category"] == category


@pytest.mark.parametrize("bad", ["lost", "<TAG_2>text<TAG_1>", "<TAG_1><TAG_1>text<TAG_2>", "<TAG_1>x<TAG_3><TAG_2>"])
def test_exchange_keeps_invalid_markers_pending(tmp_path, bad):
    with AgentTranslationExchange(tmp_path / "exchange.db") as ex:
        ex.register_job("job")
        batch = ex.create_batch(job_id="job", units=[TranslationUnit("1", "<TAG_1>one<TAG_2>", "")],
                                source_language="en", target_language="ar", attempt=1)
        with pytest.raises(ValueError, match="placeholder"):
            ex.submit(job_id="job", batch_id=batch.batch_id, translations={"1": bad})
        assert ex.next_batch("job") == batch
        ex.submit(job_id="job", batch_id=batch.batch_id, translations={"1": "<TAG_1>واحد<TAG_2>"})


@pytest.mark.parametrize("mode", ["inline", "file", "request"])
def test_duplicate_cue_keys(tmp_path, mode):
    raw = '{"1":"one","1":"two"}'
    args = ["submit-agent-batch", "--job-id", "job", "--batch-id", "batch", "--translations-json", raw]
    if mode == "file":
        file = tmp_path / "map.json"
        file.write_text(raw, encoding="utf-8")
        args[-1] = "@" + str(file)
    if mode == "request":
        args = ["--request", "-"]
        raw = '{"action":"submit-agent-batch","payload":{"job_id":"job","batch_id":"batch","translations":' + raw + '}}'
    service = AgentService(config_loader=core.default_config)
    service.execute = Mock(side_effect=AssertionError("unexpected dispatch"))
    code, data, *_ = _invoke(args, service=service, stdin_text=raw)
    assert code == 2 and "conflict" in data["error"]["message"]
    service.execute.assert_not_called()


def test_large_cue_notes_are_valid_json(tmp_path):
    path = tmp_path / "agent-assisted.sqlite3"
    with AgentTranslationExchange(path) as ex:
        ex.register_job("job")
        notes = {str(i): {"hint": "أ" * 4000} for i in range(10)}
        ex.create_batch(job_id="job", units=[TranslationUnit(k, "text", "") for k in notes],
                        source_language="en", target_language="ar", attempt=1,
                        guidance={"cue_notes": json.dumps(notes, ensure_ascii=False)})
    code, data, *_ = _invoke(["agent-batch", "--job-id", "job"], service=AgentService(config_loader=core.default_config))
    assert code == 0
    exposed = json.loads(data["result"]["batch"]["guidance"]["cue_notes"])
    assert 0 < len(exposed) < len(notes) and all(notes[k] == v for k, v in exposed.items())


def test_historical_long_error(tmp_path):
    db = tmp_path / "agent-jobs.sqlite3"
    jobs = GuiJobService(core.default_config, db_path=db)
    try:
        job = jobs.submit(GuiJobSpec(input_path=str(sample(tmp_path)), provider="free"), job_id="known", enqueue=False)
    finally:
        jobs.shutdown()
    with closing(sqlite3.connect(db)) as conn, conn:
        # Place synthetic credentials across both the error and the public-string limits.
        marker = "BOUNDARY-CANARY-VALUE"
        error = "translation failed ".ljust(1991, "ع") + marker
        error = error.ljust(16375, "ع") + marker
        conn.execute("UPDATE gui_jobs SET state='failed',error=?", (error,))
    cfg = core.default_config()
    cfg["providers"]["openrouter"]["api_key"] = marker
    code, data, *_ = _invoke(["status", "--job-id", job.id], service=AgentService(config_loader=lambda: cfg))
    assert code == 5 and len(data["error"]["message"]) <= 2000
    assert "BOUNDARY" not in json.dumps(data)


@pytest.mark.parametrize("action", ["artifacts", "report"])
def test_artifact_pagination(root, action):
    db = root / "agent.db"
    jobs = GuiJobService(core.default_config, db_path=db)
    try:
        job = jobs.submit(GuiJobSpec(input_path=str(sample(root)), provider="free"), job_id="known", enqueue=False)
        job.state = JobState.COMPLETED
        job.report_path = root / "report.json"
        job.report_path.write_text('{"valid":true}', encoding="utf-8")
        for i in range(202):
            path = root / f"{i}.srt"
            path.touch()
            job.artifacts[f"translated-output-{i}"] = path
        jobs._persist(job)
    finally:
        jobs.shutdown()
    service = AgentService(config_loader=core.default_config, job_manager_factory=lambda: AgentJobManager(db_path=db))
    args = [action, "--job-id", job.id]
    code, first, *_ = _invoke(args, service=service)
    assert code == 0, first.get("error")
    assert first["result"]["artifact_count"] == 203 and first["result"]["has_more"]
    assert len(first["artifacts"]) == 200
    code, last, *_ = _invoke(args + ["--offset", "200", "--limit", "3"], service=service)
    assert code == 0 and not last["result"]["has_more"]
    assert len({a["path"] for a in first["artifacts"] + last["artifacts"]}) == 203
    tool = "nyx_get_report" if action == "report" else "nyx_list_artifacts"
    _, mcp = asyncio.run(build_server(lambda: service).call_tool(tool, dict(job_id=job.id, offset=200, limit=3)))
    assert mcp["artifacts"] == last["artifacts"]
    for options in (dict(limit=201), dict(limit=True), dict(offset=-1)):
        assert service.execute(AgentRequest(action, {"job_id": job.id, **options}))[1] == 2
    if action == "report":
        assert last["result"]["report"] == {"valid": True}


def test_artifacts_fit_ascii_escaped_byte_budget():
    from nyx_ai_translator.agent.contracts import AgentArtifact, AgentEnvelope, AgentStatus
    from nyx_ai_translator.agent.service import _fit_artifact_page

    paths = {f"translated-output-{i}": "ع" * 4000 + str(i) for i in range(200)}
    envelope = AgentEnvelope(
        nyx_version=core.VERSION, request_id="page", status=AgentStatus.COMPLETED,
        result={"job": {"artifacts": paths}, "has_more": False},
        artifacts=tuple(AgentArtifact(kind, path) for kind, path in paths.items()),
    )
    page = _fit_artifact_page(envelope)
    assert page.result["has_more"] and 0 < len(page.artifacts) < 200
    assert json.loads(page.json_text())["artifacts"][0]["path"] == next(iter(paths.values()))


def test_stop_after_request_keeps_partial_folder_usage(root, monkeypatch):
    from nyx_ai_translator.gui.jobs import JobStopped

    def interrupt(*args, usage, **kw):
        usage.record("free", None, 0, {"usage": {"cached_tokens": 7, "cost": 0.0}})
        raise JobStopped("after first request")

    monkeypatch.setattr(core, "translate_input_file", interrupt)
    src = sample(root / "in")
    jobs = GuiJobService(core.default_config, db_path=root / "jobs.db")
    try:
        spec = GuiJobSpec(input_path=str(src.parent), input_mode="folder", selected_inputs=(str(src),),
                          provider="free", report_json=False)
        job = jobs.run_pending(jobs.submit(spec, enqueue=False).id)
        assert job.state == JobState.STOPPED
        assert (job.usage["request_count"], job.usage["cached_tokens"], job.usage["cost"]) == (1, 7, 0.0)
    finally:
        jobs.shutdown()


@pytest.mark.parametrize("field,value", [
    ("provider", None), ("target_languages", None), ("target_languages", False), ("target_languages", [None]),
])
def test_invalid_choices_never_dispatch(tmp_path, field, value):
    payload = dict(input_path=str(sample(tmp_path)), provider="free", target_languages=["ar"])
    payload[field] = value
    translate = Mock(side_effect=AssertionError("unexpected translation"))
    service = AgentService(config_loader=core.default_config, translator=translate)
    response, code = service.execute(AgentRequest("translate", payload))
    assert code == 2 and response.error.code.value == "invalid_input"
    translate.assert_not_called()
