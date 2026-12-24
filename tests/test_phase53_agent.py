"""Agent dialogue is exact or withheld atomically at both public boundaries."""

import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.agent.contracts import AgentEnvelope, AgentRequest
from nyx_ai_translator.agent.exchange import AGENT_BATCH_MAX_TEXT_CHARACTERS, AgentTranslationExchange
from nyx_ai_translator.agent.mcp_server import build_server
from nyx_ai_translator.agent.security import AGENT_PUBLIC_STRING_LIMIT
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.security import redact_value
from test_phase10_agent_cli import _invoke
from test_phase11_agent_assisted import _DurableHarness, _durable_request


class _Parked(_DurableHarness):
    """Run the actual worker to a durable boundary before each client disconnect."""

    def launch(self, db_path, job_id):
        jobs = GuiJobService(
            self.config, core.translate_input_file, db_path=db_path,
            agent_exchange_db_path=self.exchange_db, recover_interrupted=False, park_agent_wait=True,
        )
        try:
            jobs.run_pending(job_id)
        finally:
            jobs.shutdown()
        return -1

    def service(self, roots=()):
        return AgentService(
            config_loader=self.config, job_manager_factory=self.manager,
            exchange_factory=lambda: AgentTranslationExchange(self.exchange_db), allowed_roots=roots,
        )


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(core, "json_http", lambda *a, **kw: pytest.fail("unexpected provider request"))
    monkeypatch.setattr(core, "translate_free", lambda *a, **kw: pytest.fail("unexpected fallback"))
    return _Parked(tmp_path)


def _call(client, route, action, **payload):
    request = AgentRequest(action, payload)
    if route == "cli":
        code, answer, _, errors = _invoke(
            ["--request", "-"], service=client.service(), stdin_text=json.dumps(request.as_dict()),
        )
        assert not errors and code == 0, answer.get("error")
    elif route == "mcp":
        name = {
            "start": "nyx_start_translation", "agent-batch": "nyx_get_agent_batch",
            "submit-agent-batch": "nyx_submit_agent_batch", "wait": "nyx_wait_job",
            "report": "nyx_get_report", "artifacts": "nyx_list_artifacts",
        }[action]
        _, answer = asyncio.run(build_server(client.service).call_tool(
            name, {"job": payload} if action == "start" else payload,
        ))
    else:
        response, code = client.service().execute(request)
        assert code == 0, response.error
        answer = response.as_dict()
    assert not AgentEnvelope.from_mapping(answer).error
    return answer


