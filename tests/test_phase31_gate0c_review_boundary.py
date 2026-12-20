"""Gate 0C. Exercise serialized review requests and durable receipts entirely offline."""

import json
from pathlib import Path

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.pipeline.best_review import run_full_review
from nyx_ai_translator.reports import review_dispatch
from nyx_ai_translator.reports.bilingual import BilingualReview
from nyx_ai_translator.reports.review_dispatch import dispatch_status, review_step
from phase31_support import FIXTURES, cue_signature, estimate_guard, source_hash


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "settings")
    with estimate_guard(), pytest.MonkeyPatch.context() as patch:
        # Best/Full imports review_step at call time. Exercise that one real
        # ledger function. The provider factory, HTTP, sockets and children stay blocked.
        patch.setattr(review_dispatch, "review_step", review_step)
        yield


def pair(folder, ext="ass"):
    source, draft = [folder / f"ten.{lang}.{ext}" for lang in ("en", "ar")]
    text = (FIXTURES / f"ten.{ext}").read_text(encoding="utf-8")
    source.write_text(text, encoding="utf-8")
    draft.write_text(text.replace("Beacon-", "Draft-").replace("Blue ", "Azure "), encoding="utf-8-sig")
    assert len(cue_signature(source)) == 10
    return source, draft


def issue(row, quote):
    return dict(id=row["id"], category="meaning", source_quote=quote, reason="Restore wording",
                replacement=row["draft"].replace("Draft-", "Corrected-"), linked_ids=[row["id"]])


def reply(packet, *issues):
    return dict(snapshot=packet["snapshot"], checked_ids=packet["ids"], issues=list(issues))


class Recorder:
    def __init__(self, fault=None):
        self.payloads = []
        self.fault = fault

    def __call__(self, payload):
        self.payloads.append(payload)
        packet = json.loads(payload["messages"][-1]["content"])
        issues = [issue(row, "Blue sky" if self.fault != "hidden" else "Secret-ASS-Rain")
                  for row in packet["current"] if row["id"] == "5"]
        value = reply(packet, *issues)
        if self.fault == "missing":
            value["checked_ids"] = packet["ids"][1:]
        content = "{" if self.fault == "malformed" else json.dumps(value, ensure_ascii=False)
        return {"usage": {"total_tokens": 50}, "choices": [{"message": {"content": content}}]}


def step(review, recorder, **kwargs):
    return review_step(review, model="test/reviewer", max_requests=10, token_budget=100_000,
                       sender=recorder, **kwargs)


def assert_clean(payload):
    wire = json.dumps(payload, ensure_ascii=False)
    for canary in ("Hidden-", "Veil-", "Note-", "Secret-", "DrawingActor", "7381", "9274", "5842", "1637",
                   r"\an8", r"\k20", r"\k15", r"\p1", r"\i1", r"\i0", "<v Alice>", "</v>", "align:start",
                   "card-", "X1:731", "00:00:01", "__ass_", "__speaker__", "spans", "fixture-credential"):
        assert canary not in wire
    packet = json.loads(payload["messages"][-1]["content"])
    assert packet["schema_version"] == 5
    return packet


