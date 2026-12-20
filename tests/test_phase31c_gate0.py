"""Gate 0: exercise the actual chunk router and privacy builder without a provider."""
from io import BytesIO
import json
from urllib.parse import parse_qs

from fastapi.testclient import TestClient
import pytest

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.jobs import GuiJobService, GuiJobSpec
from nyx_ai_translator.providers import http
from nyx_ai_translator.pipeline.privacy import build_privacy_receipt
from nyx_ai_translator.subtitles import parse_subtitle_text
from phase31_support import FIXTURES, estimate_guard, record_provider_requests


TEN = FIXTURES / "ten.srt"


@pytest.mark.parametrize("free_fails", [True, False], ids=["paid", "free"])
def test_auto_stops_at_failed_local_provider(free_fails):
    cfg = core.default_config()
    cfg["general"]["default_provider"] = "ollama"
    cfg["providers"]["ollama"]["enabled"] = True
    cfg["providers"]["openrouter"].update(enabled=True, api_key="synthetic")
    units = parse_subtitle_text(TEN.read_text(encoding="utf-8-sig"), ".srt").units
    assert len(units) == 10
    calls = []

    def backend(name):
        def invoke(chunk, *args, **kwargs):
            calls.append(name)
            if name == "ollama" and len(calls) == 2:
                raise RuntimeError("local unavailable")
            if name == "free" and free_fails:
                raise RuntimeError("free unavailable")
            return {u.id: u.text for u in chunk}
        return invoke

    translate = core.translate_chunk
    with estimate_guard(), pytest.MonkeyPatch.context() as patch:
        # Styled cues re-enter the production router after local preparation.
        patch.setattr(core, "translate_chunk", translate)
        patch.setattr(core, "translate_ollama", backend("ollama"))
        patch.setattr(core, "translate_free", backend("free"))
        patch.setattr(core, "translate_openai_compatible", backend("openrouter"))
        assert set(translate(units[:5], "en", "ar", "auto", cfg)) == {u.id for u in units[:5]}
        try:
            translate(units[5:], "en", "ar", "auto", cfg)
        except RuntimeError as exc:
            assert "local unavailable" in str(exc)
        else:
            pytest.fail(f"unexpected successful dispatch: {calls}")
    assert calls == ["ollama", "ollama"]


@pytest.mark.parametrize(("options", "remote"), [
    ({"review_provider": "openrouter", "reviewer_consent": True}, "OpenRouter"),
    ({"default_quality": "best"}, "OpenRouter"),
    ({"full_review": True}, "OpenRouter"),
    ({"fallback_providers": ["free"]}, "Google"),
    ({}, ""),
], ids=["reviewer", "best", "full", "fallback", "local"])
def test_network_receipt_covers_all_destinations(options, remote):
    cfg = core.default_config()
    cfg["general"].update(options)
    receipt = build_privacy_receipt("ollama", [], cfg)
    if "review_provider" in options:
        assert receipt.reviewer_destination == "OpenRouter"
    assert receipt.network_transfer is bool(remote), (receipt.network_transfer, receipt.reviewer_destination)
    if remote:
        assert remote in receipt.summary()
        assert "this computer only" not in receipt.summary()
    else:
        assert receipt.destination == "this computer only"


def test_gui_auto_checks_default_only_on_submission(tmp_path):
    cfg = core.default_config()
    cfg["general"]["default_provider"] = "local:ollama"
    cfg["providers"]["ollama"].update(enabled=True, model="")
    with estimate_guard() as guard:
        jobs = guard.manage_jobs(GuiJobService(lambda: cfg, db_path=tmp_path / "jobs.sqlite3"))
        spec = GuiJobSpec(input_path=str(TEN), provider="auto")
        with pytest.raises(ValueError, match="needs server/model"):
            jobs.submit(spec, enqueue=False)
        jobs.submit(GuiJobSpec(input_path=str(TEN), provider="auto", estimate_only=True), enqueue=False)
        cfg["providers"]["ollama"]["model"] = "synthetic"
        jobs.submit(spec, enqueue=False)


@pytest.mark.parametrize("options", [
    {"quality": "best"}, {"full_review": True}, {"review_provider": "openrouter"},
    {"fallback_providers": ["free"]},
])
def test_gui_estimate_includes_remote_destinations(tmp_path, options):
    cfg = core.default_config()
    cfg["general"]["default_provider"] = "local:ollama"
    with estimate_guard():
        app = create_app(config_loader=lambda: cfg, job_db_path=tmp_path / "jobs.sqlite3")
        with TestClient(app, base_url="http://127.0.0.1") as client:
            client.get("/")
            response = client.post("/api/estimate", json={"input_path": str(TEN), "provider": "auto", **options})
            assert response.status_code == 200
            receipt = response.json()["privacy_receipt"]
    assert receipt["network_transfer"] is True
    assert receipt["destination"] == "this computer"
    if "fallback_providers" in options:
        assert "MyMemory" in receipt["fallback_destinations"][0]
    elif "review_provider" in options:
        assert receipt["reviewer_destination"] == "OpenRouter"
    else:
        assert receipt["full_review_destination"] == "OpenRouter"


def test_final_request_recording_covers_json_and_form():
    cfg = core.default_config()
    cfg["providers"]["deepl"]["api_key"] = "synthetic"
    units = parse_subtitle_text(TEN.read_text(encoding="utf-8-sig"), ".srt").units
    url = "https://example.invalid/test?q=synthetic"
    payload = {"text": units[0].text}
    with record_provider_requests(lambda request: BytesIO(b'{"translations":[{"text":"ok"}]}')) as calls:
        http.json_get(url)
        http.json_http(url, payload)
        assert core.translate_deepl(units[:1], "en", "ar", cfg) == {units[0].id: "ok"}
    assert [req.get_method() for req in calls] == ["GET", "POST", "POST"]
    assert calls[0].full_url == url
    assert json.loads(calls[1].data) == payload
    assert calls[2].has_header("Authorization")
    assert parse_qs(calls[2].data.decode())["text"] == [units[0].text]