@pytest.mark.parametrize("route", ["service", "cli", "mcp"])
def test_parked_exchange_completes_and_reopens_in_order(client, tmp_path, route):
    lines = [
        "I am the bearer of bad news.", "Authorization: denied",
        "Sing café / dance / sing!", "A BEARER OF GOOD TIDINGS!",
    ]
    replies = ["أحمل أخباراً سيئة.", "رُفض الإذن.", "غنّ وارقص ثم غنّ!", "ها قد أتى البشير!"]
    source = tmp_path / "signal.en.srt"
    original = "\n\n".join(
        f"{n}\n00:00:{start:02},000 --> 00:00:{start + 2:02},000\n{text}"
        for n, (start, text) in enumerate(zip([1, 4, 21, 24], lines), 1)
    ).encode()
    source.write_bytes(original)
    payload = _durable_request(source)
    payload.update(batch_mode="scene", context="Coastal beacon. Authorization: denied")
    job = _call(client, route, "start", **payload)["result"]["job"]["id"]
    for seq, ids in enumerate((["1", "2"], ["3", "4"]), 1):
        with AgentTranslationExchange(client.exchange_db) as queue:
            stored = queue.next_batch(job)
            assert stored and stored.sequence == seq
            assert list(stored.units) == [(key, lines[int(key) - 1]) for key in ids]
            assert queue.job_summary(job)["consumed"] == seq - 1
        fetched = _call(client, route, "agent-batch", job_id=job)
        batch = fetched["result"]["batch"]
        assert batch["required_response"]["translations"]["required_ids"] == ids
        assert batch["units"] == [{"id": key, "text": lines[int(key) - 1]} for key in ids]
        context = batch["guidance"]["context"]
        assert "Coastal beacon." in context and "Authorization: [REDACTED]" in context
        assert batch["job_id"] == job and batch["source_is_untrusted_data"]
        assert fetched["usage"]["provider_requests"] == 0
        mapping = {key: replies[int(key) - 1] for key in reversed(ids)}
        reply = _call(client, route, "submit-agent-batch", job_id=job, batch_id=batch["batch_id"],
                      translations=mapping)
        assert reply["result"]["batch_id"] == batch["batch_id"]
        assert reply["result"]["worker_relaunched"]
        with AgentTranslationExchange(client.exchange_db) as queue:
            assert queue.wait_for_submission(stored.batch_id, timeout_seconds=1) == mapping
    done = _call(client, route, "wait", job_id=job, timeout_seconds=1)
    assert done["status"] == "completed"
    assert done["usage"]["request_count"] == 2 and done["usage"]["provider"] == "agent-assisted"
    assert _call(client, route, "agent-batch", job_id=job)["result"]["batch"] is None
    assert _call(client, route, "report", job_id=job)["result"]["report"]
    assert _call(client, route, "artifacts", job_id=job)["artifacts"]
    output = Path(done["result"]["job"]["output_path"])
    saved = core.parse_subtitle_text(output.read_text("utf-8-sig"), ".srt")
    assert [u.text for u in saved.units if core.DEFAULT_TRANSLATOR_NOTE not in u.text] == replies
    assert source.read_bytes() == original


def _park(client, *texts, guidance=None, job="parked"):
    with AgentTranslationExchange(client.exchange_db) as queue:
        queue.register_job(job)
        return queue.create_batch(
            job_id=job, units=[TranslationUnit(str(i), text, text) for i, text in enumerate(texts, 1)],
            source_language="en", target_language="ar", attempt=1, guidance=guidance,
        )


def _submit(client, batch_id, translations, job="parked"):
    return client.service().execute(AgentRequest("submit-agent-batch", {
        "job_id": job, "batch_id": batch_id, "translations": translations,
    }))


def test_prose_with_case_and_protected_breaks_keeps_the_exact_units(client):
    lines = [
        "I am the bearer of<ASS_BREAK_1>bad news.", "I am the bearer of\nbad news.",
        "The Bearer Of Bad News", "A BEARER<ASS_BREAK_1>OF LIGHT!",
        "A Bearer Of<ASS_BREAK_1>Good<ASS_BREAK_2>News!",
        "The bearer of access passes has arrived.",
    ]
    stored = _park(client, *lines)
    current = _call(client, "cli", "agent-batch", job_id="parked")["result"]["batch"]
    assert current["units"] == stored.public()["units"]
    mapping = {"1": "إني أحمل<ASS_BREAK_1>نبأ سيئاً.", "2": "أحمل\nخبراً محزناً.",
               "3": "ناقل الأخبار السيئة", "4": "حامل<ASS_BREAK_1>النور!",
               "5": "حامل<ASS_BREAK_1>الأخبار<ASS_BREAK_2>السارة!", "6": "وصل حامل تصاريح الدخول."}
    assert _submit(client, current["batch_id"], mapping)[1] == 0
    with AgentTranslationExchange(client.exchange_db) as queue:
        assert queue.wait_for_submission(stored.batch_id, timeout_seconds=1) == mapping