@pytest.mark.parametrize("ext", ["ass", "ssa", "srt", "vtt"])
def test_serialized_current_neighbors_and_frozen_proposals(tmp_path, ext):
    paths = pair(tmp_path, ext)
    before = [source_hash(p) for p in paths]
    ledger = tmp_path / "review.sqlite"
    review = BilingualReview(ledger, *paths)
    recorder = Recorder()
    for _ in range(5):
        assert step(review, recorder, batch_size=2)["state"] == "recorded"
    assert len(recorder.payloads) == 5
    packets = [assert_clean(payload) for payload in recorder.payloads]
    rows = [row for packet in packets for row in packet["current"]]
    assert [r["id"] for r in rows] == [str(i) for i in range(1, 11)]
    expected = [
        "هل وصلت، Mira 42؟", "Café 7", "North جنوب", "Print <TAG_37> literally.",
        "Blue sky", "Sunrise", "Door 12", "Lina & Sam" if ext == "vtt" else "Lina &amp; Sam", "Check https://example.test/map",
        "إلى اللقاء، <i>Noor</i>!" if ext in ("ass", "ssa") else "إلى اللقاء، Noor!",
    ]
    for packet in packets:
        assert packet["neighbors"]
        for row in packet["current"] + packet["neighbors"]:
            i = int(row["id"])
            assert row["source"] == f"Beacon-{ext.upper()}-{i} {expected[i-1]}"
            if ext in ("ass", "ssa"):
                assert row["speaker"] == f"Actor{i}"
            if ext == "vtt" and i == 5:
                assert row["speaker"] == "Alice"
    reopened = BilingualReview(ledger, *paths)
    assert "<NYX_LITERAL_" in rows[3]["draft"]
    assert rows[3]["draft"] == reopened._packet_for(["4"])["current"][0]["draft"]
    assert "<ASS_BREAK_" in rows[2]["draft"]
    proposal, = reopened.status()["proposals"]
    local = {"ass": "Blue {Secret-ASS-Rain}sky", "ssa": "Blue {Secret-SSA-Rain}sky",
             "vtt": "Blue <v Alice>sky"}.get(ext, "Blue sky")
    assert proposal["source_quote"] == local and local in proposal["source"]
    assert [source_hash(p) for p in paths] == before


@pytest.mark.parametrize(("cue", "quote", "local"), [
    ("2", "2 Café 7", r"2 {\i1}Café 7"),
    ("3", "North  جنوب", r"North\Nجنوب"),
    ("4", "<TAG_37>", "<TAG_37>"),
    ("5", "Blue sky", "Blue {Secret-ASS-Rain}sky"),
    ("6", "Sunrise", r"Sun{\k15}rise"),
    ("7", "Door 12", r"Door\h12"),
    ("8", "Lina &amp; Sam", "Lina &amp; Sam"),
    ("9", "https://example.test/map", "https://example.test/map"),
    ("10", "اللقاء، <i>Noor</i>!", "اللقاء، <i>Noor</i>!"),
])
def test_record_maps_visible_quote_to_original_span(tmp_path, cue, quote, local):
    review = BilingualReview(tmp_path / "r.sqlite", *pair(tmp_path))
    packet = review.packet(selected_ids=[cue])
    response = reply(packet, issue(packet["current"][0], quote))
    proposal, = review.record(packet, response)["proposals"]
    assert proposal["source_quote"] == local
    assert response["issues"][0]["source_quote"] == quote


@pytest.mark.parametrize(("cue", "quote"), [
    ("1", r"{\an8}"), ("1", r"\an8"), ("1", "7381 9274"), ("1", "Actor1"),
    ("5", "Secret-ASS-Rain"), ("5", "Blue {Secret-ASS-Rain}sky"), ("5", "Sunrise"),
    ("5", "Blue ocean"), ("5", ""), ("5", " \t "), ("6", r"\k20"),
    ("7", r"Door\h12"), ("10", "اللقاء، Noor!"),
])
def test_record_rejects_hidden_invented_or_skipped_evidence(tmp_path, cue, quote):
    review = BilingualReview(tmp_path / "r.sqlite", *pair(tmp_path))
    packet = review.packet(selected_ids=[cue])
    with pytest.raises(ValueError, match="exact quote"):
        review.record(packet, reply(packet, issue(packet["current"][0], quote)))
    assert review.status()["checked"] == 0


