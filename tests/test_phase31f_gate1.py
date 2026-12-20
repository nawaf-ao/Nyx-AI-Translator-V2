"""Synthetic provider transactions and GUI certification receipts only."""
from copy import deepcopy
import json
from pathlib import Path
import sys
from unittest.mock import Mock

from fastapi.testclient import TestClient

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.certification import generate_core_matrix, model_digest
from nyx_ai_translator.pipeline.qa import add_translator_note_to_output
from scripts import run_gui_certification_matrix as runner
from nyx_ai_translator.gui.providers import public_routes
from nyx_ai_translator.models import ProviderError, ProviderUsage
from nyx_ai_translator.providers.self_test import run_provider_transaction
from phase31b_gate5_support import root as root

ROOT = Path(__file__).resolve().parents[1]
SRT = "1\n00:00:05,000 --> 00:00:06,000\n<i>Hello</i>\n"
AR = SRT.replace("Hello", "أهلا")


def configured():
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(enabled=True, api_key="synthetic-private", model="test/model")
    cfg["_runtime"] = {"provider_model_fallbacks": ["previous"]}
    return cfg


def answer(units):
    return {u.id: u.text + " أهلا" for u in units}


def test_charged_failure():
    def translate(*args, usage, **kwargs):
        error = ProviderError("rate-limit", "synthetic-private private-dialogue https://user:pass@invalid")
        usage.record_retry(error, 1)
        usage.record("openrouter", "test/model", .2, {"usage": {
            "prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8, "cost": .01,
        }})
        raise error

    result = run_provider_transaction("ai:openrouter", configured(), translate)
    assert (result.request_count, result.prompt_tokens, result.completion_tokens, result.total_tokens,
            result.cost, result.model) == (1, 5, 3, 8, .01, "test/model")
    assert result.status == "failed" and result.failure_category == "rate-limit"
    assert "retries=1" in result.message
    assert all(token not in str(result) for token in ("synthetic-private", "private-dialogue", "user:pass"))


def test_isolated_transaction():
    cfg = configured()
    original = deepcopy(cfg)

    def translate(units, src, target, provider, local, **kwargs):
        local["providers"][provider]["model"] = "changed"
        local["_runtime"]["provider_model_fallbacks"] = []
        return answer(units)

    result = run_provider_transaction("openrouter", cfg, translate)
    assert cfg == original
    assert result.model is None and result.request_count == 0
    assert result.status == "failed" and "unknown" in result.message


def test_no_contact():
    result = run_provider_transaction("openrouter", core.default_config(), lambda *a, **k: pytest.fail())
    assert result.request_count == 0 and result.status == "not-ready"
    assert "not attempted" in result.message


@pytest.mark.parametrize("backend,model", [("openai", "test/model"), ("openrouter", "other/model")])
def test_substitution(backend, model):
    def translate(units, *args, usage, **kwargs):
        usage.record(backend, model, .1)
        return answer(units)

    result = run_provider_transaction("openrouter", configured(), translate)
    assert result.status == "failed" and result.failure_category == "routing"
    assert backend in result.message and "test/model" in result.message and result.model == model
    assert "differs" in result.message
    assert result.request_count == 1 and result.structural_compliance and result.target_script_evidence


def test_composite_free():
    def translate(units, *args, usage, **kwargs):
        for route in ("free:google", "free:mymemory"):
            usage.record(route, None, .1)
        return answer(units)

    result = run_provider_transaction("free:auto", configured(), translate)
    assert result.status == "passed" and result.provider == "free" and result.request_count == 2
    assert "google_free" in result.message and "mymemory" in result.message


