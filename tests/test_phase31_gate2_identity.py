"""Agent CLI identity, wait bounds and durable replay, with no external worker."""

import json
from types import SimpleNamespace
import time

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.agent import jobs
from nyx_ai_translator.agent.contracts import AgentEnvelope, AgentExitCode, AgentStatus
from nyx_ai_translator.agent.service import AgentService
from phase31_support import FIXTURES, estimate_guard
from test_phase10_agent_cli import _invoke


@pytest.fixture
def capture(tmp_path, monkeypatch):
    requests = []
    service = AgentService(config_loader=dict, allowed_roots=[tmp_path])

    def execute(request, *, progress):
        requests.append(request)
        progress("ready")
        return AgentEnvelope(core.VERSION, AgentStatus.COMPLETED, request.request_id), AgentExitCode.SUCCESS

    monkeypatch.setattr(service, "execute", execute)
    with estimate_guard():
        yield service, requests


@pytest.mark.parametrize("action", [["capabilities"], ["wait", "--job-id", "j"], ["retry", "--job-id", "j"]])
@pytest.mark.parametrize("split", [0, 2, 4, 6])
def test_flags_survive_either_side_of_action(tmp_path, capture, action, split):
    service, requests = capture
    events = tmp_path / "تقدم.jsonl"
    flags = ["--request-id", "طلب-٤٢", "--idempotency-key", "operation", "--events-jsonl", str(events)]
    code, envelope, _, _ = _invoke(flags[:split] + action + flags[split:], service=service)
    assert code == 0 and len(requests) == 1
    assert requests[0].request_id == envelope["request_id"] == "طلب-٤٢"
    assert requests[0].idempotency_key == "operation"
    assert json.loads(events.read_text(encoding="utf-8"))["request_id"] == "طلب-٤٢"
    assert not {"request_id", "idempotency_key", "events_jsonl"}.intersection(requests[0].payload)


@pytest.mark.parametrize("flag", ["--request-id", "--idempotency-key", "--events-jsonl"])
@pytest.mark.parametrize("position", ["before", "after", "both"])
def test_duplicate_flags_require_agreement(tmp_path, capture, flag, position):
    service, requests = capture
    path = tmp_path / "first"
    other = tmp_path / "second"
    first = [flag, str(path) if flag == "--events-jsonl" else "first"]
    second = [flag, str(other) if flag == "--events-jsonl" else "second"]

    def args(duplicate):
        if position == "before":
            return [*first, *duplicate, "capabilities"]
        if position == "after":
            return ["capabilities", *first, *duplicate]
        return [*first, "capabilities", *duplicate]

    code, envelope, _, _ = _invoke(args(second), service=service)
    assert code == 2 and envelope["error"]["code"] == "invalid_request"
    assert "conflicting" in envelope["error"]["message"]
    assert not requests and not path.exists() and not other.exists()
    assert _invoke(args(first), service=service)[0] == 0
    assert len(requests) == 1


@pytest.mark.parametrize("use_stdin", [True, False])
@pytest.mark.parametrize("field", ["request_id", "idempotency_key"])
@pytest.mark.parametrize("value", [None, "stable", "different"])
def test_request_identity_may_be_filled_but_never_overridden(tmp_path, capture, field, value, use_stdin):
    service, requests = capture
    text = json.dumps({"action": "capabilities", "schema_version": 1, "payload": {}, field: value})
    source = tmp_path / "request.json"
    source.write_text(text, encoding="utf-8")
    events = tmp_path / "events"
    args = ["--request", "-" if use_stdin else str(source), "--" + field.replace("_", "-"),
            "stable", "--events-jsonl", str(events)]
    code, result, _, _ = _invoke(args, service=service, stdin_text=text)
    if value == "different":
        assert code == 2 and result["error"]["code"] == "invalid_request"
        assert not requests and not events.exists()
    else:
        assert code == 0 and getattr(requests[0], field) == "stable" and events.exists()
    assert source.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("field", ["request_id", "idempotency_key"])