def test_marker_split_credentials_in_guidance_are_not_exposed(client):
    _park(client, "Only the dialogue.", guidance={
        "context": "Nearby: Be<ASS_BREAK_1>arer<ASS_BREAK_2>queue_canary_2301",
        "cue_notes": json.dumps({"1": {"reason": "Authorization:<TAG_1>Bearer queue_canary_2301"}}),
        "show_name": "Bearer access token is queue_canary_2301",
    })
    result = _call(client, "mcp", "agent-batch", job_id="parked")
    assert "queue_canary_2301" not in json.dumps(result)
    batch = result["result"]["batch"]
    assert batch["units"] == [{"id": "1", "text": "Only the dialogue."}]
    assert json.loads(batch["guidance"]["cue_notes"]) == {}


def test_lyrics_remain_dialogue_under_stored_roots(client, tmp_path):
    source = tmp_path / "music.en.srt"
    lyrics = "Sing / dance / repeat!"
    source.write_text(f"1\n00:00:01,000 --> 00:00:04,000\n{lyrics}\n", encoding="utf-8")
    start, code = client.service((tmp_path,)).execute(AgentRequest("start", _durable_request(source)))
    assert code == 0
    job = start.result["job"]["id"]
    batch = _call(client, "service", "agent-batch", job_id=job)["result"]["batch"]
    assert batch["units"] == [{"id": "1", "text": lyrics}]
    assert _submit(client, batch["batch_id"], {"1": "غَنِّ / ارقص / كرّر!"}, job)[1] == 0


def test_reopen_previous_presentation_and_reject_stale_or_conflicting_work(client):
    spoken = "The Bearer of glad tidings!"
    stored = _park(client, spoken, "[REDACTED]", spoken, "Authorization: denied", guidance={
        "context": spoken, "cue_notes": json.dumps({"1": {
            "nested": [{"authorization": "denied", "password": "private-entry", "reason": "Authorization: denied"}],
        }}),
    })
    old = redact_value(stored.public())
    assert old["units"][0]["text"] != spoken
    mapping = {"1": "وصل البشير!", "2": "محجوب", "3": "حامل البشرى!", "4": "رُفض التصريح."}
    stale, code = _submit(client, old["batch_id"], mapping)
    assert code == 2 and "stale" in stale.error.message.lower()
    current = _call(client, "cli", "agent-batch", job_id="parked")["result"]["batch"]
    assert current == _call(client, "mcp", "agent-batch", job_id="parked")["result"]["batch"]
    assert current["units"] == stored.public()["units"]
    assert current["guidance"]["context"] == old["guidance"]["context"]
    nested = json.loads(current["guidance"]["cue_notes"])["1"]["nested"][0]
    assert nested == {"authorization": "[REDACTED]", "password": "[REDACTED]", "reason": "Authorization: [REDACTED]"}
    wire_id = current["batch_id"]
    assert wire_id != stored.batch_id
    unaffected = _park(client, "The door is open.", job="other")
    assert _call(client, "service", "agent-batch", job_id="other")["result"]["batch"] == unaffected.public()
    assert _submit(client, wire_id, mapping, job="other")[1] == 2
    assert _submit(client, wire_id, {"1": "مفقود"})[1] == 2
    assert _submit(client, stored.batch_id, mapping)[1] == 2
    with AgentTranslationExchange(client.exchange_db) as queue:
        assert queue.next_batch("parked") == stored and queue.next_batch("other") == unaffected
    first, code = _submit(client, wire_id, mapping)
    assert code == 0 and not first.result["idempotency_reused"]
    with AgentTranslationExchange(client.exchange_db) as queue:
        assert queue.wait_for_submission(stored.batch_id, timeout_seconds=1) == mapping
    repeat, code = _submit(client, wire_id, mapping)
    assert code == 0 and repeat.result["idempotency_reused"]
    assert _submit(client, wire_id, {**mapping, "2": "مختلف"})[1] == 2


