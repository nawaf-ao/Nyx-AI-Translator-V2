import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.reports import bilingual_cli, review_dispatch


@pytest.fixture
def review(tmp_path, monkeypatch):
    source, draft = tmp_path / "source.srt", tmp_path / "draft.srt"
    for path, lines in (
        (source, ["Turn back.", "Wait here.", "Look up."]),
        (draft, ["Fais demi-tour.", "Attends ici.", "Regarde en haut."]),
    ):
        path.write_text(
            "\n\n".join(
                f"{i}\n00:00:0{i},000 --> 00:00:0{i},900\n{text}"
                for i, text in enumerate(lines, 1)
            ) + "\n",
            encoding="utf-8",
        )
    ledger = tmp_path / "review.sqlite"
    args = ["--source", str(source), "--draft", str(draft), "--ledger", str(ledger)]
    calls = []

    def send(payload):
        packet = json.loads(payload["messages"][1]["content"])
        calls.append(packet["ids"])
        reply = dict(snapshot=packet["snapshot"], checked_ids=packet["ids"], issues=[])
        return {
            "usage": {"total_tokens": 500},
            "choices": [{"message": {"content": json.dumps(reply)}}],
        }

    monkeypatch.setattr(core, "load_config", core.default_config)
    monkeypatch.setattr(review_dispatch, "openrouter_sender", lambda config: send)
    paid = [
        *args, "review-all", "--model", "test/review", "--allow-paid-review",
        "--max-requests", "2", "--token-budget", "100000",
    ]
    return args, paid, calls, ledger


@pytest.mark.parametrize("scope", [[], ["--scope", "all"], ["--scope", "flagged"]])
@pytest.mark.parametrize("bounds", [["--first", "1"], ["--last", "2"], ["--first", "2", "--last", "2"]])
def test_review_bounds_require_range_before_opening_ledger(review, capsys, scope, bounds):
    _, paid, calls, ledger = review
    assert bilingual_cli.main(paid + scope + bounds) == 1
    assert "--scope range" in json.loads(capsys.readouterr().err)["error"]
    assert calls == []
    assert not ledger.exists()


def test_empty_range_cannot_expand_to_paid_full_file_review(review, capsys):
    _, paid, calls, ledger = review
    assert bilingual_cli.main(paid + ["--scope", "range"]) == 1
    assert "--first or --last" in json.loads(capsys.readouterr().err)["error"]
    assert calls == []
    assert not ledger.exists()


@pytest.mark.parametrize("first,last", [(0, 1), (3, 2), (2, 4)])
def test_invalid_range_never_sends(review, first, last):
    _, paid, calls, _ = review
    assert bilingual_cli.main(paid + ["--scope", "range", "--first", str(first), "--last", str(last)]) == 1
    assert calls == []


@pytest.mark.parametrize(("selection", "ids"), [
    ([], ["1", "2", "3"]),
    (["--scope", "all"], ["1", "2", "3"]),
    (["--scope", "range", "--first", "2", "--last", "2"], ["2"]),
    (["--scope", "range", "--last", "1"], ["1"]),
    (["--scope", "range", "--first", "3"], ["3"]),
    (["--scope", "flagged", "--source-language", "en", "--target-language", "fr"], ["3"]),
])
def test_review_dispatch_and_whole_file_coverage(review, monkeypatch, capsys, selection, ids):
    args, paid, calls, _ = review
    monkeypatch.setattr(bilingual_cli.BilingualReview, "flagged_ids", lambda *a, **kw: ["3"])
    assert bilingual_cli.main(paid + selection) == 0
    assert calls == [ids]
    result = json.loads(capsys.readouterr().out)
    assert result["review"]["eligible"] == 3
    assert result["review"]["checked"] == len(ids)
    assert result["review"]["coverage_complete"] is (len(ids) == 3)
    if len(ids) < 3:
        assert result["state"] == "selection-checked"
        assert bilingual_cli.main(args + ["export"]) == 1


def test_packet_bounds_still_page_without_range_scope(review, capsys):
    args, _, calls, _ = review
    assert bilingual_cli.main(args + ["packet", "--first", "2", "--last", "2"]) == 0
    assert json.loads(capsys.readouterr().out)["ids"] == ["2"]
    assert calls == []
