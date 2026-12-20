"""Owner decision 2026-12-05: Best quality (experimental) uses a deeper review; a separate Full review
switch gives the standard review after any quality. Suggestions are never applied automatically."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.pipeline import best_review
from nyx_ai_translator.pipeline.checkpoint import translation_contract_fingerprint

from test_phase23_gate8_best_quality import DRAFT, SRT, SUGGESTION, home  # noqa: F401


def _cfg(**general):
    cfg = core.default_config()
    cfg["general"].update(add_translator_note=False, fallback_providers=[], translation_memory="",
                          review_provider="", rolling_summary=False, term_proposals=False)
    cfg["general"].update({"default_quality": "best", "best_review_scope": "all", **general})
    cfg["providers"]["openrouter"]["api_key"] = "test-key"
    return cfg


def _capture(monkeypatch):
    seen = {"review_payloads": [], "translate": 0}

    def fake(url, payload, **_kw):
        user = payload["messages"][-1]["content"]
        if "Translate all subtitle text:\n" in user:
            seen["translate"] += 1
            items = json.loads(user.rsplit("Translate all subtitle text:\n", 1)[1])
            content = json.dumps([{"id": i["id"], "text": DRAFT[i["text"]]} for i in items], ensure_ascii=False)
        else:
            seen["review_payloads"].append(payload)
            packet = json.loads(user)
            content = json.dumps({"snapshot": packet["snapshot"], "checked_ids": packet["ids"], "issues": [],
                                  "uncertain_ids": []})
        return {"choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10, "cost": 0.0001}}

    monkeypatch.setattr(core, "json_http", fake)
    return seen


def _translate(home, cfg):  # noqa: F811
    source = home / "Episode.en.srt"
    source.write_text(SRT, encoding="utf-8")
    trace: dict = {}
    out = core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, resume=False, trace=trace)
    return out, trace


def test_best_reviews_with_more_reasoning_and_stronger_arabic_instructions(home, monkeypatch):  # noqa: F811
    seen = _capture(monkeypatch)
    _out, trace = _translate(home, _cfg())
    payload = seen["review_payloads"][0]
    assert payload["reasoning"] == {"effort": "medium"} and payload["max_tokens"] == 6000
    system = payload["messages"][0]["content"]
    assert best_review.CLEAR_ERRORS_ONLY in system and best_review.ARABIC_ADDRESS_RULES in system
    assert trace["best_review"]["mode"] == "best" and trace["best_review"]["effort"] == "medium"


def test_effort_is_configurable_and_sent_to_any_reviewer_model(home, monkeypatch):  # noqa: F811
    seen = _capture(monkeypatch)
    _translate(home, _cfg(best_review_effort="high", best_review_model="deepseek/deepseek-v4-flash"))
    payload = seen["review_payloads"][0]
    assert payload["model"] == "deepseek/deepseek-v4-flash" and payload["reasoning"] == {"effort": "high"}


def test_full_review_switch_uses_the_standard_review_with_any_quality(home, monkeypatch):  # noqa: F811
    seen = _capture(monkeypatch)
    out, trace = _translate(home, _cfg(default_quality="balanced", full_review=True))
    payload = seen["review_payloads"][0]
    assert payload["reasoning"] == {"effort": "low"} and payload["max_tokens"] == 2400  # standard Luna review
    assert best_review.ARABIC_ADDRESS_RULES not in payload["messages"][0]["content"]
    assert trace["best_review"]["mode"] == "standard" and trace["best_review"]["state"] == "complete"
    assert SUGGESTION not in out.read_text(encoding="utf-8-sig")


def test_no_review_unless_best_or_switch(home, monkeypatch):  # noqa: F811
    seen = _capture(monkeypatch)
    _out, trace = _translate(home, _cfg(default_quality="balanced"))
    assert seen["review_payloads"] == [] and "best_review" not in trace


def test_switch_needs_an_openrouter_key_before_any_request(home, monkeypatch):  # noqa: F811
    seen = _capture(monkeypatch)
    cfg = _cfg(default_quality="balanced", full_review=True)
    cfg["providers"]["openrouter"]["api_key"] = ""
    try:
        _translate(home, cfg)
    except ValueError as exc:
        assert "Full review" in str(exc)
    else:
        raise AssertionError("expected a missing-key error")
    assert seen["translate"] == 0


def test_review_settings_do_not_change_the_translation_contract():
    base = _cfg(default_quality="balanced")
    changed = _cfg(default_quality="balanced", full_review=True, best_review_effort="high",
                   best_review_model="x/y")
    assert translation_contract_fingerprint(base, "openrouter", "en", "ar") == \
        translation_contract_fingerprint(changed, "openrouter", "en", "ar")


def test_estimates_show_the_review_for_best_and_for_the_switch(home):  # noqa: F811
    source = home / "Episode.en.srt"
    source.write_text(SRT, encoding="utf-8")
    cfg = _cfg(default_quality="balanced")
    app = create_app(session_token="t", config_loader=lambda: cfg)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")

        def estimate(**extra):
            return client.post("/api/estimate", json={"input_path": str(source), "target_languages": ["ar"],
                                                      "provider": "openrouter", **extra}).json()
        plain, switch, best = estimate(quality="balanced"), estimate(quality="balanced", full_review=True), \
            estimate(quality="best")
    assert plain["full_review"] is None and plain["best_quality"] is None
    assert switch["full_review"]["mode"] == "standard" and switch["best_quality"] is None
    assert best["full_review"]["mode"] == "best" and best["best_quality"]["review_effort"] == "medium"
    assert best["full_review"]["review_output_tokens"] > switch["full_review"]["review_output_tokens"]
    assert switch["estimated_requests"] == plain["estimated_requests"] + switch["full_review"]["review_requests"]
    cli = core.estimate_translation(core.parse_subtitle_text(SRT, ".srt").units, quality="balanced",
                                    cfg={"general": {"full_review": True}})
    assert cli["full_review"]["mode"] == "standard"


def test_switch_is_in_every_surface():
    assert GuiJobSpec.from_mapping({"input_path": "x.srt", "full_review": True}).full_review is True
    from nyx_ai_translator.agent.cli import _parser
    args = _parser().parse_args(["translate", "--input", "x.srt", "--full-review"])
    assert args.full_review is True
    html = (core.Path(core.__file__).parent / "gui/static/index.html").read_text(encoding="utf-8")
    assert 'id="fullReview"' in html
