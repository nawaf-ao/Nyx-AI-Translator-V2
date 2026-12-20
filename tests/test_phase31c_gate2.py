"""Gate 2 regressions. No real provider, keyring, configuration or media."""
from contextlib import contextmanager
from io import BytesIO
import json
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from threading import Event
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from phase31b_gate5_support import repo_work

from nyx_ai_translator import core, credentials, diagnostics, security
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.models import ProviderError
from nyx_ai_translator.pipeline import checkpoint, folder_workers, privacy
from nyx_ai_translator.providers import http, routing
from nyx_ai_translator.reports.bilingual import BilingualReview
from nyx_ai_translator.reports.review_dispatch import review_step, dispatch_status
from test_phase31_gate0c_review_boundary import pair
from nyx_ai_translator.providers import discovery, glossary_analysis, self_test
from nyx_ai_translator.reports.review_dispatch import openrouter_sender
from phase31_support import FIXTURES, _offline_guard, record_provider_requests
from test_phase14_gate1_credentials import FakeStore


@pytest.fixture(autouse=True)
def vault(tmp_path, monkeypatch):
    import platform
    platform.system()  # Windows version discovery can invoke a shell on the first call.
    store = FakeStore()
    monkeypatch.setattr(credentials, "default_store", lambda: store)
    monkeypatch.setattr(credentials, "_SESSION_CREDENTIALS", {})
    monkeypatch.setattr(core, "config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path)
    with _offline_guard(deny_dispatch=False):
        yield store


@pytest.fixture
def units():
    return core.parse_subtitle_text((FIXTURES / "ten.srt").read_text(encoding="utf-8-sig"), ".srt").units


@contextmanager
def gui(tmp_path):
    with TestClient(create_app(job_db_path=tmp_path / "jobs.db"), base_url="http://127.0.0.1") as client:
        client.get("/")
        yield client


def test_i6_environment_source_without_overlay_history(vault, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "temporary-value")
    cfg = core.load_config()
    # An ordinary provider settings copy may lack the transient override history.
    credentials.prepare_for_persistence({"providers": cfg["providers"]})
    assert not vault.values, "environment key was written to the vault"


def test_i58_google_key_absent_from_url(units):
    cfg = core.default_config()
    cfg["providers"]["google_cloud"]["api_key"] = "synthetic"
    def reply(req):
        values = [{"translatedText": s} for s in json.loads(req.data)["q"]]
        return BytesIO(json.dumps({"data": {"translations": values}}).encode())

    with record_provider_requests(reply) as requests:
        core.translate_google_cloud(units, "en", "ar", cfg)
    assert requests and all("key=" not in req.full_url for req in requests), "Google credential in URL"
    assert all(req.get_header("X-goog-api-key") for req in requests)


def test_i60_header_and_transaction_redaction():
    for name in ("DeepL-Auth-Key", "x-goog-api-key:", "Ocp-Apim-Subscription-Key:"):
        assert "xyz" not in security.redact_text(name + " xyz"), "authentication value exposed"
    cfg = core.default_config()
    marker = "synthetic-private-value"
    cfg["providers"]["openrouter"].update(enabled=True, api_key=marker)
    fail = Mock(side_effect=ValueError(marker))
    assert marker not in str(discovery.provider_health("openrouter", cfg, json_get=fail))
    assert marker not in str(self_test.run_provider_transaction("openrouter", cfg, fail))


def test_i147_gui_endpoint_requires_consent(tmp_path, vault):
    vault.values["openrouter"] = "stored"
    with gui(tmp_path) as client:
        response = client.post("/api/providers/ai-openrouter/configure", json={"base_url": "https://other.invalid"})
        assert response.status_code == 400, "existing key silently retargeted"
        assert response.json()["code"] == "endpoint-consent-required"
    assert not core.config_path().exists()


def test_i147_import_with_dormant_vault_key(vault):
    vault.values["azure"] = "stored"
    cfg = core.default_config()
    cfg["providers"]["azure"]["credential_mode"] = "environment"
    imported = core.export_transferable_settings(cfg)
    imported["providers"]["azure"]["endpoint"] = "https://changed.invalid"
    with pytest.raises(ValueError, match="existing credential"):
        core.import_transferable_settings(imported, cfg)


def test_i153_clear_survives_mode_switch_and_recovery(vault):
    vault.values["openai"] = "stored"
    cfg = core.default_config()
    cfg["providers"]["openai"].update(credential_mode="plaintext", api_key="previous")
    core.save_config(cfg)
    credentials.clear_credential(cfg, "openai")
    core.save_config(cfg)
    assert not vault.values, "previous vault key survived clear"
    assert "previous" not in core.config_backup_path().read_text(encoding="utf8")
    core.config_path().write_text("{", encoding="utf8")
    with pytest.warns(RuntimeWarning):
        assert not core.load_config()["providers"]["openai"]["api_key"]


@pytest.mark.parametrize("stage", ["review", "glossary"])
def test_i162_auxiliary_restrictions_and_controller(units, stage, monkeypatch):
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(api_key="synthetic", provider_order=["only"], allow_fallbacks=False)
    controller = object()
    cfg["_runtime"] = {"adaptive_concurrency_controller": controller}
    send = Mock(return_value={"choices": [{"message": {"content": "[]"}}]})
    monkeypatch.setattr(core, "json_http", send)
    if stage == "review":
        openrouter_sender(cfg)({"provider": {"allow_fallbacks": False}})
    else:
        glossary_analysis.analyze_glossary_with_provider(units, "ar", "openrouter", cfg, json_http=send)
    assert send.call_args.args[1].get("provider") == {"order": ["only"], "allow_fallbacks": False}
    assert send.call_args.kwargs.get("concurrency_controller") is controller


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("destination", ["https://other.invalid/request", "http://same.invalid/request"])
@pytest.mark.parametrize("method", ["get", "post", "form"])
def test_redirect_refused_by_urllib(monkeypatch, code, destination, method, units):
    calls = []
    url = "https://same.invalid/translate"
    def receive(handler, request):
        calls.append(request)
        assert len(calls) == 1, "redirect was followed"
        response = BytesIO()
        response.code = code
        response.msg = "redirect"
        response.info = lambda: response.headers
        response.headers = Message()
        response.headers["Location"] = destination
        return response

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", receive)
    monkeypatch.setattr(urllib.request.HTTPHandler, "http_open", receive)
    monkeypatch.setattr(urllib.request, "getproxies", dict)
    headers = {"Authorization": "Bearer synthetic"}
    with pytest.raises(ProviderError, match="redirect refused"):
        if method == "get":
            http.json_get(url, headers)
        elif method == "post":
            http.json_http(url, {"dialogue": units[0].text}, headers)
        else:
            cfg = core.default_config()
            cfg["providers"]["deepl"].update(api_key="test", endpoint=url)
            core.translate_deepl(units[:1], "en", "ar", cfg)
    assert len(calls) == 1 and calls[0].get_header("Authorization")


def test_clear_failure_reported_and_environment_source_visible(tmp_path, vault, monkeypatch):
    vault.values["azure"] = "saved-marker"
    credentials.set_session_credential("azure", "session-marker")
    monkeypatch.setenv("AZURE_TRANSLATOR_KEY", "temporary-marker")
    monkeypatch.setenv("AZURE_TRANSLATOR_ENDPOINT", "https://lan.invalid/api?token=value")
    summary = routing.provider_routing_summary("azure", core.load_config())
    assert summary["credential_source"] == summary["endpoint_source"] == "environment"
    assert summary["endpoint_origin"] == "https://lan.invalid"
    assert "marker" not in str(summary) and "token=value" not in str(summary)
    url = "/api/providers/ai-azure/configure"
    with gui(tmp_path) as client:
        with monkeypatch.context() as patch:
            patch.setattr(vault, "delete", lambda name: None)
            refused = client.post(url, json={"clear_api_key": True})
            assert refused.status_code == 400 and "verify" in refused.text
        response = client.post(url, json={"clear_api_key": True})
        route = response.json()["route"]
        assert route["credential_source"] == route["endpoint_source"] == "environment"
        assert route["endpoint_origin"] == "https://lan.invalid"
        assert "marker" not in response.text and "token=value" not in response.text
    assert not credentials.session_credential("azure") and not vault.values
    monkeypatch.delenv("AZURE_TRANSLATOR_KEY")
    monkeypatch.delenv("AZURE_TRANSLATOR_ENDPOINT")
    saved = core.load_config()["providers"]["azure"]
    assert not saved["api_key"] and not saved["endpoint"]


def test_endpoint_confirmation_or_replacement(tmp_path, vault):
    vault.values["openrouter"] = "saved-marker"
    url = "/api/providers/ai-openrouter/configure"
    with gui(tmp_path) as client:
        assert client.post(url, json={"base_url": "https://other.invalid", "api_key": "  "}).status_code == 400
        for value in (False, 1, "true"):
            assert client.post(url, json={"base_url": "https://other.invalid",
                               "confirm_endpoint_change": value}).status_code == 400
        response = client.post(url, json={"base_url": "https://other.invalid", "confirm_endpoint_change": True})
        assert response.status_code == 200
        assert core.load_config()["providers"]["openrouter"]["base_url"] == "https://other.invalid"
        assert client.post(url, json={"base_url": "https://other.invalid/"}).status_code == 200
        response = client.post(url, json={"base_url": "https://new.invalid", "api_key": "new-marker"})
        assert response.status_code == 200 and "marker" not in response.text
    assert vault.values["openrouter"] == "new-marker"
    for file in (core.config_path(), core.config_backup_path()):
        raw = file.read_text(encoding="utf8")
        assert "marker" not in raw and "https://new.invalid" in raw


def test_recover_legacy_backup_via_verified_persistence(vault):
    core.config_path().write_text("{", encoding="utf8")
    core.config_backup_path().write_text(json.dumps({"providers": {"openrouter": {"api_key": "legacy-marker"}}}))
    with pytest.warns(RuntimeWarning, match="recovered"):
        assert core.load_config()["providers"]["openrouter"]["api_key"] == "legacy-marker"
    assert vault.values["openrouter"] == "legacy-marker"
    for file in (core.config_path(), core.config_backup_path()):
        assert "legacy-marker" not in file.read_text(encoding="utf8")


@pytest.mark.parametrize("change", ["default", "endpoint", "model", "backup", "reviewer", "full"])
def test_saved_job_refuses_new_destination(tmp_path, change):
    cfg = core.default_config()
    cfg["general"]["default_provider"] = "ollama"
    cfg["providers"]["ollama"]["enabled"] = True
    cfg["providers"]["openrouter"].update(enabled=True, api_key="synthetic")
    options = {"backup": {"fallback_providers": ("openrouter",)},
               "reviewer": {"review_provider": "openrouter", "reviewer_consent": True},
               "full": {"full_review": True}}.get(change, {})
    spec = GuiJobSpec(input_path=str(FIXTURES / "ten.srt"), provider="auto", **options)
    with pytest.raises(ValueError, match="unknown"):
        GuiJobSpec.from_mapping({**spec.as_dict(), "_route": {}})
    db = tmp_path / "jobs.db"
    translate = Mock(side_effect=AssertionError("unexpected dispatch"))
    jobs = GuiJobService(lambda: cfg, translate, db_path=db, recover_interrupted=False)
    try:
        job = jobs.submit(spec, enqueue=False)
        stored = json.loads(job._stored_spec)
        assert stored["_route"]["provider"] == "ollama"
        assert stored["_route"]["model"] == cfg["providers"]["ollama"]["model"]
        assert "synthetic" not in job._stored_spec and "localhost" not in job._stored_spec
    finally:
        jobs.shutdown()
    if change == "default":
        cfg["general"]["default_provider"] = "free"
    elif change == "model":
        cfg["providers"]["ollama"]["model"] = "replacement"
    else:
        cfg["providers"]["ollama" if change == "endpoint" else "openrouter"]["base_url"] = "https://new.invalid"
    jobs = GuiJobService(lambda: cfg, translate, db_path=db, recover_interrupted=False)
    try:
        result = jobs.run_pending(job.id)
        assert "route changed" in result.error
        with pytest.raises(ValueError, match="route changed"):
            jobs.retry(job.id)
        translate.assert_not_called()
    finally:
        jobs.shutdown()


def exercise_recovery(root, vault, monkeypatch):
    monkeypatch.setattr(core, "config_path", lambda: root / "config.json")
    cfg = core.default_config()
    cfg["providers"]["openai"].update(api_key="old-marker", credential_mode="plaintext")
    core.save_config(cfg)
    credentials.clear_credential(cfg, "openai")
    core.save_config(cfg)
    for path in (core.config_path(), core.config_backup_path()):
        assert "old-marker" not in path.read_text(encoding="utf8")
    cleared = core.config_path().read_bytes()
    cfg["general"]["parallel"] = 3
    core.save_config(cfg)
    assert core.config_path().read_bytes() != cleared
    assert core.config_backup_path().read_bytes() == cleared
    source = root / "ten.srt"
    source.write_bytes((FIXTURES / source.name).read_bytes())
    path = checkpoint.checkpoint_path_for(source, root, "ar")
    cfg["general"]["default_provider"] = "ollama"
    cfg["providers"]["ollama"]["enabled"] = True
    checkpoint.save_checkpoint(path, source, "en", "ar", "auto", "", {"1": "old"})
    previous = path.read_bytes()
    progress = []
    translate = Mock(side_effect=lambda units, *a, **kw: {u.id: u.text for u in units})
    monkeypatch.setattr(core, "translate_units", translate)
    core.translate_subtitle_file(source, "en", "ar", "auto", cfg, resume=True, checkpoint_dir=root,
                                 progress=progress.append)
    assert translate.call_args.args[3] == "ollama" and path.read_bytes() == previous
    assert any("started fresh" in message for message in progress)
    assert checkpoint.load_checkpoint(path.with_name("2." + path.name))["provider"] == "ollama"


def test_backup_and_checkpoint_recovery(tmp_path, vault, monkeypatch):
    exercise_recovery(tmp_path, vault, monkeypatch)


@pytest.mark.skipif(Path(__file__).resolve().drive.upper() != "F:", reason="F: repository volume")
def test_backup_and_checkpoint_on_repo_drive(vault, monkeypatch):
    with repo_work() as work:
        exercise_recovery(Path(work), vault, monkeypatch)


def test_manifest_and_contract_bind_route_not_key(tmp_path):
    cfg = core.default_config()
    provider = cfg["providers"]["openrouter"]
    provider.update(api_key="before", enabled=True)
    def options():
        return {"provider": "openrouter", "_route": routing.authorized_route("openrouter", cfg)}

    def fingerprint():
        return checkpoint.translation_contract_fingerprint(cfg, "openrouter", "en", "ar")

    with core.BatchManifest(tmp_path) as manifest:
        run = manifest.start_run(options())
        original = fingerprint()
        provider.update(api_key="after", credential_source="environment", credential_mode="environment")
        assert fingerprint() == original and manifest.start_run(options(), resume_run=run) == run
        for field in ("model", "base_url"):
            previous = provider[field]
            provider[field] = "replacement"
            assert fingerprint() != original
            with pytest.raises(ValueError, match="route changed"):
                manifest.start_run(options(), resume_run=run)
            provider[field] = previous


def test_legacy_pending_jobs_only_allow_known_fixed_routes():
    cfg = core.default_config()
    for name in ("free", "google_free", "agent:codex", "gemini"):
        routing.verify_route(None, routing.authorized_route(name, cfg), name)
    for name in ("auto", "ollama", "openrouter", "azure", "deepl"):
        with pytest.raises(ValueError, match="cannot be verified"):
            routing.verify_route(None, routing.authorized_route(name, cfg), name)


def test_explicit_fallback_events_and_pinned_chunks(units, monkeypatch):
    cfg = core.default_config()
    cfg["general"].update(default_provider="ollama", fallback_providers=["openai", "openrouter"])
    cfg["providers"]["ollama"]["enabled"] = True
    cfg["_runtime"] = {"fallback_events": []}
    calls = []
    def primary(chunk, *args, **kwargs):
        calls.append("ollama")
        cfg["general"]["default_provider"] = "free"
        if len(calls) > 1:
            raise RuntimeError("local failure")
        return {u.id: u.text for u in chunk}

    def secondary(chunk, source, target, provider, *args, **kwargs):
        calls.append(provider)
        if provider == "openai":
            raise RuntimeError("explicit backup failed")
        return {u.id: u.text for u in chunk}

    monkeypatch.setattr(core, "translate_ollama", primary)
    monkeypatch.setattr(core, "translate_openai_compatible", secondary)
    monkeypatch.setattr(core, "translate_free", Mock(side_effect=AssertionError("unauthorized")))
    result = core.translate_units(units, "en", "es", "auto", cfg, parallel=1, max_chars=50)
    assert calls[:4] == ["ollama", "ollama", "openai", "openrouter"]
    assert set(result) == {u.id for u in units}
    events = [e for e in cfg["_runtime"]["fallback_events"] if e["role"] == "fallback"]
    assert [e["status"] for e in events[:2]] == ["failed", "success"]
    assert events[0]["cue_ids"] == events[1]["cue_ids"] and events[1]["cue_ids"]
    assert events[1]["model"] == cfg["providers"]["openrouter"]["model"]


@pytest.mark.parametrize(("code", "message", "expected"), [
    (404, "No endpoints found that support the requested parameters", "manual-check-required"),
    (None, "Explicit pre-generation routing refusal", "routing-rejected"),
    (400, "Provider returned error", "manual-check-required"),
    (408, "Request timeout", "manual-check-required"),
    (500, "Unavailable", "manual-check-required"),
    (401, "Unauthorized", "manual-check-required"),
    (429, "Rate limited", "manual-check-required"),
])
def test_review_rejection_accounting(tmp_path, code, message, expected):
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(api_key="synthetic", provider_order=["only"])
    review = BilingualReview(tmp_path / "review.sqlite", *pair(tmp_path, "srt"))
    def fail(req):
        assert json.loads(req.data)["provider"] == {"order": ["only"], "allow_fallbacks": False}
        if code is None:
            raise ProviderError("routing-rejected", message)
        body = json.dumps({"error": {"code": code, "message": message}}).encode()
        raise urllib.error.HTTPError(req.full_url, code, "rejected", {}, BytesIO(body))

    def step():
        return review_step(review, model="test/review", max_requests=1, token_budget=100_000,
                           sender_factory=lambda: openrouter_sender(cfg))

    with record_provider_requests(fail) as sent:
        result = step()
        assert result["state"] == expected
        assert step()["state"] == ("allowance-reached" if expected == "routing-rejected" else expected)
        assert len(sent) == 1
    usage = dispatch_status(review)
    assert usage["requests"] == 1
    assert (usage["budget_tokens_used_or_reserved"] == 0) == (expected == "routing-rejected")


def test_review_local_refusal_before_reservation(tmp_path):
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(api_key="synthetic", provider_order=[None])
    review = BilingualReview(tmp_path / "review.sqlite", *pair(tmp_path, "srt"))
    with pytest.raises(ValueError, match="order"):
        review_step(review, model="test/review", max_requests=1, token_budget=100_000,
                    sender_factory=lambda: openrouter_sender(cfg))
    assert dispatch_status(review)["requests"] == 0


def test_parallel_folder_auxiliary_requests_share_cooldown(tmp_path, monkeypatch, units):
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(api_key="synthetic", provider_order=["only"])
    cfg["general"]["request_interval"] = 2
    now = [0.0]
    gate = core.AdaptiveConcurrencyController(2, clock=lambda: now[0], request_interval=2)
    gate.record_rate_limit(5)
    monkeypatch.setattr(gate._condition, "wait", lambda timeout: now.__setitem__(0, now[0] + timeout))
    monkeypatch.setattr(folder_workers, "AdaptiveConcurrencyController", lambda *a, **kw: gate)
    times = []
    first_done = Event()
    def reply(req):
        times.append(now[0])
        return BytesIO(b'{"choices":[{"message":{"content":"[]"}}]}')

    def run(path, db, local, progress):
        if path.name == "two":
            assert first_done.wait(5)
        assert local["_runtime"]["adaptive_concurrency_controller"] is gate
        glossary_analysis.analyze_glossary_with_provider(units, "ar", "openrouter", local, json_http=http.json_http)
        openrouter_sender(local)({"model": "test/review"})
        first_done.set()

    with record_provider_requests(reply), core.BatchManifest(tmp_path) as manifest:
        folder_workers.run_files([Path("one"), Path("two")], 2, manifest, cfg, None, run)
    assert times == [5, 7, 9, 11]


def test_terminal_endpoint_confirmation(vault, monkeypatch):
    vault.values["libretranslate"] = "synthetic"
    cfg = core.load_config()
    monkeypatch.setattr(core, "prompt_secret", lambda _, old: old)
    for answer in ("n", "y"):
        replies = iter(("1", "https://new.invalid", answer))
        monkeypatch.setattr(core, "prompt", lambda *args: next(replies))
        core.configure_provider(cfg)
        assert core.config_path().exists() == (answer == "y")
        assert (cfg["providers"]["libretranslate"]["base_url"] == "https://new.invalid") == (answer == "y")
    assert core.load_config()["providers"]["libretranslate"]["api_key"] == "synthetic"


def test_transaction_does_not_inherit_fallbacks():
    cfg = core.default_config()
    cfg["general"]["fallback_providers"] = ["openai"]
    cfg["providers"]["openrouter"].update(enabled=True, api_key="synthetic")
    attempt = Mock(side_effect=ValueError("offline"))
    self_test.run_provider_transaction("openrouter", cfg, attempt)
    assert attempt.call_args.args[4]["general"]["fallback_providers"] == []
    assert cfg["general"]["fallback_providers"] == ["openai"]


def test_gemini_disclosure_and_fixed_model(units):
    cfg = core.default_config()
    cfg["providers"]["gemini"].update(enabled=True, api_key="synthetic")
    assert "discovery" in privacy.build_privacy_receipt("gemini", units, cfg).destination
    cfg["providers"]["gemini"]["allow_model_fallback"] = False
    assert "discovery" not in privacy.build_privacy_receipt("gemini", units, cfg).destination

    def missing(req):
        raise urllib.error.HTTPError(req.full_url, 404, "missing", {}, BytesIO(b"{}"))

    with record_provider_requests(missing) as sent, pytest.raises(ProviderError, match="HTTP 404"):
        core.translate_chunk(units, "en", "ar", "gemini", cfg)
    assert len(sent) == 1


def test_redacted_markers_in_diagnostics_and_reports():
    for prefix, marker in (("Authorization: DeepL-Auth-Key ", "xyz"), ("DeepL-Auth-Key: ", "xyz"),
                           ("x-goog-api-key: ", "xyz"), ("", "AIza" + "x" * 35), ("", "hf_" + "x" * 34),
                           ("", "00000000-" + "a" * 27 + ":fx")):
        assert marker not in diagnostics.sanitize_diagnostic_text(prefix + marker)
        assert marker not in str(security.redact_value({"failure": prefix + marker}))


def test_same_origin_get_redirect(monkeypatch):
    calls = []

    def receive(handler, request):
        calls.append(request.full_url)
        assert request.get_header("Authorization") == "Bearer synthetic"
        response = BytesIO(b"{}")
        response.code = 302 if len(calls) == 1 else 200
        response.msg = "test"
        response.info = lambda: response.headers
        response.headers = Message()
        response.headers["Location"] = "/models"
        return response

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", receive)
    monkeypatch.setattr(urllib.request, "getproxies", dict)
    assert http.json_get("https://same.invalid/start", {"Authorization": "Bearer synthetic"}) == {}
    assert calls == ["https://same.invalid/start", "https://same.invalid/models"]


def test_import_without_hydration_cannot_retarget_stored_key(vault):
    vault.values["azure"] = "synthetic"
    payload = core.export_transferable_settings(core.default_config())
    payload["providers"]["azure"]["endpoint"] = "https://new.invalid"
    with pytest.raises(ValueError, match="existing credential"):
        core.import_transferable_settings(payload)


def test_authorized_worker_accepts_key_rotation(tmp_path, vault):
    vault.values["openrouter"] = "synthetic-old"
    cfg = core.load_config()
    cfg["general"]["default_provider"] = "openrouter"
    cfg["providers"]["openrouter"]["enabled"] = True
    core.save_config(cfg)
    db = tmp_path / "jobs.db"
    spec = GuiJobSpec(input_path=str(FIXTURES / "ten.srt"), provider="auto")
    jobs = GuiJobService(core.load_config, Mock(), db_path=db, recover_interrupted=False)
    try:
        job = jobs.submit(spec, enqueue=False)
    finally:
        jobs.shutdown()
    vault.values["openrouter"] = "synthetic-new"
    translate = Mock(side_effect=ValueError("test stop"))
    jobs = GuiJobService(core.load_config, translate, db_path=db, recover_interrupted=False)
    try:
        jobs.run_pending(job.id)
        translate.assert_called_once()
        assert translate.call_args.args[3] == "openrouter"
        assert translate.call_args.args[4]["providers"]["openrouter"]["api_key"] == "synthetic-new"
    finally:
        jobs.shutdown()


def test_openrouter_denial_without_order_survives_gui_and_auxiliary_requests(units):
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(api_key="synthetic", allow_fallbacks=False)
    spec = GuiJobSpec(input_path=str(FIXTURES / "ten.srt"), provider="openrouter")
    configured = GuiJobService._configured_copy(spec, cfg)
    with record_provider_requests(lambda req: BytesIO(b'{"choices":[{"message":{"content":"[]"}}]}')) as requests:
        glossary_analysis.analyze_glossary_with_provider(units, "ar", "openrouter", configured, json_http=http.json_http)
        openrouter_sender(configured)({"model": "test/review"})
    assert [json.loads(req.data)["provider"] for req in requests] == [{"allow_fallbacks": False}] * 2


@pytest.mark.parametrize("mode", ["plaintext", "session"])
def test_clear_without_system_vault(tmp_path, monkeypatch, mode):
    store = FakeStore(available=False)
    monkeypatch.setattr(credentials, "default_store", lambda: store)
    cfg = core.default_config()
    cfg["providers"]["openai"].update(api_key="synthetic-marker", credential_mode=mode)
    core.save_config(cfg)
    credentials.set_session_credential("openai", "session-marker")
    with gui(tmp_path) as client:
        response = client.post("/api/providers/ai-openai/configure", json={"clear_api_key": True})
        assert response.status_code == 200
        assert not response.json()["route"]["has_api_key"]
        assert client.post("/api/providers/ai-openai/configure",
                           json={"base_url": "https://new.invalid"}).status_code == 200
    assert not credentials.session_credential("openai")
    assert not core.load_config()["providers"]["openai"]["api_key"]
    for file in (core.config_path(), core.config_backup_path()):
        assert "marker" not in file.read_text(encoding="utf8")


@pytest.mark.parametrize("mode", ["system", "environment", "plaintext", "session"])
def test_keyless_endpoint_import_without_system_vault(monkeypatch, mode):
    store = FakeStore(available=False)
    monkeypatch.setattr(credentials, "default_store", lambda: store)
    cfg = core.default_config()
    cfg["providers"]["azure"]["credential_mode"] = mode
    credentials.hydrate_credentials(cfg)
    payload = core.export_transferable_settings(cfg)
    payload["providers"]["azure"]["endpoint"] = "https://changed.invalid"
    imported = core.import_transferable_settings(payload, cfg)
    assert imported["providers"]["azure"]["endpoint"] == "https://changed.invalid"
    cfg["providers"]["azure"]["api_key_present"] = True
    with pytest.raises(ValueError, match="existing credential"):
        core.import_transferable_settings(payload, cfg)


def test_vault_operation_errors_remain_protected(vault, monkeypatch):
    cfg = core.default_config()
    payload = core.export_transferable_settings(cfg)
    payload["providers"]["azure"]["endpoint"] = "https://changed.invalid"
    monkeypatch.setattr(vault, "get", Mock(side_effect=credentials.CredentialStoreError("read failed")))
    with pytest.raises(ValueError, match="existing credential"):
        core.import_transferable_settings(payload, cfg)
    credentials.hydrate_credentials(cfg)
    assert cfg["providers"]["azure"]["credential_source"] == "vault-unavailable"
    with pytest.raises(credentials.CredentialStoreError, match="read failed"):
        credentials.clear_credential(cfg, "azure")
    monkeypatch.setattr(vault, "delete", Mock(side_effect=credentials.CredentialStoreError("delete failed")))
    with pytest.raises(credentials.CredentialStoreError, match="delete failed"):
        credentials.clear_credential(cfg, "azure")


def test_known_vault_entry_stays_protected_if_backend_disappears(vault):
    cfg = core.default_config()
    vault.values["openai"] = "synthetic"
    credentials.hydrate_credentials(cfg)
    core.save_config(cfg)
    vault.is_available = False
    loaded = core.load_config()
    assert loaded["providers"]["openai"]["credential_source"] == "vault-unavailable"
    with pytest.raises(credentials.CredentialStoreError, match="Reconnect"):
        credentials.clear_credential(loaded, "openai")
    assert credentials.endpoint_change_requires_consent(loaded, "openai", {"base_url": "https://new.invalid"})


def test_backup_refresh_survives_failed_write(monkeypatch):
    cfg = core.default_config()
    credentials.clear_credential(cfg, "openai")
    with monkeypatch.context() as patch:
        patch.setattr(core, "_write_config_payload", Mock(side_effect=[None, OSError("write failed")]))
        with pytest.raises(OSError, match="write failed"):
            core.save_config(cfg)
    core.save_config(cfg)
    assert core.config_backup_path().read_bytes() == core.config_path().read_bytes()
