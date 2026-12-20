import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from nyx_ai_translator.reports.bilingual import BilingualReview
from nyx_ai_translator.reports.review_dispatch import (
    dispatch_status,
    review_step,
    openrouter_sender,
)
from nyx_ai_translator.models import ProviderError, ProviderUsage


@pytest.fixture
def paths(tmp_path):
    items = [tmp_path / "review.sqlite", tmp_path / "en.srt", tmp_path / "fr.srt"]
    for p, word in zip(items[1:], ("Wait", "Attends")):
        p.write_text(
            "\n\n".join(
                f"{i}\n00:00:0{i},000 --> 00:00:0{i},900\n{word}." for i in (1, 2)
            )
            + "\n",
            encoding="utf-8",
        )
    return items


def reply(payload):
    packet = json.loads(payload["messages"][1]["content"])
    content = {
        "snapshot": packet["snapshot"],
        "checked_ids": packet["ids"],
        "issues": [],
    }
    return {
        "usage": {"total_tokens": 750, "cost": 0.0002},
        "choices": [{"message": {"content": json.dumps(content)}}],
    }


def step(review, send=reply, **changes):
    opts = dict(
        model="openai/gpt-4o-mini",
        max_requests=2,
        token_budget=15000,
        batch_size=1,
        sender=send,
    )
    return review_step(review, **(opts | changes))


def forbidden(*args, **kwargs):
    pytest.fail("unexpected provider request")


def test_explicit_recheck_never_resends_or_clears_an_unknown_request(paths):
    from nyx_ai_translator.reports.review_dispatch import reconsider_receipt
    r = BilingualReview(*paths)
    res = step(r, lambda payload: {"usage":{"total_tokens":12},"choices":[]})
    assert res["state"] == "manual-check-required"
    usage = reconsider_receipt(r,1)
    assert usage["requests"]==1 and usage["reported_tokens"]==12
    assert r.status()["checked"]==0
    assert step(r,forbidden,max_requests=1)["state"] == "allowance-reached"
    with pytest.raises(ValueError):
        reconsider_receipt(r,1)
    def lost(payload): raise OSError("lost")
    assert step(r,lost)["state"]=="manual-check-required"
    with pytest.raises(ValueError):
        reconsider_receipt(r,2)


def test_partial_receipt_quarantines_unverifiable_quote_without_resend(paths):
    from nyx_ai_translator.reports.review_dispatch import reconsider_receipt
    review = BilingualReview(*paths)
    def mixed(payload):
        raw = reply(payload)
        msg = raw["choices"][0]["message"]
        value = json.loads(msg["content"])
        value["issues"] = [
            dict(id=i, category="meaning", reason="Restore instruction", replacement="Patiente.",
                 source_quote=quote)
            for i, quote in [("1", "Wait."), ("2", "Invented quote")]
        ]
        msg["content"] = json.dumps(value)
        return raw
    assert step(review, mixed, batch_size=2)["state"] == "manual-check-required"
    assert review.status()["checked"] == 0
    usage = reconsider_receipt(review, 1)
    result = review.status()
    assert usage["requests"] == 1 and usage["reported_tokens"] == 750
    assert result["checked"] == 2 and result["uncertain_ids"] == ["2"]
    assert [p["id"] for p in result["proposals"]] == ["1"]


def test_review_usage_counts_attempts_but_never_fabricates_missing_usage(paths):
    review = BilingualReview(*paths)
    usage = ProviderUsage()

    def incomplete(payload):
        response = reply(payload)
        response["usage"] = {"total_tokens": 5, "cost": -1, "prompt_tokens": True,
                             "completion_tokens": -3, "prompt_tokens_details": {"cached_tokens": "invalid"}}
        return response

    def lost(payload):
        raise OSError("lost response")

    step(review, incomplete, provider_usage=usage)
    assert usage.request_count == 1 and usage.total_tokens == 5
    assert usage.cost is usage.prompt_tokens is usage.completion_tokens is usage.cached_tokens is None
    assert step(review, lost, provider_usage=usage)["state"] == "manual-check-required"
    assert step(review, forbidden, provider_usage=usage)["state"] == "manual-check-required"
    assert usage.request_count == 2 and usage.cost is None and usage.total_tokens == 5