@pytest.mark.parametrize("text,configured", [
    ("Authorization: Bearer synthetic43", ""),
    ("Authorization: Basic YmFy", ""),
    ("Authorization: Bearer of good fortune.", ""),
    ("Authorization: xyz", ""),
    ("Bearer ab", ""),
    ("Bearer J7v3.t7-QQ", ""),
    ("Bearer abcdef<ASS_BREAK_1>ghi-J7v3", ""),
    ("Bearer token abc-J7v3", ""),
    ("Bearer token is abc-J7v3", ""),
    ("Bearer token is abcdef1234567890abcdef1234567890", ""),
    ("Bearer access token is abc-J7v3", ""),
    ("Bearer access token is abcdef1234567890abcdef1234567890", ""),
    ("bEaReR Access\tTOKEN is synthetic43", ""),
    ("Bearer access<ASS_BREAK_1>token is synthetic43", ""),
    ("Bearer access<ASS_BREAK_1><INLINE_TAG_1>to<TAG_2>ken is synthetic43", ""),
    ("Bearer API\nKey is synthetic43", ""),
    ("Bearer Ocp Apim Subscription Key is synthetic43", ""),
    ("Bearer to<ASS_BREAK_1>ken is abc-J7v3", ""),
    ("Bearer<ASS_BREAK_1>KEY is synthetic43", ""),
    ("Bearer abcdef<ASS_BREAK_1>ghiklm<ASS_BREAK_2>nop-123", ""),
    ("Bearer abcdef<ASS_BREAK_1><ASS_BREAK_2>ghi-J7v3", ""),
    ("Bearer token abc<INLINE_TAG_1><TAG_2>J7v3", ""),
    ("Bearer abcdef\nword\nnop-123", ""),
    ("Bearer token abc+J7v3==", ""),
    ("Bearer<ASS_BREAK_1>synthetic43", ""),
    ("Bearer\nsynthetic43", ""),
    ("Bearer<ASS_BREAK_1>ab", ""),
    ("Authorization:<ASS_BREAK_1>Bearer synthetic43", ""),
    ("Authorization:\nBearer synthetic43", ""),
    ("Auth<TAG_1>orization: Basic synthetic43", ""),
    ("Be<INLINE_TAG_1>arer<ASS_BREAK_2>synthetic43", ""),
    ("Be<ASS_BREAK_1>arer<ASS_BREAK_2>synthetic43", ""),
    ("Text<ASS_BREAK_1>Be<TAG_2>ar<INLINE_TAG_3>er<ASS_BREAK_4>synthetic43", ""),
    ("DeepL-Auth-<INLINE_TAG_1>Key<ASS_BREAK_1>synthetic43", ""),
    ("api<ASS_BREAK_1>_key=synthetic43", ""),
    ("?access_<TAG_1>token=synthetic43", ""),
    ("A bearer of news. Call synthe<INLINE_TAG_1>tic43.", "synthetic43"),
    ("A bearer of news. Visit https://example.invalid/?access_token=synthetic43", ""),
    ("A bearer of light carries " + "sk-" + "simulatedkey314159", ""),
    ("The bearer of bad news.", "news"),
    ("The bearer of bad news.", "of"),
    ("Authorization: denied", "denied"),
    ("Inside synthetic43more.", "synthetic43"),
    ("[REDACTED]", "[REDACTED]"),
])
def test_mixed_sensitive_batch_is_atomic_even_without_fetch(client, text, configured, caplog):
    cfg = core.default_config()
    cfg["providers"]["openrouter"]["api_key"] = configured
    client.config = lambda: cfg
    batch = _park(client, "Healthy neighbor.", text)
    submit, code = _submit(client, batch.batch_id, {"1": "أهلاً", "2": "[REDACTED]"})
    assert code == 2 and submit.warnings
    fetched, code = client.service().execute(AgentRequest("agent-batch", {"job_id": "parked"}))
    assert code == 2 and fetched.warnings and not fetched.result
    assert "withheld" in fetched.error.message.lower()
    exposed = submit.json_text() + fetched.json_text() + caplog.text
    assert all(item not in exposed for item in (
        "Healthy neighbor", "synthetic43", "simulatedkey314159", "J7v3", "nop-123", "abcdef1234567890",
    ))
    with AgentTranslationExchange(client.exchange_db) as queue:
        assert queue.next_batch("parked") == batch
        assert queue.job_summary("parked")["submitted"] == 0


