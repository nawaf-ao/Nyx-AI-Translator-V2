import json
import urllib.parse

import pytest

from nyx_ai_translator import core as nyx
from nyx_ai_translator.languages import normalize_language
from nyx_ai_translator.models import ProviderUsage, TranslationUnit
from nyx_ai_translator.providers import backends, routing


def unit(text="Hello"):
    return TranslationUnit(id="1", text=text, original_text=text)


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [
        ("EN_us", "en-US"),
        ("zh_hans", "zh-Hans"),
        ("PT-br", "pt-BR"),
        ("Japanese", "ja"),
        ("Hindi", "hi"),
        ("fas", "fa"),
        ("und", "auto"),
    ],
)
def test_language_codes_are_canonicalized_without_losing_locale_or_script(raw, normalized):
    assert normalize_language(raw) == normalized


def test_provider_decision_distinguishes_locked_native_model_and_unsupported_auto():
    locked = routing.provider_language_decision("ai:deepl", "en-US", "pt-BR")
    native = routing.provider_language_decision("ai:azure", "auto", "fr")
    model = routing.provider_language_decision("ai:openrouter", "auto", "ar")

    assert locked.source_mode == "locked-explicit"
    assert locked.source_code == "EN-US"
    assert locked.target_code == "PT-BR"
    assert native.source_mode == "native-auto" and native.source_code is None
    assert model.source_mode == "model-auto" and model.source_code is None
    with pytest.raises(RuntimeError, match="requires an explicit source language"):
        routing.provider_language_decision("free:mymemory", "auto", "ar")
    with pytest.raises(RuntimeError, match="requires an explicit source language"):
        routing.provider_language_decision("local:argos", "auto", "ar")


def test_deepl_sends_locked_source_and_omits_only_for_native_auto(monkeypatch):
    cfg = nyx.default_config()
    cfg["providers"]["deepl"].update(api_key="test", endpoint="https://deepl.test/translate")
    calls = []

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self):
            return json.dumps({"translations": [{"text": "Bonjour"}]}).encode()

    def fake_urlopen(opener, request, timeout=90):
        context = next(h._context for h in opener.handlers if hasattr(h, "_context"))
        calls.append({
            "fields": urllib.parse.parse_qs(request.data.decode()),
            "authorization": request.get_header("Authorization"),
            "content_type": request.get_header("Content-type"),
            "context": context,
        })
        return Response()

    monkeypatch.setattr(backends.urllib.request.OpenerDirector, "open", fake_urlopen)
    usage = ProviderUsage()
    backends.translate_deepl([unit()], "en-US", "fr", cfg, normalize_language=normalize_language, usage=usage)
    backends.translate_deepl([unit()], "auto", "fr", cfg, normalize_language=normalize_language, usage=usage)

    assert calls[0]["fields"]["source_lang"] == ["EN-US"]
    assert calls[0]["fields"]["target_lang"] == ["FR"]
    assert "source_lang" not in calls[1]["fields"]
    assert "auth_key" not in calls[0]["fields"]
    assert calls[0]["authorization"] == "DeepL-Auth-Key test"
    assert calls[0]["content_type"] == "application/x-www-form-urlencoded"
    assert calls[0]["context"] is not None
    assert calls[0]["context"].cert_store_stats()["x509_ca"] > 0
    assert usage.provider == "deepl"
    from nyx_ai_translator.pipeline.direct_context import bind_deepl_neighbors
    from nyx_ai_translator.pipeline.privacy import build_privacy_receipt
    doc=nyx.parse_subtitle_text("1\n00:00:01,000 --> 00:00:02,000\n<i>The ship is turning.</i>\n\n2\n00:00:03,000 --> 00:00:04,000\nPort!\n\n3\n00:01:02,000 --> 00:01:03,000\nAnother scene.\n",".srt")
    bind_deepl_neighbors(doc,"deepl","nearby")
    backends.translate_deepl([doc.units[1]],"en","fr",cfg,normalize_language=normalize_language)
    assert calls[-1]["fields"]["context"]==["The ship is turning."]
    assert build_privacy_receipt("deepl",doc.units,cfg).context_characters>0
    for route,mode in [("deepl","none"),("auto","nearby")]:
        bind_deepl_neighbors(doc,route,mode)
        assert all("__deepl_context__" not in u.tags for u in doc.units)
    assert usage.request_count == 2


def test_google_and_azure_omit_auto_but_send_locked_source():
    cfg = nyx.default_config()
    cfg["providers"]["google_cloud"]["api_key"] = "test"
    cfg["providers"]["azure"].update(api_key="test", endpoint="https://azure.test", region="test")
    google_calls = []
    azure_calls = []

    def google_http(url, payload, **kwargs):
        google_calls.append(payload)
        return {"data": {"translations": [{"translatedText": "Bonjour"}]}}

    def azure_http(url, payload, **kwargs):
        azure_calls.append(url)
        return [{"translations": [{"text": "Bonjour"}]}]

    google_usage = ProviderUsage()
    azure_usage = ProviderUsage()
    backends.translate_google_cloud([unit()], "auto", "fr", cfg, json_http=google_http, normalize_language=normalize_language, usage=google_usage)
    backends.translate_google_cloud([unit()], "en-US", "fr", cfg, json_http=google_http, normalize_language=normalize_language, usage=google_usage)
    backends.translate_azure([unit()], "auto", "fr", cfg, json_http=azure_http, normalize_language=normalize_language, usage=azure_usage)
    backends.translate_azure([unit()], "en-US", "fr", cfg, json_http=azure_http, normalize_language=normalize_language, usage=azure_usage)

    assert "source" not in google_calls[0]
    assert google_calls[1]["source"] == "en-US"
    assert "&from=" not in azure_calls[0]
    assert "&from=en-US" in azure_calls[1]
    assert google_usage.request_count == 2
    assert azure_usage.request_count == 2


def test_pipeline_locks_detected_source_before_explicit_only_provider(tmp_path, monkeypatch):
    source = tmp_path / "demo.srt"
    source.write_text(
        "1\n00:00:01,000 --> 00:00:03,000\nBonjour, nous devons partir avant la tempête.\n",
        encoding="utf-8",
    )
    seen = {}

    def fake_translate(units, source_language, target_language, provider, cfg, **kwargs):
        seen.update(source=source_language, target=target_language, provider=provider)
        return {item.id: "We must leave before the storm." for item in units}

    monkeypatch.setattr(nyx, "translate_units", fake_translate)
    trace = {}
    nyx.translate_subtitle_file(
        source, "auto", "en", "mymemory", nyx.default_config(), overwrite=True, trace=trace,
    )

    assert seen["source"] == "fr"
    decision = trace["routing"]["language_decision"]
    assert decision["source_mode"] == "locked-explicit"
    assert decision["source_code"] == "fr"
