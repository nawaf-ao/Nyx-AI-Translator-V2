"""Captured local requests only. No provider keys or settings are loaded."""
from io import BytesIO
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

from nyx_ai_translator import core, diagnostics
from nyx_ai_translator.models import ProviderError, ProviderUsage, TranslationUnit
from nyx_ai_translator.pipeline import control
from nyx_ai_translator.pipeline.batch_plan import estimate_paths
from nyx_ai_translator.pipeline.context import estimate_context_tokens
from nyx_ai_translator.providers import http
from nyx_ai_translator.providers.capabilities import provider_capabilities
from nyx_ai_translator.providers.discovery import discover_models
from nyx_ai_translator.providers.evidence import PROVIDER_ROUTES, historical_status

TEN = Path(__file__).parent / "fixtures/phase31/ten.srt"


def cues(*texts):
    return [TranslationUnit(str(i), text, text) for i, text in enumerate(texts, 1)]


@pytest.fixture
def route(monkeypatch, tmp_path):
    cfg = core.default_config()
    for name in ("openai", "openrouter", "deepl", "gemini", "ollama"):
        cfg["providers"][name].update(api_key="synthetic", enabled=True)
    cfg["general"].update(add_translator_note=False, request_interval=0, parallel=1)
    calls = []
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(control, "retry_wait", lambda *_: None)

    def install(answer):
        def send(req, **kwargs):
            calls.append(req)
            return BytesIO(json.dumps(answer(req, len(calls))).encode())
        monkeypatch.setattr(http, "open_provider_request", send)

    install(lambda *_: pytest.fail("unexpected transport"))
    return cfg, install, calls


def fields(req):
    return parse_qs(req.data.decode())


def rows(texts):
    return {"translations": [{"text": t} for t in texts]}


def test_deepl_context_cap_and_order(route):
    cfg, install, calls = route
    units = cues(*(f"line {i}" for i in range(54)))
    for unit in units[51:53]:
        unit.tags["__deepl_context__"] = "neighbor"
    install(lambda req, n: rows(["fr " + t for t in fields(req)["text"]]))
    usage = ProviderUsage()
    assert core.translate_deepl(units, "en", "fr", cfg, usage=usage) == {u.id: "fr " + u.text for u in units}
    assert [len(fields(r)["text"]) for r in calls] == [50, 1, 2, 1]
    assert [fields(r).get("context") for r in calls] == [None, None, ["neighbor"], None]
    assert usage.request_count == 4


def test_deepl_body_limit(route):
    cfg, install, calls = route
    install(lambda req, n: rows(["oui"] * len(fields(req)["text"])))
    core.translate_deepl(cues("界" * 8000, "界" * 8000, "short"), "en", "fr", cfg)
    assert len(calls) == 2 and all(len(r.data) <= 128 * 1024 for r in calls)
    with pytest.raises(ProviderError, match="too large"):
        core.translate_deepl(cues("界" * 15000), "en", "fr", cfg)
    assert len(calls) == 2


@pytest.mark.parametrize("bad", [[], ["one"], ["one", "two", "three"], ["one", "\ud800"]])
def test_invalid_deepl_group(route, bad):
    cfg, install, calls = route
    install(lambda *_: rows(bad))
    with pytest.raises(ProviderError) as failure:
        core.translate_deepl(cues("a", "b"), "en", "fr", cfg)
    assert failure.value.category == "malformed-response" and len(calls) == 1


def test_deepl_ass_breaks_and_repair(route):
    cfg, install, calls = route
    units = cues("Hello<ASS_BREAK_1>friend", "Look<ASS_BREAK_1>here", "<TAG_1>Hi<TAG_2>")
    replies = [["ami", "ici"], ["Bonjour ami", "Regarde ici", "Salut"], ["Salut"]]
    install(lambda req, n: rows(replies[n-1]))
    result = core.translate_deepl(units, "en", "fr", cfg)
    assert list(result.values()) == ["Bonjour<ASS_BREAK_1>ami", "Regarde<ASS_BREAK_1>ici", "<TAG_1>Salut<TAG_2>"]
    assert [fields(r)["text"] for r in calls] == [["friend", "here"], [u.text for u in units], ["Hi"]]


