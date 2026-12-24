"""Gate 1: never execute a display-only historical row."""
import asyncio
from contextlib import closing
import json
from pathlib import Path
import platform
import shutil
import sqlite3
import subprocess
import time
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from nyx_ai_translator import core
from nyx_ai_translator.agent import jobs, worker
from nyx_ai_translator.agent.contracts import AgentRequest
from nyx_ai_translator.agent.exchange import AgentTranslationExchange
from nyx_ai_translator.agent.mcp_server import build_server
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.jobs import GuiJobService, HistoricalJob
from nyx_ai_translator.models import TranslationUnit
from phase31_support import FIXTURES, estimate_guard
from test_phase10_agent_cli import _invoke


CANARY = "private-saved-option"


@pytest.fixture
def store(tmp_path, monkeypatch):
    platform.system()
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(core, "load_config", core.default_config)
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    source = allowed / "ten.srt"
    shutil.copyfile(FIXTURES / "ten.srt", source)
    db = jobs.default_agent_job_db()
    GuiJobService(core.default_config, db_path=db).shutdown()
    forbidden = Mock(side_effect=AssertionError("unexpected execution"))

    def manager():
        return jobs.AgentJobManager(db_path=db, config_loader=core.default_config, translator=forbidden,
                                    folder_translator=forbidden, worker_launcher=forbidden)

    def seed(job_id="old", state="queued", *, options=None, age=0, artifact=None, report=None):
        spec = {"input_path": str(source), "context": CANARY, **(
            {"overwrite": "false"} if options is None else options)}
        stamp = time.time() - age
        with closing(sqlite3.connect(db)) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO gui_jobs(id,spec_json,state,message,error,usage_json,"
                "artifacts_json,events_json,created_at,updated_at,output_path,report_path) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (job_id, json.dumps(spec), state, CANARY, CANARY, "{}", "{}", "[]", stamp, stamp,
                 str(artifact) if artifact else None, str(report) if report else None))
            conn.commit()

    def row(job_id="old"):
        with closing(sqlite3.connect(db)) as conn:
            return conn.execute("SELECT * FROM gui_jobs WHERE id=?", (job_id,)).fetchone()

    service = AgentService(config_loader=core.default_config, allowed_roots=[allowed], job_manager_factory=manager)
    yield SimpleNamespace(db=db, seed=seed, row=row, source=source, manager=manager, service=service,
                          exchange=tmp_path / "agent-assisted.sqlite3", forbidden=forbidden)
    forbidden.assert_not_called()


@pytest.mark.parametrize(("options", "field"), [
    ({"overwrite": "false", "schema_version": 1}, "overwrite"),
    ({"reviewer_consent": CANARY, "review_model": "review"}, "reviewer_consent"),
    ({"review_csv": []}, "review_csv"), ({"estimate_only": 1}, "estimate_only"),
    ({"full_review": None}, "full_review"), ({"ocr": None}, "ocr"),
    ({"ocr": {"install_runtime": "false"}}, "install_runtime"),
    ({"ocr": {"allow_download": CANARY}}, "allow_download"),
    ({CANARY: 1}, "Invalid stored job options"),
])
def test_history_and_gui_preserve_original_row(store, options, field):
    store.seed(options=options)
    before = store.row()
    store.seed("later", "completed", options={"schema_version": 2})
    store.seed("legacy", "completed", options={"schema_version": 1, "overwrite": False})
    with estimate_guard():
        app = create_app(config_loader=core.default_config, job_db_path=store.db, translator=store.forbidden)
        service = app.state.nyx_runtime.jobs
        with TestClient(app, base_url="http://127.0.0.1") as client:
            client.get("/")
            assert "old" not in service._jobs and service.refresh("old") is None
            assert service.get("later").spec.schema_version == 2
            assert service.get("legacy").spec.selected_inputs == ()
            assert json.loads(store.row("legacy")[1])["schema_version"] == 2
            stub = service.lookup("old", refresh=True)
            assert isinstance(stub, HistoricalJob) and not hasattr(stub, "spec")
            assert field in stub.warning and len(stub.warning) < 120
            direct = client.get("/api/jobs/old").json()
            assert direct == stub.public() and direct["runnable"] is False and direct["state"] == "queued"
            assert CANARY not in json.dumps(direct) and str(store.source) not in str(direct)
            pages = [client.get(f"/api/jobs?page={i}&page_size=2").json() for i in (1, 2)]
            assert all(p["total"] == 3 and p["pages"] == 2 for p in pages)
            assert len(pages[0]["jobs"]) + len(pages[1]["jobs"]) == 3
            assert direct in pages[0]["jobs"] + pages[1]["jobs"]
            for action in ("retry", "retry-selected", "pause", "continue", "stop", "archive"):
                response = client.post("/api/jobs/old/" + action, json={"paths": [str(store.source)]})
                assert response.status_code == 400 and CANARY not in response.text
            assert "old" not in service._jobs
    assert store.row() == before


