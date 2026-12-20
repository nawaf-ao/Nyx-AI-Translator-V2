"""Phase 23 Gate 8 (R8): the "Best quality" preset.

Refined translation, then a full bilingual review of every cue whose suggestions
wait in the review table. Nothing is applied automatically; other modes are
unchanged (see the Gate 4 goldens).
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.pipeline.best_review import DEFAULT_BEST_REVIEW_MODEL, review_allowance

SRT = ("1\n00:00:01,000 --> 00:00:02,000\nGood job defeating Lügner.\n\n"
       "2\n00:00:03,000 --> 00:00:04,000\nThe whole team was here.\n")
DRAFT = {"Good job defeating Lügner.": "أحسنت في هزيمة ليغنر.", "The whole team was here.": "كان الفريق كله هنا."}
SUGGESTION = "أحسنتَ صنعًا في هزيمة ليغنر."


def _fake_openrouter(monkeypatch):
    calls = {"translate": 0, "review": 0, "review_models": []}

    def fake(url, payload, **_kw):
        user = payload["messages"][-1]["content"]
        if "Translate all subtitle text:\n" in user:
            calls["translate"] += 1
            items = json.loads(user.rsplit("Translate all subtitle text:\n", 1)[1])
            out = [{"id": i["id"], "text": DRAFT[i["text"]]} for i in items]
            content = json.dumps(out, ensure_ascii=False)
        else:
            calls["review"] += 1
            calls["review_models"].append(payload["model"])
            packet = json.loads(user)
            first = packet["current"][0]
            issue = {"id": first["id"], "category": "meaning", "source_quote": "Good job",
                     "reason": "More natural praise.", "replacement": SUGGESTION, "linked_ids": [first["id"]]}
            content = json.dumps({"snapshot": packet["snapshot"], "checked_ids": packet["ids"],
                                  "issues": [issue] if first["source"].startswith("Good job") else [],
                                  "uncertain_ids": []}, ensure_ascii=False)
        return {"choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10, "cost": 0.0001}}

    monkeypatch.setattr(core, "json_http", fake)
    return calls


def _cfg(**general):
    cfg = core.default_config()
    cfg["general"].update(add_translator_note=False, fallback_providers=[], translation_memory="",
                          review_provider="", rolling_summary=False, term_proposals=False,
                          default_quality="best", **{"best_review_scope": "all", **general})
    cfg["providers"]["openrouter"]["api_key"] = "test-key"
    return cfg


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    return tmp_path


def test_best_translates_then_reviews_every_cue_without_applying_anything(home, monkeypatch):
    calls = _fake_openrouter(monkeypatch)
    source = home / "Episode.en.srt"
    source.write_text(SRT, encoding="utf-8")
    trace: dict = {}
    out = core.translate_subtitle_file(source, "en", "ar", "openrouter", _cfg(), resume=False, trace=trace)
    text = out.read_text(encoding="utf-8-sig")
    assert DRAFT["Good job defeating Lügner."] in text and SUGGESTION not in text  # suggestion not applied
    best = trace["best_review"]
    assert best["state"] == "complete" and best["checked"] == best["eligible"] == 2
    assert best["suggestions"] == 1 and best["model"] == DEFAULT_BEST_REVIEW_MODEL
    assert calls["translate"] >= 1 and calls["review"] == 1
    assert calls["review_models"] == [DEFAULT_BEST_REVIEW_MODEL]
    assert (home / "config" / "bilingual-reviews").is_dir()

    # The review table opens the same ledger: the suggestion is waiting for a decision.
    app = create_app(session_token="best", config_loader=lambda: _cfg())
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        opened = client.post("/api/review/open", json={"source_path": str(source), "output_path": str(out)}).json()
        status = client.post(f"/api/review/{opened['review_id']}/bilingual", json={"action": "status"}).json()
    assert status["coverage_complete"] is True
    assert [p["replacement"] for p in status["proposals"]] == [SUGGESTION]
    assert status["proposals"][0]["decision"] is None


def test_a_rerun_of_a_finished_review_sends_nothing(home, monkeypatch):
    from nyx_ai_translator.pipeline.best_review import run_full_review

    calls = _fake_openrouter(monkeypatch)
    source = home / "Episode.en.srt"
    source.write_text(SRT, encoding="utf-8")
    out = core.translate_subtitle_file(source, "en", "ar", "openrouter", _cfg(), resume=False)
    before = dict(calls)
    again = run_full_review(source, out, _cfg(), source_language="en", target_language="ar")
    assert again["state"] == "complete" and calls == before


def test_best_without_an_openrouter_key_fails_before_any_request(home, monkeypatch):
    calls = _fake_openrouter(monkeypatch)
    source = home / "Episode.en.srt"
    source.write_text(SRT, encoding="utf-8")
    cfg = _cfg()
    cfg["providers"]["openrouter"]["api_key"] = ""
    with pytest.raises(ValueError, match="OpenRouter API key"):
        core.translate_subtitle_file(source, "en", "ar", "free", cfg, resume=False)
    assert calls["translate"] == calls["review"] == 0


def test_a_review_failure_keeps_the_saved_translation(home, monkeypatch):
    calls = _fake_openrouter(monkeypatch)
    real = core.json_http

    def broken(url, payload, **kw):
        if "Translate all subtitle text:\n" not in payload["messages"][-1]["content"]:
            raise OSError("network down")
        return real(url, payload, **kw)

    monkeypatch.setattr(core, "json_http", broken)
    source = home / "Episode.en.srt"
    source.write_text(SRT, encoding="utf-8")
    trace: dict = {}
    out = core.translate_subtitle_file(source, "en", "ar", "openrouter", _cfg(), resume=False, trace=trace)
    assert out.is_file() and DRAFT["The whole team was here."] in out.read_text(encoding="utf-8-sig")
    assert trace["best_review"]["state"] in {"incomplete", "failed"}
    assert calls["translate"] >= 1


def test_estimate_shows_the_extra_review_before_running(home):
    source = home / "Episode.en.srt"
    source.write_text(SRT, encoding="utf-8")
    app = create_app(session_token="estimate", config_loader=lambda: _cfg())
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        results = {q: client.post("/api/estimate", json={"input_path": str(source), "target_languages": ["ar"],
                                                         "provider": "openrouter", "quality": q}).json()
                   for q in ("refined", "best")}
    refined, best = results["refined"], results["best"]
    assert refined["best_quality"] is None and refined["components"]["best_quality_full_review_requests"] == 0
    extra = best["best_quality"]
    assert extra["review_model"] == DEFAULT_BEST_REVIEW_MODEL and extra["review_requests"] == 1
    assert best["estimated_requests"] == refined["estimated_requests"] + 1
    assert best["estimated_total_tokens"] > refined["estimated_total_tokens"]
    assert "nothing is applied automatically" in extra["note"]


def test_best_is_a_choice_everywhere_and_never_a_default(capsys):
    assert GuiJobSpec(input_path="x.srt", target_languages=("ar",), quality="best").quality == "best"
    assert core.default_config()["general"]["default_quality"] == "balanced"
    with pytest.raises(SystemExit):
        core.main(["--help"])
    assert "{fast,balanced,refined,best}" in capsys.readouterr().out
    from nyx_ai_translator.agent.cli import _add_job_options
    import argparse
    parser = argparse.ArgumentParser()
    _add_job_options(parser, translation=True)
    assert parser.parse_args(["--input", "x.srt", "--quality", "best"]).quality == "best"
    requests, tokens = review_allowance(25)
    assert requests >= 3 and tokens >= 25 * 1200


def test_gui_offers_best_quality_labelled_experimental():
    app = create_app(session_token="label", config_loader=lambda: _cfg())
    with TestClient(app, base_url="http://127.0.0.1") as client:
        page = client.get("/").text
    assert page.count('<option value="best">Best quality (experimental)</option>') == 4
    assert '<option value="balanced" selected>Balanced</option>' in page