def test_deepl_auth_hint(route):
    cfg, install, calls = route
    def reject(req, n):
        raise HTTPError(req.full_url, 403, "private", {}, BytesIO())
    install(reject)
    with pytest.raises(ProviderError, match="Free.*Pro") as failure:
        core.translate_deepl(cues("a"), "en", "fr", cfg)
    assert failure.value.status == 403 and len(calls) == 1


def test_deepl_resume(route, tmp_path):
    cfg, install, calls = route
    source = tmp_path / "two.en.srt"
    source.write_text("".join(f"{i}\n00:00:{s:02},000 --> 00:00:{s+1:02},000\nHello number {i}.\n\n"
                              for i, s in enumerate((1, 2, 20, 21), 1)), encoding="utf8")
    def answer(req, n):
        if n == 2:
            raise control.JobStopped()
        return rows(["Bonjour " + t[-2:] for t in fields(req)["text"]])
    install(answer)
    def estimate():
        return core.estimate_file(source, cfg=cfg, provider="deepl", source_language="en", targets=("fr",), resume=True)
    assert estimate()["components"]["translation_requests"] == 2 and not calls
    with pytest.raises(control.JobStopped):
        core.translate_subtitle_file(source, "en", "fr", "deepl", cfg, resume=True)
    assert estimate()["components"]["translation_requests"] == 1
    output = core.translate_subtitle_file(source, "en", "fr", "deepl", cfg, resume=True)
    assert len(calls) == 3 and calls[1].data == calls[2].data
    assert output.read_text("utf8").count("Bonjour") == 4
    reference = core.translate_subtitle_file(source, "en", "fr", "deepl", cfg, resume=False)
    assert reference.read_bytes() == output.read_bytes()
    assert [r.data for r in calls[3:]] == [calls[0].data, calls[1].data]


@pytest.mark.parametrize("completed", [0, 1])
def test_nearby_backup_batches_only_remaining_cues(route, tmp_path, completed):
    cfg, install, calls = route
    cfg["general"].update(context_memory="nearby", fallback_providers=["openai"])
    cfg["_runtime"] = {"explicit_quality_controls": ["context_memory"]}
    path = tmp_path / "nearby.en.srt"
    path.write_text("".join(f"{i}\n00:00:0{i},000 --> 00:00:0{i+1},000\nThe train is here {i}.\n\n"
                            for i in range(1, 6)), encoding="utf8")
    paid = []

    def answer(req, n):
        if "deepl" in req.host:
            assert len(fields(req)["text"]) == 1 and fields(req)["context"]
            if n <= completed:
                return rows(["Le train arrive 1."])
            raise HTTPError(req.full_url, 456, "", {}, BytesIO())
        prompt = json.loads(req.data)["messages"][-1]["content"]
        ids = [u["id"] for u in json.loads(prompt.split("Translate all subtitle text:\n")[-1])]
        paid.append(ids)
        return {"choices": [{"message": {"content": json.dumps({i: f"Le train arrive {i}." for i in ids})}}]}

    install(answer)
    estimate = core.estimate_file(path, cfg=cfg, provider="deepl", source_language="en", targets=("fr",))
    trace = {}
    core.translate_subtitle_file(path, "en", "fr", "deepl", cfg, trace=trace, resume=True)
    assert paid == [[str(i) for i in range(completed + 1, 6)]]
    assert len(calls) == completed + 2
    assert trace["provider_fallback_events"][-1]["cue_ids"] == paid[0]
    assert estimate["components"]["translation_requests"] == trace["estimate"]["estimated_requests"] == 5