def test_json_duplicate_identity_and_multiple_request_sources(capture, tmp_path, field):
    service, requests = capture
    events = tmp_path / "out.jsonl"
    args = ["--request", "-", "--events-jsonl", str(events)]
    text = '{"action":"capabilities","schema_version":1,"payload":{},"FIELD":"a","FIELD":"b"}'.replace("FIELD", field)
    assert _invoke(args, service=service, stdin_text=text)[0] == 2
    assert _invoke([*args, "--request", "other"], service=service, stdin_text=text)[0] == 2
    assert not events.exists() and not requests
    assert _invoke(args, service=service, stdin_text=text.replace('"b"', '"a"'))[0] == 0
    assert getattr(requests[0], field) == "a"


def test_numeric_zero_is_distinct_from_absent_boolean_flags(capture):
    service, requests = capture
    for args in (["wait", "--job-id", "j"], ["wait", "--job-id", "j", "--timeout-seconds", "0"],
                 ["models", "--provider", "free", "--offset", "0", "--limit", "0"]):
        assert _invoke(args, service=service)[0] == 0
    assert requests[0].payload["timeout_seconds"] == 10.0
    assert requests[1].payload["timeout_seconds"] == 0.0
    assert requests[2].payload == {"provider": "free", "offset": 0, "limit": 0}
    assert _invoke(["--timeout-seconds", "0", "wait", "--job-id", "j"], service=service)[0] == 2
    assert _invoke(["status", "--job-id", "j", "--timeout-seconds", "0"], service=service)[0] == 2
    assert len(requests) == 3


@pytest.mark.parametrize("timeout", ["-1", "inf", "nan", "30.1"])
def test_wait_bounds_precede_event_creation(capture, tmp_path, timeout):
    service, requests = capture
    events = tmp_path / "events"
    code, result, _, _ = _invoke(["wait", "--job-id", "j", "--timeout-seconds", timeout,
                                  "--events-jsonl", str(events)], service=service)
    assert code == 2 and result["error"]["code"] == "invalid_input"
    assert not requests and not events.exists()


def test_durable_retry_uses_one_job_and_immediate_wait(tmp_path, monkeypatch):
    cfg = core.default_config()
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path)
    source = tmp_path / "episode.en.srt"
    source.write_bytes((FIXTURES / "ten.srt").read_bytes())
    launched = []

    def launch(db_path, job_id):
        launched.append(job_id)
        return -1

    def manager():
        return jobs.AgentJobManager(db_path=tmp_path / "jobs.sqlite3", config_loader=lambda: cfg,
                                    worker_launcher=launch)

    service = AgentService(config_loader=lambda: cfg, allowed_roots=[tmp_path], job_manager_factory=manager)
    start = ["start", "--input", str(source), "--provider", "free", "--to", "ar"]
    key = ["--idempotency-key", "episode-operation"]
    with estimate_guard():
        code, first, _, _ = _invoke([*key, *start, "--events-jsonl", str(tmp_path / "one")], service=service)
        assert code == 0
        job_id = first["result"]["job"]["id"]
        assert not first["result"]["idempotency_reused"]
        code, retry, _, _ = _invoke(["--events-jsonl", str(tmp_path / "two"), *start, *key], service=service)
        assert code == 0 and retry["result"]["idempotency_reused"]
        assert retry["result"]["job"]["id"] == job_id
        code, conflict, _, _ = _invoke([*key, *start, "--quality", "fast"], service=service)
        assert code == 2 and conflict["error"]["code"] == "invalid_input"
        assert "idempotency" in conflict["error"]["message"]
        assert launched == [job_id]
        clock = SimpleNamespace(monotonic=time.monotonic, time=time.time,
                                sleep=lambda _: pytest.fail("zero wait must not sleep"))
        monkeypatch.setattr(jobs, "time", clock)
        code, status, _, _ = _invoke(["wait", "--job-id", job_id, "--timeout-seconds", "0"], service=service)
        assert code == 0 and status["result"]["job"]["id"] == job_id
