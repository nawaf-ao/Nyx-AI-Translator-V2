"""Phase 23 Gate 5: real-corrections benchmark (format, import, split, scoring, cache, CLI).

Fixtures are synthetic copies of the private evidence layouts; no private data is in the repo.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from nyx_ai_translator.benchmark.dataset import (
    clean_text,
    failure_type_from_reason,
    import_benchmark,
    load_items,
    split_of,
    verify_benchmark,
)
from nyx_ai_translator.benchmark.scoring import (
    RUBRIC,
    JudgementCache,
    Spend,
    dexter_category,
    score,
    score_arm,
    summarize,
)
from nyx_ai_translator.cli import main as cli_main


SOURCES = {"dexter": ".certification/phase21-r0/private-r1",
           "phase21": ".certification/phase21-qualification/balanced-qualification-r4/source-only-rescore",
           "odyssey": "../odyssey", "dbs": "../dbs/episodes", "dbk": "../dbk"}


def write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    path.write_text(text, encoding="utf-8")


def srt(rows) -> str:
    return "\n\n".join(f"{i}\n00:00:0{i},000 --> 00:00:0{i},900\n{t}" for i, t in rows) + "\n"


@pytest.fixture
def evidence(tmp_path):
    repo = tmp_path / "repo"
    dexter = repo / ".certification/phase21-r0/private-r1"
    write(dexter / "edits-private.json", [
        {"episode": "S02E01", "id": 2, "source": "I got an address on the Ripper.", "draft": " لدي عنوان عن السفاح.",
         "neighbors": ["Hermano.", "Cubano."], "accepted": "لدي عنوان للسفاح.", "proposal": "",
         "previous_reason": "An address on means a location, not information.", "whitespace_only": False},
        {"episode": "S02E01", "id": 9, "source": "Thank you, Ms. Prater.", "draft": "شكرًا لك يا سيد براتر.",
         "neighbors": ["Here.", "Sure."], "accepted": "شكرًا لكِ يا سيدة براتر.", "proposal": "",
         "previous_reason": "Feminine address for Ms. Prater.", "whitespace_only": False},
    ])
    write(dexter / "classification-private.json", {"S02E01:2": {"category": "substantive", "reason": "x"},
                                                   "S02E01:9": {"category": "disputed", "reason": "y"}})
    write(dexter / "blind.json", [{"case": "c1", "source": "You're no hero.", "draft": "لست بطلًا.",
                                   "neighbors": ["Fine.", "Go."]}])
    write(dexter / "identity-private.json", {"c1": ["S02E01", 1]})
    odyssey = tmp_path / "odyssey"
    write(odyssey / "source.srt", srt([(1, "Sail!"), (2, "Burn it to the ground!"), (3, "Port! Port!"), (4, "Go.")]))
    write(odyssey / "draft.srt", srt([(1, "أبحروا!"), (2, "أحرقها وهي تصرخ!"), (3, "يمين! يمين!"), (4, "اذهب.")]))
    write(odyssey / "review-decisions.json", [{"id": 2, "text": "أحرقوها عن آخرها!", "reason": "Keep the destruction.",
                                               "before": "أحرقها وهي تصرخ!", "english": "Burn it to the ground!"}])
    episode = tmp_path / "dbs/episodes/S01E001"
    episode.mkdir(parents=True)
    with (episode / "review.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["id", "start", "end", "original", "translated", "severity", "warnings", "provider"])
        writer.writerow(["1", "", "", "Let's go!", "{\\i1}هيا بنا!", "ok", "", "openrouter"])
        writer.writerow(["2", "", "", "Kakarot!", "كاكاروت!", "ok", "", "openrouter"])
    write(episode / "pairs.json", [{"id": "1", "en": "Let's go!", "ar": "‏هيا بنا!‏"},
                                   {"id": "2", "en": "Kakarot!", "ar": "كاكاروتو!"}])
    write(episode / "adjudication.json", {"applied": [{"id": "2", "before": "كاكاروت!", "after": "كاكاروتو!",
                                                       "reason": "Name spelling: Kakarot."}], "rejected": []})
    qual = repo / ".certification/phase21-qualification/balanced-qualification-r4/source-only-rescore"
    packet = "Translate all subtitle text:\n" + json.dumps([{"id": "4", "text": "Ms. Frieren.", "speaker": "FERN"},
                                                             {"id": "5", "text": "You're late.", "speaker": "FRIEREN"}])
    write(qual / "all-packet-content.json", {"abc": packet})
    write(qual / "rescore.json", {"ledger": [{"episode": "frieren-e11", "id": 5, "request_sha256": "abc",
                                              "decision": "material", "reason": "Gender of the addressee.",
                                              "source": "You're late.", "draft": "تأخرتَ.", "export": "تأخرتَ."}],
                                  "episodes": {"frieren-e11": {"dialogue": 2}}})
    write(qual / "final-decision.json", {"new_material": [], "total": [1, 2], "by_episode": {"frieren-e11": [1, 2]}})
    return repo


def test_import_is_reproducible_traceable_and_split_by_id(evidence, tmp_path):
    out = tmp_path / "bench"
    manifest = import_benchmark(evidence, out, SOURCES)
    items = load_items(out)
    by_id = {i.item_id: i for i in items}
    assert manifest["items"] == len(items) == 2 + 1 + 1 + 1 + 2 + 1  # dexter edits+control, odyssey edit+control, dbs, phase21
    assert by_id["dexter:S02E01:2"].severity == "substantive" and by_id["dexter:S02E01:2"].reference == "لدي عنوان للسفاح."
    assert by_id["dexter:S02E01:1"].label == "control" and by_id["dexter:S02E01:1"].neighbors_after == ["Go."]
    assert by_id["odyssey:2"].neighbors_before == ["Sail!"] and by_id["odyssey:2"].neighbors_after == ["Port! Port!"]
    assert by_id["dbs:S01E001:2"].label == "corrected" and by_id["dbs:S01E001:2"].failure_type == "name"
    assert by_id["dbs:S01E001:1"].label == "control"  # bidi marks and ASS tags are not edits
    assert by_id["phase21:frieren-e11:5"].speaker == "FRIEREN" and by_id["phase21:frieren-e11:5"].neighbors_before == ["Ms. Frieren."]
    assert all(item.provenance["sha256"] and item.split in ("dev", "heldout") for item in items)
    first = (out / "items.jsonl").read_bytes()
    assert import_benchmark(evidence, out, SOURCES)["items_sha256"] == manifest["items_sha256"]
    assert (out / "items.jsonl").read_bytes() == first
    assert verify_benchmark(out)["ok"]
    (evidence / ".certification/phase21-r0/private-r1/blind.json").write_text("[]", encoding="utf-8")
    check = verify_benchmark(out)
    assert not check["ok"] and check["evidence_files_changed"]


def test_split_never_depends_on_other_items():
    assert split_of("dexter:S02E01:2") == split_of("dexter:S02E01:2")
    halves = {split_of(f"x:{i}") for i in range(50)}
    assert halves == {"dev", "heldout"}


@pytest.mark.parametrize("reason, kind", [
    ("Name spelling: Kakarot.", "name"), ("The cue alone does not establish the addressee.", "addressee"),
    ("Feminine address for Ms. Prater.", "addressee"), ("Masculine dual for two women.", "gender"),
    ("Candidate A changes the subject from you to Prater.", "role"), ("Whatever is dismissive and absent.", "omission"),
    ("The revision is more idiomatic.", "style"), ("", "unknown"),
])
def test_failure_type_heuristic(reason, kind):
    assert failure_type_from_reason(reason) == kind


def test_clean_text_ignores_markup_and_bidi_marks():
    assert clean_text("‏{\\i1}هيا<ASS_BREAK_1>بنا\\N!‏") == "هيا بنا !"


def test_dexter_category_matches_phase21_rule():
    assert dexter_category("C", "G", False) == "critical"
    assert dexter_category("S", "P", False) == "substantive"
    assert dexter_category("P", "G", False) == "optional"
    assert dexter_category("S", "S", False) == "disputed"
    assert dexter_category("G", "U", False) == "disputed"
    assert dexter_category("", "", False) == "unscored"
    assert dexter_category("C", "G", True) == "layout-only"


class FakeJudge:
    """Grades by text: anything containing BAD is S; records exactly what it saw."""

    def __init__(self):
        self.calls = []

    def __call__(self, messages):
        self.calls.append(messages)
        rows = json.loads(messages[1]["content"].split("A, B. ", 1)[1])
        out = [[r[0], "S" if "BAD" in r[4] else "G", "S" if "BAD" in r[5] else "G", "ok"] for r in rows]
        return out, {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0001}


def test_scoring_is_blind_randomized_cached_and_capped(evidence, tmp_path):
    out = tmp_path / "bench"
    import_benchmark(evidence, out, SOURCES)
    items = load_items(out)
    candidates = {i.item_id: ("BAD " + i.nyx_output if i.label == "control" else "fixed") for i in items}
    judge = FakeJudge()
    cache = JudgementCache(out / "judgements.jsonl")
    results = score_arm(items, candidates, arm="t", cache=cache, judge=judge, spend=Spend(cap_usd=1.0))
    assert len(results) == len(items) and len(judge.calls) == 1
    sent = judge.calls[0][1]["content"]
    assert judge.calls[0][0]["content"] == RUBRIC
    assert all(i.reference not in sent for i in items if i.reference)  # the judge never sees the accepted correction
    assert "candidate" not in sent.casefold() and "nyx" not in sent.casefold()
    rows = json.loads(sent.split("A, B. ", 1)[1])
    positions = {("fixed" == r[4]) for r in rows}
    assert positions == {True, False}  # the arm appears as both A and B
    summary = summarize(items, results, candidates)
    assert summary["controls"]["harmful_rewrites"] == summary["controls"]["items"]
    again = FakeJudge()
    cached = score_arm(items, candidates, arm="t", cache=JudgementCache(out / "judgements.jsonl"), judge=again,
                       spend=Spend(cap_usd=1.0))
    assert again.calls == [] and cached.keys() == results.keys() and all(r["cached"] for r in cached.values())
    with pytest.raises(RuntimeError, match="spending cap"):
        score_arm(items, {k: v + "!" for k, v in candidates.items()}, arm="t2", cache=cache, judge=FakeJudge(),
                  spend=Spend(cap_usd=0.001))


def test_score_without_judge_uses_only_cached_and_spends_nothing(evidence, tmp_path):
    out = tmp_path / "bench"
    import_benchmark(evidence, out, SOURCES)
    report = score(out, arm="stored", candidates={}, split="all", judge=None)
    assert report["scored"] == 0 and report["spend"]["requests"] == 0
    assert (out / "reports" / "stored-all.json").exists()


def test_cli_import_verify_stats(evidence, tmp_path, capsys):
    out = tmp_path / "bench"
    sources = tmp_path / "sources.json"
    sources.write_text(json.dumps(SOURCES), encoding="utf-8")
    assert cli_main(["benchmark", "import", "--evidence-root", str(evidence), "--out", str(out),
                     "--sources", str(sources)]) == 0
    capsys.readouterr()
    assert cli_main(["benchmark", "verify", "--data", str(out)]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert cli_main(["benchmark", "stats", "--data", str(out)]) == 0