def test_deepl_failed_boundary_never_rebills_full_group(route, tmp_path):
    cfg, install, calls = route
    path = tmp_path / "break.en.ass"
    header = TEN.with_suffix(".ass").read_text("utf8").split("Comment:")[0]
    path.write_text(header + "".join(
        f"Dialogue: 0,0:00:0{i}.00,0:00:0{i+1}.00,Veil-ASS,,0,0,0,,Hello {i}\\Nfriend\n"
        for i in (1, 2)), encoding="utf8")
    texts = []

    def answer(req, n):
        batch = fields(req)["text"]
        texts.append(batch)
        if batch == ["friend", "friend"]:
            if texts.count(batch) == 1:
                raise HTTPError(req.full_url, 456, "", {}, BytesIO())
            return rows(["ami", "ami"])
        return rows(["Bonjour 1 ami", "Bonjour 2 ami"])

    install(answer)
    with pytest.raises(ProviderError, match="quota"):
        core.translate_subtitle_file(path, "en", "fr", "deepl", cfg, resume=True)
    output = core.translate_subtitle_file(path, "en", "fr", "deepl", cfg, resume=True)
    assert output.read_text("utf8").count("\\Nami") == 2
    assert sum("Hello" in batch[0] for batch in texts) == 1


def test_invalid_unresolved_is_not_blocked(route, tmp_path, monkeypatch):
    cfg, _, _ = route
    source = tmp_path / "one.en.srt"
    source.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello!\n", encoding="utf8")
    def unresolved(units, *args, usage, **kw):
        usage.unresolved_cue_ids.extend(u.id for u in units)
        return {u.id: u.text for u in units}
    monkeypatch.setattr(core, "translate_units", unresolved)
    with pytest.raises(ProviderError) as failure:
        core.translate_subtitle_file(source, "en", "fr", "openai", cfg)
    assert failure.value.category == "validation"


def test_google_outage_and_unresolved_source(route):
    cfg, install, calls = route
    def answer(req, n):
        if "google" in req.host:
            raise HTTPError(req.full_url, 503, "", {}, BytesIO())
        return {"responseData": {"translatedText": "Salut"}}
    install(answer)
    assert core.translate_free(cues("a", "b"), "en", "fr") == {"1": "Salut", "2": "Salut"}
    assert len(calls) == 5
    install(lambda *_: {})
    with pytest.raises(ProviderError, match="Google"):
        core.translate_free(cues("a"), "auto", "fr")


def test_capabilities_and_evidence():
    assert provider_capabilities("local:ollama").supports_usage_reporting
    assert not any(provider_capabilities(p).supports_native_glossary for p in ("deepl", "google_cloud", "azure"))
    route = next(r for r in PROVIDER_ROUTES if r.canonical == "deepl")
    assert "endpoint" in route.setup_fields and route.certification != "tested"
    assert route.evidence()["certification_date"] == "2026-07-15"
    assert "unverified" in historical_status("deepl")
    assert historical_status("ai:deepl") == historical_status("deepl")
    assert historical_status("custom_openai") == "not-recorded"
    assert core.provider_setup_status("deepl", {"providers": {"deepl": {"api_key": "synthetic"}}}) == "needs server URL"


def test_gemini_pagination(route):
    cfg, _, _ = route
    seen = []
    def page(url, **kwargs):
        seen.append(parse_qs(urlsplit(url).query))
        return {"models": [{"name": "models/" + m, "supportedGenerationMethods": ["generateContent"]}
                           for m in (["a", "b"] if len(seen) == 1 else ["b", "c"])],
                "nextPageToken": "t+?" if len(seen) == 1 else ""}
    assert [m.id for m in discover_models("gemini", cfg, json_get=page)] == ["a", "b", "c"]
    assert seen == [{"pageSize": ["1000"]}, {"pageSize": ["1000"], "pageToken": ["t+?"]}]
    def cycle(*a, **kw):
        return {"models": [], "nextPageToken": "secret-token"}
    with pytest.raises(RuntimeError, match="incomplete") as error:
        discover_models("gemini", cfg, json_get=cycle)
    assert "secret-token" not in str(error.value)
    pages = []
    def endless(*args, **kwargs):
        pages.append(1)
        return {"models": [], "nextPageToken": str(len(pages))}
    with pytest.raises(RuntimeError, match="incomplete"):
        discover_models("gemini", cfg, json_get=endless)
    assert len(pages) == 10


