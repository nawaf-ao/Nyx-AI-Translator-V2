from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.models import ProviderError
from nyx_ai_translator.pipeline.context import ContextState
from nyx_ai_translator.pipeline.privacy import build_privacy_receipt
from nyx_ai_translator.providers import discovery as provider_discovery
from nyx_ai_translator.providers.self_test import run_provider_transaction


SRT = """1
00:00:01,000 --> 00:00:03,000
Secret dialogue, Luffy.

2
00:00:04,000 --> 00:00:06,000
Set sail for the Grand Line!
"""


def _configured_openrouter() -> dict:
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(
        enabled=True,
        api_key="test-secret-key",
        model="test/model",
    )
    return cfg


def _successful_translate(units, _source, _target, provider, _cfg, **kwargs):
    usage = kwargs["usage"]
    usage.record(
        provider,
        "test/model",
        0.01,
        {"usage": {
            "prompt_tokens": 40,
            "completion_tokens": 20,
            "total_tokens": 60,
            "cost": 0.0001,
        }},
    )
    return {
        unit.id: (
            unit.text
            .replace("Hello, Dr. Varen!", "مرحباً دكتور فارين!")
            .replace("First line", "السطر الأول")
            .replace("North Gate", "البوابة الشمالية")
            .replace("ready?", "هل أنت مستعد؟")
            .replace("Price: 12.50 — wait... Go!", "السعر: 12.50 — انتظر... انطلق!")
        )
        for unit in units
    }


def test_privacy_receipt_discloses_counts_without_retaining_content_or_paths():
    cfg = _configured_openrouter()
    cfg["general"]["glossary_analysis"] = "ai"
    cfg["general"]["fallback_providers"] = ["gemini"]
    context = ContextState(
        user_context="One Piece pirate terminology",
        show_name="One Piece",
        glossary={"Grand Line": "الجراند لاين"},
        previous_pairs=[(["hello"], ["مرحباً"])],
    )
    units = core.parse_subtitle_text(SRT, ".srt").units
    receipt = build_privacy_receipt("openrouter", units, cfg, context)
    payload = receipt.as_dict()

    assert payload["destination"] == "OpenRouter"
    assert payload["network_transfer"] is True
    assert payload["subtitle_text_units"] == 2
    assert payload["subtitle_characters"] == sum(len(unit.text) for unit in units)
    assert payload["context_characters"] == len(context.user_context)
    assert payload["glossary_terms"] == 1
    assert payload["includes_show_name"] is True
    assert payload["includes_prior_translation_context"] is True
    assert payload["additional_glossary_analysis_call"] is True
    assert payload["fallback_providers"] == ("gemini",)
    serialized = json.dumps(payload, ensure_ascii=False)
    assert "Secret dialogue" not in serialized
    assert "One Piece pirate terminology" not in serialized
    assert "test-secret-key" not in serialized
    assert "C:\\" not in serialized
    assert payload["content_retained_in_receipt"] is False


def test_local_privacy_receipt_truthfully_reports_no_network_transfer():
    units = core.parse_subtitle_text(SRT, ".srt").units
    receipt = build_privacy_receipt(
        "local:ollama", units, core.default_config(), ContextState(),
    )
    assert receipt.provider == "ollama"
    assert receipt.destination == "this computer only"
    assert receipt.network_transfer is False

    cfg = core.default_config()
    cfg["providers"]["libretranslate"]["base_url"] = "http://127.0.0.1:5000"
    libre = build_privacy_receipt(
        "local:libretranslate", units, cfg, ContextState(),
    )
    assert libre.destination == "this computer only"
    assert libre.network_transfer is False

    cfg["providers"]["custom_openai"]["base_url"] = "http://localhost:8080/v1"
    custom = build_privacy_receipt(
        "local:openai-compatible", units, cfg, ContextState(),
    )
    assert custom.destination == "this computer only"
    assert custom.network_transfer is False