@pytest.mark.parametrize("action", ["history", "lookup", "refresh", "pause", "continue_job", "stop",
                                    "retry", "retry_selected", "archive", "run_pending", "persist"])
def test_replaced_runnable_spec_evicted(store, action):
    store.seed(options={"schema_version": 2})
    with estimate_guard() as guard:
        service = guard.manage_jobs(GuiJobService(core.default_config, store.forbidden, db_path=store.db,
                                                 recover_interrupted=False))
        cached = service.get("old")
        assert cached is not None
        store.seed()
        before = store.row()
        if action == "history":
            assert service.history_page()["jobs"][0]["runnable"] is False
        elif action == "lookup":
            assert isinstance(service.lookup("old"), HistoricalJob)
        elif action == "refresh":
            assert service.refresh("old") is None
        else:
            with pytest.raises(ValueError):
                if action == "persist":
                    service._persist(cached)
                elif action == "retry_selected":
                    service.retry_selected("old", [str(store.source)])
                else:
                    getattr(service, action)("old")
        assert service.get("old") is None
        assert store.row() == before


def test_worker_orphan_controls_and_terminal_retry(store, monkeypatch):
    store.seed(age=3600)
    store.seed("finished", "failed")
    before = store.row(), store.row("finished")
    monkeypatch.setattr(jobs.AgentJobManager, "_recover_if_orphaned", store.forbidden)
    with estimate_guard(), store.manager() as manager:
        assert isinstance(manager.get("old"), HistoricalJob)
        assert worker.main(["--db", str(store.db), "--job-id", "old"]) == 2
        with pytest.raises(ValueError):
            manager.wake_agent_assisted("old")
        for action in ("pause", "continue_job", "cancel"):
            with pytest.raises(ValueError):
                getattr(manager, action)("old")
        for selected in (None, [str(store.source)]):
            with pytest.raises(ValueError):
                manager.retry("finished", idempotency_key="never", selected_inputs=selected)
        assert not manager._db.execute("SELECT * FROM agent_idempotency").fetchall()
        assert not manager._db.execute("SELECT * FROM agent_workers").fetchall()
    assert (store.row(), store.row("finished")) == before


@pytest.mark.parametrize("state", ["queued", "translating", "paused", "waiting-agent"])
def test_wait_immediate_cli_mcp_and_status(store, state, monkeypatch):
    store.seed(state=state, age=3600)
    before = store.row()
    clock = SimpleNamespace(monotonic=lambda: 0, sleep=store.forbidden, time=time.time)
    monkeypatch.setattr(jobs, "time", clock)
    with estimate_guard():
        for action in ("status", "wait"):
            args = [action, "--job-id", "old", "--request-id", "test"]
            code, response, raw, stderr = _invoke(args, service=store.service)
            assert code == 2 and response["status"] == "blocked"
            assert response["error"]["code"] == "invalid_input"
            assert response["error"]["required_action"]["type"] == "submit_new_job"
            assert not response["error"]["recoverable"]
            stub = response["result"]["job"]
            assert not stub["runnable"] and stub["state"] == state
            assert CANARY not in raw + stderr
        server = build_server(lambda: store.service)
        _, structured = asyncio.run(server.call_tool("nyx_wait_job", {
            "job_id": "old", "timeout_seconds": 30, "request_id": "test",
        }))
        assert structured == response
    assert store.row() == before


def test_valid_active_wait_still_polls(store, monkeypatch):
    store.seed(options={})
    ticks = [0.0]
    clock = SimpleNamespace(monotonic=lambda: ticks[-1], sleep=lambda n: ticks.append(ticks[-1] + n),
                            time=time.time)
    monkeypatch.setattr(jobs, "time", clock)
    with store.manager() as manager:
        assert manager.wait("old", 0.2).state.value == "queued"
    assert ticks == [0.0, 0.1, 0.2]