def test_limits_across_restarts(paths):
    ledger = BilingualReview(*paths)
    assert step(ledger, forbidden, token_budget=1)["state"] == "allowance-reached"
    assert not dispatch_status(ledger)["requests"]
    assert step(ledger)["review"]["checked"] == 1
    ledger = BilingualReview(*paths)
    assert step(ledger, forbidden, max_requests=1)["state"] == "allowance-reached"
    assert step(ledger)["review"]["coverage_complete"]
    assert step(ledger, forbidden)["state"] == "all-checked"
    assert dispatch_status(ledger)["reported_tokens"] == 1500
    assert dispatch_status(ledger)["reported_usd"] == pytest.approx(0.0004)


def test_selection_preserves_whole_file_denominator_and_budget(paths):
    ledger = BilingualReview(*paths)
    ids = ledger.setup_selection("range", source_language="en", target_language="fr",first=2,last=2)
    assert ids == ["2"]
    packet = ledger.packet(selected_ids=ids)
    assert packet["language_pair"] == {"source":"en","target":"fr"}
    assert [u["id"] for u in packet["neighbors"]] == ["1"]
    r = step(ledger, selected_ids=ids)
    assert r["review"]["checked"] == 1 and not r["review"]["coverage_complete"]
    assert step(ledger, forbidden, selected_ids=ids)["state"] == "selection-checked"
    with pytest.raises(ValueError):
        ledger.export()
    assert step(BilingualReview(*paths))["review"]["coverage_complete"]
    assert dispatch_status(ledger)["requests"] == 2


def test_empty_selection_never_sends_and_context_replay_is_verified(paths,tmp_path):
    import hashlib
    ledger = BilingualReview(*paths)
    assert step(ledger, forbidden, selected_ids=[])["usage"]["requests"] == 0
    glossary = tmp_path/"terms.json"
    glossary.write_text(json.dumps([{"source_term":"Wait","target_term":"Patiente","status":"approved",
                "cue_scope":{"first":1,"last":1,"target_language":"fr",
                "source_sha256":hashlib.sha256(paths[1].read_bytes()).hexdigest()}}]))
    ledger.setup_selection("all",source_language="en",target_language="fr",glossary=glossary)
    reopened = BilingualReview(*paths)
    assert reopened.setup_info()["scoped_cues"] == 1
    p = reopened.packet()
    assert "approved_terms_for_this_cue" not in p["current"][1]
    assert p["current"][0]["approved_terms_for_this_cue"] == {"Wait":"Patiente"}
    rr=dict(snapshot=p["snapshot"],checked_ids=p["ids"],issues=[])
    with pytest.raises(ValueError):
        reopened.record(dict(p,language_pair={"source":"fr","target":"en"}),rr)
    p["current"][0]["approved_terms_for_this_cue"]={"Wait":"Different"}
    with pytest.raises(ValueError):
        reopened.record(p,rr)


def test_flagged_scope_uses_actual_detector_and_local_language_contract(paths):
    paths[2].write_text(paths[1].read_text().replace("Wait.","Attends.",1))
    ledger = BilingualReview(*paths)
    ids = ledger.setup_selection("flagged",source_language="en",target_language="fr")
    assert "2" in ids
    with pytest.raises(ValueError):
        ledger.setup_selection("range",first=3,last=3)


def test_crash_after_send_no_hidden_retry(paths):
    ledger = BilingualReview(*paths)

    def died(payload):
        raise KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        step(ledger, died)
    ledger = BilingualReview(*paths)
    status = step(ledger, forbidden)
    assert status["state"] == "manual-check-required"
    assert (
        status["usage"]["unknown_usage_requests"] == 1
        and status["usage"]["reported_usd"] is None
    )
    assert status["usage"]["budget_tokens_used_or_reserved"] > 2400
    p = ledger.packet(limit=1)
    ledger.record(p, dict(snapshot=p["snapshot"], checked_ids=p["ids"], issues=[]))
    assert step(ledger)["review"]["checked"] == 2
    assert dispatch_status(ledger)["requests"] == 2
    assert dispatch_status(ledger)["unknown_usage_requests"] == 1


@pytest.mark.parametrize("when", ["before_record", "after_record"])
def test_saved_receipt_replay_never_dispatches(paths, monkeypatch, when):
    ledger = BilingualReview(*paths)
    original = ledger.record

    def interrupted(*args):
        if when == "after_record":
            original(*args)
        raise KeyboardInterrupt()

    monkeypatch.setattr(ledger, "record", interrupted)
    with pytest.raises(KeyboardInterrupt):
        step(ledger)
    reopened = BilingualReview(*paths)
    assert step(reopened, forbidden)["review"]["checked"] == 1
    assert dispatch_status(reopened)["requests"] == 1