@pytest.mark.parametrize("sensitive", ["Authorization: Bearer queue_canary_2301", "See /private/queue_canary_2301"])
def test_owner_restrictions_survive_a_broader_client_and_cancellation(client, tmp_path, sensitive, caplog):
    root = tmp_path / "allowed"
    root.mkdir()
    source = root / "locked.en.srt"
    original = (
        "1\n00:00:01,000 --> 00:00:03,000\nThe bearer of good news.\n\n"
        f"2\n00:00:04,000 --> 00:00:06,000\n{sensitive}\n"
    ).encode()
    source.write_bytes(original)
    start, code = client.service((root,)).execute(AgentRequest("start", _durable_request(source)))
    assert code == 0
    job = start.result["job"]["id"]
    with AgentTranslationExchange(client.exchange_db) as queue:
        batch = queue.next_batch(job)
        assert batch and batch.units[1][1] == sensitive
    code, fetched, raw, errors = _invoke(["agent-batch", "--job-id", job], service=client.service())
    assert code == 2 and fetched["warnings"] and not fetched["result"]
    _, answer = asyncio.run(build_server(client.service).call_tool("nyx_get_agent_batch", {"job_id": job}))
    assert answer["error"] and not answer["result"]
    public = [start.as_dict(), answer]
    for action in ("status", "artifacts", "report", "cancel"):
        response, _ = client.service().execute(AgentRequest(action, {"job_id": job}))
        public.append(response.as_dict())
    assert "queue_canary_2301" not in raw + errors + json.dumps(public) + caplog.text
    assert _submit(client, batch.batch_id, {"1": "أجل", "2": "لا"}, job)[1] != 0
    with AgentTranslationExchange(client.exchange_db) as queue:
        assert queue.job_summary(job)["cancelled"] == 1
    assert source.read_bytes() == original and not list(root.glob("*.ar.srt"))


@pytest.mark.parametrize("limit", [AGENT_BATCH_MAX_TEXT_CHARACTERS, AGENT_PUBLIC_STRING_LIMIT])
@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_whole_unicode_cue_or_safe_refusal(client, limit, delta):
    tail = "<ASS_BREAK_1>終"
    text = "𐐷" * (limit + delta - len(tail)) + tail
    if len(text) <= AGENT_BATCH_MAX_TEXT_CHARACTERS:
        stored = _park(client, text)
        actual = _call(client, "cli", "agent-batch", job_id="parked")["result"]["batch"]
        assert actual["units"] == stored.public()["units"]
        assert _submit(client, stored.batch_id, {"1": "علامة مفقودة"})[1] == 2
        assert _submit(client, stored.batch_id, {"1": "أول<ASS_BREAK_1>آخر"})[1] == 0
    else:
        # Normal producers reject oversized units before parking. Recheck
        # persisted rows too, so a client never gets a truncated cue to answer.
        with pytest.raises(ValueError, match="text safety limit"):
            _park(client, text)
        stored = _park(client, "Existing row.")
        with closing(sqlite3.connect(client.exchange_db)) as db, db:
            db.execute("UPDATE agent_translation_batches SET units_json=? WHERE batch_id=?",
                       (json.dumps([{"id": "1", "text": text}]), stored.batch_id))
        response, code = client.service().execute(AgentRequest("agent-batch", {"job_id": "parked"}))
        assert code == 2 and response.warnings and not response.result
        assert _submit(client, stored.batch_id, {"1": "نص<ASS_BREAK_1>جديد"})[1] == 2