def test_automatic_route_discloses_the_configured_free_default():
    units = core.parse_subtitle_text(SRT, ".srt").units
    context = ContextState(
        user_context="One Piece terminology",
        show_name="One Piece",
    )

    receipt = build_privacy_receipt("auto", units, core.default_config(), context)

    assert receipt.provider == "free"
    assert "Google Translate" in receipt.destination and "MyMemory" in receipt.destination
    assert "LibreTranslate" not in receipt.destination
    assert receipt.network_transfer is True
    assert receipt.sends_cue_ids is False
    assert receipt.context_characters == 0
    assert receipt.includes_show_name is False


def test_provider_transaction_passes_structure_script_and_usage():
    report = run_provider_transaction(
        "openrouter", _configured_openrouter(), _successful_translate,
    )
    assert report.status == "passed"
    assert report.structural_compliance is True
    assert report.target_script_evidence is True
    assert report.request_count == 1
    assert report.total_tokens == 60
    assert report.semantic_quality == "not-evaluated"
    assert report.synthetic_fixture is True
    assert report.subtitle_content_retained is False


def test_provider_transaction_reports_configuration_agent_and_structural_failures():
    cfg = core.default_config()
    missing = run_provider_transaction("openrouter", cfg, _successful_translate)
    assert missing.status == "not-ready"
    assert missing.failure_category == "configuration"
    assert missing.request_count == 0

    agent = run_provider_transaction("agent_assisted", cfg, _successful_translate)
    assert agent.status == "needs-agent"
    assert agent.failure_category == "agent-action-required"
    assert agent.request_count == 0
    assert "will not simulate" in agent.message

    broken = run_provider_transaction(
        "google_free",
        cfg,
        lambda units, *_args, **_kwargs: {
            unit.id: "ترجمة عربية بلا رموز" for unit in units
        },
    )
    assert broken.status == "failed"
    assert broken.failure_category == "structure"


def test_provider_transaction_preserves_provider_failure_category():
    def fail(*_args, **_kwargs):
        raise ProviderError("rate-limit", "quota reached", retryable=True)

    report = run_provider_transaction(
        "openrouter", _configured_openrouter(), fail,
    )
    assert report.status == "failed"
    assert report.failure_category == "rate-limit"
    assert "quota reached" not in report.message and "provider returned an error (rate-limit)" in report.message
    assert report.request_count == 0