def test_incomplete_prices_not_free(route):
    cfg, _, _ = route
    rates = [{"request": "1"}, {"prompt": "0"}, {"prompt": 0, "completion": 0, "request": 1},
             {"prompt": False, "completion": "0"}, {"prompt": "0.00", "completion": "0"}]
    result = discover_models("openrouter", cfg, json_get=lambda *_a, **_k: {
        "data": [{"id": str(i), "pricing": p} for i, p in enumerate(rates)]})
    assert [m.free for m in result] == [False, None, False, None, True]


def test_support_counters_and_numeric_ids():
    for uid in ("401", "429", "503"):
        assert diagnostics.classify_exception(ValueError("missing cue ID " + uid))[0] == "invalid_input"
    values = dict(prompt_tokens=3, completion_tokens=4, cached_tokens=1, network_attempt_count=2,
                  cost=.01, retry_count=1, missing_usage_requests=0, validation_split_count=2)
    assert diagnostics._safe_job_summary({"usage": {**values, "secret": 42, "retries": True}})["usage"] == values


@pytest.mark.parametrize("provider,rates", [("openai", (None, 1)), ("openai", (-1, 1)), ("openai", (True, 1)),
                                            ("openai", (1, float("nan"))), ("deepl", (1, 2)),
                                            ("custom_openai", (None, None)), ("ollama", (None, None))])
def test_unknown_prices(route, provider, rates):
    cfg, _, _ = route
    est = core.estimate_file(TEN, *rates, cfg=cfg, provider=provider, source_language="en", targets=("fr", "ar"))
    assert est["estimated_cost"] is est["estimated_cost_all_targets"] is None and est["price_basis"]


def test_shared_and_separate_pricing(route):
    cfg, _, _ = route
    cfg["providers"]["openrouter"]["model"] = "openai/gpt-6-luna"
    cfg["general"].update(full_review=True, best_review_model="openai/gpt-6-luna")
    def estimate(**kw):
        return estimate_paths([TEN, TEN], cfg, "openrouter", "en", ("fr", "ar"), input_price=1, output_price=2, **kw)
    est = estimate()
    assert est["full_review"] and est["estimated_cost_all_targets"] == pytest.approx(
        (est["estimated_input_tokens_all_targets"] + 2 * est["estimated_output_tokens_all_targets"]) / 1e6)
    assert est["estimated_requests"] == sum(est["components"].values())
    cfg["general"]["best_review_model"] = "other/model"
    assert estimate()["estimated_cost"] is None
    cfg["general"].update(full_review=False, fallback_providers=["openai"])
    assert estimate()["estimated_cost"] is None
    cfg["general"].update(fallback_providers=[], review_provider="openrouter", reviewer_consent=True)
    assert estimate()["estimated_cost"] > 0
    cfg["general"]["review_model"] = "other/model"
    mixed = estimate()
    assert mixed["estimated_cost"] > 0 and mixed["estimated_cost_all_targets"] is None
    assert "separate charges" in mixed["price_basis"]
    cfg["general"]["review_model"] = ""
    assert estimate(pending_files=1)["estimated_cost_all_targets"] is None
    assert core.estimate_file(TEN, 0, 0, cfg=cfg, provider="openrouter")["estimated_cost"] == 0


