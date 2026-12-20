"""Phase 24 Gate 8: Best reviews only risky cues; style-only corrections are rejected in code."""

from __future__ import annotations

import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.pipeline.best_review import best_review_scope, run_full_review
from nyx_ai_translator.reports.bilingual import BilingualReview

SRT = ("1\n00:00:01,000 --> 00:00:02,000\nThe train leaves at six.\n\n"
       "2\n00:00:03,000 --> 00:00:04,000\nWhere are you going?\n\n"
       "3\n00:00:05,000 --> 00:00:06,000\nI never said that.\n\n"
       "4\n00:00:07,000 --> 00:00:08,000\nRoom 12 is empty.\n\n"
       "5\n00:00:09,000 --> 00:00:10,000\nThe sky is blue.\n")
DRAFT = ("1\n00:00:01,000 --> 00:00:02,000\nيغادر القطار في السادسة.\n\n"
         "2\n00:00:03,000 --> 00:00:04,000\nإلى أين تذهب؟\n\n"
         "3\n00:00:05,000 --> 00:00:06,000\nقلت ذلك.\n\n"
         "4\n00:00:07,000 --> 00:00:08,000\nالغرفة فارغة.\n\n"
         "5\n00:00:09,000 --> 00:00:10,000\nthe sky أزرق.\n")


@pytest.fixture
def pair(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    source, draft = tmp_path / "e.en.srt", tmp_path / "e.ar.srt"
    source.write_text(SRT, encoding="utf-8")
    draft.write_text(DRAFT, encoding="utf-8")
    return source, draft


def test_risky_selection_skips_safe_cues(pair, tmp_path):
    review = BilingualReview(tmp_path / "r.sqlite", *pair)
    selected = review.setup_selection("risky", source_language="en", target_language="ar")
    # 2: unclear "you"; 3: the negation disappeared; 4: the number disappeared; 5: English left in the draft
    assert selected == ["2", "3", "4", "5"]
    assert review.setup_selection("all", source_language="en", target_language="ar") is None  # None = every cue


def test_scope_setting_is_validated():
    assert best_review_scope({"general": {}}) == "risky"
    assert best_review_scope({"general": {"best_review_scope": "all"}}) == "all"
    with pytest.raises(ValueError):
        best_review_scope({"general": {"best_review_scope": "some"}})


def test_best_reviews_risky_cues_and_rejects_style_only_edits(pair):
    source, draft = pair
    sent: list[list[str]] = []

    def sender(payload):
        packet = json.loads(payload["messages"][-1]["content"])
        sent.append(packet["ids"])
        issues = []
        for row in packet["current"]:
            if row["id"] == "3":
                issues.append({"id": "3", "category": "meaning", "source_quote": "never", "reason": "negation lost",
                               "replacement": "لم أقل ذلك قط.", "linked_ids": ["3"]})
            if row["id"] == "4":
                issues.append({"id": "4", "category": "style", "source_quote": "Room 12", "reason": "smoother",
                               "replacement": "الغرفة 12 خالية.", "linked_ids": ["4"]})
        content = json.dumps({"snapshot": packet["snapshot"], "checked_ids": packet["ids"], "issues": issues,
                              "uncertain_ids": []}, ensure_ascii=False)
        return {"choices": [{"message": {"content": content}}], "usage": {"total_tokens": 10, "cost": 0.0001}}

    cfg = core.default_config()
    cfg["providers"]["openrouter"]["api_key"] = "test-key"
    summary = run_full_review(source, draft, cfg, source_language="en", target_language="ar",
                              sender_factory=lambda: sender, mode="best")
    assert [i for batch in sent for i in batch] == ["2", "3", "4", "5"]  # cue 1 never sent
    assert summary["state"] == "complete" and summary["scope"] == "risky" and summary["selected"] == 4
    assert summary["style_rejected"] == 1 and summary["suggestions"] == 1  # only the meaning fix waits


def test_a_quote_that_is_not_in_the_source_is_rejected(pair, tmp_path):
    review = BilingualReview(tmp_path / "q.sqlite", *pair)
    review.setup_selection("all", source_language="en", target_language="ar")
    packet = review.packet(limit=2)
    bad = {"snapshot": packet["snapshot"], "checked_ids": packet["ids"], "uncertain_ids": [],
           "issues": [{"id": packet["ids"][0], "category": "meaning", "source_quote": "leaves at seven",
                       "reason": "time", "replacement": "يغادر القطار في السابعة.", "linked_ids": [packet["ids"][0]]}]}
    with pytest.raises(ValueError, match="exact quote"):
        review.record(packet, bad)