def test_authorized_inspection_and_denied_paths(store, tmp_path):
    outside = tmp_path / "protected.json"
    outside.write_text("{}", encoding="utf-8")
    report = store.source.with_suffix(".json")
    report.write_text('{"cues":10}', encoding="utf-8")
    store.seed(artifact=store.source, report=report)
    store.seed("denied", artifact=outside, report=outside)
    store.seed("private", options={"input_path": str(outside), "overwrite": 1})
    with estimate_guard():
        app = create_app(config_loader=core.default_config, job_db_path=store.db)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            assert client.get("/api/jobs/old/artifacts/output").status_code == 403
            client.get("/")
            assert client.get("/api/jobs/old/artifacts/output").content == store.source.read_bytes()
        for action in ("artifacts", "report"):
            code, result, _, _ = _invoke([action, "--job-id", "old"], service=store.service)
            assert code == 0 and len(result["artifacts"]) == 2
            assert not result["result"]["job"]["runnable"]
            if action == "report":
                assert result["result"]["report"] == {"cues": 10}
        for action, job in (("status", "private"), ("artifacts", "private"), ("report", "denied"),
                            ("artifacts", "denied")):
            code, result, raw, err = _invoke([action, "--job-id", job], service=store.service)
            assert "protected.json" not in raw + err
            if job == "denied" and action == "artifacts":
                assert not result["artifacts"]
            else:
                assert code == 2 and result["error"]["code"] == "path_not_allowed"


def test_invalid_nonterminal_bounded_and_corruption_isolated(store):
    store.seed(age=100 * 86400)
    before = store.row()
    store.seed("expired", "completed", age=100 * 86400)
    store.seed("corrupt")
    with closing(sqlite3.connect(store.db)) as conn:
        conn.execute("UPDATE gui_jobs SET spec_json=? WHERE id='corrupt'", ("{" + CANARY,))
        conn.commit()
    store.seed("good", "completed", options={})
    with store.manager() as manager:
        service = manager._jobs
        assert store.row("expired") is None
        assert service.get("good") and not service.get("corrupt")
        assert len(service.recovery_warnings) == 1 and CANARY not in str(service.recovery_warnings)
        assert service.history_page(query="ten")["total"] == 1
        for i in range(100):
            store.seed(f"done-{i}", "completed")
        assert before and store.row() is None
        assert service.enforce_history_limit(max_terminal_jobs=100) == 2
        assert service.cleanup_stale_jobs(max_age_days=1) == 0


def _batch(store):
    with AgentTranslationExchange(store.exchange) as exchange:
        exchange.register_job("old")
        return exchange.create_batch(job_id="old", units=[TranslationUnit("1", "hello", "hello")],
                                     source_language="en", target_language="ar", attempt=1)


@pytest.mark.parametrize("action", ["stop", "agent-batch", "submit-agent-batch", "malformed", "startup"])
def test_legacy_estimate_exchange_cannot_supply_dialogue(store, action):
    store.seed(state="waiting-agent", options={"schema_version": 2, "provider": "agent_assisted", "input_mode": "folder",
               "input_path": str(store.source.parent), "estimate_only": "false" if action == "malformed" else True})
    before = store.row()
    if action == "stop":
        with store.manager() as manager:
            _batch(store)
            assert manager.cancel("old").state.value == "stopped"
    else:
        batch = _batch(store)
        if action == "startup":
            with store.manager():
                pass
        else:
            payload = {"job_id": "old"}
            if action == "submit-agent-batch":
                payload.update(batch_id=batch.batch_id, translations={"1": "مرحبا"})
            request = AgentRequest(action="submit-agent-batch" if action == "submit-agent-batch" else "agent-batch",
                                   payload=payload)
            envelope, code = AgentService(config_loader=core.default_config).execute(request)
            assert code == 2 and "hello" not in envelope.json_text()
        assert store.row() == before
    with AgentTranslationExchange(store.exchange) as exchange:
        assert exchange.job_summary("old")["state"] == "cancelled"
        assert exchange.next_batch("old") is None


@pytest.mark.parametrize("action", ["agent-batch", "submit-agent-batch"])
def test_unregistered_estimate_reports_invalid_input(store, action):
    store.seed(options={"schema_version": 2, "provider": "agent_assisted", "estimate_only": True})
    before = store.row()
    payload = {"job_id": "old"}
    if action == "submit-agent-batch":
        payload.update(batch_id="unknown", translations={"1": "مرحبا"})
    request = AgentRequest(action=action, payload=payload, request_id="never-registered")
    envelope, code = store.service.execute(request)
    assert code == 2 and envelope.request_id == "never-registered"
    assert envelope.error.code.value == "invalid_input"
    assert "cannot exchange dialogue" in envelope.error.message
    assert store.row() == before
    with AgentTranslationExchange(store.exchange) as exchange:
        with pytest.raises(ValueError, match="job not found"):
            exchange.job_summary("old")