def test_dormant_reviewer_pricing(route):
    cfg, _, _ = route
    cfg["general"].update(review_provider="openrouter", review_model="other", reviewer_consent=True)
    def estimate(target):
        return core.estimate_file(TEN, 1, 2, cfg=cfg, provider="openai", source_language="en", targets=(target,))
    assert estimate("fr")["estimated_cost"] > 0
    assert estimate("ar")["estimated_cost"] is None  # Smart Check can request an address review.
    cfg["general"]["default_quality"] = "refined"
    assert estimate("fr")["estimated_cost"] is None


def test_loopback_is_not_pricing_evidence(route):
    cfg, _, _ = route
    for provider in ("ollama", "argos", "libretranslate"):
        cfg["providers"][provider].update(enabled=True, base_url="http://127.0.0.1:8080")
        result = core.estimate_file(TEN, cfg=cfg, provider=provider, source_language="en", targets=("fr",))
        assert result["estimated_cost"] is None
    cfg["providers"]["argos"]["base_url"] = ""
    assert core.estimate_file(TEN, cfg=cfg, provider="argos", source_language="en", targets=("fr",))["estimated_cost"] == 0


def test_reported_cache_share():
    usage = ProviderUsage()
    before = usage.as_dict()
    usage.record("openrouter", "test", 0, {"usage": {"prompt_tokens": 20, "cached_tokens": 5}})
    assert usage.translation_delta(before)["cached_input_share"] == .25
    usage.record("openrouter", "test", 0, {"usage": {"prompt_tokens": 1, "cached_tokens": 99}})
    assert usage.translation_delta(before).get("cached_input_share") is None


@pytest.mark.parametrize("provider,expected", [("free", 4), ("google_free", 4), ("deepl", 2),
                                                  ("google_cloud", 1), ("azure", 1)])
def test_marker_dispatch_vs_estimate(route, tmp_path, provider, expected):
    cfg, install, calls = route
    cfg["providers"]["azure"].update(enabled=True, endpoint="https://example.invalid", region="here", api_key="synthetic")
    cfg["providers"]["google_cloud"].update(enabled=True, api_key="synthetic")
    source = tmp_path / "pair.en.ass"
    header = TEN.with_suffix(".ass").read_text("utf8").split("Comment:")[0]
    source.write_text(header + "".join(
        f"Dialogue: 0,0:00:0{i}.00,0:00:0{i+1}.00,Veil-ASS,,0,0,0,,Hello {i}\\Nfriend\n"
        for i in (1, 2)), encoding="utf8")
    def answer(req, n):
        if provider == "deepl":
            return rows(["ami" if t == "friend" else "Bonjour ami" for t in fields(req)["text"]])
        if provider in ("free", "google_free"):
            return [[["ami" if n % 2 == 0 else "Bonjour ami"]]]
        text = "Bonjour<ASS_BREAK_1>ami"
        if provider == "google_cloud":
            return {"data": {"translations": [{"translatedText": text}] * 2}}
        return [{"translations": [{"text": text}]}] * 2
    install(answer)
    estimate = core.estimate_file(source, cfg=cfg, provider=provider, source_language="en", targets=("fr",))
    assert not calls
    trace = {}
    output = core.translate_subtitle_file(source, "en", "fr", provider, cfg, trace=trace)
    assert output.read_text("utf8").count("Bonjour\\Nami") == 2
    assert len(calls) == expected == estimate["components"]["translation_requests"]
    assert trace["estimate"]["estimated_requests"] == expected