@pytest.mark.parametrize("fault", ["neighbor", "current", "snapshot", "missing", "duplicate", "order", "version"])
def test_bad_current_receipt_is_atomic(tmp_path, fault):
    review = BilingualReview(tmp_path / "r.sqlite", *pair(tmp_path))
    packet = review.packet(first=4, last=5)
    response = reply(packet)
    if fault == "neighbor":
        packet["neighbors"][0]["source"] = "tampered"
    elif fault == "current":
        packet["current"][1]["source"] = review.rows[4]["original"]
    elif fault == "snapshot":
        response["snapshot"] = "wrong"
    elif fault == "version":
        packet["schema_version"] = 6
    else:
        response["checked_ids"] = {"missing": ["4"], "duplicate": ["4", "4"], "order": ["5", "4"]}[fault]
    with pytest.raises(ValueError):
        review.record(packet, response)
    assert review.status()["checked"] == 0


@pytest.mark.parametrize("version", [1, 2, 3])
@pytest.mark.parametrize("state", ["sending", "blocked", "received"])
def test_historical_rows_reconcile_locally_without_transmission(tmp_path, version, state):
    paths = pair(tmp_path)
    ledger = tmp_path / "r.sqlite"
    review = BilingualReview(ledger, *paths)
    review.bind_languages("en", "ar")
    packet = review._packet_for(["5"], version=version)
    row = packet["current"][0]
    assert row["source"].endswith("Blue {Secret-ASS-Rain}sky")
    assert any(r"\k20" in n["source"] for n in packet["neighbors"])
    with pytest.raises(ValueError, match="exact quote"):
        review.record(packet, reply(packet, issue(row, "Blue sky")), validate_only=True)
    content = json.dumps(reply(packet, issue(row, "Secret-ASS-Rain")))
    dispatch_status(review)
    with review.connect() as db:
        db.execute("INSERT INTO nyx_review_dispatch(model,packet,reserve,state,content) VALUES(?,?,?,?,?)",
                   ("test/reviewer", json.dumps(packet), 100, state, content if state == "received" else None))
    recorder = Recorder()
    result = step(BilingualReview(ledger, *paths), recorder)
    assert recorder.payloads == [] and result["usage"]["requests"] == 1
    if state == "received":
        assert result["state"] == "recorded"
        assert result["review"]["proposals"][0]["source_quote"] == "Secret-ASS-Rain"
        assert step(review, recorder, selected_ids=["6"])["state"] == "recorded"
        assert assert_clean(recorder.payloads[0])["ids"] == ["6"]
    else:
        assert result["state"] == "manual-check-required" and result["review"]["checked"] == 0


def test_nested_listener_evidence_and_bounded_speaker_are_safe(tmp_path):
    source, draft = pair(tmp_path)
    lines = source.read_text(encoding="utf-8").splitlines()
    changes = {
        "Actor1": ("RIN", r"{\an8}Ms. Vega, over here."),
        "Actor2": ("VEGA", "The bridge is closed."),
        "Actor3": ("RIN", "You're right."),
        "Actor4": ("A" * 70, "Wait."),
        "Actor5": ("Actor{Secret-label}", "Blue sky"),
    }
    for index, line in enumerate(lines):
        if line.startswith("Dialogue:"):
            fields = line.split(",", 9)
            if fields[4] in changes:
                fields[4], fields[9] = changes[fields[4]]
                lines[index] = ",".join(fields)
    source.write_text("\n".join(lines) + "\n", encoding="utf-8")
    review = BilingualReview(tmp_path / "r.sqlite", source, draft)
    review.bind_languages("en", "ar")
    recorder = Recorder()
    assert step(review, recorder, selected_ids=["3"])["state"] == "recorded"
    packet = assert_clean(recorder.payloads[0])
    assert packet["current"][0]["reply_evidence"] == {
        "previous_speaker": "VEGA", "turn": "2", "source_title": "Ms. Vega",
        "title_cue": "1", "link": "apparent reply",
    }
    neighbors = {row["id"]: row for row in packet["neighbors"]}
    # Overlong labels are suppressed instead of transmitting a prefix of a possible note.
    assert "speaker" not in neighbors["4"] and "speaker" not in neighbors["5"]