def test_concurrent_dispatch_is_single_flight(paths):
    ledger = BilingualReview(*paths)
    sent, finish = Event(), Event()

    def wait(payload):
        sent.set()
        assert finish.wait(4)
        return reply(payload)

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(step, ledger, wait)
        assert sent.wait(3)
        try:
            assert step(BilingualReview(*paths), forbidden)["usage"]["requests"] == 1
        finally:
            finish.set()
        assert first.result()["review"]["checked"] == 1


def test_invalid_and_missing_usage(paths):
    ledger = BilingualReview(*paths)
    r = step(ledger, lambda p: {"choices": []})
    assert r["state"] == "manual-check-required" and r["review"]["checked"] == 0
    assert r["usage"]["unknown_usage_requests"] == 1
    assert r["usage"]["last"]["note"] == "invalid-or-conflicting-receipt"
    assert step(ledger, forbidden)["state"] == "manual-check-required"


def test_missing_key_before_send_creates_no_outstanding_reservation(paths):
    ledger = BilingualReview(*paths)
    with pytest.raises(ValueError, match="API key"):
        step(ledger, None, sender_factory=lambda: openrouter_sender({}))
    assert dispatch_status(ledger)["requests"] == 0
    assert step(ledger, batch_size=2)["review"]["coverage_complete"]
    # Once coverage is complete, even constructing a network client is unnecessary.
    assert step(ledger, None, sender_factory=forbidden)["state"] == "all-checked"


def test_http_failure_is_recorded_without_secrets(paths):
    def fail(_):
        raise ProviderError("authentication", "example credential: must-not-log")

    result = step(BilingualReview(*paths), fail)
    assert result["usage"]["last"]["note"] == "authentication"
    assert "must-not-log" not in str(result)
    with pytest.raises(ValueError):
        openrouter_sender({})


def test_literal_marker_across_reopen_and_export(paths):
    source, draft = paths[1:]
    source.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nType <TAG_1> now.\n", encoding="utf-8"
    )
    draft.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nTapez <TAG_1> hier.\n", encoding="utf-8"
    )
    p = BilingualReview(*paths).packet()
    change = p["current"][0]["draft"].replace("hier", "maintenant")
    reopened = BilingualReview(*paths)
    reopened.record(
        p,
        dict(
            snapshot=p["snapshot"],
            checked_ids=p["ids"],
            issues=[
                dict(
                    id="1",
                    category="meaning",
                    source_quote="now",
                    reason="Wrong time",
                    replacement=change,
                )
            ],
        ),
    )
    final = BilingualReview(*paths)
    final.decide("1", "accept")
    assert "Tapez <TAG_1> maintenant." in final.export().read_text(encoding="utf-8-sig")


def test_credit_rejection_can_be_cleared_without_retrying_or_resetting_count(paths):
    from nyx_ai_translator.reports.review_dispatch import acknowledge_rejection

    ledger = BilingualReview(*paths)

    def quota(payload):
        raise ProviderError("quota", "payment required")

    report = step(ledger, quota)["usage"]
    assert report["last"]["note"] == "quota"
    assert acknowledge_rejection(ledger, report["last"]["id"])["requests"] == 1
    assert step(ledger, forbidden, max_requests=1)["state"] == "allowance-reached"
    assert step(ledger)["usage"]["requests"] == 2
    with pytest.raises(ValueError):
        acknowledge_rejection(ledger, 1)


def test_gui_consent_and_review(paths, monkeypatch):
    from fastapi.testclient import TestClient
    from nyx_ai_translator import core
    from nyx_ai_translator.gui.app import create_app
    from nyx_ai_translator.reports import review_dispatch as mod

    app = create_app(
        session_token="test",
        config_loader=core.default_config,
        job_db_path=paths[0].parent / "jobs.sqlite",
    )
    monkeypatch.setattr(mod, "openrouter_sender", lambda c: reply)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert "paidReviewStart" in client.get("/").text
        rid = client.post(
            "/api/review/open",
            json={"source_path": str(paths[1]), "output_path": str(paths[2])},
        ).json()["review_id"]
        route = f"/api/review/{rid}/bilingual"
        payload = dict(
            action="paid-step",
            model="openai/gpt-4o-mini",
            max_requests=1,
            token_budget=10000,
        )
        assert client.post(route, json=payload).status_code == 400
        assert client.post(route, json={"action": "usage"}).json()["requests"] == 0
        assert client.post(route, json=dict(payload, consent=True)).json()["review"][
            "coverage_complete"
        ]
        assert (
            client.post(route, json=dict(payload, consent=True)).json()["usage"][
                "requests"
            ]
            == 1
        )