@pytest.mark.parametrize("provider,limit", [("ollama", 0), ("openai", 2048), ("openrouter", 0)])
def test_payload_plan(route, tmp_path, provider, limit):
    cfg, install, calls = route
    cfg["providers"]["openrouter"]["model"] = "anthropic/example"
    cfg["general"].update(request_token_limit=limit, context_memory="none", scene_aware_batching=False)
    cfg["_runtime"] = {"explicit_quality_controls": ["context_memory"]}
    source = tmp_path / "eight.en.srt"
    source.write_text("".join(f"{i}\n00:00:0{i},000 --> 00:00:0{i+1},000\n{'hello ' * 50}{i}.\n\n"
                              for i in range(1, 9)), encoding="utf8")
    def answer(req, n):
        payload = json.loads(req.data)
        items = json.loads(payload["messages"][-1]["content"].split("Translate all subtitle text:\n")[-1])
        message = {"content": json.dumps({u["id"]: "Bonjour " + u["id"] for u in items})}
        return {"message": message} if provider == "ollama" else {"choices": [{"message": message}]}
    install(answer)
    estimate = core.estimate_file(source, cfg=cfg, provider=provider, source_language="en", targets=("fr",))
    assert not calls
    trace = {}
    core.translate_subtitle_file(source, "en", "fr", provider, cfg, trace=trace)
    assert len(calls) == estimate["components"]["translation_requests"] == trace["estimate"]["estimated_requests"]
    assert len(calls) == (4 if limit else 1)
    actual = sum(estimate_context_tokens(json.dumps(value, ensure_ascii=False))
                 for req in calls for key, value in json.loads(req.data).items() if key in ("messages", "format"))
    assert estimate["estimated_input_tokens"] == actual


def test_preview_price_and_deepl_consent(route, tmp_path):
    from fastapi.testclient import TestClient
    from nyx_ai_translator.gui.app import create_app

    cfg, _, calls = route
    saves = []
    app = create_app(config_loader=lambda: cfg, config_saver=saves.append, job_db_path=tmp_path / "gui.db")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        from nyx_ai_translator.gui.contracts import GuiJobSpec, JobState
        from nyx_ai_translator.gui.jobs import JobRecord
        usage = ProviderUsage()
        usage.record("free:google", None, 0)
        app.state.nyx_runtime.jobs._persist(JobRecord(
            "free-only", GuiJobSpec(input_path=str(TEN), provider="free"), JobState.COMPLETED, usage=usage.as_dict()))
        assert app.state.nyx_runtime.jobs.get("free-only")
        row, = client.get("/api/benchmarks").json()["rows"]
        assert row["no_fee"] and row["cost"] == 0 and row["tokens"] is None
        payload = dict(input_path=str(TEN), provider="openai", target_languages=["fr"],
                       price_input_per_million=1, price_output_per_million=2)
        result = client.post("/api/estimate", json=payload).json()
        assert result["estimated_provider_fee"] == result["estimated_cost"] > 0
        payload.update(provider="local:ollama", price_input_per_million=None, price_output_per_million=None)
        assert client.post("/api/estimate", json=payload).json()["estimated_provider_fee"] is None
        endpoint = "https://api.deepl.com/v2/translate"
        url = "/api/providers/ai-deepl/configure"
        response = client.post(url, json={"endpoint": endpoint})
        assert response.json()["code"] == "endpoint-consent-required" and not saves
        response = client.post(url, json={"endpoint": endpoint, "confirm_endpoint_change": True})
        assert response.status_code == 200 and "synthetic" not in response.text
        assert saves[-1]["providers"]["deepl"]["endpoint"] == endpoint and not calls