def test_mixed_drawing_blocks_unaligned_pair_before_reservation(tmp_path):
    source, draft = pair(tmp_path)
    source.write_text(source.read_text(encoding="utf-8").replace("Blue ", r"{\p 1}m 7381 9274{\p0}"), encoding="utf-8")
    # The mixed event is now kept local, so its unmodified counterpart in
    # the older draft breaks alignment before a review can even be opened.
    assert len(cue_signature(source)) == 9 and len(cue_signature(draft)) == 10
    ledger = tmp_path / "r.sqlite"
    with pytest.raises(ValueError, match="cue counts"):
        BilingualReview(ledger, source, draft)
    assert not ledger.exists()


@pytest.mark.parametrize(("ext", "old", "bad"), [
    ("ass", "Blue ", "{outer {inner} not}"),
    ("vtt", "<v Alice>", r"{\an8<v Alice>}"),
])
def test_ambiguous_neighbor_blocks_dispatch_before_reservation(tmp_path, ext, old, bad):
    source, draft = pair(tmp_path, ext)
    source.write_text(source.read_text(encoding="utf-8").replace(old, bad), encoding="utf-8")
    review = BilingualReview(tmp_path / "r.sqlite", source, draft)
    recorder = Recorder()
    with pytest.raises(ValueError, match="Ambiguous|Overlapping"):
        step(review, recorder, selected_ids=["4"])
    assert not recorder.payloads and dispatch_status(review)["requests"] == 0


def test_dispatch_refuses_legacy_packet_before_reservation(tmp_path, monkeypatch):
    review = BilingualReview(tmp_path / "r.sqlite", *pair(tmp_path))
    old = review._packet_for(["5"], version=3)
    monkeypatch.setattr(review, "packet", lambda **kw: old)
    recorder = Recorder()
    with pytest.raises(ValueError, match="local replay"):
        step(review, recorder)
    assert not recorder.payloads and dispatch_status(review)["requests"] == 0


@pytest.mark.parametrize("mode", ["best", "standard"])
@pytest.mark.parametrize("fault", [None, "hidden", "malformed", "missing"])
def test_best_full_review_never_resends_an_invalid_receipt(tmp_path, mode, fault):
    paths = pair(tmp_path)
    cfg = {"general": {"best_review_scope": "all"},
           "providers": {"openrouter": {"api_key": "fixture-credential"}}}
    recorder = Recorder(fault)
    for attempt in range(2):
        summary = run_full_review(*paths, cfg, source_language="en", target_language="ar",
                                  mode=mode, ledger_dir=tmp_path, sender_factory=lambda: recorder)
        assert len(recorder.payloads) == 1 and summary["requests"] == 1 - attempt
        packet = assert_clean(recorder.payloads[0])
        assert packet["current"][4]["source"] == "Beacon-ASS-5 Blue sky"
        if fault in ("malformed", "missing"):
            assert summary["state"] == "incomplete" and summary["last"]["state"] == "blocked"
            assert summary["checked"] == 0
        else:
            assert summary["state"] == "complete" and summary["checked"] == 10
            assert summary["suggestions"] == int(fault is None)
            assert summary["uncertain"] == int(fault == "hidden")
    if fault is None:
        review = BilingualReview(Path(summary["ledger"]), *paths)
        assert review.status()["proposals"][0]["source_quote"] == "Blue {Secret-ASS-Rain}sky"


def test_v4_entity_receipt_stays_local_and_exact(tmp_path):
    review = BilingualReview(tmp_path / "review.sqlite", *pair(tmp_path, "vtt"))
    old = review._packet_for(["8"], version=4)
    row = old["current"][0]
    assert "Lina &amp; Sam" in row["source"]
    with pytest.raises(ValueError, match="exact quote"):
        review.record(old, reply(old, issue(row, "Lina & Sam")), validate_only=True)
    review.record(old, reply(old, issue(row, "Lina &amp; Sam")), validate_only=True)
    packet = review.packet(selected_ids=["8"])
    proposal, = review.record(packet, reply(packet, issue(packet["current"][0], "Lina & Sam")))["proposals"]
    assert proposal["source_quote"] == "Lina &amp; Sam"