@pytest.mark.parametrize("change", ["extra", "missing", "reordered", "duplicate", "script", "id", "blank"])
def test_exact_cues(change):
    def translate(units, *args, usage, **kwargs):
        usage.record("google_free", None, .1)
        reply = answer(units)
        if change == "script":
            reply["3"] = "123 ،، ١٢٣"
        elif change == "id":
            reply["4"] = reply.pop("3")
        elif change == "blank":
            reply["3"] = " "
        else:
            reply["2"] = "أهلا " + {
                "extra": "<TAG_1><TAG_2><TAG_3>", "missing": "<TAG_1>",
                "reordered": "<TAG_2><TAG_1>", "duplicate": "<TAG_1><TAG_1><TAG_2>",
            }[change]
        return reply

    result = run_provider_transaction("free:google", configured(), translate)
    assert result.status == "failed" and result.request_count == 1
    assert result.structural_compliance == (change == "script")
    assert result.target_script_evidence == (change not in {"id", "blank", "script"})
    assert result.semantic_quality == "not-evaluated"


@pytest.fixture
def finalizer(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    from scripts import finalize_gui_certification_matrix
    return finalize_gui_certification_matrix


def setup_case(folder, finalizer, slug="free-google"):
    row = next(r for r in generate_core_matrix(core.default_config()) if r["case_id"] == "external-srt__" + slug)
    case = folder / "cases" / row["case_id"]
    case.mkdir(parents=True)
    source = case / "tiny.en.srt"
    source.write_text(SRT, encoding="utf-8")
    row["fixture_sha256"] = finalizer.sha256(source)
    row["planned_at"] = 1
    return row, case, source


def receipt(row):
    return dict({k: row[k] for k in ("case_id", "input", "provider_slug", "provider_value",
                                      "provider_label", "fixture_sha256", "readiness")},
                version=core.VERSION, platform="Windows", started_at=2, finished_at=4)


@pytest.mark.parametrize("reason", ["empty", "crash", "400", "403", "500", "job", "artifact"])
def test_false_preflight(tmp_path, finalizer, reason):
    row, case, source = setup_case(tmp_path, finalizer, "ai-openrouter")
    attempt = None
    if reason == "empty":
        source.unlink()
    else:
        attempt = dict(receipt(row), status="preflight-blocked", http_status=400, rejection=row["readiness"])
        if reason.isdigit():
            attempt.update(http_status=int(reason), rejection="unrelated")
        if reason == "crash":
            attempt["status"] = "runner-error"
        if reason == "job":
            attempt["job_id"] = "unexpected"
        if reason == "artifact":
            (case / "other.log").touch()
    assert finalizer.reconcile(row, case.parent, tmp_path, attempt)["status"] == "failed"


def artifacts(case, source, selector, backend, text=AR):
    output = case / "tiny.ar.srt"
    output.write_text(text, encoding="utf-8-sig")
    usage = ProviderUsage()
    usage.record(backend, "connected-agent" if backend == "agent-assisted" else None, .1)
    report = case / "tiny.nyx-report.json"
    report.write_text(json.dumps(dict(schema_version=2, job_id="job1", input_path=str(source),
                                      output_path=str(output), provider=selector, target_languages=["ar"],
                                      usage=usage.as_dict())))
    return output, report, usage.as_dict()


@pytest.mark.parametrize("issue", ["job", "selector", "backend", "fixture", "stale", "credit", "reference", "crash", "signature", "old", "model", "id", "markup"])
def test_false_translation(tmp_path, finalizer, issue):
    row, case, source = setup_case(tmp_path, finalizer)
    text = AR
    if issue == "credit":
        text = AR.replace("<i>", "").replace("</i>", "").replace("1\n", "9\n")
        text += "\n10\n00:00:07,000 --> 00:00:08,000\nTranslated by Nyx-AI-Translator\n"
    elif issue in {"id", "markup"}:
        text = add_translator_note_to_output(AR.replace("1\n", "9\n") if issue == "id"
                                             else AR.replace("<i>", "").replace("</i>", ""), ".srt")
    output, report, usage = artifacts(case, source, "openai" if issue == "selector" else "google_free",
                                  "openai" if issue == "backend" else "google_free", text)
    attempt = dict(receipt(row), created_at=3, http_status=200, request_count=1,
                   provider_request_counts=usage["provider_request_counts"], resolved_provider=row["resolved_provider"],
                   route_signature=row["route_signature"], model_sha256=None, job_id="wrong" if issue == "job" else "job1", output_sha256=finalizer.sha256(output),
                   report_sha256=finalizer.sha256(report), status="runner-error" if issue == "crash" else "completed")
    if issue == "old":
        attempt["started_at"] = .5
    if issue == "signature":
        attempt["route_signature"] = "0" * 64
    if issue == "model":
        attempt["model_sha256"] = model_digest("unexpected")
    if issue == "reference":
        source.unlink()
    if issue == "fixture":
        source.write_text(SRT.replace("Hello", "Changed"), encoding="utf-8")
    if issue == "stale":
        output.write_text(AR.replace("أهلا", "مرحبا"), encoding="utf-8-sig")
    assert finalizer.reconcile(row, case.parent, tmp_path, attempt)["status"] == "failed"


def test_invalid_plan(tmp_path, finalizer, monkeypatch):
    matrix = tmp_path / "matrix.json"
    matrix.write_text(json.dumps({"schema": 2, "version": core.VERSION, "created_at": 1, "count": 0, "rows": []}))
    runner.write_progress(tmp_path / "live-results.json", [])
    monkeypatch.setattr(sys, "argv", ["finalize", "--matrix", str(matrix), "--cases", str(tmp_path / "cases"),
                                      "--fixtures", str(tmp_path), "--json", str(tmp_path / "out.json"),
                                      "--csv", str(tmp_path / "out.csv")])
    assert finalizer.main() == 1


@pytest.mark.parametrize("category", [
    "authentication", "rate-limit", "quota", "provider-http", "provider-unavailable", "network", "timeout",
])
def test_failure_contact(category):
    def translate(*args, usage, **kwargs):
        usage.record("openrouter", "test/model", .1)
        if category == "timeout":
            raise TimeoutError("private-dialogue")
        raise ProviderError(category, "private-dialogue")

    result = run_provider_transaction("openrouter", configured(), translate)
    assert result.status == "failed" and result.request_count == 1
    assert "private-dialogue" not in result.message and "translation returned" not in result.message
    if category in {"network", "timeout"}:
        assert "response unknown" in result.message
    else:
        assert f"provider returned an error ({category})" in result.message
        assert "response unknown" not in result.message


def test_historical_registry():
    routes = {r["slug"]: r for r in public_routes(core.default_config())}
    assert routes["automatic"].get("certification_version") == "0.6.2"
    for slug, date in (("ai-openrouter", "2026-12-16"), ("free-auto", "2026-12-03")):
        assert routes[slug]["certification_date"] == "2026-07-15"
        assert routes[slug]["certification_version"] == "0.6.2"
        assert routes[slug]["limited_check_date"] == date
    assert "four ten-cue cases" in routes["free-auto"]["certification_note"]
    for detail in ("v0.6.2", "2026-07-15", "2026-12-03", "2026-12-16", "openai/gpt-6-luna", "Best"):
        assert detail in routes["ai-openrouter"]["certification_note"]
    assert routes["ai-openai"]["certification_date"] is None
    assert routes["agent-claude"]["certification_date"] == "2026-12-04"
    assert routes["agent-assisted"]["certification_date"] == "2026-07-24"
    assert all(r["historical"] for r in routes.values() if r["certification"] == "tested")
    docs = (ROOT / "docs/PROVIDER_STATUS.md").read_text(encoding="utf-8")
    for locale in ("ar", "en"):
        table = json.loads((ROOT / f"nyx_ai_translator/gui/static/locales/{locale}.json").read_bytes())["strings"]
        for r in routes.values():
            assert table[r["certification_note"]]
            if r["certification_date"]:
                assert r["certification_date"] in docs
    assert "qwen2.5:3b" in docs and "gpt-4o-mini" in docs and "Windows only" in docs


def test_gui_receipts(root, finalizer, monkeypatch):
    def translate(path, src, target, provider, cfg, *, usage, **kwargs):
        usage.record("google_free", None, .1)
        output = path.with_name("tiny.ar.srt")
        output.write_text(add_translator_note_to_output(AR, ".srt"), encoding="utf-8-sig")
        return output

    app = create_app(config_loader=core.default_config, translator=translate, job_db_path=root / "jobs.db")
    receipts = {}
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        session = Mock()
        session.post.side_effect = lambda url, json, **kw: client.post(url, json=json)
        session.get.side_effect = lambda url, **kw: client.get(url)
        for slug, status in [("ai-openrouter", "preflight-blocked"), ("free-google", "completed")]:
            row, case, source = setup_case(root, finalizer, slug)
            attempt = receipt(row)
            runner.submit(session, "", attempt, source, 5)
            assert attempt["status"] == status, attempt
            assert finalizer.reconcile(row, case.parent, root, attempt)["status"] == "passed"
            assert "Hello" not in json.dumps(attempt) and "أهلا" not in json.dumps(attempt, ensure_ascii=False)
            receipts[row["case_id"]] = attempt

    # A recorded runner error must fail, while absent attempts stay untested.
    rows = generate_core_matrix(core.default_config())
    for planned in rows:
        planned["fixture_sha256"] = finalizer.sha256(source)
    attempts = [receipts.get(r["case_id"], dict(receipt(r), status="runner-error")) for r in rows]
    plan = dict(schema=2, version=core.VERSION, count=len(rows), rows=rows, created_at=1)
    matrix = root / "matrix.json"
    matrix.write_text(json.dumps(plan))
    progress = root / "live-results.json"
    runner.write_progress(progress, attempts[::-1])
    monkeypatch.setattr(sys, "argv", ["finalize", "--matrix", str(matrix), "--cases", str(root / "cases"),
                                      "--fixtures", str(root), "--json", str(root / "out.json"),
                                      "--csv", str(root / "out.csv")])
    assert finalizer.main() == 1
    report = json.loads((root / "out.json").read_bytes())
    assert (report["real_outputs"], report["preflight_blocks"], report["failed"]) == (1, 1, len(rows) - 2)
    assert report["complete"] is True and report["not_run"] == 0
    scoped = list(receipts.values())
    invalid = dict(plan, rows=rows[1:], count=len(rows) - 1)
    with pytest.raises(ValueError):
        finalizer.reconcile_matrix(invalid, dict(schema=2, rows=scoped, count=2), root / "cases", root)
    runner.write_progress(progress, scoped)
    assert finalizer.main() == 0
    report = json.loads((root / "out.json").read_bytes())
    assert report["complete"] is False and report["not_run"] == len(rows) - 2
    assert (report["passed"], report["failed"], report["real_outputs"], report["preflight_blocks"]) == (2, 0, 1, 1)
    assert all(r["status"] == ("passed" if r["case_id"] in receipts else "not-run") for r in report["rows"])
    assert (root / "out.csv").read_text(encoding="utf-8-sig").count("not-run") == len(rows) - 2
    runner.write_progress(progress, scoped + [attempts[0]])
    assert finalizer.main() == 1
    report = json.loads((root / "out.json").read_bytes())
    assert (report["failed"], report["not_run"], report["complete"]) == (1, len(rows) - 3, False)
    runner.write_progress(progress, [])
    assert finalizer.main() == 1
    assert json.loads((root / "out.json").read_bytes())["not_run"] == len(rows)
    for bad in (attempts + attempts[:1], scoped + scoped[:1], [dict(scoped[0], case_id="unknown")],
                [dict(scoped[0], job_id=scoped[1]["job_id"]), scoped[1]]):
        with pytest.raises(ValueError):
            finalizer.reconcile_matrix(plan, dict(schema=2, rows=bad, count=len(bad)), root / "cases", root)


@pytest.mark.parametrize("slug,backend", [("free-libretranslate", "libretranslate"), ("agent-claude", "agent-assisted"),
                                          ("automatic", "free:google")])
def test_completed_alias(tmp_path, finalizer, slug, backend, monkeypatch):
    row, case, source = setup_case(tmp_path, finalizer, slug)
    row.update(readiness="configured", expected="real-output")
    output, report, usage = artifacts(case, source, row["provider_value"], backend)
    attempt = dict(receipt(row), job_id="job1", http_status=200)
    job = dict(id="job1", created_at=3, route_signature=row["route_signature"], usage=usage, state="completed",
               summary=dict(provider=row["provider_value"], resolved_provider=row["resolved_provider"],
                            target_languages=["ar"], input_path=str(source)),
               target_hashes={"ar": {"source": row["fixture_sha256"], "output": finalizer.sha256(output)}},
               report_sha256=finalizer.sha256(report), output_path=str(output), report_path=str(report),
               message="private-dialogue https://user:pass@invalid")
    if slug == "agent-claude":
        from scripts import complete_gui_agent_cases as helper
        waiting = dict(job, state="waiting-agent")
        runner.record_job(attempt, waiting, source)
        results = tmp_path / "live-results.json"
        runner.write_progress(results, [attempt])
        (tmp_path / "agent-simple-translations.json").write_text(json.dumps({"1": "أهلا"}))
        monkeypatch.setitem(sys.modules, "requests", Mock())
        monkeypatch.setattr(helper, "wait_for_state", Mock(side_effect=[waiting, job]))
        batch = dict(batch_id="one", required_response={"translations": {"required_ids": ["1"]}})
        agent = Mock(side_effect=[{"result": {"batch": batch}}, {}])
        monkeypatch.setattr(helper, "run_agent", agent)
        monkeypatch.setattr(sys, "argv", ["complete", "--results", str(results), "--translations", str(tmp_path)])
        assert helper.main() == 0
        assert agent.call_count == 2 and not Path(agent.call_args.args[1][-1]).exists()
        attempt, = json.loads(results.read_bytes())["rows"]
        assert attempt["agent_source"] == "supplied-mapping"
        assert not list(case.glob("*agent-batch*"))
    else:
        runner.record_job(attempt, job, source)
    assert "private-dialogue" not in str(attempt) and "user:pass" not in str(attempt)
    assert finalizer.reconcile(row, case.parent, tmp_path, attempt)["status"] == "passed"

@pytest.mark.parametrize("code", [400, 403, 500])
def test_http_error_is_not_a_configuration_block(tmp_path, finalizer, code):
    row, case, source = setup_case(tmp_path, finalizer, "ai-openrouter")
    attempt = receipt(row)
    session = Mock()
    response = session.post.return_value
    response.status_code = code
    response.json.return_value = {"error": "unrelated private-dialogue https://user:pass@invalid"}
    runner.submit(session, "", attempt, source, 1)
    assert session.post.call_count == 1 and not session.get.called
    assert attempt["status"] == "unexpected-response" and "private-dialogue" not in str(attempt)


def test_frozen_matrix_and_private_endpoint(tmp_path):
    from nyx_ai_translator.gui.certification import CORE_CERTIFICATION_INPUTS

    for spec in CORE_CERTIFICATION_INPUTS:
        (tmp_path / spec.fixture).write_text(SRT, encoding="utf-8")
    cfg = configured()
    cfg["providers"]["custom_openai"].update(base_url="https://user:pass@invalid", model="private-name")
    rows = generate_core_matrix(cfg, tmp_path)
    assert all(r["fixture_sha256"] for r in rows)
    assert not any(x in str(rows) for x in ("synthetic-private", "user:pass", "private-name", "Hello"))