def test_observed_cost_incomplete(tmp_path):
    import sqlite3
    from types import SimpleNamespace
    from nyx_ai_translator.gui.jobs import GuiJobService
    from nyx_ai_translator.providers.benchmark import benchmark_matrix

    manifest = tmp_path / "manifest.db"
    with sqlite3.connect(manifest) as db:
        db.executescript("CREATE TABLE events(job_id, details_json, created_at, event); "
                         "CREATE TABLE jobs(id, run_id); INSERT INTO jobs VALUES(1, 'r');")
        for usage in [{"request_count": 1, "cost": .25}, {"request_count": 1, "total_tokens": 10}]:
            db.execute("INSERT INTO events VALUES(1, ?, 1, 'pipeline-trace')", (json.dumps({"usage": usage}),))
    db.close()
    totals = GuiJobService._folder_usage(SimpleNamespace(created_at=0), manifest, "r", [])
    assert totals["request_count"] == 2 and totals["cost"] is None and totals["total_tokens"] is None
    incomplete = {"cost": .25, "incomplete_metrics": ["cost"]}
    assert benchmark_matrix([{"usage": incomplete}])[0]["cost"] is None
    assert core.estimate_actual_comparison({}, incomplete)["actual_cost"] is None
    for name in ("free:google", "free:mymemory", "google_free", "mymemory"):
        free = {"provider": name, "request_count": 1}
        assert benchmark_matrix([{"usage": free}])[0]["cost"] == 0
    from nyx_ai_translator.models import add_observation
    totals = {}
    local = ProviderUsage()
    local.record("argos", "en->fr", 0, no_fee=True)
    add_observation(totals, local.as_dict(), "cost")
    add_observation(totals, {"provider": "mixed", "request_count": 2,
                            "provider_request_counts": {"free:google": 1, "free:mymemory": 1}}, "cost")
    assert totals["no_fee"] and totals["cost"] == 0
    add_observation(totals, {"provider": "argos", "request_count": 1}, "cost")
    assert not totals.get("no_fee") and totals["cost"] is None
    mixed = {"provider": "mixed", "request_count": 2, "provider_request_counts": {"free:google": 1, "openai": 1}}
    assert benchmark_matrix([{"routing": {"provider": "free"}, "usage": mixed}])[0]["cost"] is None


def test_deepl_explicit_size_reduction(route):
    cfg, install, calls = route
    def answer(req, n):
        if n == 1:
            raise HTTPError(req.full_url, 413, "too large", {}, BytesIO())
        return rows(["Merci"])
    install(answer)
    assert core.translate_units(cues("a", "b"), "en", "fr", "deepl", cfg) == {"1": "Merci", "2": "Merci"}
    assert [len(fields(r)["text"]) for r in calls] == [2, 1, 1]


def test_oversized_singleton_offline(route, tmp_path):
    cfg, _, calls = route
    source = tmp_path / "large.srt"
    source.write_text("1\n00:00:00,000 --> 00:00:03,000\n" + "中" * 3000, encoding="utf8")
    cfg["general"]["request_token_limit"] = 1024
    result = core.estimate_file(source, 1, 2, provider="openai", cfg=cfg)
    assert result["batch_plan"][0]["request_limit_exceeded"]
    assert result["estimated_cost"] is None and result["estimated_requests"] == 0 and not calls


def test_gemini_two_files_two_targets_one_memory_hit(route, tmp_path):
    from nyx_ai_translator.pipeline.memory import TranslationMemory, context_fingerprint
    cfg, install, calls = route
    paths = [tmp_path / f"{n}.en.srt" for n in range(2)]
    for n, path in enumerate(paths):
        path.write_text(f"1\n00:00:00,000 --> 00:00:01,000\nHello from station {n}.\n", encoding="utf8")
    units = core.parse_subtitle_text(paths[0].read_text("utf8"), ".srt").units
    db = tmp_path / "approved.sqlite"
    cfg["general"].update(translation_memory=str(db), character_name_style="off")
    with TranslationMemory(db) as memory:
        entry = memory.propose(units[0].text, "Bonjour 0.", "en", "fr", context_fingerprint(units, 0))
        memory.set_status(entry, "approved")
    targets = ("fr", "es")
    first = estimate_paths(paths, cfg, "gemini", "en", targets)
    total = estimate_paths(paths, cfg, "gemini", "en", targets, aggregate=True)
    assert first["estimated_requests"] == 1 and not calls
    install(lambda *_: {"candidates": [{"content": {"parts": [{"text": '{"1":"Bonjour."}'}]}}]})
    for target in targets:
        for path in paths:
            core.translate_subtitle_file(path, "en", target, "gemini", cfg)
    assert len(calls) == total["estimated_requests"] == 3
    assert total["estimated_input_tokens"] == sum(
        estimate_context_tokens(json.loads(req.data)["contents"][0]["parts"][0]["text"]) for req in calls)