def test_history_filters_without_sqlite_json(store, monkeypatch):
    store.seed("invalid", options={"overwrite": "false", "provider": "free"})
    store.seed("valid", "completed", options={"provider": "free"})
    store.seed("different", "completed", options={"provider": "auto"})
    store.seed("corrupt")
    with closing(sqlite3.connect(store.db)) as db:
        db.execute("UPDATE gui_jobs SET spec_json='{' WHERE id='corrupt'")
        db.commit()

    registered = []

    class NoJson(sqlite3.Connection):
        def execute(self, sql, parameters=()):
            if sql.startswith("SELECT json_valid("):
                raise sqlite3.OperationalError("no such function: json_valid")
            return super().execute(sql, parameters)

        def create_function(self, name, *args, **kwargs):
            registered.append(name)
            return super().create_function(name, *args, **kwargs)

    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: connect(*a, factory=NoJson, **kw))
    with store.manager() as manager:
        assert registered == ["json_valid", "json_extract", "nyx_history_fold"]
        page = manager._jobs.history_page
        assert page()["total"] == 3
        pages = [page(provider="free", query="TEN", page_size=1, page=index) for index in (1, 2)]
        assert all(p["pages"] == 2 and p["total"] == 2 for p in pages)
        assert {p["jobs"][0]["id"] for p in pages} == {"valid", "invalid"}
        assert page(state="queued")["jobs"][0]["runnable"] is False


def test_gui_historical_polling_and_counts():
    source = Path("nyx_ai_translator/gui/static/nyx.js").read_text(encoding="utf-8")
    functions = []
    for name in ("isActiveJob", "jobActionButtons", "jobDetailActions", "renderJob", "pollJob", "refreshRunningCount",
                 "jobDetails", "settingsWarningText", "showSettingsWarning", "jobStorage", "stopJobPoll",
                 "validJobStatus", "releaseJob", "updateJobContact"):
        start = source.index("function " + name + "(")
        if source[start-6:start] == "async ":
            start -= 6
        functions.append(source[start:source.index("\n}", start) + 2])
    assert "job.runnable === false" in functions[3] and "filter(isActiveJob)" in functions[5]
    node = shutil.which("node")
    if not node:
        return  # The Python-only test environment still checks integration above.
    harness = """
const assert = require("node:assert/strict");
const terminalStates = new Set(["completed"]);
const JOB_STATE_LITERALS = {translating:"Translating"};
const elements = {};
const $ = key => elements[key] ??= {style:{}, setAttribute(){}};
const document = {querySelector: $}, localStorage = {removeItem(){}};
let busy = true, activeJobId = "old", pollTimer, polls = 0, notices = [];
const pendingJobActions = new Map();
let displayedJob, activeJobMayBill, jobContactMessage, statusWarning;
function setTranslationBusy(value){busy = value;}
function toast(value){notices.push(value);}
let settingsWarningKeys = [];
const ar = JSON.parse(require("node:fs").readFileSync("nyx_ai_translator/gui/static/locales/ar.json", "utf8")).strings;
function t(key){return ar[key] || key;}
function escapeText(text){return text;}
function jobStateLabel(){return "قيد الترجمة";}
function setTimeout(){polls++;}
const old = {id:"old", state:"translating", runnable:false};
async function jsonRequest(url){
  return url.endsWith("old") ? old : {jobs:[old,{state:"queued"},{state:"completed"}]};
}
(async () => {
  await pollJob("old");
  assert.equal(polls,0);
  assert.equal(busy,false);
  assert.equal(activeJobId,null);
  assert.equal($("#jobPanel").hidden,true);
  assert.equal($("#progressFill").style.width,"0%");
  assert.equal($("#stopJob").disabled,true);
  assert.equal(notices.length,1);
  assert.equal(jobActionButtons(old),"");
  assert.equal(jobDetailActions(old,false),"");
  const detail = jobDetails({...old,validation_warning:"overwrite must be a boolean"},false);
  assert.match(detail,/ابدأ مهمة جديدة/);
  assert.match(detail,/overwrite/);
  assert.match(detail,/إما true أو false/);
  assert.doesNotMatch(detail,/must be a boolean/);
  assert.doesNotMatch(jobDetails({...old,validation_warning:"Invalid stored job options"}),/Invalid stored/);
  showSettingsWarning(["general.preserve_format"]);
  assert.equal($("#settingsWarning").hidden,false);
  assert.match($("#settingsWarning").textContent,/general.preserve_format/);
  assert.match($("#settingsWarning").textContent,/راجع هذه الإعدادات/);
  showSettingsWarning([]);
  assert.equal($("#settingsWarning").hidden,true);
  await refreshRunningCount();
  assert.equal($("#navRunningCount").textContent,"1");
})().catch(error => {console.error(error);process.exitCode=1;});
"""
    subprocess.run([node, "-"], input="\n".join(functions) + harness, text=True, encoding="utf-8",
                   timeout=10, check=True)