def test_gui_estimate_returns_content_free_privacy_receipt(tmp_path):
    source = tmp_path / "private-show.en.srt"
    source.write_text(SRT, encoding="utf-8")
    glossary = tmp_path / "terms.json"
    glossary.write_text(
        json.dumps({"Grand Line": "الجراند لاين"}, ensure_ascii=False),
        encoding="utf-8",
    )
    app = create_app(
        session_token="privacy-estimate",
        config_loader=_configured_openrouter,
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        response = client.post("/api/estimate", json={
            "input_path": str(source),
            "provider": "openrouter",
            "context": "Private plot information",
            "show_name": "One Piece",
            "glossary": str(glossary),
            "glossary_analysis": "ai",
            "fallback_providers": ["gemini"],
        })
    assert response.status_code == 200
    receipt = response.json()["privacy_receipt"]
    assert receipt["subtitle_text_units"] == 2
    assert receipt["glossary_terms"] == 1
    assert receipt["fallback_providers"] == ["gemini"]
    serialized = json.dumps(receipt, ensure_ascii=False)
    assert "Secret dialogue" not in serialized
    assert "Private plot information" not in serialized
    assert str(source) not in serialized


def test_gui_transaction_endpoint_requires_session_and_explicit_confirmation(monkeypatch):
    calls: list[str] = []

    class FakeResult:
        def as_dict(self):
            return {
                "provider": "openrouter",
                "status": "passed",
                "failure_category": None,
                "model": "tiny",
                "latency_seconds": 0.1,
                "request_count": 1,
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "total_tokens": 15,
                "cost": 0.0,
                "structural_compliance": True,
                "target_script_evidence": True,
                "semantic_quality": "not-evaluated",
                "synthetic_fixture": True,
                "subtitle_content_retained": False,
                "message": "passed",
            }

    def fake_transaction(provider, _cfg, _translate):
        calls.append(provider)
        return FakeResult()

    monkeypatch.setattr(
        "nyx_ai_translator.gui.app.run_provider_transaction",
        fake_transaction,
    )
    app = create_app(
        session_token="transaction-session",
        config_loader=_configured_openrouter,
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:
        denied = client.post(
            "/api/providers/ai-openrouter/transaction-test",
            json={"confirmed": True},
        )
        client.get("/")
        unconfirmed = client.post(
            "/api/providers/ai-openrouter/transaction-test",
            json={"confirmed": False},
        )
        accepted = client.post(
            "/api/providers/ai-openrouter/transaction-test",
            json={"confirmed": True},
        )
    assert denied.status_code == 403
    assert unconfirmed.status_code == 400
    assert accepted.status_code == 200
    assert accepted.json()["semantic_quality"] == "not-evaluated"
    assert accepted.json()["certification"]
    assert calls == ["openrouter"]


def test_gui_exposes_receipt_and_confirmed_real_transaction_language():
    root = Path(__file__).parents[1]
    html = (root / "nyx_ai_translator/gui/static/index.html").read_text(
        encoding="utf-8",
    )
    script = (root / "nyx_ai_translator/gui/static/nyx.js").read_text(
        encoding="utf-8",
    )
    assert 'id="privacyReceipt"' in html
    assert html.index('id="privacyReceipt"') < html.index('id="translateButton"')
    assert 'id="transactionTestButton"' in html
    assert "may consume quota, tokens, or a free-service request" in html
    assert "window.confirm(" in script
    assert "tiny synthetic three-cue fixture" in script
    assert "it does not certify semantic translation quality" in script
    assert "body: JSON.stringify({confirmed: true})" in script


def test_pipeline_records_and_announces_receipt_before_provider_call(
    tmp_path, monkeypatch,
):
    source = tmp_path / "one-piece.en.srt"
    source.write_text(SRT, encoding="utf-8")
    cfg = core.default_config()
    messages: list[str] = []
    trace: dict = {}

    def fake_translate(units, *_args, **_kwargs):
        messages.append("FAKE PROVIDER CALLED")
        return {unit.id: "ترجمة عربية واضحة." for unit in units}

    monkeypatch.setattr(core, "translate_units", fake_translate)
    output = core.translate_subtitle_file(
        source,
        "en",
        "ar",
        "google_free",
        cfg,
        overwrite=True,
        progress=messages.append,
        trace=trace,
    )
    assert output.exists()
    receipt_index = next(
        index for index, message in enumerate(messages)
        if message.startswith("Privacy receipt:")
    )
    provider_index = messages.index("FAKE PROVIDER CALLED")
    assert receipt_index < provider_index
    serialized = json.dumps(trace["privacy_receipt"], ensure_ascii=False)
    assert "Secret dialogue" not in serialized
    assert str(source) not in serialized
    assert trace["privacy_receipt"]["subtitle_text_units"] == 2


def test_direct_cli_real_provider_test_requires_yes(monkeypatch):
    with pytest.raises(SystemExit) as exc:
        core.main(["--provider", "google_free", "--provider-self-test"])
    assert exc.value.code == 2

    fake = SimpleNamespace(
        status="passed",
        as_dict=lambda: {
            "status": "passed",
            "semantic_quality": "not-evaluated",
        },
    )
    monkeypatch.setattr(
        "nyx_ai_translator.providers.self_test.run_provider_transaction",
        lambda *_args, **_kwargs: fake,
    )
    assert core.main([
        "--provider", "google_free", "--provider-self-test", "--yes",
    ]) == 0


def test_documented_custom_openai_alias_returns_health_report_not_traceback() -> None:
    cfg = core.default_config()
    report = provider_discovery.provider_health("ai:custom-openai", cfg)
    assert report["provider"] == "custom_openai"
    assert report["status"] == "not-ready"
    assert "provider is disabled" in report["problems"]
